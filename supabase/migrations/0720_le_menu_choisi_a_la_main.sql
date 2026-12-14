-- ═══════════════════════════════════════════════════════════════════════════
-- 0720 · LE MENU CHOISI À LA MAIN (issue #1177, spec Cuisiner § 6.3)
--
-- « Je choisis » retient toute recette visible avec des parts, sans « Plus jamais » (`cuisiner_retient_une_recette`,
-- 0335), planifiable ou non ; le menu proposé n'en lisait que les planifiables. Vu au test total de l'essai : une
-- soupe de l'ancienne appli (non planifiable) retenue à la main, « J'en propose » rendait `plus_de_menu`, et rien ne
-- validait un menu choisi à la main : la session ne quittait plus l'étape Menu.
--
-- 1. `public.cuisiner_entrees_du_menu(uuid)` : 0662, plus les recettes que la session retient sans être planifiables,
--    et `plannable` sur chaque recette : le classement les garde au menu sans jamais les proposer.
-- 2. `public.cuisiner_valide_un_menu(uuid, uuid, text)` : 0401, et une recette retenue par la session reste valable
--    sans être planifiable (le menu de « J'en propose » la garde).
-- 3. `public.cuisiner_valide_le_menu_retenu(uuid, int)` : « On passe aux courses » d'un menu choisi à la main, à la
--    cible ou sous elle. Sous la version lue, pose `menu_validated_at` sur le menu retenu tel quel, puis l'état suit
--    (`shopping`, ou `ready` si rien n'est à acheter) ; un menu déjà validé ne s'écrit pas une seconde fois.
--
-- DROITS : les trois fonctions, `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, une clé neuve qu'elle ignore, une fonction neuve qu'elle
-- n'appelle pas. Entre cette migration et le code, une recette retenue non planifiable peut sortir d'une proposition
-- (le code d'avant croit toute entrée planifiable) : la session la retient déjà, rien de neuf n'entre au menu.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_entrees_du_menu(uuid)` de 0662 et `public.cuisiner_valide_un_menu(uuid,
--   uuid, text)` de 0401 (`create or replace`, avec leurs `revoke` et `grant`) ;
--   drop function public.cuisiner_valide_le_menu_retenu(uuid, int);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_entrees_du_menu(p_session uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_last uuid;
  v_members int;
  v_cooks int;
  v_appliances jsonb;
  v_targets jsonb;
  v_allergies jsonb;
  v_vegetarian boolean;
  v_more_protein boolean;
  v_recipes jsonb;
  v_foods jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;

  select count(*) into v_members from public.user_profile p where p.household_id = v_household;
  select s.id into v_last
    from public.cook_session s
   where s.household_id = v_household and s.id <> p_session
     and s.state in ('ready', 'cooking', 'paused', 'to_store', 'stored', 'stopped')
   order by s.created_at desc, s.id desc
   limit 1;
  select count(*) into v_cooks from public.cook_session_cook c where c.session_id = v_last;
  select case when count(*) > 0
              then coalesce(jsonb_agg(a.appliance_code order by a.appliance_code) filter (where a.available),
                            '[]'::jsonb) end
    into v_appliances
    from public.cook_session_appliance a
   where a.session_id = v_last;
  select case when t.kcal is not null then jsonb_build_object('kcal', t.kcal, 'protein_g', t.protein_g) end
    into v_targets
    from private.cuisiner_cibles_du_menu(v_household) t;
  if private.allergies_connues(v_household) then
    select coalesce(jsonb_agg(distinct a.allergen), '[]'::jsonb) into v_allergies
      from private.allergies_du_foyer(v_household) a;
  end if;
  select g.vegetarian, g.more_protein into v_vegetarian, v_more_protein from private.gouts_du_foyer(v_household) g;

  with offered as (
    select r.id, r.title, r.image_url is not null as pictured, r.yield_servings, r.plannable, r.appliances,
           r.freezable,
           ceil(coalesce(r.active_time_min, r.total_time_min, 0))::int as minutes, n.protein_g, n.kcal,
           preference.kind is not distinct from 'like' as liked
      from public.recipe r
      left join public.recipe_nutrition n on n.recipe_id = r.id
      left join public.recipe_preference preference
             on preference.household_id = v_household and preference.recipe_id = r.id
     where (r.owner_household_id is null or r.owner_household_id = v_household)
       and not exists (select 1 from public.household_recipe_override o
                        where o.household_id = v_household and o.catalogue_recipe_id = r.id)
       and (r.plannable
            or r.id in (select sr.recipe_id from public.cook_session_recipe sr
                         where sr.session_id = p_session and sr.dropped_at is null))
       and r.yield_servings >= 1
       and preference.kind is distinct from 'never'
  ),
  lines as (
    select i.recipe_id, i.food_id, i.ordinal, i.grams_reference, i.raw_text,
           not private.aliment_sur(i.state, i.confidence) as doubtful
      from public.recipe_ingredient i
     where i.recipe_id in (select o.id from offered o)
  ),
  ingredients as (
    select l.recipe_id, jsonb_agg(l.food_id order by l.ordinal) as foods,
           jsonb_agg(l.doubtful order by l.ordinal) as doubtful,
           (array_agg(l.food_id order by l.grams_reference desc nulls last, l.ordinal)
              filter (where l.food_id is not null))[1] as main_food
      from lines l
     group by l.recipe_id
  ),
  pantry as (
    select s.food_id, min((s.expires_at at time zone 'Europe/Paris')::date) as expires_on
      from public.stock_item s
     where s.household_id = v_household and s.food_id is not null
     group by s.food_id
  ),
  stock as (
    select used.recipe_id,
           jsonb_agg(jsonb_build_object('food_id', p.food_id, 'expires_on', p.expires_on) order by p.food_id)
             as stock
      from (select distinct l.recipe_id, l.food_id from lines l where l.food_id is not null) used
      join pantry p on p.food_id = used.food_id
     group by used.recipe_id
  ),
  -- Cuisinée : une session rangée qui l'a gardée au menu, ou une barquette d'une session (0331).
  cooked as (
    select d.recipe_id, max(d.day) as day
      from (select sr.recipe_id, (coalesce(s.ended_at, s.created_at) at time zone 'Europe/Paris')::date as day
              from public.cook_session_recipe sr
              join public.cook_session s on s.id = sr.session_id
             where s.household_id = v_household and s.state = 'stored' and sr.dropped_at is null
            union all
            select p.recipe_id, (coalesce(p.prepared_at, p.created_at) at time zone 'Europe/Paris')::date
              from public.portion p
             where p.household_id = v_household and p.source = 'session' and p.recipe_id is not null) d
     group by d.recipe_id
  ),
  -- Cherchée pour un foyer végétarien seulement : la règle lit chaque ligne.
  flesh as (
    select o.id as recipe_id
      from offered o
     where v_vegetarian
       and (private.aliment_avec_chair(o.title, null)
            or exists (select 1 from lines l left join public.food f on f.id = l.food_id
                        where l.recipe_id = o.id
                          and (private.aliment_avec_chair(f.name, f.ciqual_subgroup)
                               or private.aliment_avec_chair(l.raw_text, null))))
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', o.id, 'title', o.title, 'pictured', o.pictured, 'servings', o.yield_servings,
           'plannable', o.plannable,
           'appliances', to_jsonb(coalesce(o.appliances, '{}'::text[])), 'freezable', o.freezable,
           'minutes', o.minutes, 'protein_g', o.protein_g, 'kcal', o.kcal, 'liked', o.liked,
           'last_cooked', c.day, 'foods', coalesce(i.foods, '[]'::jsonb),
           'doubtful', coalesce(i.doubtful, '[]'::jsonb), 'main_food', i.main_food,
           'stock', coalesce(st.stock, '[]'::jsonb), 'flesh', fl.recipe_id is not null) order by o.id),
           '[]'::jsonb),
         (select coalesce(jsonb_object_agg(f.id, jsonb_build_object(
                   'name', f.name, 'contains', to_jsonb(a.contains), 'unverifiable', to_jsonb(a.unverifiable))),
                   '{}'::jsonb)
            from public.food f
            left join public.food_allergen a on a.food_id = f.id
           where f.id in (select l.food_id from lines l))
    into v_recipes, v_foods
    from offered o
    left join ingredients i on i.recipe_id = o.id
    left join stock st on st.recipe_id = o.id
    left join cooked c on c.recipe_id = o.id
    left join flesh fl on fl.recipe_id = o.id;

  return jsonb_build_object(
    'status', 'ok',
    'epoch', v_session.inputs_epoch,
    'today', (public.maintenant() at time zone 'Europe/Paris')::date,
    'target_servings', v_session.target_servings,
    'members', greatest(v_members, 1),
    'cooks', case when v_cooks > 0 then v_cooks else greatest(v_members, 1) end,
    'appliances', v_appliances,
    'targets', v_targets,
    'allergies', v_allergies,
    'tastes', jsonb_build_object('vegetarian', v_vegetarian, 'more_protein', v_more_protein),
    'recipes', v_recipes,
    'foods', v_foods);
end $$;

create or replace function public.cuisiner_valide_un_menu(p_op uuid, p_session uuid, p_menu_hash text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_epoch bigint;
  v_menu jsonb;
  v_recipes int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or p_session is null or p_menu_hash is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state, s.inputs_epoch into v_state, v_epoch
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
  select p.menu into v_menu
    from public.cook_menu_proposal p
   where p.session_id = p_session and p.hash = p_menu_hash and p.inputs_epoch = v_epoch
     and p.expires_at > public.maintenant();
  if not found then
    return jsonb_build_object('status', 'menu_perime');
  end if;
  select count(*) into v_recipes
    from (select r.id
            from public.recipe r
           where r.id in (select (e ->> 'recipe_id')::uuid from jsonb_array_elements(v_menu) e)
             and (r.owner_household_id is null or r.owner_household_id = v_household)
             and not exists (select 1 from public.household_recipe_override o
                              where o.household_id = v_household and o.catalogue_recipe_id = r.id)
             and (r.plannable
                  or r.id in (select sr.recipe_id from public.cook_session_recipe sr
                               where sr.session_id = p_session and sr.dropped_at is null))
             and r.yield_servings >= 1
             and not exists (select 1 from public.recipe_preference p
                              where p.household_id = v_household and p.recipe_id = r.id and p.kind = 'never')
           order by r.id
             for key share of r) proposable;
  if v_recipes <> jsonb_array_length(v_menu) then
    return jsonb_build_object('status', 'menu_perime');
  end if;
  update public.cook_session_recipe r
     set dropped_at = public.maintenant()
   where r.session_id = p_session and r.dropped_at is null
     and r.recipe_id not in (select (e ->> 'recipe_id')::uuid from jsonb_array_elements(v_menu) e);
  insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position, operation_id)
  select p_session, r.id, r.title, (e.item ->> 'servings')::int, e.position::int, p_op
    from jsonb_array_elements(v_menu) with ordinality as e(item, position)
    join public.recipe r on r.id = (e.item ->> 'recipe_id')::uuid
  on conflict (session_id, recipe_id) do update
     set title_copy = excluded.title_copy, servings = excluded.servings, position = excluded.position,
         operation_id = excluded.operation_id, dropped_at = null;
  update public.cook_session s set menu_validated_at = public.maintenant() where s.id = p_session;
  delete from public.cook_menu_proposal p where p.session_id = p_session;
  perform private.cuisiner_menu_change(p_session);
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;

create function public.cuisiner_valide_le_menu_retenu(p_session uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_version int;
  v_validated_at timestamptz;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_version is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state, s.version, s.menu_validated_at into v_state, v_version, v_validated_at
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
  if not exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.dropped_at is null) then
    return jsonb_build_object('status', 'menu_vide');
  end if;
  -- Déjà validé, par « Ça me va » ou à la main : l'état suit déjà le menu, rien ne s'écrit.
  if v_validated_at is null then
    update public.cook_session s
       set menu_validated_at = public.maintenant(),
           last_activity_at = private.cuisiner_derniere_activite(s.last_activity_at)
     where s.id = p_session;
    perform private.cuisiner_recalcule_l_etat(p_session);
  end if;
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;

revoke all on function public.cuisiner_entrees_du_menu(uuid), public.cuisiner_valide_un_menu(uuid, uuid, text),
  public.cuisiner_valide_le_menu_retenu(uuid, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_entrees_du_menu(uuid), public.cuisiner_valide_un_menu(uuid, uuid, text),
  public.cuisiner_valide_le_menu_retenu(uuid, int)
  to authenticated;
