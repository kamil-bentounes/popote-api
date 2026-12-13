-- ═══════════════════════════════════════════════════════════════════════════
-- 0342 · « C'EST PARTI ! » (plan Cuisiner, voie session, S7d ; spec § 10.4, K10 ; amendements A10, A11, A12, T3)
--
-- `public.cuisiner_lance_la_session(p_session, p_plan_version, p_inputs_version)`, `security definer`, appelée par la
-- personne (`authenticated`) ; elle rend un statut, jamais une exception pour un refus. Une session prête passe en
-- cuisine, à l'heure du serveur (`public.maintenant()`), avec la copie de son plan :
--  - `p_plan_version` : le plan que la personne a lu. Il doit être le plan courant de la session, et la version que
--    l'appelant a recalculée depuis les entrées courantes (`p_inputs_version`, nulle s'il n'en lit aucune) doit être
--    la même : une recette corrigée depuis la pose n'avance pas l'époque de la session, mais change l'empreinte
--    (`plan_perime`). Chaque entrée de la session entre dans l'empreinte : l'époque n'ajoute rien.
--  - Une session déjà lancée rend `replay` et son état, avant tout autre contrôle : deux téléphones qui lancent
--    ensemble ne lancent qu'une fois, et le second reçoit l'état.
--  - Une autre session du foyer en cuisine, en pause ou à ranger : `autre_session_en_cuisine`, avec son id.
--  - Un plan courant sans étapes (aucun plan possible) : `aucun_plan`.
--  - La copie (`cook_step_state`) : chaque étape du plan, dans son ordre (`rank`), avec son cuisinier, sa durée, ses
--    dépendances et ses étapes d'origine ; une étape de recette prend le texte de sa première étape d'origine, lu
--    maintenant. Corriger la recette ensuite ne change pas la cuisine commencée. Une étape d'origine effacée depuis
--    que l'appelant a lu les entrées n'a plus de texte : `plan_perime`, rien n'est copié.
-- Rend aussi `session_introuvable` (aussi pour un autre foyer), `session_etat_incompatible` (avec l'état),
-- `parametre_invalide` ou `aucun_foyer`.
--
-- VERROUS : le foyer (`public.verrou_du_foyer`), puis la ligne de la session. Le foyer d'abord : deux sessions du
-- foyer lancées ensemble passent l'une après l'autre, et la seconde voit la première en cuisine.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_lance_la_session(uuid, text, text);` (les sessions lancées restent
-- en cuisine avec leurs étapes).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_lance_la_session(p_session uuid, p_plan_version text, p_inputs_version text)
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
  return private.cuisiner_statut_de_session('ok', p_session) || jsonb_build_object('started_at', v_session.started_at);
end $$;

revoke all on function public.cuisiner_lance_la_session(uuid, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lance_la_session(uuid, text, text) to authenticated;
