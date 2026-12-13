-- ═══════════════════════════════════════════════════════════════════════════
-- 0349 · AIDER UN CUISINIER (plan Cuisiner, voie session, S8c3 ; spec § 11.2, K11 ; critère 17)
--
--  - `private.cuisiner_cuisine` rend aussi `others_todo` : les étapes à faire des autres cuisiniers présents dont
--    toutes les dépendances sont finies, jamais leur carte en cours, dans l'ordre du plan (« Aider Léa »).
--  - `public.cuisiner_prend_une_etape(p_session, p_step, p_cook, p_helped)` : donne au cuisinier de la personne
--    (le sien, ou un cuisinier sans compte qu'elle a ajouté) une de ces étapes du cuisinier aidé, et avance l'époque
--    des entrées du plan. Nommer le cuisinier aidé fait qu'une seule de deux prises simultanées l'obtient : la
--    seconde trouve l'étape déjà à un autre. Une étape déjà à ce cuisinier rend `ok` sans rien écrire.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`.
--
-- COMPATIBLE avec l'appli en ligne : une clé de plus dans la cuisine et une fonction neuve.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_prend_une_etape(uuid, text, uuid, uuid);`, puis
--   `create or replace` de `private.cuisiner_cuisine` avec sa définition de 0346.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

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

  select v_session.started_at + make_interval(mins => p.finish_min) + coalesce((
           select sum(greatest(coalesce(pause.to_at, p_now) - pause.from_at, interval '0'))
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
      select jsonb_build_object('done', count(*) filter (where st.state in ('done', 'skipped')),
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

create function public.cuisiner_prend_une_etape(p_session uuid, p_step text, p_cook uuid, p_helped uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_rank int;
  v_helped int;
  v_step public.cook_step_state;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_step is null or p_helped is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, v_person);
  if v_rank is null then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  select c.rank into v_helped from public.cook_session_cook c where c.session_id = p_session and c.id = p_helped;
  if not found then
    return jsonb_build_object('status', 'plan_perime');
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  select * into v_step from public.cook_step_state st where st.session_id = p_session and st.step_id = p_step;
  if not found or v_step.state = 'dropped' or v_step.cook_index is null then
    return jsonb_build_object('status', 'plan_perime');
  end if;
  if v_step.cook_index = v_rank then
    return jsonb_build_object('status', 'ok', 'step_id', p_step);
  end if;
  if v_step.cook_index <> v_helped or v_step.state <> 'todo'
     or p_step in (select card.step_id from private.cuisiner_cartes_en_cours(p_session, v_now) card) then
    return jsonb_build_object('status', 'etape_deja_prise');
  end if;
  if cardinality(v_step.depends_on) <> (
       select count(*) from private.cuisiner_etapes_finies(p_session, v_now) f
        where f.step_id = any (v_step.depends_on)) then
    return jsonb_build_object('status', 'plan_perime');
  end if;

  update public.cook_step_state st set cook_index = v_rank where st.session_id = p_session and st.step_id = p_step;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'step_id', p_step);
end $$;

revoke all on function public.cuisiner_prend_une_etape(uuid, text, uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_prend_une_etape(uuid, text, uuid, uuid) to authenticated;
