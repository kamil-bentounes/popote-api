-- ═══════════════════════════════════════════════════════════════════════════
-- 1191 · LE PLAN DE CUISINE COMPTE LES GESTES D'UNE ÉTAPE SANS TOI (issue #1617)
--
-- Suite de 1190 : une étape « sans toi » garde dans `recipe_step.hands_min` les gestes écrits avant son attente
-- (« Coupez les courgettes, mettez-les au plat et enfournez 40 min »). Le plan les planifiait comme 40 min sans
-- personne. `cuisiner_menu_a_planifier` rend en plus `steps[].hands_minutes` ; le calcul en fait une étape à part,
-- `<recette>:<rang>:hands`, qui retient un cuisinier et lance l'attente (`domain/plan/scaling.py`). Son rang est
-- celui de l'étape : la cuisine en copie le texte et les lignes comme pour l'étape elle-même (0710) ; l'apprentissage
-- des durées (0398, 0404), qui compare l'étape entière à `<recette>:<rang>`, ne l'apprend pas.
--
-- NUMÉRO : tranche 1190-1199. 0784 a changé en dernier `cuisiner_menu_a_planifier` ; aucune migration depuis.
-- VERROUS : aucun sur une table ; `lock_timeout` de 3 s pour remplacer la fonction.
-- DROITS : `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : ses entrées gagnent une clé qu'elle ignore ; la version d'un plan suit l'instance
--   calculée, qui ne change pas pour une recette sans gestes avant une attente. À poser AVANT le code qui lit
--   `hands_minutes`.
-- RETOUR ARRIÈRE : rejouer `cuisiner_menu_a_planifier` de 0784 (après le code qui lit `hands_minutes`).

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
                                 'hands_minutes', st.hands_min,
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
