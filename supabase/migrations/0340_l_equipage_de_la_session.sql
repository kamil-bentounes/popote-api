-- ═══════════════════════════════════════════════════════════════════════════
-- 0340 · L'ÉQUIPAGE D'UNE SESSION (plan Cuisiner, voie session, S7c ; spec § 10.1, K9)
--
-- `public.cuisiner_pose_l_equipage(p_session, p_version, p_cooks, p_appliances)`, `security definer`, appelée par la
-- personne (`authenticated`) ; elle rend un statut, jamais une exception pour un refus. Qui cuisine et avec quoi,
-- posés d'un bloc, avant la cuisine (menu, courses ou prête), à la version lue :
--  - `p_cooks` : un à quatre cuisiniers, dans l'ordre de l'écran ; chacun `{"person_id": uuid}`, un membre du foyer
--    (`cuisinier_hors_du_foyer` sinon), ou `{"name": texte}`, un prénom de 1 à 40 caractères sans les blancs qui
--    l'entourent. Leur rang est leur place dans la liste : le plan désigne un cuisinier par son rang.
--  - `p_appliances` : `{"code", "places" (1 à 8), "available"}`, un code du catalogue au plus une fois. Un appareil
--    éteint garde ses places pour la prochaine fois ; un appareil absent de la liste est éteint.
-- Tout autre forme est `parametre_invalide`. L'équipage posé remplace le précédent, oublie le plan et avance
-- l'époque des entrées (amendements A12 et T3). Reposer l'équipage déjà posé rend `ok` sans rien écrire, quelle que
-- soit la version : la réponse perdue d'un premier envoi se rejoue.
--
-- VERROUS : le foyer (`public.verrou_du_foyer`, que la garde de `cook_session_cook` prend aussi), puis la ligne de
-- la session. L'appartenance au foyer se lit sous le verrou du foyer : un départ concurrent attend.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_pose_l_equipage(uuid, integer, jsonb, jsonb),
-- private.cuisiner_equipage_lu(jsonb, jsonb), private.cuisiner_equipage_de(uuid);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

/* L'équipage demandé, sous la forme de `cuisiner_equipage_de` : `{cooks: [{person_id, name}], appliances: {code:
   {places, available}}}` ; nul s'il est mal formé. Chaque garde est un `if` à part : une expression qui
   combinerait les tests pourrait évaluer `jsonb_array_length` d'un objet avant de savoir que ce n'est pas une
   liste. */
create function private.cuisiner_equipage_lu(p_cooks jsonb, p_appliances jsonb) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_item jsonb;
  v_keys text[];
  v_name text;
  v_cooks jsonb := '[]';
  v_appliances jsonb := '{}';
begin
  if jsonb_typeof(p_cooks) is distinct from 'array' or jsonb_typeof(p_appliances) is distinct from 'array' then
    return null;
  end if;
  if jsonb_array_length(p_cooks) not between 1 and 4 then
    return null;
  end if;
  for v_item in select e from jsonb_array_elements(p_cooks) e loop
    if jsonb_typeof(v_item) <> 'object' then
      return null;
    end if;
    v_keys := array(select k from jsonb_object_keys(v_item) k);
    if v_keys = '{person_id}' then
      if jsonb_typeof(v_item -> 'person_id') <> 'string'
         or v_item ->> 'person_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
        return null;
      end if;
      if v_cooks @> jsonb_build_array(jsonb_build_object('person_id', (v_item ->> 'person_id')::uuid)) then
        return null;
      end if;
      v_cooks := v_cooks || jsonb_build_object('person_id', (v_item ->> 'person_id')::uuid, 'name', null);
    elsif v_keys = '{name}' then
      if jsonb_typeof(v_item -> 'name') <> 'string' then
        return null;
      end if;
      v_name := regexp_replace(v_item ->> 'name', '^\s+|\s+$', '', 'g');
      if char_length(v_name) not between 1 and 40 then
        return null;
      end if;
      v_cooks := v_cooks || jsonb_build_object('person_id', null, 'name', v_name);
    else
      return null;
    end if;
  end loop;
  for v_item in select e from jsonb_array_elements(p_appliances) e loop
    if jsonb_typeof(v_item) <> 'object' then
      return null;
    end if;
    v_keys := array(select k from jsonb_object_keys(v_item) k order by k);
    if v_keys <> '{available,code,places}' or jsonb_typeof(v_item -> 'code') <> 'string'
       or jsonb_typeof(v_item -> 'available') <> 'boolean' or jsonb_typeof(v_item -> 'places') <> 'number' then
      return null;
    end if;
    if v_item ->> 'places' !~ '^[1-8]$' or v_appliances ? (v_item ->> 'code')
       or not exists (select 1 from public.appliance_catalog a where a.code = v_item ->> 'code') then
      return null;
    end if;
    v_appliances := v_appliances || jsonb_build_object(v_item ->> 'code', jsonb_build_object(
      'places', (v_item ->> 'places')::int, 'available', (v_item ->> 'available')::boolean));
  end loop;
  return jsonb_build_object('cooks', v_cooks, 'appliances', v_appliances);
end $$;

create function private.cuisiner_equipage_de(p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'cooks', (select coalesce(jsonb_agg(jsonb_build_object('person_id', c.person_id, 'name', c.display_name)
                                        order by c.rank), '[]')
                from public.cook_session_cook c where c.session_id = p_session),
    'appliances', (select coalesce(jsonb_object_agg(a.appliance_code,
                                                    jsonb_build_object('places', a.places, 'available', a.available)),
                                   '{}')
                     from public.cook_session_appliance a where a.session_id = p_session))
$$;

create function public.cuisiner_pose_l_equipage(p_session uuid, p_version int, p_cooks jsonb, p_appliances jsonb)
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

revoke all on function private.cuisiner_equipage_lu(jsonb, jsonb), private.cuisiner_equipage_de(uuid),
  public.cuisiner_pose_l_equipage(uuid, integer, jsonb, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_pose_l_equipage(uuid, integer, jsonb, jsonb) to authenticated;
