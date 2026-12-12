-- ═══════════════════════════════════════════════════════════════════════════
-- 0346 · LA CUISINE EN LECTURE (plan Cuisiner, voie session, S8b ; spec § 11.1, § 11.2, K11)
--
-- Qui a quelle carte se dérive des étapes copiées à « C'est parti ! » : rien n'est stocké, l'autre téléphone n'a
-- pas à être réveillé quand une carte change de main.
--  - `private.cuisiner_etapes_finies(p_session, p_now)` : les étapes finies et l'heure de leur fin. Une étape faite
--    finit à son « Fait » ou à son « Sorti » ; une étape « sans toi » que personne ne sort (un repos, sans appareil,
--    ou un préchauffage) finit à la fin de son minuteur, que rien n'écrit.
--  - `private.cuisiner_cartes_en_cours(p_session, p_now)` : la carte en cours de chaque cuisinier, la première de
--    ses étapes à faire, dans l'ordre du plan, dont toutes les dépendances sont finies ; `given_at`, l'heure où
--    elle lui est donnée (la fin de sa dernière étape ou de ses dépendances), d'où se mesure sa durée réelle.
--  - `private.cuisiner_cuisine(p_session, p_cook, p_reader, p_now)` : ce que l'écran d'un cuisinier montre (sa
--    carte, ce qu'il attend, ses cartes d'avance, l'avancement, la fin, les autres, les minuteurs). Un nom de
--    cuisinier sans compte n'est rendu qu'à la personne qui l'a ajouté ; les membres se retrouvent par leur id.
--  - `public.cuisiner_cuisine(p_session, p_cook)` : la lecture de l'API, à l'heure de la base. Le cuisinier lu est
--    celui de l'appelant, ou un cuisinier sans compte qu'il a ajouté (« On partage cet écran »).
--
-- VERROUS : aucun ; une lecture.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_cuisine(uuid, uuid),
--   private.cuisiner_cuisine(uuid, int, uuid, timestamptz), private.cuisiner_carte(public.cook_step_state),
--   private.cuisiner_cartes_en_cours(uuid, timestamptz), private.cuisiner_etapes_finies(uuid, timestamptz);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_etapes_finies(p_session uuid, p_now timestamptz)
returns table (step_id text, finished_at timestamptz)
language sql stable set search_path = '' as $$
  select st.step_id, st.done_at
    from public.cook_step_state st
   where st.session_id = p_session and st.state = 'done'
  union all
  select st.step_id, t.ends_at
    from public.cook_step_state st
    join public.cook_timer t on t.session_id = st.session_id and t.step_id = st.step_id
   where st.session_id = p_session
     and st.state = 'todo'
     and st.nature = 'alone'
     and (st.appliance is null or st.label_code is not null)
     and t.state = 'running'
     and t.ends_at <= p_now;
$$;

create function private.cuisiner_cartes_en_cours(p_session uuid, p_now timestamptz)
returns table (cook_index int, step_id text, given_at timestamptz)
language sql stable set search_path = '' as $$
  with finished as (select * from private.cuisiner_etapes_finies(p_session, p_now))
  select distinct on (st.cook_index) st.cook_index, st.step_id, greatest(s.started_at, deps.at, own.at)
    from public.cook_step_state st
    join public.cook_session s on s.id = st.session_id
   cross join lateral (
     select count(*) as finished, max(f.finished_at) as at from finished f where f.step_id = any (st.depends_on)
   ) deps
   cross join lateral (
     select max(d.done_at) as at
       from public.cook_step_state d
      where d.session_id = st.session_id and d.cook_index = st.cook_index and d.state = 'done'
   ) own
   where st.session_id = p_session
     and st.state = 'todo'
     and st.cook_index is not null
     and deps.finished = cardinality(st.depends_on)
   order by st.cook_index, st.rank;
$$;

create function private.cuisiner_carte(p_step public.cook_step_state)
returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'step_id', p_step.step_id,
    'nature', p_step.nature,
    'label_code', p_step.label_code,
    'text', p_step.text,
    'duration_min', p_step.duration_min,
    'appliance', p_step.appliance,
    'temperature', p_step.temperature,
    'recipe_ids', to_jsonb(p_step.recipe_ids),
    -- « Passer » remet l'étape à plus tard : permis seulement si aucune étape à faire ne l'attend.
    'passable', not exists (
      select 1 from public.cook_step_state o
       where o.session_id = p_step.session_id and o.state = 'todo' and p_step.step_id = any (o.depends_on)
    ));
$$;

create function private.cuisiner_cuisine(p_session uuid, p_cook int, p_reader uuid, p_now timestamptz)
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

create function public.cuisiner_cuisine(p_session uuid, p_cook uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_reader constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_rank int;
begin
  if v_reader is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform 1 from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if p_cook is null then
    select c.rank into v_rank from public.cook_session_cook c
     where c.session_id = p_session and c.person_id = v_reader;
  else
    -- Un cuisinier inconnu reçoit le même refus qu'un cuisinier d'un autre : rien ne dit lequel existe.
    select c.rank into v_rank from public.cook_session_cook c
     where c.id = p_cook and c.session_id = p_session
       and (c.person_id = v_reader or (c.person_id is null and c.added_by = v_reader));
    if not found then
      return jsonb_build_object('status', 'geste_d_un_autre_compte');
    end if;
  end if;
  return jsonb_build_object('status', 'ok',
                            'kitchen', private.cuisiner_cuisine(p_session, v_rank, v_reader, v_now),
                            'server_now', v_now);
end $$;

revoke all on function private.cuisiner_etapes_finies(uuid, timestamptz),
                       private.cuisiner_cartes_en_cours(uuid, timestamptz),
                       private.cuisiner_carte(public.cook_step_state),
                       private.cuisiner_cuisine(uuid, int, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_cuisine(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_cuisine(uuid, uuid) to authenticated;
