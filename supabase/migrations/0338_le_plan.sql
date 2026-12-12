-- ═══════════════════════════════════════════════════════════════════════════
-- 0338 · LE PLAN ET SA POSE (plan Cuisiner, voie session, S7b ; spec § 10 ; amendements A12, T3, T6)
--
-- Le travailleur (`popote_api`) qui tient un travail lit les entrées de sa session, calcule le plan, puis le pose.
--  - `public.cook_plan` : un plan calculé, instantané complet (A12) : ses étapes, ses phrases, son goulot et ses bornes
--    sont des `jsonb` que l'écran relit sans jamais relire les recettes. Sans plan possible, la ligne porte la raison
--    (`no_plan_reason`) et rien d'autre. Une session a un plan par version (l'empreinte des entrées, 32 chiffres
--    hexadécimaux) : le calcul est déterministe, poser deux fois une version garde la première ligne. Le foyer lit
--    ses plans ; aucun rôle de l'appli n'y écrit en direct.
--  - `cook_session.current_plan_id` désigne un plan de la session, posé avec `plan_version` (les deux vont ensemble) ;
--    un travail `done` désigne le plan qu'il a posé (`result_plan_id`), de sa session.
--  - `public.cuisiner_lit_les_entrees(p_job, p_attempt)` (`popote_api` seul) : pour le travailleur de l'essai en cours,
--    le menu (recettes non retirées, dans l'ordre, avec leurs parts et leurs étapes ; une recette disparue se lit
--    nulle), les rangs des cuisiniers présents et les places des appareils disponibles. `perime` si l'essai n'est
--    plus le sien ; `superseded` si la session a changé d'époque depuis la demande : le travail est remplacé plutôt
--    que calculé pour rien.
--  - `public.cuisiner_pose_le_plan(p_job, p_attempt, p_plan)` (`popote_api` seul) : sous le verrou de la session,
--    pose le plan s'il est encore celui qu'elle attend (même époque que le travail, session `shopping` ou `ready`),
--    sinon remplace le travail (`superseded`) : un plan calculé sur des entrées périmées n'est jamais appliqué (T3).
--    Un plan mal formé est une faute du travailleur : une erreur, jamais un statut.
--
-- Écarts au plan, repris des amendements qui priment : pas de table `cook_plan_step` (A12) ; pas de `base_version` à
-- la pose, l'époque la remplace (T3) ; pas de colonne `inputs_hash` (la version suffit au premier plan, le recalcul
-- de S10 l'ajoutera avec son plan de départ).
--
-- VERROUS (T6) : la ligne de la session, puis celle du travail. La lecture ne verrouille rien : une seule instruction
-- la fait, donc un seul instantané, où l'époque rendue est celle des entrées rendues.
--
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; les contraintes ajoutées à `cook_session` et
-- `cook_job` tiennent sur toute ligne que le code en ligne écrit (il ne pose aucun plan et remet `plan_version` et
-- `current_plan_id` à nul ensemble) ; une clé de plus dans l'export.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_lit_les_entrees(uuid, integer),
-- public.cuisiner_pose_le_plan(uuid, integer, jsonb);`
-- `alter table public.cook_session drop constraint cook_session_plan_de_la_session,
-- drop constraint cook_session_plan_et_version;`
-- `alter table public.cook_job drop constraint cook_job_fait_avec_son_plan, drop column result_plan_id;`
-- `drop table public.cook_plan;` (les plans partent : une demande les recalcule), puis
-- `create or replace public.export_my_data()` avec sa définition d'avant cette migration, sans le dernier objet.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_plan (
  id             uuid primary key default gen_random_uuid(),
  session_id     uuid not null references public.cook_session (id) on delete cascade,
  household_id   uuid not null references public.household (id) on delete cascade,
  version        text not null check (version ~ '^[0-9a-f]{32}$'),
  inputs_epoch   bigint not null check (inputs_epoch >= 0),
  chain_gap      int not null check (chain_gap >= 0),
  leave_min      int check (leave_min >= 0),
  finish_min     int,
  sequential_min int check (sequential_min >= 0),
  steps          jsonb not null check (jsonb_typeof(steps) = 'array'),
  phrases        jsonb not null check (jsonb_typeof(phrases) = 'array'),
  bottleneck     jsonb check (jsonb_typeof(bottleneck) = 'object'),
  bounds         jsonb check (jsonb_typeof(bounds) = 'object'),
  no_plan_reason text check (no_plan_reason in ('proved_impossible', 'not_found')),
  created_at     timestamptz not null default now(),
  unique (session_id, version),
  -- La cible des clés qui exigent un plan de la même session.
  unique (id, session_id),
  check (finish_min >= leave_min),
  check (case when no_plan_reason is null
              then leave_min is not null and finish_min is not null and bounds is not null
              else leave_min is null and finish_min is null and bounds is null and bottleneck is null
                   and steps = '[]'::jsonb and phrases = '[]'::jsonb end)
);

create index cook_plan_par_foyer on public.cook_plan (household_id);

alter table public.cook_plan enable row level security;
alter table public.cook_plan force row level security;
create policy cook_plan_lecture on public.cook_plan for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.cook_plan from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_plan to authenticated;

-- Un plan n'est supprimé qu'avec sa session : les clés vers lui n'ont pas d'action.
alter table public.cook_session
  add constraint cook_session_plan_de_la_session foreign key (current_plan_id, id)
    references public.cook_plan (id, session_id),
  add constraint cook_session_plan_et_version check ((plan_version is null) = (current_plan_id is null));

alter table public.cook_job
  add column result_plan_id uuid,
  add constraint cook_job_plan_de_la_session foreign key (result_plan_id, session_id)
    references public.cook_plan (id, session_id),
  add constraint cook_job_fait_avec_son_plan check ((state = 'done') = (result_plan_id is not null));

create function public.cuisiner_lit_les_entrees(p_job uuid, p_attempt int) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_current boolean;
  v_inputs jsonb;
begin
  select s.inputs_epoch = j.inputs_epoch,
         jsonb_build_object(
           'session_id', s.id,
           'epoch', s.inputs_epoch,
           'menu', coalesce((
             select jsonb_agg(jsonb_build_object(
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
                                                join public.recipe_step b on b.id = d.before_id
                                                                         and b.recipe_id = st.recipe_id
                                               where d.after_id = st.id), '[]'::jsonb),
                                            'food', st.food_id,
                                            'gesture', st.verb,
                                            'cut', st.cut) order by st.ordinal)
                                     from public.recipe_step st
                                    where st.recipe_id = r.id), '[]'::jsonb))
                          from public.recipe r
                         where r.id = m.recipe_id)) order by m.position, m.recipe_id)
               from public.cook_session_recipe m
              where m.session_id = s.id and m.dropped_at is null), '[]'::jsonb),
           'cooks', coalesce((
             select jsonb_agg(c.rank order by c.rank)
               from public.cook_session_cook c
              where c.session_id = s.id and c.present and c.departed_at is null), '[]'::jsonb),
           'appliances', coalesce((
             select jsonb_object_agg(a.appliance_code, a.places)
               from public.cook_session_appliance a
              where a.session_id = s.id and a.available), '{}'::jsonb))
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

create function public.cuisiner_pose_le_plan(p_job uuid, p_attempt int, p_plan jsonb) returns jsonb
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

revoke all on function public.cuisiner_lit_les_entrees(uuid, integer), public.cuisiner_pose_le_plan(uuid, integer, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lit_les_entrees(uuid, integer),
  public.cuisiner_pose_le_plan(uuid, integer, jsonb) to popote_api;

-- Les plans sont une donnée du foyer. La clé s'ajoute dans un objet de plus : un appel de fonction prend au plus
-- 100 arguments.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n'
    || E'    \'cook_plans\', (select coalesce(jsonb_agg(to_jsonb(p)), \'[]\'::jsonb)\n'
    || E'      from public.cook_plan p, hh where p.household_id = hh.id)\n';
begin
  if v_corps not like '%cook_plans%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%cook_plans%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
