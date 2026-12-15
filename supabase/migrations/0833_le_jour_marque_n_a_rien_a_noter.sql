-- ═══════════════════════════════════════════════════════════════════════════
-- 0833 · UN JOUR MARQUÉ « JE NE NOTE PAS CE JOUR » N'A PLUS RIEN À NOTER (spec Semaine et Frigo § 4.5, critère 42)
--
-- `needs_noting` de `private.repas_effectifs` (0608) ignorait `day_not_noted` : seules les cartes du rattrapage
-- (`private.repas_a_rattraper`, 0273) excluaient le jour marqué. Le détail du jour (`public.jour_detail`) et la
-- grille de la semaine (`public.semaine_etat`) montraient donc « Noter ce repas » sous un jour marqué, et la feuille
-- s'ouvrait sur « C'est tout rattrapé ! ». `needs_noting` est désormais faux pour les repas d'un jour que leur personne
-- a marqué, comme la carte : tous les lecteurs disent la même chose. Le jour marqué d'une personne ne change rien aux
-- repas de l'autre. `jour_detail` rendait déjà `marked` pour la personne lue : rien de neuf n'est montré à l'autre.
-- Le filtre de `repas_a_rattraper` devient redondant ; il reste, sans effet.
--
-- `create or replace` de la définition de 0608 : un `not exists` de plus dans `needs_noting`, par la clé primaire
-- (`person_id`, `day`) de `day_not_noted`.
-- DROITS : `create or replace` les garde ; rappelés (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes colonnes ; `needs_noting` faux sur un jour marqué.
-- RETOUR ARRIÈRE : `create or replace` de `private.repas_effectifs` avec sa définition de 0608.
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
           and not exists (select 1 from public.day_not_noted d where d.person_id = e.person_id and d.day = e.day)
    from etats e
$$;

revoke all on function private.repas_effectifs(uuid, date, date, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
