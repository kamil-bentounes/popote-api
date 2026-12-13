-- ═══════════════════════════════════════════════════════════════════════════
-- 0396 · LES DÉPARTS, LES ARRIVÉES ET LES PANNES EN CUISINE (plan Cuisiner, voie session, S11a ; spec § 11.4)
--
--  - `public.cuisiner_change_de_presence(p_session, p_cook, p_present)` : « Je m'en vais » (`false`), ou l'arrivée
--    d'un cuisinier de la session (`true`), décoché au départ ou parti plus tôt. Le dernier cuisinier qui part met
--    la session en pause, comme « Pause » : personne ne reste pour cuisiner.
--  - `public.cuisiner_signale_une_panne(p_session, p_appliance)` : « Le four est pris », un appareil de la session
--    n'est plus disponible.
-- Aucun des deux ne touche une étape ni un minuteur : ils changent les entrées du plan (les cuisiniers présents,
-- les appareils disponibles) et avancent leur époque ; le recalcul (S13) les relit. Un geste déjà fait rend
-- `already_done` sans rien écrire : le renvoi d'une réponse perdue se rejoue sans clé.
--
-- Choix pris seuls, écrits :
--  - Tout membre du foyer déclare le départ ou l'arrivée de tout cuisinier, comme il met la cuisine en pause :
--    l'invité sans compte ne peut pas le dire lui-même.
--  - L'arrivée ne reprend pas une pause : « Reprendre » reste un geste à part.
--  - Un cuisinier avec compte qui a quitté le foyer, ou dont le compte est supprimé, ne revient pas
--    (`cuisinier_hors_du_foyer`) ; son départ reste permis.
--  - Pas de retour d'un appareil : le plan ne le demande pas.
--  - Les étapes du cuisinier parti gardent leur rang jusqu'au recalcul (S13) ; « Aidez-moi » ne propose déjà que les
--    cuisiniers présents.
--
-- VERROUS : le foyer (`public.verrou_du_foyer`, que la garde de `cook_session_cook` prend aussi : l'appartenance se
-- lit sous ce verrou, un retrait concurrent attend), puis la ligne de la session, puis celle du cuisinier ou de
-- l'appareil. Deux derniers départs simultanés se suivent sur la session : le second voit la cuisine vide.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_signale_une_panne(uuid, text),
--   public.cuisiner_change_de_presence(uuid, uuid, boolean);` (les départs, les pauses et les pannes écrits
--   restent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_change_de_presence(p_session uuid, p_cook uuid, p_present boolean)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_cook public.cook_session_cook;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_cook is null or p_present is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select s.state into v_state from public.cook_session s
   where s.id = p_session and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  select * into v_cook from public.cook_session_cook c where c.id = p_cook and c.session_id = p_session for update;
  if not found then
    return jsonb_build_object('status', 'cuisinier_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  if (v_cook.present and v_cook.departed_at is null) = p_present then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'cook_id', p_cook, 'present', p_present,
                              'state', v_state);
  end if;
  -- Revient un invité (un prénom, sans compte) ou un membre du foyer ; un compte supprimé ne laisse ni l'un ni
  -- l'autre.
  if p_present and not (v_cook.person_id is null and v_cook.display_name is not null
                        or exists (select 1 from public.user_profile p
                                    where p.id = v_cook.person_id and p.household_id = v_household)) then
    return jsonb_build_object('status', 'cuisinier_hors_du_foyer');
  end if;

  update public.cook_session_cook c
     set present = p_present, departed_at = case when p_present then null else v_now end
   where c.id = p_cook;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  if v_state = 'cooking' and not exists (select 1 from public.cook_session_cook c
                                          where c.session_id = p_session and c.present and c.departed_at is null) then
    perform private.cuisiner_met_en_pause(p_session, v_now);
    v_state := 'paused';
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'cook_id', p_cook, 'present', p_present,
                            'state', v_state);
end $$;

create function public.cuisiner_signale_une_panne(p_session uuid, p_appliance text)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_state text;
  v_available boolean;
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
  select a.available into v_available from public.cook_session_appliance a
   where a.session_id = p_session and a.appliance_code = p_appliance for update;
  if not found then
    return jsonb_build_object('status', 'appareil_introuvable');
  end if;
  if v_state not in ('cooking', 'paused') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  if not v_available then
    return jsonb_build_object('status', 'ok', 'outcome', 'already_done', 'appliance', p_appliance);
  end if;

  update public.cook_session_appliance a
     set available = false
   where a.session_id = p_session and a.appliance_code = p_appliance;
  update public.cook_session s
     set inputs_epoch = s.inputs_epoch + 1,
         last_gesture_at = v_now,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return jsonb_build_object('status', 'ok', 'outcome', 'applied', 'appliance', p_appliance);
end $$;

revoke all on function public.cuisiner_change_de_presence(uuid, uuid, boolean),
                       public.cuisiner_signale_une_panne(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_change_de_presence(uuid, uuid, boolean),
                          public.cuisiner_signale_une_panne(uuid, text)
  to authenticated;
