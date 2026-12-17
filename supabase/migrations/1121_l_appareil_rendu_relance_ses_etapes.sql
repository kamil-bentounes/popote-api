-- ═══════════════════════════════════════════════════════════════════════════
-- 1121 · L'APPAREIL RENDU RELANCE LES ÉTAPES QUI L'ATTENDAIENT
--        (vérification finale, verif-banc T3-25 : plaques prises, « Raté › Refaire » d'une étape qui se fait
--        seule sur les plaques, plaques rendues ; l'étape restait à faire sans minuteur, la cuisine bloquée sur
--        « Rien pour toi pour l'instant. », même après une pause et une reprise)
--
-- `public.cuisiner_rend_un_appareil` lance les minuteurs des étapes qui se font seules et ne manquaient plus que
-- de l'appareil (`private.cuisiner_demarre_les_minuteurs`, 0740, qui saute un appareil pris) : le contrat de
-- `/problems` le promet (« celui d'une étape qui se fait seule repart s'il ne lui manque rien »). Comme les autres
-- gestes, aussi pendant une pause : une pause n'arrête pas les minuteurs. Le reste du corps est celui de 0923.
--
-- NUMÉRO : au-dessus du plus haut, 0923 étant hors de la tranche 0880-0889 (règle du superviseur,
--   copilot-pretes.log 17:10).
-- DROITS : inchangés (`create or replace` les garde).
-- COMPATIBLE avec l'appli en ligne : même signature, même réponse ; un minuteur de plus après le retour.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_rend_un_appareil` de 0923.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_rend_un_appareil(p_session uuid, p_appliance text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_appliance public.cook_session_appliance;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_appliance is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  select * into v_appliance from public.cook_session_appliance a
   where a.session_id = p_session and a.appliance_code = p_appliance for update;
  if not found or not v_appliance.available and v_appliance.out_since is null then
    return jsonb_build_object('status', 'appareil_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  if v_appliance.available then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'appliance', p_appliance);
  end if;

  update public.cook_session_appliance a
     set available = true, out_since = null
   where a.session_id = p_session and a.appliance_code = p_appliance;
  perform private.cuisiner_demarre_les_minuteurs(p_session, v_now, auth.uid());
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'appliance', p_appliance);
end $$;
