-- ═══════════════════════════════════════════════════════════════════════════
-- 0908 · « UN AUTRE PLAT » PREND LE FRIGO D'ABORD, MÊME LA PART DE L'AUTRE
-- (spec Semaine et Frigo § 5.2 « Un autre plat » : « le frigo d'abord » ; règle 2 du placement ; verif-parcours, tour 5 :
-- un crumble avec, au frigo, une part de Sam qui ne tiendra pas et, au congélateur, une part de Léa ; Léa › vendredi
-- midi › Un autre plat › Crumble : sa part congelée était posée, une corvée « à sortir ce soir » naissait, et la part du
-- frigo finissait jetée)
--
-- La part choisie pour un convive suivait d'abord à qui elle est destinée (la sienne, de personne, de l'autre), puis
-- son lieu (sortie, frigo, congélateur) : sa part congelée passait avant la part du frigo de l'autre. Le placement
-- (`domain.placement`, ligne 249 de la vérification) va un lieu après l'autre, puis, dans chaque lieu, la sienne,
-- celle de personne, celle de l'autre. Les deux fonctions de la feuille d'un repas en font autant :
--  1. `private.plats_pour_un_repas` : la ligne du plat dit la part du frigo (« à manger avant le 21 »), et non plus
--     la part congelée (« à sortir ce soir »).
--  2. `public.change_un_repas` : chaque convive prend cette part. Sur un repas à deux, les convives se servent l'un
--     après l'autre (0864) : la part destinée à un convive qui ne s'est pas encore servi passe après toutes les autres,
--     sinon le premier servi prendrait la part du frigo de l'autre et lui laisserait la sienne, congelée.
-- Une part congelée sur un repas d'aujourd'hui reste le dernier recours, et la part déjà posée sur la case reste
-- prise d'abord : ces clés-là ne bougent pas.
--
-- Les fonctions changent en place, comme en 0864 : un passage pas reconnu, ou trouvé deux fois, lève. Aucune migration
-- plus haute ne les reprend.
-- DROITS : ceux des fonctions redéfinies sont redits.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes statuts, mêmes champs ; seule la part choisie change.
-- RETOUR ARRIÈRE : remettre les passages d'avant (inverser les remplacements ci-dessous).
-- NUMÉRO : tranche 0900-0909.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_remplacements constant text[][] := array[
    array['private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz)',
          $a$              case when l.for_user_id = p_person then 0 when l.for_user_id is null then 1 else 2 end,
              case when l.state = 'decongelee' then 0 when l.congelee then 2 else 1 end,
$a$,
          $r$              case when l.state = 'decongelee' then 0 when l.congelee then 2 else 1 end,
              case when l.for_user_id = p_person then 0 when l.for_user_id is null then 1 else 2 end,
$r$],
    array['public.change_un_repas(uuid, date, text, jsonb)',
          $a$                  case when p.for_user_id = v_guest.person_id then 0 when p.for_user_id is null then 1 else 2 end,
                  case when p.state = 'decongelee' then 0 when p.location = 'congelateur' then 2 else 1 end,
$a$,
          $r$                  -- La part destinée à un convive de ce repas qui ne s'est pas encore servi lui reste.
                  exists (select 1 from private.convives_du_repas(p_persons) o
                           where o.person_id = p.for_user_id and o.person_id <> v_guest.person_id
                             and o.kind = 'portion' and o.dish_id = v_guest.dish_id
                             and not v_assignments @> jsonb_build_array(jsonb_build_object('person_id', o.person_id))
                             and not v_missing @> jsonb_build_array(o.person_id)),
                  case when p.state = 'decongelee' then 0 when p.location = 'congelateur' then 2 else 1 end,
                  case when p.for_user_id = v_guest.person_id then 0 when p.for_user_id is null then 1 else 2 end,
$r$]];
  v_fonction regprocedure;
  v_avant text;
  v_corps text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_fonction := v_remplacements[i][1]::regprocedure;
    v_avant := v_remplacements[i][2];
    v_corps := pg_get_functiondef(v_fonction);
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage n''a pas été reconnu', v_fonction;
    end if;
    execute replace(v_corps, v_avant, v_remplacements[i][3]);
  end loop;
end $migration$;

revoke all on function private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.change_un_repas(uuid, date, text, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.change_un_repas(uuid, date, text, jsonb) to authenticated;
