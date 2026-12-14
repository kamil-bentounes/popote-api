-- ═══════════════════════════════════════════════════════════════════════════
-- 0621 · LES GOÛTS DU FOYER DANS LE MENU PROPOSÉ (plan socle 0.5 IA, amendement n° 14 ; questions #1081, #1063)
--
-- Le serveur filtre les menus qu'il propose (amendement n° 14, point 5) : le menu lu en parlant (`extraire_filtres`)
-- comme celui du bouton. `public.cuisiner_entrees_du_menu(uuid)` de 0401 gagne :
--  - `tastes` : les goûts du foyer, l'union des membres présents (`private.gouts_du_foyer`, 0620) ;
--  - `flesh` sur chaque recette : pour un foyer végétarien, son titre, un aliment ou le texte d'une ligne est de la
--    viande ou du poisson (`private.aliment_avec_chair`, 0620). Pour un autre foyer, la règle ne tourne pas : `false`.
-- Le classement (`domain/menu.py`) écarte ces recettes d'une proposition et fait de l'objectif de protéines un
-- plancher pour un foyer qui en veut plus.
--
-- DROITS : `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : même signature ; des clés neuves que le code d'avant ignore.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_entrees_du_menu(uuid)` de 0401 (`create or replace`, avec ses `revoke`
--   et `grant`).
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
    select r.id, r.title, r.image_url is not null as pictured, r.yield_servings, r.appliances, r.freezable,
           ceil(coalesce(r.active_time_min, r.total_time_min, 0))::int as minutes, n.protein_g, n.kcal,
           preference.kind is not distinct from 'like' as liked
      from public.recipe r
      left join public.recipe_nutrition n on n.recipe_id = r.id
      left join public.recipe_preference preference
             on preference.household_id = v_household and preference.recipe_id = r.id
     where (r.owner_household_id is null or r.owner_household_id = v_household)
       and not exists (select 1 from public.household_recipe_override o
                        where o.household_id = v_household and o.catalogue_recipe_id = r.id)
       and r.plannable and r.yield_servings >= 1
       and preference.kind is distinct from 'never'
  ),
  lines as (
    select i.recipe_id, i.food_id, i.ordinal, i.grams_reference, i.raw_text
      from public.recipe_ingredient i
     where i.recipe_id in (select o.id from offered o)
  ),
  ingredients as (
    select l.recipe_id, jsonb_agg(l.food_id order by l.ordinal) as foods,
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
           'appliances', to_jsonb(coalesce(o.appliances, '{}'::text[])), 'freezable', o.freezable,
           'minutes', o.minutes, 'protein_g', o.protein_g, 'kcal', o.kcal, 'liked', o.liked,
           'last_cooked', c.day, 'foods', coalesce(i.foods, '[]'::jsonb), 'main_food', i.main_food,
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

revoke all on function public.cuisiner_entrees_du_menu(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_entrees_du_menu(uuid) to authenticated;
