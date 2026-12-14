-- ═══════════════════════════════════════════════════════════════════════════
-- 0710 · LE DOS DE LA CARTE NE NOMME PAS UN ALIMENT SUPPOSÉ (chantier « aliments justes »)
--
-- « C'est parti ! » copiait l'aliment de chaque ligne sans regarder si la reconnaissance était sûre : une recette
-- héritée qui disait « 100 g Pois chiches (cuits) », reconnue « Pois chiche, sec » à 0,5, montrait au dos de la
-- carte « Pois chiche, sec », et la voix le lisait. La copie ne garde désormais que l'aliment sûr, selon la règle
-- unique `private.aliment_sur` (0662) : la carte nomme alors la ligne écrite, comme la fiche.
--
-- `public.cuisiner_lance_la_session` : 0403, la seule ligne `'food_id'` changée.
--
-- DROITS : `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : même signature, même forme de copie ; une ligne douteuse y a un aliment nul,
-- comme une ligne non reconnue. Les cuisines commencées gardent leur copie.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_lance_la_session` de 0403 (`create or replace`), avec les `revoke` et
--   le `grant` ci-dessous.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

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

  -- Une seule instruction lit les textes et les lignes, et les copie : une étape sans texte ne copie rien.
  with step as (
    select plan.step, plan.rank,
           case when plan.step ->> 'label_code' is null then (
             select rs.text
               from public.recipe_step rs
              where rs.recipe_id = split_part(plan.step -> 'origin_step_ids' ->> 0, ':', 1)::uuid
                and rs.ordinal = split_part(plan.step -> 'origin_step_ids' ->> 0, ':', 2)::int)
           end as text,
           case when plan.step ->> 'label_code' is null then (
             select coalesce(jsonb_agg(jsonb_build_object(
                      'recipe_id', ri.recipe_id, 'text', ri.raw_text,
                      'food_id', case when private.aliment_sur(ri.state, ri.confidence) then ri.food_id end,
                      'quantity', ri.qty::text, 'unit', ri.unit,
                      'servings', sr.servings, 'recipe_servings', r.yield_servings)
                    order by origin.position, ri.ordinal), '[]')
               from jsonb_array_elements_text(plan.step -> 'origin_step_ids') with ordinality origin(ref, position)
               join public.recipe_step rs
                 on rs.recipe_id = split_part(origin.ref, ':', 1)::uuid
                and rs.ordinal = split_part(origin.ref, ':', 2)::int
               join public.recipe_step_ingredient l on l.step_id = rs.id
               join public.recipe_ingredient ri on ri.id = l.ingredient_id
               join public.recipe r on r.id = ri.recipe_id
               join public.cook_session_recipe sr on sr.session_id = p_session and sr.recipe_id = ri.recipe_id)
           else '[]' end as ingredients
      from jsonb_array_elements(v_plan.steps) with ordinality plan(step, rank)
  )
  -- Un plan posé avant 0399 n'a ni places ni lien : une place, et ses dépendances seules le tiennent.
  insert into public.cook_step_state
    (session_id, step_id, recipe_ids, origin_step_ids, rank, label_code, text, nature, duration_min, appliance,
     temperature, depends_on, cook_index, places, link_before, link_kind, link_max_gap, ingredients)
  select p_session, st.step ->> 'id',
         array(select jsonb_array_elements_text(st.step -> 'recipe_ids'))::uuid[],
         array(select jsonb_array_elements_text(st.step -> 'origin_step_ids')),
         st.rank, st.step ->> 'label_code', st.text, st.step ->> 'nature', (st.step ->> 'duration')::int,
         st.step ->> 'appliance', (st.step ->> 'temperature')::int,
         array(select jsonb_array_elements_text(st.step -> 'depends_on')),
         (st.step ->> 'cook')::int, coalesce((st.step ->> 'places')::int, 1), st.step -> 'link' ->> 'before',
         st.step -> 'link' ->> 'kind', (st.step -> 'link' ->> 'max_gap')::int, st.ingredients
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

revoke all on function public.cuisiner_lance_la_session(uuid, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lance_la_session(uuid, text, text) to authenticated;
