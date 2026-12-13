-- ═══════════════════════════════════════════════════════════════════════════
-- 0392 · « SORTI », « + 5 MIN » ET LE MINUTEUR À LA DEMANDE (plan Cuisiner, voie session, S9b ; spec § 11.3)
--
--  - `private.cuisiner_geste_de_minuteur(p_session, p_kind, p_timer, p_by, p_at)` : le geste sur un minuteur, à
--    l'instant `p_at`, sous les verrous de l'appelant. « Sorti » (`out`) finit le minuteur et, pour un minuteur
--    d'étape, l'étape et son geste de sortie (l'étape `exit_take_out` ou `exit_turn_off` que le plan ajoute après
--    une cuisson), puis démarre les minuteurs que cela libère et finit la cuisine si c'était la dernière étape.
--    « + 5 min » (`plus5`) repousse la fin à 5 minutes après la plus tardive de sa fin et de `p_at`, d'une
--    génération de plus. Un minuteur déjà arrêté, ou un repos que son minuteur a fini, rend `already_done` : un
--    autre téléphone l'a devancé, le geste est sans effet. Le geste hors ligne (S10) passera par elle.
--  - `public.cuisiner_geste_de_minuteur(p_session, p_key, p_kind, p_timer)` : le geste en ligne, à l'heure de la
--    base, rejouable avec sa clé comme « Fait ».
--  - `public.cuisiner_lance_un_minuteur(p_session, p_timer, p_minutes, p_label_code)` : un minuteur sans étape,
--    de 1 à 600 minutes ; `p_timer` est choisi par l'écran, et le même identifiant renvoyé rend le même minuteur.
--
-- Choix pris seuls, écrits :
--  - Tout membre du foyer peut dire « Sorti » ou « + 5 min », comme il lit la cuisine : qui entend sonner sort le
--    plat. Le geste garde qui l'a fait.
--  - Un minuteur d'étape ne se touche que pendant la cuisson ou la pause (les minuteurs sonnent pendant la
--    pause) ; un minuteur à la demande, sans lien avec le plan, s'arrête même après la fin de la cuisine.
--  - Un repos (ou un préchauffage), fini à son minuteur, que l'on arrête plus tard, finit à la fin de son
--    minuteur : ce qui en dépend a pu commencer, et sa carte a été donnée à cette heure.
--  - Une session a au plus 10 minuteurs à la demande en cours : la cuisine, relue toutes les 3 s, les rend tous.
-- Les pushs (annulés par « Sorti », remis en file par « + 5 min ») viennent avec leurs types (S9c) ; la
-- rallonge apprise (`cook_extension`) avec S12b ; le recalcul après « + 5 min » avec S13.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, puis le minuteur, comme « Fait » et
-- la passe de `pg_cron` qui finit les cuissons.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; « Fait » garde sa réponse.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_lance_un_minuteur(uuid, uuid, int, text),
--   public.cuisiner_geste_de_minuteur(uuid, uuid, text, uuid),
--   private.cuisiner_geste_de_minuteur(uuid, text, uuid, uuid, timestamptz);` (les minuteurs et les gestes écrits
--   restent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_geste_de_minuteur(p_session uuid, p_kind text, p_timer uuid, p_by uuid,
                                                   p_at timestamptz)
returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_timer public.cook_timer;
  v_state text;
  v_finished_at timestamptz;
  v_ended jsonb;
begin
  select * into v_timer from public.cook_timer t where t.id = p_timer and t.session_id = p_session for update;
  if not found then
    return jsonb_build_object('status', 'minuteur_introuvable');
  end if;
  select f.finished_at into v_finished_at
    from private.cuisiner_etapes_finies(p_session, p_at) f
   where f.step_id = v_timer.step_id;
  if v_timer.state <> 'running' or (p_kind = 'plus5' and v_finished_at is not null) then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'timer_id', p_timer);
  end if;
  select s.state into v_state from public.cook_session s where s.id = p_session;
  if v_timer.kind = 'step' and v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;

  if p_kind = 'plus5' then
    update public.cook_timer t
       set generation = t.generation + 1, ends_at = greatest(t.ends_at, p_at) + interval '5 minutes'
     where t.id = p_timer
    returning t.ends_at into v_timer.ends_at;
  else
    v_finished_at := coalesce(v_finished_at, p_at);
    update public.cook_timer t set state = 'done', done_at = v_finished_at where t.id = p_timer;
    if v_timer.kind = 'step' then
      update public.cook_step_state st
         set state = 'done', done_at = v_finished_at, done_by = p_by
       where st.session_id = p_session and st.step_id = v_timer.step_id and st.state = 'todo';
      -- Le geste de sortie n'est fait avec elle que si rien d'autre ne le retient.
      update public.cook_step_state x
         set state = 'done', done_at = v_finished_at, done_by = p_by
       where x.session_id = p_session
         and x.state = 'todo'
         and x.label_code in ('exit_take_out', 'exit_turn_off')
         and v_timer.step_id = any (x.depends_on)
         and not exists (
           select 1 from unnest(x.depends_on) d (step_id)
            where d.step_id not in (select f.step_id from private.cuisiner_etapes_finies(p_session, p_at) f));
      perform private.cuisiner_demarre_les_minuteurs(p_session, p_at, p_by);
    end if;
  end if;

  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + case when v_timer.kind = 'step' then 1 else 0 end,
         last_gesture_at = p_at,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  if p_kind = 'plus5' then
    return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'timer_id', p_timer, 'ends_at', v_timer.ends_at);
  end if;
  if v_timer.kind = 'step' then
    v_ended := private.cuisiner_finit_la_cuisson(p_session, p_at);
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'timer_id', p_timer, 'step_id', v_timer.step_id,
                            'done_at', v_finished_at)
         || case when v_ended is not null then jsonb_build_object('finished', v_ended) else '{}' end;
end $$;

create function public.cuisiner_geste_de_minuteur(p_session uuid, p_key uuid, p_kind text, p_timer uuid)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_gesture public.cook_gesture;
  v_result jsonb;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_key is null or p_timer is null or p_kind is null or p_kind not in ('out', 'plus5') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform 1 from public.cook_session s where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  select * into v_gesture from public.cook_gesture g where g.session_id = p_session and g.key = p_key;
  if found then
    if v_gesture.person_id is distinct from v_person then
      return jsonb_build_object('status', 'geste_d_un_autre_compte');
    end if;
    if v_gesture.kind <> p_kind or v_gesture.target_id <> p_timer::text then
      return jsonb_build_object('status', 'identifiant_pris');
    end if;
    return v_gesture.result;
  end if;

  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;
  v_result := private.cuisiner_geste_de_minuteur(p_session, p_kind, p_timer, v_person, v_now);
  if v_result ->> 'status' = 'ok' then
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, result)
    values (p_session, p_key, v_person, p_kind, p_timer::text, v_now, v_result);
  end if;
  return v_result;
end $$;

create function public.cuisiner_lance_un_minuteur(p_session uuid, p_timer uuid, p_minutes int, p_label_code text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_timer public.cook_timer;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_timer is null or p_minutes is null or p_minutes not between 1 and 600
     or p_label_code !~ '^[a-z][a-z_]{0,39}$' then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  select * into v_timer from public.cook_timer t where t.id = p_timer;
  if found then
    if v_timer.session_id <> p_session or v_timer.kind <> 'custom' or v_timer.created_by is distinct from v_person
       or v_timer.minutes <> p_minutes or v_timer.label_code is distinct from p_label_code then
      return jsonb_build_object('status', 'identifiant_pris');
    end if;
  else
    if v_state not in ('cooking', 'paused') then
      return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
    end if;
    if (select count(*) from public.cook_timer t
         where t.session_id = p_session and t.kind = 'custom' and t.state = 'running') >= 10 then
      return jsonb_build_object('status', 'trop_de_minuteurs');
    end if;
    insert into public.cook_timer (id, session_id, kind, label_code, minutes, started_at, ends_at, created_by)
    values (p_timer, p_session, 'custom', p_label_code, p_minutes, v_now, v_now + make_interval(mins => p_minutes),
            v_person)
    returning * into v_timer;
    update public.cook_session s
       set last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
     where s.id = p_session;
  end if;
  return jsonb_build_object('status', 'ok',
                            'timer', jsonb_build_object('id', v_timer.id, 'minutes', v_timer.minutes,
                                                        'label_code', v_timer.label_code,
                                                        'started_at', v_timer.started_at,
                                                        'ends_at', v_timer.ends_at));
end $$;

revoke all on function private.cuisiner_geste_de_minuteur(uuid, text, uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.cuisiner_geste_de_minuteur(uuid, uuid, text, uuid),
                       public.cuisiner_lance_un_minuteur(uuid, uuid, int, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_geste_de_minuteur(uuid, uuid, text, uuid),
                          public.cuisiner_lance_un_minuteur(uuid, uuid, int, text)
  to authenticated;
