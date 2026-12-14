-- ═══════════════════════════════════════════════════════════════════════════
-- 0602 · « À NOTER » COMMENCE À L'ARRIVÉE (plan Semaine et Frigo, D17, D22 ; finitions API, point 9)
--
-- Un compte créé aujourd'hui lisait ses 7 jours d'avant comme autant de repas pas notés (« 14 repas pas notés » dès le
-- premier écran). Un repas fini avant la création du profil (`user_profile.created_at`, l'arrivée au foyer : un profil
-- naît avec son foyer ou à l'acceptation de l'invitation) n'est plus à noter. L'instant, et non le jour : arrivé à 16 h,
-- on n'est pas interrogé sur le midi fini à 15 h, mais sur le soir. `entre_le` (0049) n'est pas l'arrivée : c'est le
-- premier mois que le Budget compte, le 1er du mois suivant pour un invité.
--
-- La correction est faite à la source, `needs_noting` de `private.repas_effectifs` (0273) : la grille de la semaine
-- (0274), le jour (0456), la bulle 4 et les cartes de rattrapage (`private.repas_a_rattraper`, 0273 ;
-- `public.repas_a_rattraper_de`, 0287) et les relances « Jour à renseigner » (`private.jours_a_renseigner`, 0289)
-- disent la même chose. Aucune écriture ne lit `needs_noting` : rattraper un repas reste permis comme avant.
--
-- Redéfinie à signature égale : `private.repas_effectifs` (0273), une colonne interne de plus dans sa CTE.
--
-- DROITS : inchangés, rappelés ci-dessous (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : mêmes colonnes ; seuls des repas d'avant l'arrivée cessent d'être à noter.
-- RETOUR ARRIÈRE : `create or replace` de `private.repas_effectifs` avec sa définition de 0273.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.repas_effectifs(p_household uuid, p_from date, p_to date, p_now timestamptz)
returns table (person_id uuid, day date, meal text, slot_id uuid, version int, state text, plan_kind text, portion_id uuid,
               other_label text, set_by uuid, skipped boolean, passed boolean, needs_noting boolean)
language sql stable set search_path = public, pg_temp as $$
  with repas as (
    select u.id as person_id, u.created_at as arrived_at, p_from + n as day, m.meal, s.id as slot_id,
           coalesce(s.version, 0) as version,
           s.state as slot_state, s.away, s.portion_id as slot_portion, s.set_by,
           coalesce(s.catchup_skipped, false) as skipped,
           private.fin_du_repas(p_from + n, m.meal) <= p_now as passed
      from public.user_profile u
     cross join generate_series(0, p_to - p_from) as n
     cross join (values ('dejeuner'), ('diner')) as m (meal)
      left join public.meal_slot s
        on s.household_id = p_household and s.user_profile_id = u.id and s.day = p_from + n and s.meal = m.meal
     where u.household_id = p_household
  ), lus as (
    select r.*,
           case when p.state in ('au_frais', 'decongelee')
                 and (p.due_on > private.jour_de_paris(p_now)
                      or (r.passed and r.day >= private.jour_de_paris(p_now) - 7))
                then p.id end as planned_portion,
           (select e.label from public.meal_extra e
             where e.meal_slot_id = r.slot_id and e.planifie
             order by e.created_at, e.id limit 1) as planned_label
      from repas r
      left join public.portion p on p.id = r.slot_portion
  ), etats as (
    select l.*,
           case
             when l.slot_state = 'saute' then 'nothing_eaten'
             when l.slot_state = 'mange' and l.slot_portion is not null then 'eaten'
             when l.slot_state = 'mange' then 'eaten_other'
             when l.planned_portion is not null then 'planned'
             when l.away then 'away'
             when l.planned_label is not null then 'planned'
             else 'nothing_planned'
           end as state
      from lus l
  )
  select e.person_id, e.day, e.meal, e.slot_id, e.version, e.state,
         case when e.state = 'planned' then case when e.planned_portion is not null then 'portion' else 'other' end end,
         case e.state when 'eaten' then e.slot_portion when 'planned' then e.planned_portion end,
         case when e.state = 'planned' and e.planned_portion is null then e.planned_label end,
         e.set_by, e.skipped, e.passed,
         e.passed and e.state in ('nothing_planned', 'planned', 'away') and not e.skipped
           and e.day >= private.jour_de_paris(p_now) - 7
           and private.fin_du_repas(e.day, e.meal) > e.arrived_at
    from etats e
$$;

revoke all on function private.repas_effectifs(uuid, date, date, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
