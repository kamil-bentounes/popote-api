-- ═══════════════════════════════════════════════════════════════════════════
-- 0335 · LE MENU D'UNE SESSION (plan Cuisiner, voie session, S5a ; spec § 4.2, § 4.3, K2, K17)
--
-- Trois fonctions `security definer`, appelées par la personne (`authenticated`) ; chacune rend un statut, jamais une
-- exception pour un refus. Une session ou une recette d'un autre foyer répond comme une inconnue.
--  - `cuisiner_retient_une_recette(p_op, p_session, p_recipe, p_servings)`, la fonction d'un bloc « recette » de
--    Popote (K17) : avant la cuisine, 8 recettes au plus (`trop_de_recettes`), 1 à 20 parts ; une recette non
--    planifiable est acceptée (le plan demandera ses durées). Une recette sans nombre de parts rend
--    `recette_sans_parts` ; une recette « Plus jamais » du foyer, `recette_ecartee`. Déjà au menu :
--    `recette_deja_retenue` et ses parts. Retirée, elle revient à la fin du menu (la même ligne, `dropped_at` nul).
--    `p_op` est l'identifiant du geste, rangé sur la ligne : rejoué, il rend `replay` sans rien écrire, même si la
--    recette a été retirée depuis.
--  - `cuisiner_regle_les_parts(p_session, p_version, p_recipe, p_servings)` et
--    `cuisiner_retire_une_recette(p_session, p_version, p_recipe)` : avant la cuisine, à la version lue de la session
--    (`version_perimee` sinon) ; une recette absente ou déjà retirée est `recette_introuvable`.
-- Chaque changement du menu oublie le plan, avance l'époque des entrées (amendements A12 et T3), note l'activité et
-- recalcule l'état (`private.cuisiner_recalcule_l_etat`, T17) : une session prête dont le menu change redevient
-- `shopping` s'il manque un article ; un menu validé dont rien n'est à acheter est `ready` tout de suite (critère 27).
-- `private.cuisiner_besoins_couverts` dit s'il manque un article : un corps provisoire, que les courses remplacent,
-- tient une session sans recette pour couverte et toute autre pour non couverte.
--
-- VERROUS (amendement A4) : la ligne de la session d'abord (deux ajouts simultanés ne dépassent pas huit), puis la
-- recette en `for key share` : sa suppression (`cuisiner_supprime_une_recette`, 0333) attend, puis voit la recette
-- retenue. Le recalcul s'appelle sous le verrou de la session.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, une colonne nullable sur une table que rien n'écrit encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_retient_une_recette(uuid, uuid, uuid, integer),
-- public.cuisiner_regle_les_parts(uuid, integer, uuid, integer), public.cuisiner_retire_une_recette(uuid, integer,
-- uuid), private.cuisiner_menu_change(uuid), private.cuisiner_recalcule_l_etat(uuid),
-- private.cuisiner_besoins_couverts(uuid);` `alter table public.cook_session_recipe drop column operation_id;`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_session_recipe add column operation_id uuid;

create function private.cuisiner_besoins_couverts(p_session uuid) returns boolean
language sql stable set search_path = '' as $$
  select not exists (
    select 1 from public.cook_session_recipe r where r.session_id = p_session and r.dropped_at is null)
$$;

create function private.cuisiner_recalcule_l_etat(p_session uuid) returns void
language plpgsql set search_path = '' as $$
declare
  v_state text;
  v_validated_at timestamptz;
  v_expected text;
begin
  select s.state, s.menu_validated_at into v_state, v_validated_at from public.cook_session s where s.id = p_session;
  if v_state in ('shopping', 'ready') or (v_state = 'menu' and v_validated_at is not null) then
    v_expected := case when private.cuisiner_besoins_couverts(p_session) then 'ready' else 'shopping' end;
    if v_expected <> v_state then
      update public.cook_session s set state = v_expected where s.id = p_session;
    end if;
  end if;
end $$;

create function private.cuisiner_menu_change(p_session uuid) returns void
language plpgsql set search_path = '' as $$
begin
  update public.cook_session s
     set plan_version = null, current_plan_id = null, inputs_epoch = s.inputs_epoch + 1,
         last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
   where s.id = p_session;
  perform private.cuisiner_recalcule_l_etat(p_session);
end $$;

create function public.cuisiner_retient_une_recette(p_op uuid, p_session uuid, p_recipe uuid, p_servings int)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_servings int;
  v_title text;
  v_yield int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or p_session is null or p_recipe is null or p_servings is null
     or p_servings not between 1 and 20 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state
    from public.cook_session s
   where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.operation_id = p_op) then
    return private.cuisiner_statut_de_session('replay', p_session);
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  select r.servings into v_servings
    from public.cook_session_recipe r
   where r.session_id = p_session and r.recipe_id = p_recipe and r.dropped_at is null;
  if found then
    return private.cuisiner_statut_de_session('recette_deja_retenue', p_session)
           || jsonb_build_object('servings', v_servings);
  end if;
  select r.title, r.yield_servings into v_title, v_yield
    from public.recipe r
   where r.id = p_recipe and (r.owner_household_id is null or r.owner_household_id = v_household)
     for key share;
  if not found then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;
  if v_yield is null then
    return jsonb_build_object('status', 'recette_sans_parts');
  end if;
  if exists (select 1 from public.recipe_preference p
              where p.household_id = v_household and p.recipe_id = p_recipe and p.kind = 'never') then
    return jsonb_build_object('status', 'recette_ecartee');
  end if;
  if (select count(*) from public.cook_session_recipe r
       where r.session_id = p_session and r.dropped_at is null) >= 8 then
    return jsonb_build_object('status', 'trop_de_recettes', 'max', 8);
  end if;
  insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position, operation_id)
  select p_session, p_recipe, v_title, p_servings, coalesce(max(r.position), 0) + 1, p_op
    from public.cook_session_recipe r
   where r.session_id = p_session
  on conflict (session_id, recipe_id) do update
     set title_copy = excluded.title_copy, servings = excluded.servings, position = excluded.position,
         operation_id = excluded.operation_id, dropped_at = null;
  perform private.cuisiner_menu_change(p_session);
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;

create function public.cuisiner_regle_les_parts(p_session uuid, p_version int, p_recipe uuid, p_servings int)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_version is null or p_recipe is null or p_servings is null
     or p_servings not between 1 and 20 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state, s.version into v_state, v_version
    from public.cook_session s
   where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_version);
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  update public.cook_session_recipe r
     set servings = p_servings
   where r.session_id = p_session and r.recipe_id = p_recipe and r.dropped_at is null;
  if not found then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;
  perform private.cuisiner_menu_change(p_session);
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;

create function public.cuisiner_retire_une_recette(p_session uuid, p_version int, p_recipe uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_version is null or p_recipe is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state, s.version into v_state, v_version
    from public.cook_session s
   where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_version);
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  update public.cook_session_recipe r
     set dropped_at = public.maintenant()
   where r.session_id = p_session and r.recipe_id = p_recipe and r.dropped_at is null;
  if not found then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;
  perform private.cuisiner_menu_change(p_session);
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;

revoke all on function private.cuisiner_besoins_couverts(uuid), private.cuisiner_recalcule_l_etat(uuid),
  private.cuisiner_menu_change(uuid), public.cuisiner_retient_une_recette(uuid, uuid, uuid, integer),
  public.cuisiner_regle_les_parts(uuid, integer, uuid, integer), public.cuisiner_retire_une_recette(uuid, integer, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_retient_une_recette(uuid, uuid, uuid, integer),
  public.cuisiner_regle_les_parts(uuid, integer, uuid, integer), public.cuisiner_retire_une_recette(uuid, integer, uuid)
  to authenticated;
