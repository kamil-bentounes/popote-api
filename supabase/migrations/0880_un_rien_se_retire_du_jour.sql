-- ═══════════════════════════════════════════════════════════════════════════
-- 0880 · UN « RIEN MANGÉ » SE RETIRE DANS LE DÉTAIL DU JOUR (spec Semaine et Frigo § 4.4 et § 6)
--
-- « Rien mangé » est une note : elle se retire dans le détail du jour. `public.annule_une_saisie` (0288) défait déjà
-- une saisie `nothing` et rend la case à son état d'avant, mais le détail du jour ne la désignait pas : un repas noté
-- « rien » n'a aucune ligne, donc aucun `entry_id`. Les blocs `lunch` et `dinner` portent désormais `nothing_entry`
-- (`id`, `version`) : la saisie « rien » du repas quand elle est sa dernière saisie vivante (seule la dernière
-- s'annule) et que le jour se change encore ; sinon nul, dont un « rien » de l'ancienne appli, qui n'a pas de saisie.
--
-- `create or replace` de la définition de 0456 : une sous-requête `rien` de plus, et sa clé dans les deux blocs.
-- DROITS : `create or replace` les garde ; rappelés.
-- COMPATIBLE avec l'appli en ligne : même signature ; une clé de plus dans deux objets.
-- RETOUR ARRIÈRE : `create or replace` de `public.jour_detail` avec sa définition de 0456.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.jour_detail(p_person uuid, p_day date)
returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_editable constant boolean := p_day >= v_today - 7;
begin
  if v_household is null or p_day is null or not private.peut_voir_les_valeurs_de(p_person) then
    return null;
  end if;

  return (
    with repas as (
      select r.meal, jsonb_build_object(
               'person_id', r.person_id, 'version', r.version, 'state', r.state, 'needs_noting', r.needs_noting,
               -- Le plan d'une case de la semaine (0274) : la part prévue ou mangée, ou l'autre chose dite.
               'plan', case when r.portion_id is not null then jsonb_build_object(
                              'kind', 'portion',
                              'dish', jsonb_build_object('dish_id', p.dish_id, 'short_name', private.nom_court(p.label),
                                                         'image_id', img.id),
                              'portion_id', r.portion_id, 'for_person_id', p.for_user_id, 'label', p.label)
                            when coalesce(r.other_label, note.label) is not null then jsonb_build_object(
                              'kind', 'other', 'label', coalesce(r.other_label, note.label))
                       end,
               'set_by', r.set_by, 'skipped', r.skipped) as case_du_repas
        from private.repas_effectifs(v_household, p_day, p_day, v_now) r
        left join public.portion p on p.id = r.portion_id
        left join public.recipe img on img.id = p.recipe_id and img.image_url is not null
        left join lateral (select x.label from public.meal_extra x
                            where r.state = 'eaten_other' and x.meal_slot_id = r.slot_id
                            order by x.planifie, x.created_at, x.id
                            limit 1) note on true
       where r.person_id = p_person
    ), cases as (
      select s.id, s.meal, s.state, s.portion_id
        from public.meal_slot s
       where s.household_id = v_household and s.user_profile_id = p_person and s.day = p_day
    ), lignes as (
      -- La part mangée du repas, et la saisie qui l'a notée s'il y en a une (l'ancienne appli n'en écrivait pas).
      select c.meal, 0 as rang, null::timestamptz as created_at, null::int as item_index, p.id,
             jsonb_build_object(
               'line_id', p.id, 'kind', 'portion', 'provenance', 'portion', 'label', p.label, 'quantity', null,
               'kcal', round(p.kcal)::int, 'protein_g', round(p.protein_g, 1), 'estimated', p.values_estimated,
               'entry_id', e.id, 'line_version', e.version, 'editable', v_editable and e.id is not null) as ligne
        from cases c
        join public.portion p on p.id = c.portion_id
        left join lateral (select e.id, e.version from public.meal_entry e
                            where e.person_id = p_person and e.day = p_day and e.meal = c.meal and e.kind = 'meal'
                              and e.cancelled_at is null and e.portion_id = c.portion_id
                            order by e.created_at desc
                            limit 1) e on true
       where c.state = 'mange'
      union all
      select c.meal, 1, x.created_at, l.item_index, x.id,
             jsonb_build_object(
               'line_id', x.id, 'kind', k.kind,
               'provenance', case k.kind when 'portion' then 'portion' when 'food' then 'known_food'
                                         else 'estimate' end,
               'label', x.label,
               'quantity', case when k.kind = 'portion' then null
                                when l.amount is not null then jsonb_build_object('amount', l.amount, 'unit', l.unit)
                                when x.grams is not null then jsonb_build_object('amount', x.grams, 'unit', 'g') end,
               'kcal', round(x.kcal)::int, 'protein_g', round(x.protein_g, 1),
               'estimated', coalesce(l.estimated, false), 'entry_id', l.entry_id, 'line_version', l.version,
               'editable', v_editable and l.entry_id is not null)
        from cases c
        join public.meal_extra x on x.meal_slot_id = c.id
        left join public.meal_entry_line l on l.extra_id = x.id
       cross join lateral (select case when l.portion_id is not null then 'portion'
                                       when x.aliment_id is not null or x.food_id is not null then 'food'
                                       else 'free' end as kind) k
       where not x.planifie or c.state = 'mange'
    ), blocs as (
      select case when g.meal in ('petit_dejeuner', 'collation') then 'rest' else g.meal end as bloc,
             jsonb_agg(g.ligne order by g.meal = 'collation', g.rang, g.created_at, g.item_index, g.id) as lignes
        from lignes g
       group by 1
    ), rien as (
      -- La saisie « rien » d'un repas noté « rien », si c'est sa dernière saisie vivante : celle qui s'annule.
      select c.meal, jsonb_build_object('id', d.id, 'version', d.version) as saisie
        from cases c
       cross join lateral (select e.id, e.version, e.kind from public.meal_entry e
                            where e.household_id = v_household and e.person_id = p_person and e.day = p_day
                              and e.meal = c.meal and e.finalisee and not e.tombstone and e.cancelled_at is null
                            order by e.created_at desc, e.id desc
                            limit 1) d
       where v_editable and c.state = 'saute' and d.kind = 'nothing'
    ), notes as (
      select count(*) filter (where c.meal in ('dejeuner', 'diner') and c.state in ('mange', 'saute')) = 2 as complet
        from cases c
    )
    select jsonb_build_object(
      'person_id', p_person,
      'day', p_day,
      'future', p_day > v_today,
      'editable', v_editable,
      'complete', n.complet and not m.marque,
      'marked', m.marque,
      'gauges', (select case when p_day <= v_today then jsonb_build_object(
                          'energy_kcal', j.energy, 'protein_g', j.protein,
                          'goal', case when j.goals_set then jsonb_build_object('energy_kcal', j.energy_goal,
                                                                                 'protein_g', j.protein_goal) end) end
                   from private.journee_calculee(p_person, v_household, p_day) j),
      'blocks', jsonb_build_object(
        'lunch', jsonb_build_object(
          'meal', (select r.case_du_repas from repas r where r.meal = 'dejeuner'),
          'nothing_entry', (select z.saisie from rien z where z.meal = 'dejeuner'),
          'lines', coalesce((select b.lignes from blocs b where b.bloc = 'dejeuner'), '[]')),
        'dinner', jsonb_build_object(
          'meal', (select r.case_du_repas from repas r where r.meal = 'diner'),
          'nothing_entry', (select z.saisie from rien z where z.meal = 'diner'),
          'lines', coalesce((select b.lignes from blocs b where b.bloc = 'diner'), '[]')),
        'rest', jsonb_build_object(
          'lines', coalesce((select b.lignes from blocs b where b.bloc = 'rest'), '[]'))),
      'server_now', v_now)
      from notes n
     cross join (select exists (select 1 from public.day_not_noted d
                                 where d.person_id = p_person and d.day = p_day) as marque) m
  );
end $$;

revoke all on function public.jour_detail(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.jour_detail(uuid, date) to authenticated;
