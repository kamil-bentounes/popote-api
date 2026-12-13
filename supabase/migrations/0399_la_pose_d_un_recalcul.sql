-- ═══════════════════════════════════════════════════════════════════════════
-- 0399 · LA POSE D'UN RECALCUL (plan Cuisiner, voie session, S13b ; spec § 10.3, § 11.4 ; amendements T3, T18)
--
-- Un travail `replan` recalcule ce qui reste d'une cuisine en cours, à partir de l'heure où il le lit ; ce qui le
-- met en file vient avec S13c (les déclencheurs).
--  - `public.cook_step_state` garde, de son plan, les places et le lien vers l'étape d'avant (`link_before`,
--    `link_kind`, `link_max_gap`) : un recalcul en a besoin, et le plan courant n'a plus les étapes finies.
--    « C'est parti ! » les copie, et ancre le plan lancé à l'heure du départ.
--  - `public.cook_plan.origin_at` : l'heure d'où partent les minutes d'un plan en cuisine, celle du départ ou de
--    la lecture de son recalcul ; nulle pour un plan d'avant le départ. La fin annoncée s'en compte, pauses
--    depuis comprises ; l'écart du bilan se mesure au plan du départ, le premier ancré.
--  - `public.cook_job.inputs_read_at` : l'heure de la lecture d'un recalcul ; `sans_plan`, l'échec d'un recalcul
--    qu'aucun plan ne tient (la cuisine garde le sien).
--  - `private.cuisiner_entrees_du_recalcul(p_session, p_now)` : ce qui reste, à `p_now` : les étapes à faire qui
--    ne sont pas finies, avec, pour une étape en cours, les minutes qui lui restent (`remaining`) : la carte d'un
--    cuisinier, sa durée moins le temps écoulé depuis qu'elle est donnée, pauses exclues ; une cuisson, jusqu'à
--    son minuteur. Au moins une minute : sonnée, une cuisson n'est pas sortie. Leur début dans le plan courant
--    (0 pour une étape qu'il n'a pas, refaite après un « Raté ») ne sert qu'à garder l'ordre.
--  - `public.cuisiner_prend_un_travail` ne remplace plus un recalcul pour une époque passée, et
--    `public.cuisiner_lit_les_entrees` lit un recalcul à l'époque courante de sa session, en cuisine ou en pause,
--    à `maintenant()` ; il remplace un recalcul d'une cuisine finie.
--  - `public.cuisiner_pose_le_plan` pose un recalcul s'il est encore celui que la cuisine attend (même époque,
--    en cuisine ou en pause) : son plan est ancré à l'heure de sa lecture, et les étapes à faire qu'il nomme
--    prennent son ordre et ses cuisiniers. Sinon il est remplacé, et un autre recalcul est mis en file à l'époque
--    courante, s'il n'y en a pas déjà un. Les mêmes restes trouvant le même plan, sa version, retrouvée, est
--    ancrée de nouveau. Un recalcul qui nomme une étape qui n'est pas à faire, ou sans plan, est une faute.
--
-- VERROUS (T6) : la pose prend la ligne de la session, puis celle du travail, puis les étapes qu'elle réécrit,
-- comme les gestes. La lecture ne verrouille rien : elle adopte l'époque, puis lit les étapes dans une instruction
-- suivante ; ce qui change entre les deux rend les entrées plus neuves que l'époque, et la pose refuse le plan.
--
-- COMPATIBLE avec l'appli en ligne : des colonnes neuves, nulles ou à une place par défaut ; rien ne met encore de
-- recalcul en file ; la fin annoncée et le bilan rendent la même chose tant qu'aucun recalcul n'est posé (les
-- plans des sessions lancées sont ancrés à leur départ). Le travailleur en ligne prend un `replan` comme un
-- `plan` : il n'y en a pas avant S13c, qui vient après le code qui le calcule.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_lance_la_session` de 0343, `private.cuisiner_cuisine` de 0349,
--   `private.cuisiner_bilan` de 0391, `public.cuisiner_lit_les_entrees` de 0341, `public.cuisiner_prend_un_travail`,
--   `public.cuisiner_abandonne_le_travail` de 0337 et `public.cuisiner_pose_le_plan` de 0338, puis
--   `drop function private.cuisiner_pose_le_recalcul(public.cook_session, public.cook_job, jsonb),
--   private.cuisiner_entrees_du_recalcul(uuid, timestamptz);`
--   `update public.cook_job set state = 'superseded', error_code = null where error_code = 'sans_plan';`
--   rendre à `cook_job_error_code_check` sa liste de 0337 ;
--   `alter table public.cook_job drop column inputs_read_at; alter table public.cook_plan drop column origin_at;`
--   `alter table public.cook_step_state drop column places, drop column link_before, drop column link_kind,
--   drop column link_max_gap;` (les recalculs posés restent des plans de leur session).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_step_state
  add column places       int not null default 1 check (places >= 0),
  add column link_before  text,
  add column link_kind    text check (link_kind in ('launch', 'chained', 'exit')),
  add column link_max_gap int check (link_max_gap >= 0),
  add constraint cook_step_state_lien_entier
    check ((link_before is null) = (link_kind is null) and (link_kind is null) = (link_max_gap is null));

alter table public.cook_plan add column origin_at timestamptz;
-- Les plans des sessions lancées avant cette migration : aucun recalcul n'a encore été posé, le plan courant est
-- celui du départ.
update public.cook_plan p
   set origin_at = s.started_at
  from public.cook_session s
 where s.current_plan_id = p.id and s.started_at is not null;

alter table public.cook_job
  add column inputs_read_at timestamptz,
  add constraint cook_job_lecture_d_un_recalcul check (kind = 'replan' or inputs_read_at is null),
  drop constraint cook_job_error_code_check,
  add constraint cook_job_error_code_check
    check (error_code in ('trop_gros', 'calcul_abandonne', 'calcul_trop_long', 'entree_invalide', 'sans_plan'));

create or replace function public.cuisiner_lance_la_session(p_session uuid, p_plan_version text, p_inputs_version text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_other uuid;
  v_plan public.cook_plan;
  v_copied int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_plan_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select * into v_session from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.started_at is not null then
    return private.cuisiner_statut_de_session('replay', p_session)
           || jsonb_build_object('started_at', v_session.started_at);
  end if;
  if v_session.state <> 'ready' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  select s.id into v_other from public.cook_session s
   where s.household_id = v_household and s.state in ('cooking', 'paused', 'to_store');
  if found then
    return jsonb_build_object('status', 'autre_session_en_cuisine', 'id', v_other);
  end if;
  if v_session.plan_version is distinct from p_plan_version or p_inputs_version is distinct from p_plan_version then
    return jsonb_build_object('status', 'plan_perime');
  end if;
  select * into v_plan from public.cook_plan p where p.id = v_session.current_plan_id;
  if v_plan.no_plan_reason is not null then
    return jsonb_build_object('status', 'aucun_plan');
  end if;

  -- Une seule instruction lit les textes et les copie : une étape sans texte ne copie rien.
  with step as (
    select plan.step, plan.rank,
           case when plan.step ->> 'label_code' is null then (
             select rs.text
               from public.recipe_step rs
              where rs.recipe_id = split_part(plan.step -> 'origin_step_ids' ->> 0, ':', 1)::uuid
                and rs.ordinal = split_part(plan.step -> 'origin_step_ids' ->> 0, ':', 2)::int)
           end as text
      from jsonb_array_elements(v_plan.steps) with ordinality plan(step, rank)
  )
  -- Un plan posé avant 0399 n'a ni places ni lien : une place, et ses dépendances seules le tiennent.
  insert into public.cook_step_state
    (session_id, step_id, recipe_ids, origin_step_ids, rank, label_code, text, nature, duration_min, appliance,
     temperature, depends_on, cook_index, places, link_before, link_kind, link_max_gap)
  select p_session, st.step ->> 'id',
         array(select jsonb_array_elements_text(st.step -> 'recipe_ids'))::uuid[],
         array(select jsonb_array_elements_text(st.step -> 'origin_step_ids')),
         st.rank, st.step ->> 'label_code', st.text, st.step ->> 'nature', (st.step ->> 'duration')::int,
         st.step ->> 'appliance', (st.step ->> 'temperature')::int,
         array(select jsonb_array_elements_text(st.step -> 'depends_on')),
         (st.step ->> 'cook')::int, coalesce((st.step ->> 'places')::int, 1), st.step -> 'link' ->> 'before',
         st.step -> 'link' ->> 'kind', (st.step -> 'link' ->> 'max_gap')::int
    from step st
   where not exists (select 1 from step missing where missing.step ->> 'label_code' is null and missing.text is null);
  get diagnostics v_copied = row_count;
  if v_copied = 0 then
    return jsonb_build_object('status', 'plan_perime');
  end if;

  update public.cook_session s
     set state = 'cooking', started_at = public.maintenant(),
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session
  returning s.started_at into v_session.started_at;
  update public.cook_plan p set origin_at = v_session.started_at where p.id = v_plan.id;
  perform private.cuisiner_demarre_les_minuteurs(p_session, v_session.started_at, auth.uid());
  return private.cuisiner_statut_de_session('ok', p_session) || jsonb_build_object('started_at', v_session.started_at);
end $$;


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

create or replace function private.cuisiner_bilan(p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('real_min', cooking.real_min, 'planned_min', launched.finish_min,
                            'delta_min', cooking.real_min - launched.finish_min)
    from public.cook_session s
   cross join lateral (
     select p.finish_min from public.cook_plan p
      where p.session_id = s.id and p.origin_at is not null
      order by p.origin_at
      limit 1
   ) launched
   cross join lateral (
     select round(extract(epoch from s.ended_at - s.started_at - coalesce(sum(
              greatest(least(coalesce(pause.to_at, s.ended_at), s.ended_at) - greatest(pause.from_at, s.started_at),
                       interval '0')), interval '0')) / 60)::int as real_min
       from public.cook_pause pause
      where pause.session_id = s.id
   ) cooking
   where s.id = p_session and s.state in ('to_store', 'stored');
$$;

create function private.cuisiner_entrees_du_recalcul(p_session uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  with finished as (select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f),
       card as (select c.step_id, c.given_at from private.cuisiner_cartes_en_cours(p_session, p_now) c)
  select jsonb_build_object(
           'session_id', s.id,
           'previous_version', s.plan_version,
           'chain_gap', plan.chain_gap,
           'cooks', coalesce((
             select jsonb_agg(c.rank order by c.rank)
               from public.cook_session_cook c
              where c.session_id = s.id and c.present and c.departed_at is null), '[]'::jsonb),
           'appliances', coalesce((
             select jsonb_object_agg(a.appliance_code, a.places)
               from public.cook_session_appliance a
              where a.session_id = s.id and a.available), '{}'::jsonb),
           'steps', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'id', st.step_id,
                      'recipe_ids', to_jsonb(st.recipe_ids),
                      'label_code', st.label_code,
                      'nature', st.nature,
                      'duration', st.duration_min,
                      'appliance', st.appliance,
                      'temperature', st.temperature,
                      'places', st.places,
                      'link', case when st.link_before is not null then jsonb_build_object(
                                'before', st.link_before, 'kind', st.link_kind, 'max_gap', st.link_max_gap) end,
                      'depends_on', to_jsonb(st.depends_on),
                      'cook', st.cook_index,
                      'start', coalesce((
                        select (planned ->> 'start')::int
                          from jsonb_array_elements(plan.steps) planned
                         where planned ->> 'id' = st.step_id), 0),
                      'remaining', case
                        when card.step_id is not null then greatest(1, st.duration_min - (
                          select floor(extract(epoch from greatest(p_now - card.given_at - coalesce(sum(
                                   least(coalesce(pause.to_at, p_now), p_now) - greatest(pause.from_at, card.given_at)),
                                   interval '0'), interval '0')) / 60)::int
                            from public.cook_pause pause
                           where pause.session_id = s.id
                             and coalesce(pause.to_at, p_now) > card.given_at and pause.from_at < p_now))
                        when timer.id is not null
                          then greatest(1, ceil(extract(epoch from timer.ends_at - p_now) / 60)::int)
                      end) order by st.rank)
               from public.cook_step_state st
               left join card on card.step_id = st.step_id
               left join public.cook_timer timer
                 on timer.session_id = st.session_id and timer.step_id = st.step_id and timer.state = 'running'
              where st.session_id = s.id
                and st.state = 'todo'
                and st.step_id not in (select finished.step_id from finished)), '[]'::jsonb))
    from public.cook_session s
    join public.cook_plan plan on plan.id = s.current_plan_id
   where s.id = p_session;
$$;

create or replace function public.cuisiner_prend_un_travail(p_job uuid, p_lease_s int) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_job uuid;
  v_taken jsonb;
begin
  if p_lease_s is null or p_lease_s not between 10 and 300 then
    raise exception 'bail hors bornes' using errcode = 'invalid_parameter_value';
  end if;
  -- Un recalcul se lit à l'époque courante : une époque passée ne le rend pas inutile.
  update public.cook_job j
     set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
    from public.cook_session s
   where s.id = j.session_id and s.inputs_epoch <> j.inputs_epoch and j.kind <> 'replan'
     and (j.state = 'queued' or (j.state = 'running' and j.locked_until <= pg_catalog.now()))
     and (p_job is null or j.id = p_job);
  update public.cook_job j
     set state = 'failed', error_code = 'calcul_abandonne', locked_until = null, finished_at = pg_catalog.now()
   where j.state = 'running' and j.locked_until <= pg_catalog.now() and j.attempts >= 3
     and (p_job is null or j.id = p_job);
  loop
    select j.id into v_job from public.cook_job j
     where (p_job is null or j.id = p_job)
       and ((j.state = 'queued'
             and not exists (select 1 from public.cook_job r where r.household_id = j.household_id and r.state = 'running'))
         or (j.state = 'running' and j.locked_until <= pg_catalog.now()))
     order by j.created_at, j.id
     limit 1
       for update of j skip locked;
    if not found then
      return null;
    end if;
    begin
      update public.cook_job j
         set state = 'running', attempts = j.attempts + 1,
             locked_until = pg_catalog.now() + pg_catalog.make_interval(secs => p_lease_s)
       where j.id = v_job
      returning jsonb_build_object('id', j.id, 'session_id', j.session_id, 'kind', j.kind,
                                   'inputs_epoch', j.inputs_epoch, 'attempt', j.attempts)
        into v_taken;
      return v_taken;
    exception when unique_violation then
      -- Un autre travailleur vient de prendre un travail de ce foyer : la recherche suivante écarte le foyer.
      if p_job is not null then
        return null;
      end if;
    end;
  end loop;
end $$;

create or replace function public.cuisiner_abandonne_le_travail(p_job uuid, p_attempt int, p_error_code text)
returns boolean
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_error_code is null or p_error_code not in ('trop_gros', 'calcul_trop_long', 'entree_invalide', 'sans_plan') then
    raise exception 'code d''échec inconnu' using errcode = 'invalid_parameter_value';
  end if;
  update public.cook_job j
     set state = 'failed', error_code = p_error_code, locked_until = null, finished_at = pg_catalog.now()
   where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
  return found;
end $$;

create or replace function public.cuisiner_lit_les_entrees(p_job uuid, p_attempt int) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_kind text;
  v_session uuid;
  v_current boolean;
  v_inputs jsonb;
begin
  select j.kind into v_kind from public.cook_job j where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
  if not found then
    return jsonb_build_object('status', 'perime');
  end if;
  if v_kind = 'replan' then
    update public.cook_job j
       set inputs_epoch = s.inputs_epoch, inputs_read_at = v_now
      from public.cook_session s
     where j.id = p_job and j.state = 'running' and j.attempts = p_attempt
       and s.id = j.session_id and s.state in ('cooking', 'paused')
    returning j.session_id into v_session;
    if not found then
      update public.cook_job j
         set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
       where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
      return jsonb_build_object('status', case when found then 'superseded' else 'perime' end);
    end if;
    return jsonb_build_object('status', 'ok', 'inputs', private.cuisiner_entrees_du_recalcul(v_session, v_now));
  end if;
  select s.inputs_epoch = j.inputs_epoch, public.cuisiner_entrees_de_la_session(s.id)
    into v_current, v_inputs
    from public.cook_job j
    join public.cook_session s on s.id = j.session_id
   where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
  if not found then
    return jsonb_build_object('status', 'perime');
  end if;
  if not v_current then
    update public.cook_job j
       set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
     where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
    return jsonb_build_object('status', 'superseded');
  end if;
  return jsonb_build_object('status', 'ok', 'inputs', v_inputs);
end $$;

create function private.cuisiner_pose_le_recalcul(p_session public.cook_session, p_job public.cook_job, p_plan jsonb)
returns jsonb
language plpgsql volatile set search_path = '' as $$
declare
  v_version constant text := p_plan ->> 'version';
  v_plan uuid;
  v_last_rank int;
begin
  if p_session.state not in ('cooking', 'paused') or p_session.inputs_epoch <> p_job.inputs_epoch then
    update public.cook_job j
       set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
     where j.id = p_job.id;
    if p_session.state in ('cooking', 'paused') then
      insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch)
      values (gen_random_uuid(), p_session.id, p_session.household_id, 'replan', p_session.inputs_epoch)
      on conflict (session_id, kind) where state = 'queued' do nothing;
    end if;
    return jsonb_build_object('status', 'superseded');
  end if;
  if p_plan ->> 'no_plan_reason' is not null or jsonb_array_length(p_plan -> 'steps') = 0
     or exists (select 1
                  from jsonb_array_elements(p_plan -> 'steps') planned
                 where not exists (select 1 from public.cook_step_state st
                                    where st.session_id = p_session.id and st.step_id = planned ->> 'id'
                                      and st.state = 'todo')) then
    raise exception 'recalcul mal formé' using errcode = 'invalid_parameter_value';
  end if;
  insert into public.cook_plan (session_id, household_id, version, inputs_epoch, chain_gap, leave_min, finish_min,
                                sequential_min, steps, phrases, bottleneck, bounds, origin_at)
  values (p_session.id, p_session.household_id, v_version, p_job.inputs_epoch, (p_plan ->> 'chain_gap')::int,
          (p_plan ->> 'leave_min')::int, (p_plan ->> 'finish_min')::int, (p_plan ->> 'sequential_min')::int,
          p_plan -> 'steps', p_plan -> 'phrases', nullif(p_plan -> 'bottleneck', 'null'::jsonb),
          nullif(p_plan -> 'bounds', 'null'::jsonb), p_job.inputs_read_at)
  -- Une version nomme un plan trouvé : le même, retrouvé, part de la nouvelle lecture.
  on conflict (session_id, version) do update set origin_at = excluded.origin_at, inputs_epoch = excluded.inputs_epoch
  returning id into v_plan;
  update public.cook_session s set plan_version = v_version, current_plan_id = v_plan where s.id = p_session.id;
  -- Les étapes à faire passent après toutes les autres, dans l'ordre du plan : rien ne se renumérote.
  select max(st.rank) into v_last_rank from public.cook_step_state st where st.session_id = p_session.id;
  update public.cook_step_state st
     set rank = v_last_rank + planned.position, cook_index = (planned.step ->> 'cook')::int
    from jsonb_array_elements(p_plan -> 'steps') with ordinality planned (step, position)
   where st.session_id = p_session.id and st.step_id = planned.step ->> 'id';
  update public.cook_job j
     set state = 'done', result_plan_id = v_plan, locked_until = null, finished_at = pg_catalog.now()
   where j.id = p_job.id;
  return jsonb_build_object('status', 'ok', 'plan_id', v_plan, 'version', v_version);
end $$;

create or replace function public.cuisiner_pose_le_plan(p_job uuid, p_attempt int, p_plan jsonb) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_session public.cook_session%rowtype;
  v_job public.cook_job%rowtype;
  v_version constant text := p_plan ->> 'version';
  v_plan uuid;
begin
  -- Une clé mal nommée se lirait nulle sans bruit : le plan porte toutes ses clés, et elles seules.
  if p_plan is null or jsonb_typeof(p_plan) <> 'object'
     or array(select k from pg_catalog.jsonb_object_keys(p_plan) k order by k)
        <> array['bottleneck', 'bounds', 'chain_gap', 'finish_min', 'leave_min', 'no_plan_reason', 'phrases',
                 'sequential_min', 'steps', 'version'] then
    raise exception 'plan mal formé' using errcode = 'invalid_parameter_value';
  end if;
  select * into v_session from public.cook_session s
   where s.id = (select j.session_id from public.cook_job j where j.id = p_job)
     for update;
  select * into v_job from public.cook_job j where j.id = p_job for update;
  if not found or v_job.state <> 'running' or v_job.attempts <> p_attempt then
    return jsonb_build_object('status', 'perime');
  end if;
  if v_job.kind = 'replan' then
    return private.cuisiner_pose_le_recalcul(v_session, v_job, p_plan);
  end if;
  if v_session.inputs_epoch <> v_job.inputs_epoch or v_session.state not in ('shopping', 'ready') then
    update public.cook_job j
       set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
     where j.id = p_job;
    return jsonb_build_object('status', 'superseded');
  end if;
  insert into public.cook_plan (session_id, household_id, version, inputs_epoch, chain_gap, leave_min, finish_min,
                                sequential_min, steps, phrases, bottleneck, bounds, no_plan_reason)
  values (v_session.id, v_session.household_id, v_version, v_job.inputs_epoch, (p_plan ->> 'chain_gap')::int,
          (p_plan ->> 'leave_min')::int, (p_plan ->> 'finish_min')::int, (p_plan ->> 'sequential_min')::int,
          p_plan -> 'steps', p_plan -> 'phrases', nullif(p_plan -> 'bottleneck', 'null'::jsonb),
          nullif(p_plan -> 'bounds', 'null'::jsonb), p_plan ->> 'no_plan_reason')
  on conflict (session_id, version) do nothing
  returning id into v_plan;
  if v_plan is null then
    select p.id into v_plan from public.cook_plan p where p.session_id = v_session.id and p.version = v_version;
  end if;
  update public.cook_session s set plan_version = v_version, current_plan_id = v_plan where s.id = v_session.id;
  update public.cook_job j
     set state = 'done', result_plan_id = v_plan, locked_until = null, finished_at = pg_catalog.now()
   where j.id = p_job;
  return jsonb_build_object('status', 'ok', 'plan_id', v_plan, 'version', v_version);
end $$;

revoke all on function public.cuisiner_lance_la_session(uuid, text, text), private.cuisiner_cuisine(uuid, int, uuid, timestamptz),
  private.cuisiner_bilan(uuid), private.cuisiner_entrees_du_recalcul(uuid, timestamptz),
  public.cuisiner_prend_un_travail(uuid, integer), public.cuisiner_abandonne_le_travail(uuid, integer, text),
  public.cuisiner_lit_les_entrees(uuid, integer),
  private.cuisiner_pose_le_recalcul(public.cook_session, public.cook_job, jsonb),
  public.cuisiner_pose_le_plan(uuid, integer, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lance_la_session(uuid, text, text) to authenticated;
grant execute on function public.cuisiner_prend_un_travail(uuid, integer),
  public.cuisiner_abandonne_le_travail(uuid, integer, text), public.cuisiner_lit_les_entrees(uuid, integer),
  public.cuisiner_pose_le_plan(uuid, integer, jsonb)
  to popote_api;
