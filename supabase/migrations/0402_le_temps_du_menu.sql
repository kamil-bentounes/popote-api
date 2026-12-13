-- ═══════════════════════════════════════════════════════════════════════════
-- 0402 · LE TEMPS DU MENU PROPOSÉ (plan Cuisiner, voie session, S6b2 ; spec § 6.2 « Le résumé », amendement A9)
--
-- « 1 h 50 à deux » est le temps du vrai plan du menu affiché : un travail `preview` le calcule, comme un plan,
-- sans rien poser sur la session.
--  - `cook_job.menu_hash` : le menu proposé (`cook_menu_proposal`) qu'un `preview` calcule, et lui seul ;
--    `cook_job.preview_minutes` : son temps, posé quand il est fini (nul si aucun plan ne tient).
--  - `cuisiner_menu_a_planifier(p_household, p_menu)` : le menu `[{recipe_id, servings}]` sous la forme que lit
--    le calcul, dans l'ordre donné ; `cuisiner_entrees_de_la_session` s'en sert pour les recettes retenues. Une
--    recette d'un autre foyer s'y lit nulle : le calcul échoue en `entree_invalide` sans rien en lire.
--  - `private.cuisiner_entrees_d_un_apercu(p_session, p_menu_hash)` : les entrées d'un `preview`. Les cuisiniers
--    et appareils de la session quand elle a son équipage ; sinon ceux de la dernière session passée par
--    « prête » (comme `cuisiner_entrees_du_menu`) ; sinon les membres du foyer et tout le catalogue à sa
--    capacité (A18 : sans dernière session, aucun filtre d'appareil). Nul quand le menu proposé est parti.
--  - `cuisiner_propose_un_menu` rend aussi `preview` (`{id, state, minutes, to_start}`) : le calcul du menu
--    proposé à l'époque des entrées, repris s'il existe déjà (en file, en cours ou fini), mis en file sinon ;
--    un autre `preview` en file de la session est remplacé (un seul en file, A9). Nul pour un menu proposé sur
--    des entrées que la session a dépassées. Les `preview` finis depuis plus d'une heure de la session partent.
--  - `cuisiner_lit_les_entrees` lit les entrées d'un `preview`, remplacé (`superseded`) si son menu est parti ou
--    si l'époque a changé ; `cuisiner_pose_le_plan` pose son temps, sans toucher à la session.
--
-- VERROUS : `cuisiner_propose_un_menu` prend la ligne de la session, puis les travaux : deux propositions
-- concurrentes passent l'une après l'autre, et la seconde remplace le `preview` en file de la première.
--
-- COMPATIBLE avec l'appli en ligne : elle ignore `preview` ; son travailleur prend un `preview` dans sa file,
-- que ces fonctions savent lire et poser.
-- RETOUR ARRIÈRE : rejouer `cuisiner_entrees_de_la_session` de 0398, `cuisiner_lit_les_entrees` et
-- `cuisiner_pose_le_plan` de 0399, `cuisiner_propose_un_menu` de 0401 ; puis
-- `drop function private.cuisiner_entrees_d_un_apercu(uuid, text), public.cuisiner_menu_a_planifier(uuid, jsonb);`
-- `delete from public.cook_job where kind = 'preview';` (des calculs d'une heure) et
-- `alter table public.cook_job drop column preview_minutes, drop column menu_hash,
-- drop constraint cook_job_fait_avec_son_plan,
-- add constraint cook_job_fait_avec_son_plan check ((state = 'done') = (result_plan_id is not null));`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Un `preview` fini ne pose aucun plan : son résultat est son temps.
alter table public.cook_job
  add column menu_hash text check (menu_hash ~ '^[0-9a-f]{64}$'),
  add column preview_minutes int check (preview_minutes >= 0),
  add constraint cook_job_apercu_d_un_menu check ((kind = 'preview') = (menu_hash is not null)),
  add constraint cook_job_temps_d_un_apercu check (preview_minutes is null or (kind = 'preview' and state = 'done')),
  drop constraint cook_job_fait_avec_son_plan,
  add constraint cook_job_fait_avec_son_plan
    check ((state = 'done' and kind <> 'preview') = (result_plan_id is not null));

create function public.cuisiner_menu_a_planifier(p_household uuid, p_menu jsonb) returns jsonb
language sql stable security invoker set search_path = '' as $$
  select coalesce(jsonb_agg(jsonb_build_object(
           'recipe_id', m.recipe_id,
           'servings', m.servings,
           'recipe', (
             select jsonb_build_object(
                      'yield_servings', r.yield_servings,
                      'steps', coalesce((
                        select jsonb_agg(jsonb_build_object(
                                 'rank', st.ordinal,
                                 'load_type', st.load_type,
                                 'minutes', st.duration_min,
                                 'scale_rule', st.scale_rule,
                                 'appliance', st.appliance_type,
                                 'temperature', st.temperature_c,
                                 'chained', st.chained,
                                 'depends_on', coalesce((
                                   select jsonb_agg(b.ordinal order by b.ordinal)
                                     from public.recipe_step_dependency d
                                     join public.recipe_step b on b.id = d.before_id and b.recipe_id = st.recipe_id
                                    where d.after_id = st.id), '[]'::jsonb),
                                 'food', st.food_id,
                                 'gesture', st.verb,
                                 'cut', st.cut,
                                 'household_minutes', (
                                   select hd.minutes from public.household_step_duration hd
                                    where hd.household_id = p_household and hd.recipe_step_id = st.id))
                               order by st.ordinal)
                          from public.recipe_step st
                         where st.recipe_id = r.id), '[]'::jsonb))
               from public.recipe r
              -- Sous `security definer` (le travailleur), la sécurité des lignes ne filtre plus les recettes.
              where r.id = m.recipe_id and (r.owner_household_id is null or r.owner_household_id = p_household)))
           order by m.position), '[]'::jsonb)
    from jsonb_array_elements(p_menu) with ordinality as line(item, position),
         lateral (select (line.item ->> 'recipe_id')::uuid as recipe_id, (line.item ->> 'servings')::int as servings,
                         line.position) m
$$;

create or replace function public.cuisiner_entrees_de_la_session(p_session uuid) returns jsonb
language sql stable security invoker set search_path = '' as $$
  select jsonb_build_object(
           'session_id', s.id,
           'epoch', s.inputs_epoch,
           'menu', public.cuisiner_menu_a_planifier(s.household_id, coalesce((
             select jsonb_agg(jsonb_build_object('recipe_id', m.recipe_id, 'servings', m.servings)
                              order by m.position, m.recipe_id)
               from public.cook_session_recipe m
              where m.session_id = s.id and m.dropped_at is null), '[]'::jsonb)),
           'cooks', coalesce((
             select jsonb_agg(c.rank order by c.rank)
               from public.cook_session_cook c
              where c.session_id = s.id and c.present and c.departed_at is null), '[]'::jsonb),
           'appliances', coalesce((
             select jsonb_object_agg(a.appliance_code, a.places)
               from public.cook_session_appliance a
              where a.session_id = s.id and a.available), '{}'::jsonb))
    from public.cook_session s
   where s.id = p_session
$$;

create function private.cuisiner_entrees_d_un_apercu(p_session uuid, p_menu_hash text) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_session public.cook_session;
  v_menu jsonb;
  v_last uuid;
  v_cooks jsonb;
  v_appliances jsonb;
begin
  select * into v_session from public.cook_session s where s.id = p_session;
  select p.menu into v_menu from public.cook_menu_proposal p where p.session_id = p_session and p.hash = p_menu_hash;
  if v_session.id is null or v_menu is null then
    return null;
  end if;
  if exists (select 1 from public.cook_session_cook c where c.session_id = p_session) then
    select coalesce(jsonb_agg(c.rank order by c.rank), '[]'::jsonb) into v_cooks
      from public.cook_session_cook c
     where c.session_id = p_session and c.present and c.departed_at is null;
    select coalesce(jsonb_object_agg(a.appliance_code, a.places), '{}'::jsonb) into v_appliances
      from public.cook_session_appliance a
     where a.session_id = p_session and a.available;
  else
    select s.id into v_last
      from public.cook_session s
     where s.household_id = v_session.household_id and s.id <> p_session
       and s.state in ('ready', 'cooking', 'paused', 'to_store', 'stored', 'stopped')
     order by s.created_at desc, s.id desc
     limit 1;
    -- La dernière session a cuisiné avec tout son équipage, même ceux qui sont partis en route.
    select jsonb_agg(c.rank order by c.rank) into v_cooks from public.cook_session_cook c where c.session_id = v_last;
    if v_cooks is null then
      select jsonb_agg(member.rank) into v_cooks
        from generate_series(1, (select count(*)::int from public.user_profile p
                                  where p.household_id = v_session.household_id)) as member(rank);
      select jsonb_object_agg(a.code, a.default_capacity) into v_appliances from public.appliance_catalog a;
    else
      select coalesce(jsonb_object_agg(a.appliance_code, a.places), '{}'::jsonb) into v_appliances
        from public.cook_session_appliance a
       where a.session_id = v_last and a.available;
    end if;
  end if;
  return jsonb_build_object(
    'session_id', v_session.id,
    'epoch', v_session.inputs_epoch,
    'menu', public.cuisiner_menu_a_planifier(v_session.household_id, v_menu),
    'cooks', coalesce(v_cooks, '[]'::jsonb),
    'appliances', coalesce(v_appliances, '{}'::jsonb));
end $$;

create or replace function public.cuisiner_propose_un_menu(p_session uuid, p_epoch bigint, p_menu jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_uuid constant text := '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$';
  v_session public.cook_session;
  v_menu jsonb;
  v_hash text;
  v_recipes int;
  v_preview public.cook_job;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_epoch is null or jsonb_typeof(p_menu) is distinct from 'array'
     or jsonb_array_length(p_menu) not between 1 and 8
     or exists (select 1 from jsonb_array_elements(p_menu) e
                 where case when jsonb_typeof(e) <> 'object' then true
                            when jsonb_typeof(e -> 'recipe_id') is distinct from 'string' then true
                            when (e ->> 'recipe_id') !~ v_uuid then true
                            when jsonb_typeof(e -> 'servings') is distinct from 'number' then true
                            when (e ->> 'servings') !~ '^[0-9]{1,2}$' then true
                            else (e ->> 'servings')::int not between 1 and 20 end) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select jsonb_agg(jsonb_build_object('recipe_id', e.recipe_id, 'servings', e.servings) order by e.recipe_id),
         encode(sha256(convert_to(string_agg(e.recipe_id || ':' || e.servings, ',' order by e.recipe_id),
                                  'UTF8')), 'hex'),
         count(distinct e.recipe_id)
    into v_menu, v_hash, v_recipes
    from (select (item ->> 'recipe_id')::uuid as recipe_id, (item ->> 'servings')::int as servings
            from jsonb_array_elements(p_menu) item) e;
  if v_recipes <> jsonb_array_length(p_menu) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  insert into public.cook_menu_proposal (session_id, hash, menu, inputs_epoch, created_at, expires_at)
  values (p_session, v_hash, v_menu, p_epoch, v_now, v_now + interval '1 hour')
  on conflict (session_id, hash) do update
     set inputs_epoch = excluded.inputs_epoch, created_at = excluded.created_at, expires_at = excluded.expires_at;
  delete from public.cook_menu_proposal p
   where p.session_id = p_session
     and (p.expires_at <= v_now
          or p.hash in (select kept.hash from public.cook_menu_proposal kept
                         where kept.session_id = p_session
                         order by kept.created_at desc, kept.hash
                        offset 20));

  delete from public.cook_job j
   where j.session_id = p_session and j.kind = 'preview'
     and j.finished_at < pg_catalog.now() - interval '1 hour';
  if p_epoch <> v_session.inputs_epoch then
    return jsonb_build_object('status', 'ok', 'hash', v_hash, 'preview', null);
  end if;
  -- Un calcul échoué ne se reprend pas : le même menu le remet en file.
  select * into v_preview
    from public.cook_job j
   where j.session_id = p_session and j.kind = 'preview' and j.menu_hash = v_hash and j.inputs_epoch = p_epoch
     and j.state in ('queued', 'running', 'done')
   order by j.created_at desc
   limit 1;
  update public.cook_job j
     set state = 'superseded', finished_at = pg_catalog.now()
   where j.session_id = p_session and j.kind = 'preview' and j.state = 'queued' and j.id is distinct from v_preview.id;
  if v_preview.id is null then
    insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch, menu_hash)
    values (gen_random_uuid(), p_session, v_household, 'preview', p_epoch, v_hash)
    returning * into v_preview;
  end if;
  return jsonb_build_object(
    'status', 'ok',
    'hash', v_hash,
    'preview', jsonb_build_object(
      'id', v_preview.id,
      'state', v_preview.state,
      'minutes', v_preview.preview_minutes,
      -- Comme `GET …/plan-jobs/{id}` : un bail échu est celui d'un calcul mort ou endormi.
      'to_start', (v_preview.state = 'queued' or v_preview.locked_until <= pg_catalog.now()) is true));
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
  select s.inputs_epoch = j.inputs_epoch,
         case when j.kind = 'preview' then private.cuisiner_entrees_d_un_apercu(s.id, j.menu_hash)
              else public.cuisiner_entrees_de_la_session(s.id) end
    into v_current, v_inputs
    from public.cook_job j
    join public.cook_session s on s.id = j.session_id
   where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
  if not found then
    return jsonb_build_object('status', 'perime');
  end if;
  if not v_current or v_inputs is null then
    update public.cook_job j
       set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
     where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
    return jsonb_build_object('status', 'superseded');
  end if;
  return jsonb_build_object('status', 'ok', 'inputs', v_inputs);
end $$;

create or replace function public.cuisiner_pose_le_plan(p_job uuid, p_attempt int, p_plan jsonb) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_session public.cook_session%rowtype;
  v_job public.cook_job%rowtype;
  v_version constant text := p_plan ->> 'version';
  v_plan uuid;
  v_posed jsonb;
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
  if v_job.kind = 'preview' then
    update public.cook_job j
       set state = case when v_session.inputs_epoch = v_job.inputs_epoch then 'done' else 'superseded' end,
           preview_minutes = case when v_session.inputs_epoch = v_job.inputs_epoch
                                  then (p_plan ->> 'finish_min')::int end,
           locked_until = null, finished_at = pg_catalog.now()
     where j.id = p_job
    returning jsonb_build_object('status', case when j.state = 'done' then 'ok' else j.state end) into v_posed;
    return v_posed;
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

revoke all on function public.cuisiner_menu_a_planifier(uuid, jsonb), public.cuisiner_entrees_de_la_session(uuid),
  private.cuisiner_entrees_d_un_apercu(uuid, text), public.cuisiner_propose_un_menu(uuid, bigint, jsonb),
  public.cuisiner_lit_les_entrees(uuid, integer), public.cuisiner_pose_le_plan(uuid, integer, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_menu_a_planifier(uuid, jsonb), public.cuisiner_entrees_de_la_session(uuid),
  public.cuisiner_propose_un_menu(uuid, bigint, jsonb)
  to authenticated;
grant execute on function public.cuisiner_lit_les_entrees(uuid, integer),
  public.cuisiner_pose_le_plan(uuid, integer, jsonb)
  to popote_api;
