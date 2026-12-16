-- ═══════════════════════════════════════════════════════════════════════════
-- 0895 · UN PRÉNOM UNE FOIS DANS L'ÉQUIPAGE
--        (vérification finale, verif-monde-cuisine : l'invité « Sam » ajouté alors que Sam, membre, cuisine déjà ;
--        deux lignes « Sam » dans la frise, « 14 min de gestes pour Sam, 17 pour toi, 16 pour Sam »)
--
-- `public.cuisiner_pose_l_equipage` (0340) refuse désormais, par le statut `prenom_deja_la`, un invité qui porte
-- le prénom d'un autre cuisinier de l'équipage, membre (son `display_name`) ou invité. Les prénoms se comparent
-- par `public.nom_comparable` (0124) : sans casse, sans accents, blancs réduits ; « lea » est Léa. Un membre qui
-- ne cuisine pas ne compte pas : l'invité peut porter son prénom. Deux membres du même prénom restent acceptés :
-- ce sont deux comptes, que l'écran distingue autrement. Le contrôle suit celui de l'appartenance au foyer, sous
-- le verrou du foyer : le prénom lu d'un membre ne change pas pendant la pose.
--
-- Le reste du corps est celui de 0340, inchangé.
--
-- NUMÉRO : tranche 0890-0899.
-- DROITS : inchangés (`create or replace` les garde).
-- COMPATIBLE avec l'appli en ligne : même signature ; un statut de plus, que l'API d'avant rendrait en `500` pour
--   un équipage que l'écran ne propose plus.
-- RETOUR ARRIÈRE : remettre le corps de `public.cuisiner_pose_l_equipage` de 0340.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_pose_l_equipage(p_session uuid, p_version int, p_cooks jsonb,
                                                           p_appliances jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_crew constant jsonb := private.cuisiner_equipage_lu(p_cooks, p_appliances);
  v_session public.cook_session;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_version is null or v_crew is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if private.cuisiner_equipage_de(p_session) = v_crew then
    return private.cuisiner_statut_de_session('ok', p_session);
  end if;
  if v_session.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_session.version);
  end if;
  if v_session.state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if exists (select 1 from jsonb_array_elements(v_crew -> 'cooks') c
              where c ->> 'person_id' is not null
                and not exists (select 1 from public.user_profile p
                                 where p.id = (c ->> 'person_id')::uuid and p.household_id = v_household)) then
    return jsonb_build_object('status', 'cuisinier_hors_du_foyer');
  end if;
  if exists (select 1
               from jsonb_array_elements(v_crew -> 'cooks') with ordinality guest(cook, rank)
               join jsonb_array_elements(v_crew -> 'cooks') with ordinality other(cook, rank)
                 on other.rank <> guest.rank
               left join public.user_profile p on p.id = (other.cook ->> 'person_id')::uuid
              where guest.cook ->> 'name' is not null
                and public.nom_comparable(guest.cook ->> 'name')
                    = public.nom_comparable(coalesce(other.cook ->> 'name', p.display_name))) then
    return jsonb_build_object('status', 'prenom_deja_la');
  end if;
  delete from public.cook_session_cook c where c.session_id = p_session;
  insert into public.cook_session_cook (session_id, person_id, display_name, added_by, rank)
  select p_session, (c.value ->> 'person_id')::uuid, c.value ->> 'name', auth.uid(), c.ordinality
    from jsonb_array_elements(v_crew -> 'cooks') with ordinality c;
  delete from public.cook_session_appliance a where a.session_id = p_session;
  insert into public.cook_session_appliance (session_id, appliance_code, places, available)
  select p_session, a.key, (a.value ->> 'places')::int, (a.value ->> 'available')::boolean
    from jsonb_each(v_crew -> 'appliances') a;
  update public.cook_session s
     set plan_version = null, current_plan_id = null, inputs_epoch = s.inputs_epoch + 1,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;
