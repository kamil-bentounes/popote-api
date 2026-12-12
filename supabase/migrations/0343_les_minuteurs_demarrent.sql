-- ═══════════════════════════════════════════════════════════════════════════
-- 0343 · LES MINUTEURS DÉMARRENT TOUT SEULS (plan Cuisiner, voie session, S9a ; spec § 11.3)
--
-- `private.cuisiner_demarre_les_minuteurs(p_session, p_at, p_by)` : chaque étape « sans toi » (`alone`) à faire, sans
-- minuteur en cours, dont toutes les dépendances sont faites, reçoit son minuteur (`cook_timer`, `step`). Il commence à
-- `p_at`, ou plus tard si une de ses dépendances a été faite après (un geste hors ligne rejoué en retard), et finit
-- `duration_min` plus tard ; aucun processus ne tourne à zéro. Un minuteur en cours ne finit pas son étape : ce qui la
-- suit attend « Sorti », qui la fait.
-- `p_at` : l'heure du serveur, ou l'heure bornée d'un geste hors ligne. `p_by` : qui l'a lancé (nul : personne).
-- L'appelant tient la ligne de la session : deux appels ensemble ne doublent rien. « C'est parti ! » l'appelle à
-- l'heure du départ (la fonction de 0342 est remplacée, son seul ajout est cet appel) ; « Fait » l'appellera.
-- Les pushs des minuteurs viennent avec leurs types.
--
-- VERROUS : aucun de plus ; la fonction ne verrouille rien, elle suit ceux de son appelant.
--
-- COMPATIBLE avec l'appli en ligne : « C'est parti ! » rend la même réponse, et ne fait qu'ajouter des minuteurs que
-- rien ne lit encore.
-- RETOUR ARRIÈRE : rejouer la définition de `public.cuisiner_lance_la_session` de 0342, puis
-- `drop function private.cuisiner_demarre_les_minuteurs(uuid, timestamptz, uuid);` (les minuteurs posés restent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_demarre_les_minuteurs(p_session uuid, p_at timestamptz, p_by uuid)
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
                      where t.session_id = st.session_id and t.step_id = st.step_id and t.state = 'running');
$$;

revoke all on function private.cuisiner_demarre_les_minuteurs(uuid, timestamptz, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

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
  insert into public.cook_step_state
    (session_id, step_id, recipe_ids, origin_step_ids, rank, label_code, text, nature, duration_min, appliance,
     temperature, depends_on, cook_index)
  select p_session, st.step ->> 'id',
         array(select jsonb_array_elements_text(st.step -> 'recipe_ids'))::uuid[],
         array(select jsonb_array_elements_text(st.step -> 'origin_step_ids')),
         st.rank, st.step ->> 'label_code', st.text, st.step ->> 'nature', (st.step ->> 'duration')::int,
         st.step ->> 'appliance', (st.step ->> 'temperature')::int,
         array(select jsonb_array_elements_text(st.step -> 'depends_on')),
         (st.step ->> 'cook')::int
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
  perform private.cuisiner_demarre_les_minuteurs(p_session, v_session.started_at, auth.uid());
  return private.cuisiner_statut_de_session('ok', p_session) || jsonb_build_object('started_at', v_session.started_at);
end $$;

revoke all on function public.cuisiner_lance_la_session(uuid, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lance_la_session(uuid, text, text) to authenticated;
