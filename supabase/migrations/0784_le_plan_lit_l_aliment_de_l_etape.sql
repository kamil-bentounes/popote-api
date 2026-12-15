-- Le plan lit l'aliment et la coupe d'une étape dans son texte (critère 28, vu au second passage, P2C-4).
--
-- La fusion de deux gestes demande le même geste sur le même aliment, coupé de la même façon ; or rien n'écrit
-- `recipe_step.food_id` ni `cut` (ni l'ingestion du catalogue, ni « Garder », ni une correction) : aucune fusion
-- n'était jamais retenue. `cuisiner_menu_a_planifier` rend en plus le texte de chaque étape (`text`) et les aliments
-- des lignes de la recette (`foods`, le nom par identifiant) ; le calcul y lit ce que la recette ne dit pas
-- (`domain/plan/fusion.py`). Les colonnes, quand elles sont écrites, passent avant.
--
-- COMPATIBLE avec l'appli en ligne : ses entrées gagnent deux clés qu'elle ignore ; la version d'un plan suit déjà
-- les entrées, un plan posé avant reste valable jusqu'à son prochain calcul.
-- RETOUR ARRIÈRE : rejouer `cuisiner_menu_a_planifier` de 0402 (après le code qui lit `text` et `foods`).

set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_menu_a_planifier(p_household uuid, p_menu jsonb) returns jsonb
language sql stable security invoker set search_path = '' as $$
  select coalesce(jsonb_agg(jsonb_build_object(
           'recipe_id', m.recipe_id,
           'servings', m.servings,
           'recipe', (
             select jsonb_build_object(
                      'yield_servings', r.yield_servings,
                      'foods', coalesce((
                        select jsonb_object_agg(f.id, f.name)
                          from public.food f
                         where f.id in (select i.food_id from public.recipe_ingredient i where i.recipe_id = r.id)),
                        '{}'::jsonb),
                      'steps', coalesce((
                        select jsonb_agg(jsonb_build_object(
                                 'rank', st.ordinal,
                                 'load_type', st.load_type,
                                 'minutes', st.duration_min,
                                 'scale_rule', st.scale_rule,
                                 'appliance', st.appliance_type,
                                 'temperature', st.temperature_c,
                                 'chained', st.chained,
                                 'depends_on', coalesce((
                                   select jsonb_agg(b.ordinal order by b.ordinal)
                                     from public.recipe_step_dependency d
                                     join public.recipe_step b on b.id = d.before_id and b.recipe_id = st.recipe_id
                                    where d.after_id = st.id), '[]'::jsonb),
                                 'food', st.food_id,
                                 'gesture', st.verb,
                                 'cut', st.cut,
                                 'text', st.text,
                                 'household_minutes', (
                                   select hd.minutes from public.household_step_duration hd
                                    where hd.household_id = p_household and hd.recipe_step_id = st.id))
                               order by st.ordinal)
                          from public.recipe_step st
                         where st.recipe_id = r.id), '[]'::jsonb))
               from public.recipe r
              -- Sous `security definer` (le travailleur), la sécurité des lignes ne filtre plus les recettes.
              where r.id = m.recipe_id and (r.owner_household_id is null or r.owner_household_id = p_household)))
           order by m.position), '[]'::jsonb)
    from jsonb_array_elements(p_menu) with ordinality as line(item, position),
         lateral (select (line.item ->> 'recipe_id')::uuid as recipe_id, (line.item ->> 'servings')::int as servings,
                         line.position) m
$$;

revoke all on function public.cuisiner_menu_a_planifier(uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_menu_a_planifier(uuid, jsonb) to authenticated;
