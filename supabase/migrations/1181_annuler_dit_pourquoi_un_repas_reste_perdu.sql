-- ═══════════════════════════════════════════════════════════════════════════
-- 1181 · ANNULER « MANGER EN PLUS » DIT POURQUOI UN REPAS RESTE PERDU (spec Semaine et Frigo § 10 ; verif-banc,
--        tour 4, T4-14 : deux burritos du frigo, jamais congelés, mangés en plus puis « Annuler » ; le samedi soir de
--        Sam avait pris un pot-au-feu entre-temps, et l'écran disait « une part sortie ne retourne pas au congélateur »)
--
-- Une part rendue ne reprend pas un repas qu'elle avait quitté pour deux raisons que l'écran dit différemment : le
-- repas a pris autre chose depuis (« a changé entre-temps »), ou la part, sortie du congélateur, n'y tient plus
-- (`due_on <= day`). `private.rend_les_repas_quittes` (0953) rendait les deux sous la même forme ; chaque repas perdu
-- porte désormais `reason` : `taken` si le repas n'est plus libre, sinon `expires_before`. Le premier l'emporte : la
-- personne voit que le repas a changé, la date de la part ne change rien à ce qu'elle peut y faire.
--
-- Les annulations déjà faites gardent leurs `lost_meals` pour le rejeu (0953) : ils reçoivent leur raison, relue de
-- la part qui portait le repas (`expires_before` si sa date ne l'atteint pas, sinon `taken`).
--
-- NUMÉRO : tranche 1180-1189 ; seul 0953 a défini cette fonction.
-- DROITS : ceux de la fonction redéfinie sont redits.
-- COMPATIBLE avec l'appli en ligne : un champ de plus dans chaque repas de `lost_meals` (annulation d'une saisie,
--   retrait d'une ligne), que le schéma de l'API annonce dans la même livraison ; l'appli d'avant l'ignore.
-- RETOUR ARRIÈRE : recréer la fonction de 0953 ;
--   `update public.meal_entry set lost_meals = (select jsonb_agg(m - 'reason') from jsonb_array_elements(lost_meals) m)
--    where jsonb_array_length(lost_meals) > 0`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.rend_les_repas_quittes(p_household uuid, p_meals jsonb, p_by uuid) returns jsonb
language plpgsql volatile set search_path = public, pg_temp as $$
declare
  v_lost jsonb;
begin
  perform 1
     from public.meal_slot s
     join jsonb_to_recordset(p_meals) as r (person_id uuid, day date, meal text)
       on s.user_profile_id = r.person_id and s.day = r.day and s.meal = r.meal
    where s.household_id = p_household
    order by s.id
      for update of s;

  -- Le repas d'un membre parti du foyer depuis n'est plus à rendre.
  with repas as (
    select r.*, p.due_on > r.day as reaches, s.id as slot_id,
           (s.id is null
            or (s.state = 'prevu' and s.portion_id is null and not s.away
                and not exists (select 1 from public.meal_extra x where x.meal_slot_id = s.id and x.planifie))) as free
      from jsonb_to_recordset(p_meals) as r (portion_id uuid, person_id uuid, day date, meal text, notice_id uuid)
      join public.portion p on p.id = r.portion_id
      join public.user_profile u on u.id = r.person_id and u.household_id = p_household
      left join public.meal_slot s
        on s.household_id = p_household and s.user_profile_id = r.person_id and s.day = r.day and s.meal = r.meal
  ), libres as (
    select * from repas where free and reaches
  ), rattachees as (
    update public.meal_slot s set portion_id = l.portion_id
      from libres l
     where s.id = l.slot_id
  ), nees as (
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, set_by)
    select p_household, l.person_id, l.day, l.meal, 'prevu', l.portion_id, p_by
      from libres l
     where l.slot_id is null
  ), avis as (
    delete from public.portion_taken_notice n
     using libres l
     where n.id = l.notice_id
  )
  select coalesce(jsonb_agg(jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal),
                                               'person_id', r.person_id,
                                               'reason', case when r.free then 'expires_before' else 'taken' end)
                            order by r.day, r.meal = 'diner', r.person_id), '[]')
    into v_lost
    from repas r
   where r.meal in ('dejeuner', 'diner')
     and not exists (select 1 from libres l where l.person_id = r.person_id and l.day = r.day and l.meal = r.meal);
  return v_lost;
end $$;
comment on function private.rend_les_repas_quittes(uuid, jsonb, uuid) is
  'Chaque part rendue reprend les repas notés encore libres où elle est encore bonne (la case partie renaît, posée '
  'par p_by ; l''avis du repas s''efface) ; rend les autres, du midi et du soir, avec leur raison : [{day, meal de '
  'l''API, person_id, reason}], reason `taken` (le repas a pris autre chose) ou `expires_before` (la part n''y tient '
  'plus). Les repas sont déjà verrouillés (private.verrouille_la_saisie), les parts rendues.';

revoke all on function private.rend_les_repas_quittes(uuid, jsonb, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

update public.meal_entry e
   set lost_meals = (
     select jsonb_agg(
              m || jsonb_build_object('reason', case when exists (
                select 1
                  from jsonb_to_recordset(private.repas_quittes(e.id) || e.portion_meals)
                         as q (portion_id uuid, person_id uuid, day date, meal text)
                  join public.portion p on p.id = q.portion_id
                 where q.person_id = (m ->> 'person_id')::uuid and q.day = (m ->> 'day')::date
                   and private.repas_de_l_api(q.meal) = m ->> 'meal' and p.due_on <= q.day
              ) then 'expires_before' else 'taken' end)
              order by i)
       from jsonb_array_elements(e.lost_meals) with ordinality as l (m, i))
 where jsonb_array_length(e.lost_meals) > 0;
