-- ═══════════════════════════════════════════════════════════════════════════
-- 0400 · LES DÉCLENCHEURS DU RECALCUL (plan Cuisiner, voie session, S13c ; spec § 11.4 ; critère 16)
--
-- Ce qui défait le plan d'une cuisine en cours met un travail `replan` en file, dans la transaction de l'effet :
--  - `public.cook_job.replan_reason` dit pourquoi : `ecart` (une étape finie à plus de 5 minutes de son plan),
--    `passee`, `ratee` (« Raté », refaire ou laisser tomber), `depart`, `arrivee`, `panne`, `reprise` (après une
--    pause), `rallonge` (« + 5 min » qui finit une cuisson à plus de 5 minutes de son plan), `retiree` (une
--    recette retirée en cuisine), `perimee` (un recalcul posé pour une époque passée) ; nulle pour un `plan`.
--  - `private.cuisiner_met_en_file_un_recalcul(p_session, p_reason)` : un seul recalcul attend par session (l'index
--    `cook_job_un_en_attente`) ; il garde la première raison, et lit les entrées de l'époque où il part. Rien hors
--    de la cuisson : en pause, la reprise en met un.
--  - `private.cuisiner_ecart_au_plan(p_session, p_step, p_at)` : `p_at` moins la fin de l'étape dans le plan
--    courant, comptée de son ancre, pauses depuis comprises (comme la fin annoncée) ; nul pour une étape que le
--    plan n'a pas, ou un plan d'avant le départ.
--  - Des triggers de contrainte `deferrable initially deferred` sur les lignes que les gestes écrivent : ils voient
--    l'état de la session au commit (la reprise rend la pause avant de remettre la session en cuisson ; le dernier
--    départ met la cuisine en pause après la présence). Leur condition se lit à l'écriture, sur le plan d'alors.
--    Leur fonction est `security definer` : au commit, le rôle est celui de l'appelant (`authenticated`), qui
--    n'écrit pas `cook_job`.
--  - `private.cuisiner_pose_le_recalcul` remet en file par la même fonction (raison `perimee`) : plus en pause.
--  - `public.cuisiner_retire_une_recette` retire aussi une recette en cuisine, tant qu'aucune de ses étapes n'est
--    commencée (finie, en main ou au minuteur ; `recette_commencee` sinon) : ses étapes sont laissées tombées comme
--    par « Raté » (`private.cuisiner_laisse_tomber`, sorti de `private.cuisiner_rate`), la cuisine finit si plus rien
--    ne reste à faire, s'arrête si plus aucune recette ne reste, et met un recalcul en file sinon. En pause, elle
--    reste refusée (`session_etat_incompatible`).
--
-- Choix pris seuls, écrits :
--  - Retirer une recette met son recalcul en file elle-même : un trigger sur `cook_session_recipe.dropped_at` le
--    mettrait aussi pour « Raté », sous une autre raison que la sienne.
--  - « + 5 min » ne compte que pour une étape du plan : un minuteur libre n'a pas de plan à défaire.
--
-- VERROUS : aucun de plus que le geste, qui tient déjà la session ; l'insertion du travail ne verrouille que sa
-- ligne. Le retrait en cuisine prend la session, puis toutes ses étapes par `step_id`, comme « Raté ».
--
-- COMPATIBLE avec l'appli en ligne : une colonne nullable ; les triggers ne font qu'ajouter des travaux que le
-- travailleur en ligne sait déjà poser (S13b) ; le retrait en cuisine était refusé, il ne l'est plus.
-- RETOUR ARRIÈRE :
--   drop trigger cook_step_state_recalcul on public.cook_step_state;
--   drop trigger cook_gesture_recalcul_passee on public.cook_gesture;
--   drop trigger cook_gesture_recalcul_ratee on public.cook_gesture;
--   drop trigger cook_session_cook_recalcul_depart on public.cook_session_cook;
--   drop trigger cook_session_cook_recalcul_arrivee on public.cook_session_cook;
--   drop trigger cook_session_appliance_recalcul on public.cook_session_appliance;
--   drop trigger cook_pause_recalcul on public.cook_pause;
--   drop trigger cook_timer_recalcul on public.cook_timer;
--   puis rejouer `private.cuisiner_pose_le_recalcul` de 0399, `private.cuisiner_rate` de 0397 et
--   `public.cuisiner_retire_une_recette` de 0335 (et leurs droits), puis
--   drop function private.tg_cuisiner_met_en_file_un_recalcul(), private.cuisiner_laisse_tomber(uuid, uuid[],
--     timestamptz), private.cuisiner_ecart_au_plan(uuid, text, timestamptz),
--     private.cuisiner_met_en_file_un_recalcul(uuid, text);
--   alter table public.cook_job drop column replan_reason;
--   Les recettes retirées en cuisine restent retirées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_job
  add column replan_reason text
    check (replan_reason in ('ecart', 'passee', 'ratee', 'depart', 'arrivee', 'panne', 'reprise', 'rallonge',
                             'retiree', 'perimee')),
  add constraint cook_job_raison_d_un_recalcul check (replan_reason is null or kind = 'replan');

create function private.cuisiner_met_en_file_un_recalcul(p_session uuid, p_reason text) returns void
language sql volatile set search_path = '' as $$
  insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch, replan_reason)
  select gen_random_uuid(), s.id, s.household_id, 'replan', s.inputs_epoch, p_reason
    from public.cook_session s
   where s.id = p_session and s.state = 'cooking' and s.current_plan_id is not null
  on conflict (session_id, kind) where state = 'queued' do nothing;
$$;

create function private.cuisiner_ecart_au_plan(p_session uuid, p_step text, p_at timestamptz) returns interval
language sql stable set search_path = '' as $$
  select p_at - p.origin_at
         - make_interval(mins => (planned ->> 'start')::int + (planned ->> 'duration')::int)
         - coalesce((
             select sum(greatest(least(coalesce(pause.to_at, p_at), p_at) - greatest(pause.from_at, p.origin_at),
                                 interval '0'))
               from public.cook_pause pause
              where pause.session_id = p_session), interval '0')
    from public.cook_session s
    join public.cook_plan p on p.id = s.current_plan_id
   cross join jsonb_array_elements(p.steps) planned
   where s.id = p_session and planned ->> 'id' = p_step;
$$;

create function private.tg_cuisiner_met_en_file_un_recalcul() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  perform private.cuisiner_met_en_file_un_recalcul(new.session_id, tg_argv[0]);
  return null;
end $$;

create constraint trigger cook_step_state_recalcul after update of state on public.cook_step_state
  deferrable initially deferred for each row
  when (new.state = 'done' and old.state <> 'done'
        and private.cuisiner_ecart_au_plan(new.session_id, new.step_id, new.done_at)
            not between interval '-5 minutes' and interval '5 minutes')
  execute function private.tg_cuisiner_met_en_file_un_recalcul('ecart');
create constraint trigger cook_gesture_recalcul_passee after insert on public.cook_gesture
  deferrable initially deferred for each row
  when (new.kind = 'skip')
  execute function private.tg_cuisiner_met_en_file_un_recalcul('passee');
create constraint trigger cook_gesture_recalcul_ratee after insert on public.cook_gesture
  deferrable initially deferred for each row
  when (new.kind in ('redo', 'drop'))
  execute function private.tg_cuisiner_met_en_file_un_recalcul('ratee');
create constraint trigger cook_session_cook_recalcul_depart after update of present on public.cook_session_cook
  deferrable initially deferred for each row
  when (old.present and not new.present)
  execute function private.tg_cuisiner_met_en_file_un_recalcul('depart');
create constraint trigger cook_session_cook_recalcul_arrivee after update of present on public.cook_session_cook
  deferrable initially deferred for each row
  when (not old.present and new.present)
  execute function private.tg_cuisiner_met_en_file_un_recalcul('arrivee');
create constraint trigger cook_session_appliance_recalcul after update of available on public.cook_session_appliance
  deferrable initially deferred for each row
  when (old.available and not new.available)
  execute function private.tg_cuisiner_met_en_file_un_recalcul('panne');
create constraint trigger cook_pause_recalcul after update of to_at on public.cook_pause
  deferrable initially deferred for each row
  when (old.to_at is null and new.to_at is not null)
  execute function private.tg_cuisiner_met_en_file_un_recalcul('reprise');
create constraint trigger cook_timer_recalcul after update of ends_at on public.cook_timer
  deferrable initially deferred for each row
  when (new.ends_at > old.ends_at
        and private.cuisiner_ecart_au_plan(new.session_id, new.step_id, new.ends_at) > interval '5 minutes')
  execute function private.tg_cuisiner_met_en_file_un_recalcul('rallonge');

create or replace function private.cuisiner_pose_le_recalcul(p_session public.cook_session, p_job public.cook_job,
                                                             p_plan jsonb)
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
    perform private.cuisiner_met_en_file_un_recalcul(p_session.id, 'perimee');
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

-- Sous les verrous de l'appelant : la session, puis ses étapes, puis ses minuteurs.
create function private.cuisiner_laisse_tomber(p_session uuid, p_recipes uuid[], p_at timestamptz) returns void
language plpgsql volatile set search_path = '' as $$
declare
  v_dropped_steps text[];
begin
  update public.cook_session_recipe r
     set dropped_at = p_at
   where r.session_id = p_session and r.recipe_id = any (p_recipes) and r.dropped_at is null;

  with dropped as (
    update public.cook_step_state st
       set state = 'dropped'
     where st.session_id = p_session
       and st.state in ('todo', 'skipped')
       and not exists (select 1 from public.cook_session_recipe r
                        where r.session_id = p_session and r.dropped_at is null
                          and r.recipe_id = any (st.recipe_ids))
    returning st.step_id
  )
  select coalesce(array_agg(d.step_id), '{}') into v_dropped_steps from dropped d;
  update public.cook_timer t
     set state = 'cancelled'
   where t.session_id = p_session and t.state = 'running' and t.step_id = any (v_dropped_steps);
  -- Une étape gardée n'attend plus ce qui ne sera jamais fait : sinon elle ne serait jamais donnée.
  update public.cook_step_state st
     set depends_on = array(select u.step_id from unnest(st.depends_on) with ordinality u (step_id, n)
                             where u.step_id <> all (v_dropped_steps) order by u.n)
   where st.session_id = p_session and st.state <> 'dropped' and st.depends_on && v_dropped_steps;
end $$;

create or replace function private.cuisiner_rate(p_session uuid, p_step text, p_choice text, p_by uuid,
                                                 p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_step public.cook_step_state;
  v_in_hand text[];
  v_dependents text[];
  v_redo text[] := '{}';
  v_dropped_recipes uuid[] := '{}';
  v_finished jsonb;
begin
  select * into v_step from public.cook_step_state st where st.session_id = p_session and st.step_id = p_step;
  if not found or v_step.state = 'dropped'
     or not exists (select 1 from public.cook_session_recipe r
                     where r.session_id = p_session and r.dropped_at is null
                       and r.recipe_id = any (v_step.recipe_ids)) then
    return jsonb_build_object('status', 'plan_perime');
  end if;

  select coalesce(array_agg(c.step_id), '{}') into v_in_hand
    from private.cuisiner_cartes_en_cours(p_session, p_at) c;
  if v_step.state <> 'done' and not p_step = any (v_in_hand)
     and not exists (select 1 from public.cook_timer t
                      where t.session_id = p_session and t.step_id = p_step and t.state = 'running') then
    return jsonb_build_object('status', 'etape_pas_commencee');
  end if;

  if p_choice = 'redo' then
    with recursive dependent (step_id) as (
      select st.step_id from public.cook_step_state st
       where st.session_id = p_session and p_step = any (st.depends_on)
      union
      select st.step_id from public.cook_step_state st
        join dependent d on d.step_id = any (st.depends_on)
       where st.session_id = p_session
    )
    select coalesce(array_agg(d.step_id), '{}') into v_dependents from dependent d;

    select array_agg(st.step_id order by st.rank, st.step_id) into v_redo
      from public.cook_step_state st
     where st.session_id = p_session
       and (st.step_id = p_step
            or st.step_id = any (v_dependents)
               and (st.state = 'done' or st.step_id = any (v_in_hand)
                    or exists (select 1 from public.cook_timer t
                                where t.session_id = p_session and t.step_id = st.step_id
                                  and t.state = 'running')));

    update public.cook_step_state st
       set state = 'todo', done_at = null, done_by = null
     where st.session_id = p_session and st.step_id = any (v_redo) and st.state = 'done';
    update public.cook_timer t
       set state = 'cancelled'
     where t.session_id = p_session and t.state = 'running' and t.step_id = any (v_redo);
  else
    select array_agg(r.recipe_id order by r.position) into v_dropped_recipes
      from public.cook_session_recipe r
     where r.session_id = p_session and r.dropped_at is null and r.recipe_id = any (v_step.recipe_ids);
    perform private.cuisiner_laisse_tomber(p_session, v_dropped_recipes, p_at);
  end if;

  perform private.cuisiner_demarre_les_minuteurs(p_session, p_at, p_by);
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;

  if p_choice = 'drop' then
    if exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.dropped_at is null) then
      v_finished := private.cuisiner_finit_la_cuisson(p_session, p_at);
    else
      v_finished := private.cuisiner_clot_la_cuisine(p_session, p_at, p_at, '{}');
    end if;
  end if;

  return jsonb_build_object(
    'status', 'ok',
    'step_id', p_step,
    'choice', p_choice,
    'redo', (select coalesce(jsonb_agg(jsonb_build_object('step_id', st.step_id, 'label_code', st.label_code,
                                                          'text', st.text, 'recipe_ids', to_jsonb(st.recipe_ids))
                                       order by st.rank, st.step_id), '[]')
               from public.cook_step_state st
              where st.session_id = p_session and st.step_id = any (v_redo)),
    'dropped_recipe_ids', to_jsonb(coalesce(v_dropped_recipes, '{}')),
    'state', (select s.state from public.cook_session s where s.id = p_session),
    'finished', v_finished);
end $$;

create or replace function public.cuisiner_retire_une_recette(p_session uuid, p_version int, p_recipe uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_version is null or p_recipe is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state, s.version into v_state, v_version
    from public.cook_session s
   where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_version);
  end if;
  if v_state not in ('menu', 'shopping', 'ready', 'cooking') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  if not exists (select 1 from public.cook_session_recipe r
                  where r.session_id = p_session and r.recipe_id = p_recipe and r.dropped_at is null) then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;

  if v_state <> 'cooking' then
    update public.cook_session_recipe r
       set dropped_at = v_now
     where r.session_id = p_session and r.recipe_id = p_recipe;
    perform private.cuisiner_menu_change(p_session);
    return private.cuisiner_statut_de_session('ok', p_session);
  end if;

  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;
  if exists (select 1 from public.cook_step_state st
              where st.session_id = p_session and p_recipe = any (st.recipe_ids)
                and (st.state = 'done'
                     or st.step_id in (select c.step_id from private.cuisiner_cartes_en_cours(p_session, v_now) c)
                     or exists (select 1 from public.cook_timer t
                                 where t.session_id = p_session and t.step_id = st.step_id
                                   and t.state = 'running'))) then
    return jsonb_build_object('status', 'recette_commencee');
  end if;
  perform private.cuisiner_laisse_tomber(p_session, array[p_recipe], v_now);
  perform private.cuisiner_demarre_les_minuteurs(p_session, v_now, auth.uid());
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  if exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.dropped_at is null) then
    perform private.cuisiner_finit_la_cuisson(p_session, v_now);
  else
    perform private.cuisiner_clot_la_cuisine(p_session, v_now, v_now, '{}');
  end if;
  perform private.cuisiner_met_en_file_un_recalcul(p_session, 'retiree');
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;

revoke all on function private.cuisiner_met_en_file_un_recalcul(uuid, text),
                       private.cuisiner_ecart_au_plan(uuid, text, timestamptz),
                       private.tg_cuisiner_met_en_file_un_recalcul(),
                       private.cuisiner_pose_le_recalcul(public.cook_session, public.cook_job, jsonb),
                       private.cuisiner_laisse_tomber(uuid, uuid[], timestamptz),
                       private.cuisiner_rate(uuid, text, text, uuid, timestamptz),
                       public.cuisiner_retire_une_recette(uuid, integer, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_retire_une_recette(uuid, integer, uuid) to authenticated;
