-- ═══════════════════════════════════════════════════════════════════════════
-- 0391 · TERMINER QUAND MÊME (plan Cuisiner, voie session, S12a1 ; spec § 11.6)
--
-- Quand il reste des étapes non finies, passées comprises, et que plus aucune n'est en cours, la cuisine se finit
-- sans elles : Popote les nomme, puis demande, pour chaque recette qu'elles touchent, si elle est cuite.
--  - `private.cuisiner_reste_a_finir(p_session, p_now)` : `{steps, recipe_ids}`, les étapes gardées non finies dans
--    l'ordre du plan et les recettes encore au menu qu'elles touchent, dans l'ordre du menu ; nul hors de la
--    cuisson, quand tout est fini, quand un cuisinier a une carte en cours ou quand le minuteur d'une étape qui
--    reste tourne ou sonne (un plat au four, pas encore sorti). `public.cuisiner_cuisine` le rend (`forced_finish`).
--  - `private.cuisiner_clot_la_cuisine(p_session, p_now, p_ended_at, p_cooked)` : fait les repos que leur minuteur
--    a finis, pose `cooked` (la réponse de `p_cooked`, vrai sans réponse, faux pour une recette laissée tomber),
--    puis passe la session à ranger si une recette est cuite, et l'arrête sinon. La fin de la dernière étape
--    (`private.cuisiner_finit_la_cuisson`, 0390) y passe aussi, sans réponse.
--  - `public.cuisiner_termine_quand_meme(p_session, p_cooked)` : une réponse par recette de `recipe_ids`, ni plus
--    ni moins ; finit à l'heure de la base. Tout membre du foyer peut le faire, comme lire la cuisine.
--  - `private.cuisiner_bilan` ne rend le bilan que d'une session cuite : une session arrêtée n'a pas de « C'est
--    cuit ! ».
-- Le placard n'est pas débité ici : la carte du placard d'une recette commencée et pas cuite vient avec l'arrêt.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, puis les minuteurs.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve ; la cuisine rend une clé de plus ; la fin de la dernière
-- étape garde son effet.
-- RETOUR ARRIÈRE : rejouer les définitions de `private.cuisiner_bilan`, `private.cuisiner_finit_la_cuisson` et
--   `public.cuisiner_cuisine` de 0390, puis `drop function public.cuisiner_termine_quand_meme(uuid, jsonb),
--   private.cuisiner_clot_la_cuisine(uuid, timestamptz, timestamptz, jsonb),
--   private.cuisiner_reste_a_finir(uuid, timestamptz);` (une session déjà arrêtée le reste).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_reste_a_finir(p_session uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = '' as $$
  with left_to_do as (
    select st.*
      from public.cook_step_state st
     where st.session_id = p_session
       and st.state <> 'dropped'
       and st.step_id not in (select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f)
  )
  select jsonb_build_object(
           'steps', jsonb_agg(jsonb_build_object('step_id', l.step_id, 'label_code', l.label_code,
                                                 'text', l.text, 'recipe_ids', to_jsonb(l.recipe_ids))
                              order by l.rank, l.step_id),
           'recipe_ids', (select coalesce(jsonb_agg(r.recipe_id order by r.position), '[]')
                            from public.cook_session_recipe r
                           where r.session_id = p_session and r.dropped_at is null
                             and exists (select 1 from left_to_do o where r.recipe_id = any (o.recipe_ids))))
    from left_to_do l
   where exists (select 1 from public.cook_session s where s.id = p_session and s.state = 'cooking')
     and not exists (select 1 from private.cuisiner_cartes_en_cours(p_session, p_now))
     and not exists (select 1 from public.cook_timer t join left_to_do o on o.step_id = t.step_id
                      where t.session_id = p_session and t.state = 'running')
  having count(*) > 0;
$$;

create function private.cuisiner_clot_la_cuisine(p_session uuid, p_now timestamptz, p_ended_at timestamptz,
                                                 p_cooked jsonb)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_state text;
begin
  with rested as (
    update public.cook_step_state st
       set state = 'done', done_at = f.finished_at, done_by = null
      from private.cuisiner_etapes_finies(p_session, p_now) f
     where st.session_id = p_session and st.step_id = f.step_id and st.state = 'todo'
    returning st.step_id
  )
  update public.cook_timer t
     set state = 'done', done_at = t.ends_at
    from rested
   where t.session_id = p_session and t.step_id = rested.step_id and t.state = 'running';
  update public.cook_session_recipe r
     set cooked = r.dropped_at is null and coalesce((p_cooked ->> r.recipe_id::text)::boolean, true)
   where r.session_id = p_session;
  v_state := case when exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.cooked)
                  then 'to_store' else 'stopped' end;
  update public.cook_session s
     set state = v_state, ended_at = p_ended_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  if v_state = 'to_store' then
    perform private.cuisiner_prepare_le_dressage(p_session);
  end if;
  return private.cuisiner_bilan(p_session);
end $$;

create or replace function private.cuisiner_finit_la_cuisson(p_session uuid, p_at timestamptz) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_left int;
  v_ended_at timestamptz;
begin
  perform 1 from public.cook_session s where s.id = p_session and s.state = 'cooking';
  if not found then
    return null;
  end if;
  select count(*) filter (where f.step_id is null), max(f.finished_at) into v_left, v_ended_at
    from public.cook_step_state st
    left join private.cuisiner_etapes_finies(p_session, p_at) f on f.step_id = st.step_id
   where st.session_id = p_session and st.state <> 'dropped';
  -- Une session sans étape gardée n'a pas de dernière étape : elle ne finit pas d'elle-même.
  if v_left > 0 or v_ended_at is null then
    return null;
  end if;
  return private.cuisiner_clot_la_cuisine(p_session, p_at, v_ended_at, '{}');
end $$;

create or replace function private.cuisiner_bilan(p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('real_min', cooking.real_min, 'planned_min', p.finish_min,
                            'delta_min', cooking.real_min - p.finish_min)
    from public.cook_session s
    join public.cook_plan p on p.id = s.current_plan_id
   cross join lateral (
     select round(extract(epoch from s.ended_at - s.started_at - coalesce(sum(
              greatest(least(coalesce(pause.to_at, s.ended_at), s.ended_at) - greatest(pause.from_at, s.started_at),
                       interval '0')), interval '0')) / 60)::int as real_min
       from public.cook_pause pause
      where pause.session_id = s.id
   ) cooking
   where s.id = p_session and s.state in ('to_store', 'stored');
$$;

create or replace function public.cuisiner_cuisine(p_session uuid, p_cook uuid)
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
  v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, v_reader);
  -- Un cuisinier inconnu reçoit le même refus qu'un cuisinier d'un autre : rien ne dit lequel existe.
  if p_cook is not null and v_rank is null then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  return jsonb_build_object('status', 'ok',
                            'kitchen', private.cuisiner_cuisine(p_session, v_rank, v_reader, v_now)
                                       || jsonb_build_object('finished', private.cuisiner_bilan(p_session),
                                                             'forced_finish',
                                                             private.cuisiner_reste_a_finir(p_session, v_now)),
                            'server_now', v_now);
end $$;

create function public.cuisiner_termine_quand_meme(p_session uuid, p_cooked jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_left jsonb;
  v_finished jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or jsonb_typeof(p_cooked) is distinct from 'object' then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  -- `jsonb_each` refuse ce qui n'est pas un objet : ce contrôle vient après le précédent, jamais dans le même `or`.
  if exists (select 1 from jsonb_each(p_cooked) a where jsonb_typeof(a.value) <> 'boolean') then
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
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  v_left := private.cuisiner_reste_a_finir(p_session, v_now);
  if v_left is null then
    return jsonb_build_object('status', 'terminer_impossible');
  end if;
  -- Une réponse en trop ou en moins veut dire que l'écran posait la question sur une autre cuisine.
  if (select array_agg(k order by k) from jsonb_object_keys(p_cooked) k)
     is distinct from (select array_agg(r order by r) from jsonb_array_elements_text(v_left -> 'recipe_ids') r) then
    return jsonb_build_object('status', 'recettes_a_revoir');
  end if;

  v_finished := private.cuisiner_clot_la_cuisine(p_session, v_now, v_now, p_cooked);
  return jsonb_build_object('status', 'ok',
                            'state', (select s.state from public.cook_session s where s.id = p_session),
                            'finished', v_finished);
end $$;

revoke all on function private.cuisiner_reste_a_finir(uuid, timestamptz),
                       private.cuisiner_clot_la_cuisine(uuid, timestamptz, timestamptz, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_termine_quand_meme(uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_termine_quand_meme(uuid, jsonb) to authenticated;
