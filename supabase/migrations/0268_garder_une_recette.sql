-- ═══════════════════════════════════════════════════════════════════════════
-- 0268 · GARDER UN BROUILLON EN RECETTE DU FOYER (plan Cuisiner, voie recettes, R9c ; spec § 8.4, K6)
--
-- `cuisiner_garde_une_recette` écrit d'un bloc la recette qu'un brouillon lu décrit : la recette privée du foyer, ses
-- lignes, ses étapes, les arcs qui les enchaînent dans l'ordre et ses valeurs par part ; puis elle marque le brouillon
-- `kept`, avec sa recette, et avance son échéance à 24 h au plus. L'API a déjà lu le brouillon, refusé ce qui ne se
-- garde pas (titre ou parts manquants, questions sans « garder quand même », étape inventée à vérifier) et construit
-- la recette ; la fonction tient le reste : la version lue, comme `If-Match`, et le second appui (deux clés
-- d'idempotence, deux téléphones), qui rend la recette déjà gardée au lieu d'en écrire une seconde.
--
-- Statuts : `ok` (la recette et la version suivante du brouillon), `deja_gardee` (la recette gardée, quelle que soit
-- la version envoyée), `version_perimee` et `transition_refusee` (avec l'état et la version courants ; un brouillon
-- gardé dont la recette a été supprimée depuis ne se regarde pas), `brouillon_introuvable` (inconnu, échu ou d'une
-- autre personne : la même réponse), `parametre_invalide`, `aucun_foyer`. Une ligne que la table refuse (un état
-- inconnu, une confiance hors de 0 à 1) annule tout : ni recette, ni brouillon gardé.
--
-- Aucun privilège de plus : la RLS laisse déjà un membre écrire les recettes de son foyer, leurs lignes, leurs étapes
-- et leurs valeurs (politiques `*_insert_sienne`). La fonction impose le foyer de l'appelant, la visibilité `privee`
-- et l'origine (`generee` pour une recette inventée, `manuelle` sinon) ; `created_by` est l'appelant. Une correction
-- (`source_kind = 'correction'`) ne se garde pas ici : elle remplace une recette existante (R9c, plus tard).
--
-- Verrou : la ligne du brouillon seulement (`for update`) ; ni foyer, ni personne, ni session.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_garde_une_recette(uuid, integer, jsonb);` (les recettes déjà gardées
-- restent, et leurs brouillons `kept` partent à leur échéance).
-- ═══════════════════════════════════════════════════════════════════════════

/* `p_recipe` : `{title, servings, servings_origin, plannable, ingredients: [{rank, text, food_id, quantity, unit,
   grams, confidence, state}], steps: [{rank, text, load_type, minutes, time_origin, scale_rule, appliance_type,
   temperature_c, needs_check}], nutrition: null | {grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin,
   protein_g_margin, coverage}}`, les valeurs par part. Les arcs s'écrivent dans une instruction à part : le
   déclencheur `arc_meme_recette` relit `recipe_step`, et une instruction ne voit pas ses propres insertions. */
create function public.cuisiner_garde_une_recette(p_draft uuid, p_version int, p_recipe jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_draft public.recipe_draft;
  v_recipe uuid;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_draft is null or p_version is null or p_recipe is null or jsonb_typeof(p_recipe) <> 'object'
     or jsonb_typeof(p_recipe -> 'title') is distinct from 'string'
     or jsonb_typeof(p_recipe -> 'servings') is distinct from 'number'
     or jsonb_typeof(p_recipe -> 'plannable') is distinct from 'boolean'
     or jsonb_typeof(p_recipe -> 'ingredients') is distinct from 'array'
     or jsonb_typeof(p_recipe -> 'steps') is distinct from 'array'
     or coalesce(jsonb_typeof(p_recipe -> 'nutrition'), 'null') not in ('null', 'object') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  select * into v_draft from public.recipe_draft
   where id = p_draft and person_id = v_person and household_id = v_household and expires_at > public.maintenant()
     for update;
  if not found then
    return jsonb_build_object('status', 'brouillon_introuvable');
  end if;
  if v_draft.state = 'kept' and v_draft.kept_recipe_id is not null then
    return jsonb_build_object('status', 'deja_gardee', 'recipe_id', v_draft.kept_recipe_id, 'version', v_draft.version);
  end if;
  if v_draft.state <> 'ready' or v_draft.source_kind = 'correction' then
    return jsonb_build_object('status', 'transition_refusee', 'state', v_draft.state, 'version', v_draft.version);
  end if;
  if v_draft.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'state', v_draft.state, 'version', v_draft.version);
  end if;

  insert into public.recipe (origin, owner_household_id, visibility, title, yield_servings, servings_origin, plannable,
                             created_by)
  values (case when v_draft.source_kind = 'invented' then 'generee' else 'manuelle' end, v_household, 'privee',
          p_recipe ->> 'title', (p_recipe ->> 'servings')::int, p_recipe ->> 'servings_origin',
          (p_recipe ->> 'plannable')::boolean, v_person)
  returning id into v_recipe;

  insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference,
                                        resolution_source, confidence, state)
  select v_recipe, line.rank, line.text, line.food_id, line.quantity, line.unit, line.grams,
         case when line.food_id is null then 'aucune' else 'reference' end, line.confidence, line.state
    from jsonb_to_recordset(p_recipe -> 'ingredients') as line(
           rank int, text text, food_id uuid, quantity numeric, unit text, grams numeric, confidence numeric,
           state text);

  insert into public.recipe_step (recipe_id, ordinal, text, load_type, duration_min, time_origin, scale_rule,
                                  appliance_type, temperature_c, needs_check)
  select v_recipe, step.rank, step.text, step.load_type, step.minutes, step.time_origin, step.scale_rule,
         step.appliance_type, step.temperature_c, coalesce(step.needs_check, false)
    from jsonb_to_recordset(p_recipe -> 'steps') as step(
           rank int, text text, load_type text, minutes numeric, time_origin text, scale_rule text,
           appliance_type text, temperature_c int, needs_check boolean);

  insert into public.recipe_step_dependency (before_id, after_id, origin)
  select chain.before_id, chain.id, 'defaut'
    from (select s.id, lag(s.id) over (order by s.ordinal) as before_id
            from public.recipe_step s where s.recipe_id = v_recipe) chain
   where chain.before_id is not null;

  if jsonb_typeof(p_recipe -> 'nutrition') = 'object' then
    insert into public.recipe_nutrition (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin,
                                         protein_g_margin, coverage)
    select v_recipe, n.grams, n.kcal, n.protein_g, n.fiber_g, n.carb_g, n.fat_g, n.kcal_margin, n.protein_g_margin,
           n.coverage
      from jsonb_to_record(p_recipe -> 'nutrition') as n(
             grams numeric, kcal numeric, protein_g numeric, fiber_g numeric, carb_g numeric, fat_g numeric,
             kcal_margin numeric, protein_g_margin numeric, coverage numeric);
  end if;

  update public.recipe_draft
     set state = 'kept', kept_recipe_id = v_recipe, version = version + 1,
         expires_at = least(expires_at, public.maintenant() + interval '24 hours')
   where id = p_draft
  returning * into v_draft;
  return jsonb_build_object('status', 'ok', 'recipe_id', v_recipe, 'version', v_draft.version);
end $$;
revoke all on function public.cuisiner_garde_une_recette(uuid, integer, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_garde_une_recette(uuid, integer, jsonb) to authenticated;
