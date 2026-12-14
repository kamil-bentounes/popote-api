-- ═══════════════════════════════════════════════════════════════════════════
-- 0607 · LES REPAS D'UN FOYER SE LISENT PAR INDEX (finitions API, point 1 ; preuves de charge #1051)
--
-- « Aujourd'hui » lisait 1,4 s au p95 sous 50 lecteurs en local pour une borne de 300 ms. La cause est la base, pas le
-- pool : `private.repas_effectifs` (0273, redéfinie en 0602), que l'écran appelle plusieurs fois, parcourait deux
-- tables entières, tous foyers confondus.
-- - L'extra prévu d'une case (`planned_label`) se cherchait par `meal_slot_id` seul, quand le seul index de
--   `meal_extra` commence par `household_id` : un parcours de toute la table par case et par sous-requête. Le nouvel
--   index sert aussi la cascade de `meal_slot` (une case supprimée ne parcourt plus les extras).
-- - La barquette d'une case se joignait à `portion` : le planificateur, qui compte 1 000 lignes pour tout
--   `generate_series` à bornes variables, préférait un hachage de toutes les barquettes de la base aux quelques
--   lectures par clé. Elle se lit désormais par une sous-requête sur la clé, comme l'extra. Même résultat : la case
--   n'a pas de barquette, ou la barquette n'est pas prévue, et la colonne est nulle.
-- `tests/integration/test_today_perf.py` compte les pages lues par l'écran, seul puis avec des voisins.
--
-- Création non `concurrently` (impossible en migration) : `meal_extra` a quelques milliers de lignes.
-- DROITS : un index n'en porte pas ; ceux de `private.repas_effectifs` sont rappelés (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : mêmes colonnes, mêmes lignes ; seul le plan change.
-- RETOUR ARRIÈRE : `drop index public.meal_extra_meal_slot_id_idx;` puis `create or replace` de
-- `private.repas_effectifs` avec sa définition de 0602.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create index meal_extra_meal_slot_id_idx on public.meal_extra (meal_slot_id);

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
           (select p.id from public.portion p
             where p.id = r.slot_portion and p.state in ('au_frais', 'decongelee')
               and (p.due_on > private.jour_de_paris(p_now)
                    or (r.passed and r.day >= private.jour_de_paris(p_now) - 7))) as planned_portion,
           (select e.label from public.meal_extra e
             where e.meal_slot_id = r.slot_id and e.planifie
             order by e.created_at, e.id limit 1) as planned_label
      from repas r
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
