-- ═══════════════════════════════════════════════════════════════════════════
-- 0740 · LA CUISINE SANS L'APPAREIL EN PANNE, ET CE QUI RESTE À FINIR (plan Cuisiner, spec § 11.3)
--
-- `private.cuisiner_demarre_les_minuteurs` ne démarre plus le minuteur d'une étape dont l'appareil est en panne
-- (`cook_session_appliance.available` faux, « Le blender est pris ») : « Raté → refaire » sur cette étape relançait
-- aussitôt un minuteur sur l'appareil qui ne marche pas, et la carte faisait attendre la fin d'une cuisson
-- impossible. Sans minuteur, `private.cuisiner_reste_a_finir` offre « Terminer quand même ». Une session sans ligne
-- d'appareil (aucun équipage posé) les tient tous pour disponibles, comme avant. Le reste du corps est celui de 0343.
--
-- `private.cuisiner_cuisine` compte dans `progress.done` les seules étapes faites : une étape passée reste à
-- finir, comme `private.cuisiner_reste_a_finir` (0391) la nomme ; le compteur disait 5/5 quand la cuisine offrait
-- encore « Terminer quand même ». Le reste du corps est celui de 0399.
--
-- VERROUS : aucun de plus ; les deux fonctions suivent ceux de leur appelant.
--
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes formes de réponse ; le compteur d'une session avec
-- une étape passée baisse d'autant, et une étape sur un appareil en panne attend sans minuteur.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_demarre_les_minuteurs` de 0343 et `private.cuisiner_cuisine` de 0399
-- (les minuteurs déjà posés restent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_demarre_les_minuteurs(p_session uuid, p_at timestamptz, p_by uuid)
returns void
language sql set search_path = '' as $$
  insert into public.cook_timer
    (session_id, step_id, kind, label_code, minutes, started_at, ends_at, appliance, recipe_ids, created_by)
  select st.session_id, st.step_id, 'step', st.label_code, st.duration_min, ready.at,
         ready.at + make_interval(mins => st.duration_min), st.appliance, st.recipe_ids, p_by
    from public.cook_step_state st
   cross join lateral (
     select greatest(p_at, max(d.done_at)) as at, count(*) as done
       from public.cook_step_state d
      where d.session_id = st.session_id and d.step_id = any (st.depends_on) and d.state = 'done'
   ) ready
   where st.session_id = p_session
     and st.nature = 'alone'
     and st.state = 'todo'
     and ready.done = cardinality(st.depends_on)
     and not exists (select 1 from public.cook_timer t
                      where t.session_id = st.session_id and t.step_id = st.step_id and t.state = 'running')
     and not exists (select 1 from public.cook_session_appliance a
                      where a.session_id = st.session_id and a.appliance_code = st.appliance and not a.available);
$$;

create or replace function private.cuisiner_cuisine(p_session uuid, p_cook int, p_reader uuid, p_now timestamptz)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_session public.cook_session;
  v_current_step text;
  v_current jsonb;
  v_waiting_for jsonb := '[]';
  v_finish_at timestamptz;
begin
  select * into v_session from public.cook_session s where s.id = p_session;

  select c.step_id, private.cuisiner_carte(st) || jsonb_build_object('given_at', c.given_at)
    into v_current_step, v_current
    from private.cuisiner_cartes_en_cours(p_session, p_now) c
    join public.cook_step_state st on st.session_id = p_session and st.step_id = c.step_id
   where c.cook_index = p_cook;

  if v_current is null then
    select coalesce(jsonb_agg(jsonb_build_object(
             'step_id', dep.step_id,
             'ready_in_min', case when t.id is not null
                                  then ceil(extract(epoch from greatest(t.ends_at - p_now, interval '0')) / 60)::int
                             end)
           order by dep.rank), '[]')
      into v_waiting_for
      from (select st.depends_on from public.cook_step_state st
             where st.session_id = p_session and st.cook_index = p_cook and st.state = 'todo'
             order by st.rank limit 1) upcoming
      join public.cook_step_state dep on dep.session_id = p_session and dep.step_id = any (upcoming.depends_on)
      left join public.cook_timer t
        on t.session_id = p_session and t.step_id = dep.step_id and t.state = 'running'
     where dep.step_id not in (select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f);
  end if;

  select p.origin_at + make_interval(mins => p.finish_min) + coalesce((
           select sum(greatest(least(coalesce(pause.to_at, p_now), p_now) - greatest(pause.from_at, p.origin_at),
                               interval '0'))
             from public.cook_pause pause
            where pause.session_id = p_session), interval '0')
    into v_finish_at
    from public.cook_plan p
   where p.id = v_session.current_plan_id;

  return jsonb_build_object(
    'session_state', v_session.state,
    'current', v_current,
    'waiting_for', v_waiting_for,
    'ahead', (
      select coalesce(jsonb_agg(private.cuisiner_carte(todo) || jsonb_build_object('not_before', (
                        select max(t.ends_at)
                          from public.cook_timer t
                         where t.session_id = p_session and t.step_id = any (todo.depends_on)
                           and t.state = 'running'))
                      order by todo.rank), '[]')
        from (select * from public.cook_step_state st
               where st.session_id = p_session and st.cook_index = p_cook and st.state = 'todo'
                 and st.step_id is distinct from v_current_step
               order by st.rank limit 6) todo),
    'progress', (
      select jsonb_build_object('done', count(*) filter (where st.state = 'done'),
                                'total', count(*) filter (where st.state <> 'dropped'))
        from public.cook_step_state st
       where st.session_id = p_session),
    'finish_at', v_finish_at,
    'others', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'cook_id', c.id,
               'person_id', c.person_id,
               'display_name', case when c.person_id is null and c.added_by = p_reader then c.display_name end,
               'current', case when st.step_id is not null then jsonb_build_object(
                 'step_id', st.step_id, 'label_code', st.label_code, 'text', st.text) end)
             order by c.rank), '[]')
        from public.cook_session_cook c
        left join private.cuisiner_cartes_en_cours(p_session, p_now) card on card.cook_index = c.rank
        left join public.cook_step_state st on st.session_id = p_session and st.step_id = card.step_id
       where c.session_id = p_session and c.present and c.rank is distinct from p_cook),
    'others_todo', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'cook_id', c.id, 'step_id', st.step_id, 'label_code', st.label_code, 'text', st.text)
             order by st.rank), '[]')
        from public.cook_step_state st
        join public.cook_session_cook c on c.session_id = p_session and c.rank = st.cook_index
       where st.session_id = p_session and st.state = 'todo' and c.present and c.rank is distinct from p_cook
         and st.step_id not in (select card.step_id from private.cuisiner_cartes_en_cours(p_session, p_now) card)
         and cardinality(st.depends_on) = (
           select count(*) from private.cuisiner_etapes_finies(p_session, p_now) f
            where f.step_id = any (st.depends_on))),
    'timers', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'id', t.id,
               'step_id', t.step_id,
               'ends_at', t.ends_at,
               'label_code', t.label_code,
               'appliance', t.appliance,
               'recipe_ids', to_jsonb(t.recipe_ids),
               'state', case when t.ends_at <= p_now then 'ringing' else 'running' end)
             order by t.ends_at, t.id), '[]')
        from public.cook_timer t
       where t.session_id = p_session and t.state = 'running'));
end $$;

revoke all on function private.cuisiner_demarre_les_minuteurs(uuid, timestamptz, uuid),
  private.cuisiner_cuisine(uuid, int, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
