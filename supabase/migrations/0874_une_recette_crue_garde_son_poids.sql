-- ═══════════════════════════════════════════════════════════════════════════
-- 0874 · UNE RECETTE QUI NE CHAUFFE RIEN GARDE SON POIDS (spec Cuisiner § 12.1 ; vu à la vérification finale)
--
-- Le dressage estime le poids du plat : « la somme des poids des ingrédients, à l'échelle, corrigée de ce que la
-- cuisson change ». `private.cuisiner_prepare_le_dressage` (0410) gelait le rendement de cuisson de chaque
-- ingrédient sans regarder si la recette cuit : la salade de crudités de Léa (750 g crus, aucun appareil) se
-- rangeait à 675 g, la perte d'une cuisson qui n'a pas eu lieu, et chaque barquette pesait 10 % sous le vrai.
-- Le rendement n'est désormais gelé que pour une recette dont une étape chauffe : sur le four, les plaques, le
-- micro-ondes, l'air fryer, l'autocuiseur ou le robot cuiseur (`_HEATING` de `domain/recipes/reading.py`) ; un
-- blender ou un batteur ne cuit rien. Sans rendement, l'ingrédient garde son poids cru, comme un aliment qui
-- n'en a pas.
--
-- Les sessions déjà à ranger gardent leur dressage gelé : on ne réécrit pas un poids qu'un membre a peut-être lu.
--
-- COMPATIBLE : même signature ; le gel lit une table de plus, sous le même verrou.
-- RETOUR ARRIÈRE : rejouer la définition de `private.cuisiner_prepare_le_dressage` de 0410.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_prepare_le_dressage(p_session uuid) returns void
language plpgsql set search_path = '' as $$
begin
  insert into public.cook_dressing_recipe (session_id, recipe_id, cooked, containers, snapshot)
  select r.session_id, r.recipe_id, coalesce(r.cooked, false), r.servings,
         jsonb_build_object(
           'title', coalesce(r.title_copy, recipe.title),
           'servings', r.servings,
           'recipe_servings', recipe.yield_servings,
           'lines', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'food_id', i.food_id, 'ciqual_subgroup', f.ciqual_subgroup, 'qty', i.qty, 'unit', i.unit,
                      'state', i.state, 'grams_reference', i.grams_reference, 'confidence', i.confidence,
                      'nutrients', f.nutrients, 'cooking_yield', case when heated.any_step then y.factor end)
                      order by i.ordinal)
               from public.recipe_ingredient i
               left join public.food f on f.id = i.food_id
               left join public.food_yield_factor y on y.food_id = i.food_id
              where i.recipe_id = r.recipe_id), '[]'::jsonb))
    from public.cook_session_recipe r
    left join public.recipe recipe on recipe.id = r.recipe_id
   cross join lateral (
     select exists (select 1 from public.recipe_step step
                     where step.recipe_id = r.recipe_id
                       and step.appliance_type in ('four', 'plaques', 'micro_ondes', 'air_fryer', 'autocuiseur',
                                                   'robot_cuiseur')) as any_step) heated
   where r.session_id = p_session
  on conflict (session_id, recipe_id) do nothing;
end $$;
