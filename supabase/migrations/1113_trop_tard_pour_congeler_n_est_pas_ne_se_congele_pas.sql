-- ═══════════════════════════════════════════════════════════════════════════
-- 1113 · « TROP TARD POUR LES CONGELER » N'EST PAS « CE PLAT NE SE CONGÈLE PAS » (spec Semaine et Frigo § 4.2 et
-- § 5.1 ; défaut verif-monde-cuisine, 17/12)
--
-- `private.congelabilite_du_plat` (0270) rend `no` pour une part cuite il y a plus de deux jours comme pour une recette
-- qui ne se congèle pas : le placement disait « Ce plat ne se congèle pas. » d'un gâteau rangé lundi dont l'écran du
-- rangement venait de dire « Je ne sais pas s'il se congèle ». Dans les faits du placement, `freezable` vaut
-- désormais `too_late` quand seule la date l'empêche ; une recette qui ne se congèle pas reste `no`, même trop tard,
-- comme `private.refus_de_congeler` (0275) dit `not_freezable` avant `freeze_too_late`.
--
-- Redéfinie à signature égale : `private.donnees_de_placement` (0278), la seule clé `freezable` d'une part change.
-- `congelabilite_du_plat` ne change pas : le Frigo, Aujourd'hui et la bulle de la Semaine la lisent comme avant.
--
-- DROITS : inchangés (`create or replace` les garde ; fermée à tout rôle, 0278).
-- COMPATIBLE avec l'appli en ligne : elle ne lit pas le placement.
-- RETOUR ARRIÈRE : `create or replace` de `private.donnees_de_placement` avec sa définition de 0278.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.donnees_de_placement(p_household uuid, p_now timestamptz, p_dish uuid) returns jsonb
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
                                   'freezable', case when l.location <> 'frigo' or l.state <> 'au_frais' then 'no'
                                                     when private.recette_se_congele(l.recipe_id) = 'no' then 'no'
                                                     when private.congelabilite_du_plat(l.recipe_id, l.cuit_le, j.today) = 'no'
                                                     then 'too_late'
                                                     else private.congelabilite_du_plat(l.recipe_id, l.cuit_le, j.today) end)
                                 order by l.id)
                            from libres l), '[]'))
    from jour j
$$;
