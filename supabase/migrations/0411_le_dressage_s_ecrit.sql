-- ═══════════════════════════════════════════════════════════════════════════
-- 0411 · LE DRESSAGE S'ÉCRIT (plan Cuisiner, voie C, C6 ; spec § 12.1, § 12.3 ; T6)
--
-- Les deux écritures du dressage posé en 0410, pour les routes `PUT …/dressing` et `POST …/dressing/weighings`.
--  - `public.cuisiner_dresse` : le nombre de barquettes et leur partage, sous `If-Match` (`p_version`).
--  - `public.cuisiner_pese` : le poids pesé. La confirmation d'un poids loin de l'estimation est faite par l'API,
--    qui seule calcule l'estimation.
--  - La version du dressage est `cook_session.dressing_version` : chaque écriture l'incrémente dans sa fonction,
--    après le verrou de la session (T6) ; une écriture qui ne change rien ne l'incrémente pas.
--
-- VERROUS : le foyer (le partage nomme des membres), puis la ligne de la session, puis ses lignes de dressage. La
-- pesée ne nomme personne : la session seule.
--
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_pese(uuid, uuid, integer),
--   public.cuisiner_dresse(uuid, integer, jsonb);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

/* `p_recipes` : `[{recipe_id, containers, split}]`, chaque recette une fois. Tout se valide avant la première
   écriture : un refus ne laisse rien. Chaque garde est un `if` à part, comme en 0340 : un test combiné pourrait
   lire une clé d'un élément qui n'est pas un objet. */
create function public.cuisiner_dresse(p_session uuid, p_version int, p_recipes jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_item jsonb;
  v_count jsonb;
  v_seen uuid[] := '{}';
  v_recipe uuid;
  v_containers int;
  v_changed boolean := false;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_version is null or jsonb_typeof(p_recipes) is distinct from 'array'
     or jsonb_array_length(p_recipes) not between 1 and 20 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_household);
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.dressing_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_session.dressing_version);
  end if;
  if v_session.state <> 'to_store' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;

  for v_item in select e from jsonb_array_elements(p_recipes) e loop
    if jsonb_typeof(v_item) <> 'object'
       or array(select k from jsonb_object_keys(v_item) k order by k) <> '{containers,recipe_id,split}' then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
    if jsonb_typeof(v_item -> 'recipe_id') <> 'string'
       or v_item ->> 'recipe_id' !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
       or jsonb_typeof(v_item -> 'containers') <> 'number' or v_item ->> 'containers' !~ '^[0-9]{1,2}$' then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
    v_recipe := (v_item ->> 'recipe_id')::uuid;
    v_containers := (v_item ->> 'containers')::int;
    if v_recipe = any (v_seen) or v_containers not between 1 and 40 then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
    v_seen := v_seen || v_recipe;
    if jsonb_typeof(v_item -> 'split') = 'object' then
      for v_count in select value from jsonb_each(v_item -> 'split') loop
        if jsonb_typeof(v_count) <> 'number' or v_count #>> '{}' !~ '^[0-9]{1,2}$' then
          return jsonb_build_object('status', 'parametre_invalide');
        end if;
      end loop;
      if exists (select 1 from jsonb_object_keys(v_item -> 'split') k
                  where k !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') then
        return jsonb_build_object('status', 'parametre_invalide');
      end if;
      if (select sum((value #>> '{}')::int) from jsonb_each(v_item -> 'split')) is distinct from v_containers then
        return jsonb_build_object('status', 'parametre_invalide');
      end if;
      if exists (select 1 from jsonb_object_keys(v_item -> 'split') k
                  where not exists (select 1 from public.user_profile p
                                     where p.id = k::uuid and p.household_id = v_household)) then
        return jsonb_build_object('status', 'partage_hors_du_foyer');
      end if;
    elsif jsonb_typeof(v_item -> 'split') <> 'null' then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
    if not exists (select 1 from public.cook_dressing_recipe d
                    where d.session_id = p_session and d.recipe_id = v_recipe and d.cooked) then
      return jsonb_build_object('status', 'recette_non_dressee');
    end if;
  end loop;

  for v_item in select e from jsonb_array_elements(p_recipes) e loop
    update public.cook_dressing_recipe d
       set containers = (v_item ->> 'containers')::int, split = nullif(v_item -> 'split', 'null'::jsonb)
     where d.session_id = p_session and d.recipe_id = (v_item ->> 'recipe_id')::uuid
       and (d.containers, d.split) is distinct from
           ((v_item ->> 'containers')::int, nullif(v_item -> 'split', 'null'::jsonb));
    v_changed := v_changed or found;
  end loop;
  if v_changed then
    update public.cook_session s set dressing_version = s.dressing_version + 1 where s.id = p_session
    returning s.dressing_version into v_session.dressing_version;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_session.dressing_version);
end $$;

create function public.cuisiner_pese(p_session uuid, p_recipe uuid, p_grams int)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_recipe is null or p_grams is null or p_grams not between 1 and 50000 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.state <> 'to_store' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if not exists (select 1 from public.cook_dressing_recipe d
                  where d.session_id = p_session and d.recipe_id = p_recipe and d.cooked) then
    return jsonb_build_object('status', 'recette_non_dressee');
  end if;
  update public.cook_dressing_recipe d set weighed_g = p_grams
   where d.session_id = p_session and d.recipe_id = p_recipe and d.weighed_g is distinct from p_grams;
  if found then
    update public.cook_session s set dressing_version = s.dressing_version + 1 where s.id = p_session
    returning s.dressing_version into v_session.dressing_version;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_session.dressing_version);
end $$;

revoke all on function public.cuisiner_dresse(uuid, integer, jsonb), public.cuisiner_pese(uuid, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_dresse(uuid, integer, jsonb), public.cuisiner_pese(uuid, uuid, integer)
  to authenticated;
