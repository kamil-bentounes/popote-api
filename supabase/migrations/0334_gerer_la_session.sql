-- ═══════════════════════════════════════════════════════════════════════════
-- 0334 · CRÉER, RÉGLER ET ANNULER UNE SESSION (plan Cuisiner, voie session, S5a ; spec § 4.2, § 5, K2)
--
-- Trois fonctions `security definer`, appelées par la personne (`authenticated`) ; chacune rend un statut, jamais une
-- exception pour un refus. Une session d'un autre foyer est `session_introuvable`, comme une session inconnue.
--  - `cuisiner_cree_une_session(p_id, p_target, p_day, p_reuse)` : une création est toujours possible, quelles que
--    soient les autres sessions (critères 1 et 33). Seul un menu en cours fait demander « Je le reprends, ou j'en
--    ouvre un autre ? » : `session_au_menu_existe` et le plus récent, sauf `p_reuse = false`. L'identifiant vient du
--    client : déjà pris par le foyer, c'est un rejeu (`replay`, même après minuit : le jour n'est vérifié qu'ensuite) ;
--    par un autre foyer, `identifiant_pris`. Un jour passé est refusé.
--  - `cuisiner_regle_la_session(p_id, p_version, p_target, p_day)` : la cible (1 à 40) et le jour, avant la cuisine,
--    à la version lue (`version_perimee` sinon). Un jour passé déjà posé se garde ; on n'en pose pas un nouveau. Le
--    plan est oublié et l'époque des entrées avance (amendements A12 et T3).
--  - `cuisiner_annule_la_session(p_id)` : avant la cuisine ; les besoins de la session quittent la liste
--    (`private.cuisiner_libere_les_besoins`, un corps vide que les courses remplacent) ; une session déjà annulée
--    rend `replay`.
-- Chaque écriture avance `version` (le déclencheur de 0330) et note l'activité au plus une fois toutes les cinq
-- minutes (`private.cuisiner_derniere_activite`).
--
-- VERROUS (amendement A4) : la création prend le verrou du foyer, puis lit ses menus : deux téléphones qui créent en
-- même temps n'ouvrent qu'un menu, le second le voit. Régler et annuler prennent la ligne de la session, puis
-- seulement les lignes de la liste (dans `cuisiner_libere_les_besoins`).
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_cree_une_session(uuid, integer, date, boolean),
-- public.cuisiner_regle_la_session(uuid, integer, integer, date), public.cuisiner_annule_la_session(uuid),
-- private.cuisiner_libere_les_besoins(uuid), private.cuisiner_derniere_activite(timestamptz),
-- private.cuisiner_statut_de_session(text, uuid);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_statut_de_session(p_status text, p_session uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('status', p_status, 'id', s.id, 'version', s.version, 'state', s.state)
    from public.cook_session s
   where s.id = p_session
$$;

create function private.cuisiner_derniere_activite(p_last timestamptz) returns timestamptz
language sql volatile set search_path = '' as $$
  select case when p_last <= public.maintenant() - interval '5 minutes' then public.maintenant() else p_last end
$$;

create function private.cuisiner_libere_les_besoins(p_session uuid) returns void
language plpgsql set search_path = '' as $$
begin
  -- Les courses écrivent ce corps : tant qu'elles n'existent pas, une session n'a aucun besoin sur la liste.
  null;
end $$;

create function public.cuisiner_cree_une_session(p_id uuid, p_target int, p_day date, p_reuse boolean)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_owner uuid;
  v_menu uuid;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_target is null or p_target not between 1 and 40 or p_reuse is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select s.household_id into v_owner from public.cook_session s where s.id = p_id;
  if found then
    if v_owner = v_household then
      return private.cuisiner_statut_de_session('replay', p_id);
    end if;
    return jsonb_build_object('status', 'identifiant_pris');
  end if;
  if p_day < public.aujourdhui() then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  if p_reuse then
    select s.id into v_menu
      from public.cook_session s
     where s.household_id = v_household and s.state = 'menu'
     order by s.created_at desc, s.id desc
     limit 1;
    if found then
      return jsonb_build_object('status', 'session_au_menu_existe', 'id', v_menu);
    end if;
  end if;
  insert into public.cook_session (id, household_id, created_by, target_servings, day, created_on, last_activity_at)
  values (p_id, v_household, v_person, p_target, p_day, public.aujourdhui(), public.maintenant());
  return private.cuisiner_statut_de_session('ok', p_id);
end $$;

create function public.cuisiner_regle_la_session(p_id uuid, p_version int, p_target int, p_day date) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_version is null or p_target is null or p_target not between 1 and 40 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select * into v_session from public.cook_session s where s.id = p_id and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_session.version);
  end if;
  if v_session.state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if p_day is distinct from v_session.day and p_day < public.aujourdhui() then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  update public.cook_session s
     set target_servings = p_target, day = p_day, plan_version = null, current_plan_id = null,
         inputs_epoch = s.inputs_epoch + 1, last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_id;
  return private.cuisiner_statut_de_session('ok', p_id);
end $$;

create function public.cuisiner_annule_la_session(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s where s.id = p_id and s.household_id = v_household for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state = 'cancelled' then
    return private.cuisiner_statut_de_session('replay', p_id);
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  perform private.cuisiner_libere_les_besoins(p_id);
  update public.cook_session s
     set state = 'cancelled', ended_at = public.maintenant(),
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_id;
  return private.cuisiner_statut_de_session('ok', p_id);
end $$;

revoke all on function private.cuisiner_statut_de_session(text, uuid), private.cuisiner_derniere_activite(timestamptz),
  private.cuisiner_libere_les_besoins(uuid), public.cuisiner_cree_une_session(uuid, integer, date, boolean),
  public.cuisiner_regle_la_session(uuid, integer, integer, date), public.cuisiner_annule_la_session(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_cree_une_session(uuid, integer, date, boolean),
  public.cuisiner_regle_la_session(uuid, integer, integer, date), public.cuisiner_annule_la_session(uuid)
  to authenticated;
