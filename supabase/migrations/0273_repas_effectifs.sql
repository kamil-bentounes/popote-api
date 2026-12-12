-- ═══════════════════════════════════════════════════════════════════════════
-- 0273 · LES REPAS TELS QUE LA SEMAINE LES MONTRE (plan Semaine et Frigo, W7a, MS4a1 ; spec § 4.4, § 4.5, § 5.1 à § 5.3)
--
-- Une seule définition de l'état d'un repas, que la semaine, sa bulle, le rattrapage, le placement, les fournisseurs
-- d'état d'« Aujourd'hui », les rappels et Cuisiner appelleront : une ligne par personne, jour et repas (midi, soir), la
-- case existât-elle ou non (version 0), l'état d'après le cycle de vie d'une part prévue, et « à noter » quand le repas
-- est passé (D17) sans être noté. Le rattrapage (D22) et les repas à remplir encore vides (§ 5.1) s'en déduisent.
-- Toutes reçoivent l'instant (`p_now`) : aucune ne lit d'horloge.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves, en lecture seule, fermées à tout rôle.
--
-- Retour arrière :
--   drop function private.repas_vides(uuid, date, integer, timestamptz), private.repas_a_rattraper(uuid, timestamptz),
--     private.repas_effectifs(uuid, date, date, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- `state` : nothing_planned | planned | away | eaten | eaten_other | nothing_eaten ; `plan_kind` (portion | other) et
-- `other_label` ne valent que pour `planned`. La part d'une case prévue la prévoit tant qu'elle est bonne, ou à jeter mais
-- liée à un repas passé depuis 7 jours au plus (B2, comme `parts_a_jeter_liees`) ; sinon elle a quitté le repas. Une
-- case prévue sans part se lit ensuite : « pas là », puis le premier extra planifié (« Resto »). « Pas là » n'est pas
-- une note : il reste à noter une fois passé.
create function private.repas_effectifs(p_household uuid, p_from date, p_to date, p_now timestamptz)
returns table (person_id uuid, day date, meal text, slot_id uuid, version int, state text, plan_kind text, portion_id uuid,
               other_label text, set_by uuid, skipped boolean, passed boolean, needs_noting boolean)
language sql stable set search_path = public, pg_temp as $$
  with repas as (
    select u.id as person_id, p_from + n as day, m.meal, s.id as slot_id, coalesce(s.version, 0) as version,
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
    from etats e
$$;

-- Les cartes de rattrapage d'une personne (bulle 4, S4) : ses repas à noter, hors des jours qu'elle a marqués « je ne
-- note pas ce jour », du plus ancien au plus récent.
create function private.repas_a_rattraper(p_person uuid, p_now timestamptz)
returns table (day date, meal text, slot_id uuid, version int, state text, plan_kind text, portion_id uuid, other_label text)
language sql stable set search_path = public, pg_temp as $$
  select r.day, r.meal, r.slot_id, r.version, r.state, r.plan_kind, r.portion_id, r.other_label
    from public.user_profile u
   cross join lateral private.repas_effectifs(u.household_id, private.jour_de_paris(p_now) - 7,
                                              private.jour_de_paris(p_now), p_now) r
   where u.id = p_person and r.person_id = p_person and r.needs_noting
     and not exists (select 1 from public.day_not_noted d where d.person_id = p_person and d.day = r.day)
   order by r.day, r.meal = 'diner'
$$;

-- Les repas qu'une personne remplit (son réglage ; sans réglage, les soirs) et qui n'ont encore rien de prévu, de
-- `p_from` sur `p_days` jours, à partir du prochain repas pas encore passé. « Resto » et « pas là » les remplissent.
create function private.repas_vides(p_person uuid, p_from date, p_days integer, p_now timestamptz)
returns table (day date, meal text, slot_id uuid, version int)
language sql stable set search_path = public, pg_temp as $$
  select r.day, r.meal, r.slot_id, r.version
    from public.user_profile u
    left join public.meal_fill_setting f on f.person_id = u.id
   cross join lateral private.repas_effectifs(u.household_id, p_from, p_from + p_days - 1, p_now) r
   where u.id = p_person and r.person_id = p_person and r.state = 'nothing_planned' and not r.passed
     and case r.meal when 'dejeuner' then coalesce(f.lunch, false) else coalesce(f.dinner, true) end
   order by r.day, r.meal = 'diner'
$$;

revoke all on function private.repas_effectifs(uuid, date, date, timestamptz), private.repas_a_rattraper(uuid, timestamptz),
  private.repas_vides(uuid, date, integer, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
