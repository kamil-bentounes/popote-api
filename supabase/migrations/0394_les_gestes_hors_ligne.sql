-- ═══════════════════════════════════════════════════════════════════════════
-- 0394 · LES GESTES HORS LIGNE (plan Cuisiner, voie session, S10b ; spec § 19, D2 ; critères 18, 43, 45)
--
--  - `public.cuisiner_geste_hors_ligne(p_person, p_session, p_key, p_kind, p_target, p_cook, p_at)` : un geste
--    de la file hors ligne (« Fait », « Passer », « Sorti », « + 5 min », « Pause »), appliqué à l'heure `p_at`
--    que l'API a recalculée du jeton de synchro. La personne vient de la session de l'API ; la fonction
--    revérifie les bornes de l'heure, puis passe par les mêmes fonctions privées que le geste en ligne.
--
-- Exécutable par `popote_api` seul (`base.connexion()`) : aucun rôle de personne ne peut donner une heure, un
-- client Supabase ouvert pas plus qu'un autre. Elle est dans `public`, comme les autres fonctions réservées à
-- `popote_api`, qui n'a pas l'usage du schéma `private`. Les gestes en ligne gardent leurs fonctions, à
-- `maintenant()`.
--
-- Les bornes de `p_at`, à l'heure de la base : pas plus de 2 s dans le futur, pas plus vieille que 12 h, pas
-- avant le départ de la cuisine. En plus : « Fait » et « Passer » pas avant la fin de la dernière étape faite par
-- le cuisinier (« Fait », pas avant l'heure où la carte a été donnée) ; « Sorti » et « + 5 min » pas avant le
-- départ de leur minuteur, sans la borne des étapes du cuisinier (le « Sorti » d'un autre téléphone a pu faire,
-- plus tard, l'étape du minuteur et sa sortie : le geste rend alors `already_done`) ; une « Pause » pas avant la
-- fin de la dernière pause fermée (deux pauses ne se chevauchent pas). Sinon `geste_hors_bornes`, sans rien
-- écrire. Une clé déjà vue rend son résultat gardé avant ces bornes : la base ne refuse pas la file qui renvoie
-- un geste déjà reçu (l'API, elle, refuse toujours un jeton de plus de 12 h).
--
-- Choix pris seul, écrit : `last_gesture_at` ne recule pas, un geste parti en retard ne le ramène pas en arrière.
-- `p_cook` (le cuisinier sans compte que la personne aide) ne vaut que pour « Fait » et « Passer », comme en
-- ligne.
--
-- VERROUS (A4) : la ligne de la session, puis toutes ses étapes par `step_id`, comme les gestes en ligne.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_geste_hors_ligne(uuid, uuid, uuid, text, text, uuid,
--   timestamptz);` (les gestes écrits restent, `offline = true`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_geste_hors_ligne(p_person uuid, p_session uuid, p_key uuid, p_kind text,
                                                  p_target text, p_cook uuid, p_at timestamptz)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_now constant timestamptz := public.maintenant();
  v_household uuid;
  v_session public.cook_session;
  v_rank int;
  v_floor timestamptz;
  v_result jsonb;
begin
  if p_person is null or p_session is null or p_key is null or p_at is null
     or p_kind is null or p_kind not in ('done', 'skip', 'out', 'plus5', 'pause')
     or (p_kind = 'pause') <> (p_target is null)
     or (p_cook is not null and p_kind not in ('done', 'skip'))
     or (p_kind in ('out', 'plus5')
         and p_target !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select p.household_id into v_household from public.user_profile p where p.id = p_person;
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_session from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  v_result := private.cuisiner_geste_rejoue(p_session, p_key, p_person, p_kind, p_target);
  if v_result is not null then
    return v_result;
  end if;
  if p_kind in ('done', 'skip') and v_session.state <> 'cooking' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if p_kind in ('done', 'skip') then
    v_rank := private.cuisiner_rang_du_cuisinier(p_session, p_cook, p_person);
    if v_rank is null then
      return jsonb_build_object('status', 'geste_d_un_autre_compte');
    end if;
  end if;
  perform 1 from public.cook_step_state st where st.session_id = p_session order by st.step_id for update;

  -- `greatest` ignore les nuls : une borne inconnue (pas de départ, pas d'étape faite) ne borne rien.
  v_floor := v_session.started_at;
  if p_kind in ('done', 'skip') then
    v_floor := greatest(v_floor,
                        (select max(st.done_at) from public.cook_step_state st
                          where st.session_id = p_session and st.cook_index = v_rank and st.state = 'done'));
  end if;
  if p_kind = 'done' then
    v_floor := greatest(v_floor, (select c.given_at from private.cuisiner_cartes_en_cours(p_session, p_at) c
                                   where c.cook_index = v_rank and c.step_id = p_target));
  elsif p_kind in ('out', 'plus5') then
    v_floor := greatest(v_floor, (select t.started_at from public.cook_timer t
                                   where t.id = p_target::uuid and t.session_id = p_session));
  elsif p_kind = 'pause' then
    v_floor := greatest(v_floor, (select max(pause.to_at) from public.cook_pause pause
                                   where pause.session_id = p_session));
  end if;
  if p_at > v_now + interval '2 seconds' or p_at < v_now - interval '12 hours' or p_at < v_floor then
    return jsonb_build_object('status', 'geste_hors_bornes');
  end if;

  v_result := case p_kind
    when 'done' then private.cuisiner_fait(p_session, v_rank, p_target, p_person, p_at)
    when 'skip' then private.cuisiner_passe(p_session, v_rank, p_target, p_at)
    when 'pause' then private.cuisiner_met_en_pause(p_session, p_at)
    else private.cuisiner_geste_de_minuteur(p_session, p_kind, p_target::uuid, p_person, p_at)
  end;
  if v_result ->> 'status' = 'ok' then
    insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, offline, result)
    values (p_session, p_key, p_person, p_kind, p_target, p_at, true, v_result);
    update public.cook_session s
       set last_gesture_at = greatest(v_session.last_gesture_at, p_at)
     where s.id = p_session;
  end if;
  return v_result;
end $$;

revoke all on function public.cuisiner_geste_hors_ligne(uuid, uuid, uuid, text, text, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_geste_hors_ligne(uuid, uuid, uuid, text, text, uuid, timestamptz)
  to popote_api;
