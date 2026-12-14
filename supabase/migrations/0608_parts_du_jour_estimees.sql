-- ═══════════════════════════════════════════════════════════════════════════
-- 0608 · LES PARTS ET LES CASES D'UN FOYER SE LISENT PAR LEURS CLÉS (finitions API, point 1 ; suite de 0607)
--
-- - Les tâches du jour d'« Aujourd'hui » joignent les parts d'un foyer (`private.parts_*`, 0272) aux cases et aux
--   barquettes. Comptées 1 000 lignes, comme toute fonction qui rend une table, elles faisaient hacher toutes les
--   cases de la base, tous foyers confondus. Un foyer a quelques dizaines de parts au plus : l'estimation le dit, et
--   la jointure passe par les clés.
-- - `private.repas_effectifs` (0607) joint ses jours, comptés 1 000 eux aussi (`generate_series` à bornes
--   variables), aux cases du foyer par le jour : le planificateur hachait toutes les cases du foyer (une année
--   d'historique pour quelques repas), et sur une base de peu de foyers, toutes celles de la base. La jointure dit
--   aussi la période, que l'égalité sur le jour impliquait : la lecture suit l'index (foyer, jour), quel que soit
--   le plan. Mêmes lignes.
-- `tests/integration/test_today_perf.py` compte, table par table, les lignes lues par l'écran parmi peu puis parmi
-- plus de voisins.
--
-- Un `create or replace` de l'une des quatre fonctions de parts remettrait son estimation à 1 000 : il doit redire
-- `rows 20`.
-- DROITS : `alter function … rows` n'y touche pas ; ceux de `private.repas_effectifs` sont rappelés (`private.*` à
-- personne).
-- COMPATIBLE avec l'appli en ligne : mêmes fonctions, mêmes lignes ; seul le plan change.
-- RETOUR ARRIÈRE : `alter function … rows 1000` pour chacune des quatre fonctions de parts, puis `create or replace`
-- de `private.repas_effectifs` avec sa définition de 0607.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter function private.parts_reservees(uuid, timestamptz) rows 20;
alter function private.parts_a_jeter_liees(uuid, timestamptz) rows 20;
alter function private.parts_a_sortir(uuid, timestamptz) rows 20;
alter function private.parts_a_manger_aujourdhui(uuid, timestamptz) rows 20;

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
       and s.day between p_from and p_to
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
