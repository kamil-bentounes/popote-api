-- ═══════════════════════════════════════════════════════════════════════════
-- 0278 · LES FAITS DU PLACEMENT (plan Semaine et Frigo, W11b, MS5a ; spec § 5.1, critère 56 ; D11, M4)
--
-- `private.donnees_de_placement(p_household, p_now, p_dish)` rend en un `jsonb` ce que `domain.placement.place` reçoit,
-- sans rien écrire :
--  - `meals` : les repas vides à remplir de chaque membre (`private.repas_effectifs` : « rien de prévu », pas passés),
--    d'aujourd'hui à aujourd'hui + 6, selon son réglage (`meal_fill_setting` ; sans réglage, les soirs, rien n'est
--    écrit pour lui), avec la version de leur case (0 sans case) ;
--  - `portions` : les parts bonnes et libres (vivantes, `due_on` après aujourd'hui, réservées par aucun repas ni en
--    attente de devenir : `private.parts_reservees`), leur version, leur plat (le nom de sa plus ancienne part libre), leur état
--    pour le placement (`taken_out`, `fridge`, `freezer`), leur date, leur ancienneté (le jour de congélation au
--    congélateur, sinon de cuisson) et, au frigo, si « Congeler » est permis ; d'un seul plat si `p_dish` est donné ;
--  - `people` : les membres, leur rang d'arrivée (l'ordre des convives) et s'ils ont un réglage ;
--  - `cursor` : l'instant de la plus récente part neuve (créée après `placement_state.answered_at`, comme la bulle
--    `fresh_portions` de 0274), nul quand un seul plat est placé : sa réponse ne vaut pas pour les autres parts.
-- `pose_un_placement` (MS5b) la relira sur l'état propre après un refus.
--
-- `public.placement_etat(p_dish)` en est la porte pour la route, comme `semaine_etat` (0274) : `security definer`,
-- bornée à `auth.uid()` et à son foyer, nulle sans l'un ou l'autre, à l'heure de `public.maintenant()`. Écart au plan
-- (qui faisait appeler `private.donnees_de_placement` par `base.connexion()`) : la liste fermée de
-- `tests/unit/test_architecture.py` ne s'élargit pas, et le foyer est lu dans la même instruction que les faits.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves, en lecture seule, que rien n'appelle encore.
--
-- Retour arrière :
--   drop function public.placement_etat(uuid);
--   drop function private.donnees_de_placement(uuid, timestamptz, uuid);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.donnees_de_placement(p_household uuid, p_now timestamptz, p_dish uuid) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  with jour as (
    select private.jour_de_paris(p_now) as today
  ), membres as (
    select m.id, m.display_name, row_number() over (order by m.created_at, m.id) as rang, f.lunch, f.dinner
      from public.user_profile m
      left join public.meal_fill_setting f on f.person_id = m.id
     where m.household_id = p_household
  ), repas as (
    select r.person_id, r.day, r.meal, r.version
      from jour j
     cross join private.repas_effectifs(p_household, j.today, j.today + 6, p_now) r
      join membres m on m.id = r.person_id
     where r.state = 'nothing_planned' and not r.passed
       and case r.meal when 'dejeuner' then coalesce(m.lunch, false) else coalesce(m.dinner, true) end
  ), libres as (
    select p.*, coalesce(p.cooked_on, private.jour_de_paris(p.prepared_at)) as cuit_le,
           first_value(p.label) over (partition by p.dish_id order by p.created_at, p.id
                                      rows between unbounded preceding and unbounded following) as dish_name
      from public.portion p, jour j
     where p.household_id = p_household
       and p.state in ('au_frais', 'decongelee') and p.due_on > j.today
       and (p_dish is null or p.dish_id = p_dish)
       and not exists (select 1 from private.parts_reservees(p_household, p_now) r where r.portion_id = p.id)
  ), neuves as (
    select max(p.created_at) as curseur
      from public.portion p, jour j
     where p_dish is null
       and p.household_id = p_household
       and p.state in ('au_frais', 'decongelee') and p.due_on > j.today
       and p.created_at > coalesce((select s.answered_at from public.placement_state s
                                     where s.household_id = p_household), '-infinity')
  )
  select jsonb_build_object(
    'today', j.today,
    'horizon_end', j.today + 6,
    'cursor', (select n.curseur from neuves n),
    'people', coalesce((select jsonb_agg(jsonb_build_object('person_id', m.id, 'first_name', m.display_name,
                                                            'rank', m.rang, 'has_setting', m.lunch is not null)
                                         order by m.rang)
                          from membres m), '[]'),
    'meals', coalesce((select jsonb_agg(jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal),
                                                           'person_id', r.person_id, 'slot_version', r.version)
                                        order by r.day, r.meal = 'diner', r.person_id)
                         from repas r), '[]'),
    'portions', coalesce((select jsonb_agg(jsonb_build_object(
                                   'portion_id', l.id, 'version', l.version, 'dish_id', l.dish_id,
                                   'dish_name', l.dish_name, 'dish_short_name', private.nom_court(l.dish_name),
                                   'state', case when l.state = 'decongelee' then 'taken_out'
                                                 when l.location = 'congelateur' then 'freezer' else 'fridge' end,
                                   'due_on', l.due_on, 'for_person_id', l.for_user_id,
                                   'age_on', case when l.location = 'congelateur' and l.state = 'au_frais'
                                                  then private.jour_de_paris(l.frozen_at)
                                                  else l.cuit_le end,
                                   'freezable', case when l.location = 'frigo' and l.state = 'au_frais'
                                                     then private.congelabilite_du_plat(l.recipe_id, l.cuit_le, j.today)
                                                     else 'no' end)
                                 order by l.id)
                            from libres l), '[]'))
    from jour j
$$;
comment on function private.donnees_de_placement(uuid, timestamptz, uuid) is
  'Les faits du placement (repas vides à remplir, parts bonnes et libres, membres, curseur des parts neuves) : ce que domain.placement.place reçoit. Fermée à tout rôle.';
revoke all on function private.donnees_de_placement(uuid, timestamptz, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create function public.placement_etat(p_dish uuid) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
begin
  if v_person is null or v_household is null then
    return null;
  end if;
  return private.donnees_de_placement(v_household, public.maintenant(), p_dish)
         || jsonb_build_object('me', v_person);
end;
$$;
comment on function public.placement_etat(uuid) is
  'Les faits du placement pour la personne connectée et son foyer, à l''heure de la base ; nulle sans personne ou sans foyer.';
revoke all on function public.placement_etat(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.placement_etat(uuid) to authenticated;
