-- ═══════════════════════════════════════════════════════════════════════════
-- 0393 · « PASSER », « PAUSE » ET « REPRENDRE » (plan Cuisiner, voie session, S10b ; spec § 11.2, § 11.6)
--
--  - `private.cuisiner_geste_rejoue(p_session, p_key, p_person, p_kind, p_target)` : le résultat gardé d'une clé
--    déjà vue, le refus si elle est à une autre personne ou à un autre geste, nul si elle est neuve. Le geste hors
--    ligne (S10b2) la reprend.
--  - `private.cuisiner_passe(p_session, p_cook, p_step, p_at)` : remet à plus tard une étape à faire du cuisinier,
--    si aucune étape à faire ne l'attend ; sinon rend `etape_non_passable` avec les étapes qui l'attendent. Elle
--    avance l'époque des entrées du plan, comme « Fait ».
--  - `private.cuisiner_met_en_pause(p_session, p_at)` : met la session en pause pour tout le monde à `p_at` ; une
--    session déjà en pause rend `already_done` avec l'heure de la pause ouverte.
--  - `public.cuisiner_passe(p_session, p_key, p_cook, p_step)` et `public.cuisiner_met_en_pause(p_session, p_key)` :
--    les gestes en ligne, à `maintenant()`, rejouables avec leur clé comme « Fait ».
--  - `public.cuisiner_reprend(p_session)` : ferme la pause et remet la session en cuisine ; si la dernière étape
--    a fini pendant la pause (un repos, à son minuteur), la cuisine finit là, à l'heure de cette étape.
--
-- Choix pris seuls, écrits :
--  - Tout membre du foyer peut mettre en pause et reprendre, comme il lit la cuisine : la pause est celle de la
--    session, pas d'un cuisinier. « Passer » reste le geste du cuisinier sur ses étapes.
--  - Une étape passée ne revient pas comme carte : « Terminer quand même » la nomme, et la fin normale l'attend.
--  - Une seconde « Pause » rend `already_done` ; « Reprendre » une session déjà en cuisine ne fait rien.
--  - Une pause et une reprise au même instant laissent une pause vide [T, T] ; une nouvelle pause à cet instant la
--    rouvre.
-- Les minuteurs tournent pendant la pause. Le recalcul après « Reprendre » vient avec S13.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id` (« Passer », « Reprendre »), comme
-- « Fait » et la passe de `pg_cron` qui finit les cuissons.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_reprend(uuid), public.cuisiner_met_en_pause(uuid, uuid),
--   public.cuisiner_passe(uuid, uuid, uuid, text), private.cuisiner_met_en_pause(uuid, timestamptz),
--   private.cuisiner_passe(uuid, int, text, timestamptz),
--   private.cuisiner_geste_rejoue(uuid, uuid, uuid, text, text);` (les étapes passées, les pauses et les gestes
--   écrits restent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_geste_rejoue(p_session uuid, p_key uuid, p_person uuid, p_kind text,
                                              p_target text)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_gesture public.cook_gesture;
begin
  select * into v_gesture from public.cook_gesture g where g.session_id = p_session and g.key = p_key;
  if not found then
    return null;
  end if;
  if v_gesture.person_id is distinct from p_person then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  if v_gesture.kind <> p_kind or v_gesture.target_id is distinct from p_target then
    return jsonb_build_object('status', 'identifiant_pris');
  end if;
  return v_gesture.result;
end $$;

create function private.cuisiner_passe(p_session uuid, p_cook int, p_step text, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_step public.cook_step_state;
  v_needed_by jsonb;
begin
  select * into v_step from public.cook_step_state st where st.session_id = p_session and st.step_id = p_step;
  if not found or v_step.state <> 'todo' or v_step.cook_index is distinct from p_cook then
    -- L'étape d'un autre cuisinier lui reste ; toute autre étape veut dire que l'écran lisait un autre plan.
    if v_step.cook_index is distinct from p_cook and v_step.cook_index is not null then
      return jsonb_build_object('status', 'etape_deja_prise');
    end if;
    return jsonb_build_object('status', 'plan_perime');
  end if;

  select jsonb_agg(jsonb_build_object('step_id', o.step_id, 'label_code', o.label_code, 'text', o.text,
                                      'recipe_ids', to_jsonb(o.recipe_ids))
                   order by o.rank)
    into v_needed_by
    from public.cook_step_state o
   where o.session_id = p_session and o.state = 'todo' and p_step = any (o.depends_on);
  if v_needed_by is not null then
    return jsonb_build_object('status', 'etape_non_passable', 'needed_by', v_needed_by);
  end if;

  update public.cook_step_state st set state = 'skipped' where st.session_id = p_session and st.step_id = p_step;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'step_id', p_step);
end $$;

create function private.cuisiner_met_en_pause(p_session uuid, p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_state text;
  v_paused_at timestamptz;
begin
  select s.state into v_state from public.cook_session s where s.id = p_session;
  if v_state = 'paused' then
    select pause.from_at into v_paused_at
      from public.cook_pause pause
     where pause.session_id = p_session and pause.to_at is null;
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'paused_at', v_paused_at);
  end if;
  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;

  update public.cook_session s
     set state = 'paused',
         last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  insert into public.cook_pause (session_id, from_at) values (p_session, p_at)
  on conflict (session_id, from_at) do update set to_at = null;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'paused_at', p_at);
end $$;

create function public.cuisiner_passe(p_session uuid, p_key uuid, p_cook uuid, p_step text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_rank int;
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null or p_step is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  v_result := private.cuisiner_geste_rejoue(p_session, p_key, v_person, 'skip', p_step);
  if v_result is not null then
    return v_result;
  end if;
  if v_state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, v_person);
  if v_rank is null then
    return jsonb_build_object('status', 'geste_d_un_autre_compte');
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  v_result := private.cuisiner_passe(p_session, v_rank, p_step, v_now);
  if v_result ->> 'status' = 'ok' then
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, result)
    values (p_session, p_key, v_person, 'skip', p_step, v_now, v_result);
  end if;
  return v_result;
end $$;

create function public.cuisiner_met_en_pause(p_session uuid, p_key uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform 1 from public.cook_session s where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  v_result := private.cuisiner_geste_rejoue(p_session, p_key, v_person, 'pause', null);
  if v_result is not null then
    return v_result;
  end if;
  v_result := private.cuisiner_met_en_pause(p_session, v_now);
  if v_result ->> 'status' = 'ok' then
    insert into public.cook_gesture (session_id, key, person_id, kind, at, result)
    values (p_session, p_key, v_person, 'pause', v_now, v_result);
  end if;
  return v_result;
end $$;

create function public.cuisiner_reprend(p_session uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_ended jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state = 'cooking' then
    return jsonb_build_object('status', 'ok', 'state', 'cooking', 'finished', null);
  end if;
  if v_state <> 'paused' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  update public.cook_pause pause
     set to_at = greatest(pause.from_at, v_now)
   where pause.session_id = p_session and pause.to_at is null;
  update public.cook_session s
     set state = 'cooking',
         inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  v_ended := private.cuisiner_finit_la_cuisson(p_session, v_now);
  return jsonb_build_object('status', 'ok', 'state', case when v_ended is null then 'cooking' else 'to_store' end,
                            'finished', v_ended);
end $$;

revoke all on function private.cuisiner_geste_rejoue(uuid, uuid, uuid, text, text),
                       private.cuisiner_passe(uuid, int, text, timestamptz),
                       private.cuisiner_met_en_pause(uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_passe(uuid, uuid, uuid, text),
                       public.cuisiner_met_en_pause(uuid, uuid),
                       public.cuisiner_reprend(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_passe(uuid, uuid, uuid, text),
                          public.cuisiner_met_en_pause(uuid, uuid),
                          public.cuisiner_reprend(uuid)
  to authenticated;
