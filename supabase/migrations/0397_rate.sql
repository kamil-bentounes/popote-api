-- ═══════════════════════════════════════════════════════════════════════════
-- 0397 · « RATÉ » : REFAIRE OU LAISSER TOMBER (plan Cuisiner, voie session, S11 ; spec § 11.2 « Un souci »)
--
--  - `public.cook_gesture.kind` admet `redo` et `drop`, les deux réponses à « Raté » sur une étape.
--  - `private.cuisiner_rate(p_session, p_step, p_choice, p_by, p_at)` : sous les verrous de l'appelant, sur une
--    étape commencée (finie, en main d'un cuisinier, ou dont le minuteur tourne) :
--      · `redo` rend à faire l'étape et celles qui en dépendent, même de loin, qui étaient finies, en main ou
--        au minuteur ; il arrête leurs minuteurs et relance ceux qui ne manquent de rien ; il les nomme ;
--      · `drop` retire du menu les recettes de l'étape (toutes, pour une étape fusionnée) et laisse tomber les
--        étapes restantes qui ne servent plus aucune recette gardée ; une étape gardée cesse de les attendre. La
--        cuisine finit si plus rien ne reste à faire ; elle s'arrête au geste si plus aucune recette ne reste.
--    L'une et l'autre avancent l'époque des entrées du plan.
--  - `public.cuisiner_signale_un_rate(p_session, p_key, p_step, p_choice)` : le geste en ligne, à
--    `maintenant()`, rejouable avec sa clé comme « Fait ».
--
-- Choix pris seuls, écrits :
--  - Tout membre du foyer peut le dire, comme « Pause » : une étape au four n'a pas de cuisinier.
--  - Une étape passée n'est pas commencée ; une étape dont aucune recette ne reste au menu est d'un autre plan.
--  - Une recette laissée tombée n'est pas cuite (`cooked` faux) ; ses étapes déjà finies restent finies.
--  - Le recalcul du plan vient avec S13 ; le débit du placard d'une recette commencée puis laissée, avec S12a2.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, puis les minuteurs, comme « Fait ».
--
-- COMPATIBLE avec l'appli en ligne : une contrainte élargie et des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_signale_un_rate(uuid, uuid, text, text),
--   private.cuisiner_rate(uuid, text, text, uuid, timestamptz);` ; puis, une fois retirés les gestes `redo` et
--   `drop` (`delete from public.cook_gesture where kind in ('redo', 'drop')`), rendre à la contrainte
--   `cook_gesture_kind_check` sa liste `('done', 'out', 'plus5', 'skip', 'pause')`. Les recettes laissées tombées
--   et les étapes reprises restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_gesture drop constraint cook_gesture_kind_check;
alter table public.cook_gesture add constraint cook_gesture_kind_check
  check (kind in ('done', 'out', 'plus5', 'skip', 'pause', 'redo', 'drop')) not valid;
alter table public.cook_gesture validate constraint cook_gesture_kind_check;

create function private.cuisiner_rate(p_session uuid, p_step text, p_choice text, p_by uuid, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_step public.cook_step_state;
  v_in_hand text[];
  v_dependents text[];
  v_redo text[] := '{}';
  v_dropped_recipes uuid[] := '{}';
  v_dropped_steps text[];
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
    update public.cook_session_recipe r
       set dropped_at = p_at
     where r.session_id = p_session and r.recipe_id = any (v_dropped_recipes);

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

create function public.cuisiner_signale_un_rate(p_session uuid, p_key uuid, p_step text, p_choice text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null or p_step is null or p_choice is null
     or p_choice not in ('redo', 'drop') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  v_result := private.cuisiner_geste_rejoue(p_session, p_key, v_person, p_choice, p_step);
  if v_result is not null then
    return v_result;
  end if;
  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  v_result := private.cuisiner_rate(p_session, p_step, p_choice, v_person, v_now);
  if v_result ->> 'status' = 'ok' then
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, result)
    values (p_session, p_key, v_person, p_choice, p_step, v_now, v_result);
  end if;
  return v_result;
end $$;

revoke all on function private.cuisiner_rate(uuid, text, text, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_signale_un_rate(uuid, uuid, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_signale_un_rate(uuid, uuid, text, text) to authenticated;
