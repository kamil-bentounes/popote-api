-- ═══════════════════════════════════════════════════════════════════════════
-- 0943 · GARDER UNE RECETTE ÉCRIT LE VERBE DE SES ÉTAPES, ET LE FOUR CHAUFFE PENDANT LES GESTES (issue #1541)
--
-- Trouvé par verif-monde-recettes le 17/12 : une quiche gardée depuis un lien disait « 1 h 21 en tout » (12 min de
-- préchauffage, puis 21 de gestes, puis 48 de cuisson, en série) au lieu de « 1 h 09 ». 0942 ne recouvre le
-- préchauffage que pour une recette sans arc ; une recette gardée a toujours les siens, et perdait le verbe que l'API
-- avait lu sur chaque étape.
--
--  - `private.enchaine_les_etapes(p_recipe)` écrit les arcs d'une recette que personne n'a enchaînée : la chaîne dans
--    l'ordre (`defaut`), sauf qu'un préchauffage n'est attendu que par la première étape suivante du même appareil.
--    C'est la règle de 0942 écrite en arcs ; elle remplace la chaîne simple de 0268 et de 0502.
--  - `p_recipe.steps[].verb` (le verbe lu, ou nul) s'écrit désormais : à chaque étape gardée
--    (`cuisiner_garde_une_recette`, 0268), à chaque étape de la recette du foyer corrigée, gardée en place ou neuve,
--    et de la copie du catalogue (`cuisiner_garde_une_correction`, 0502 : la copie prenait le verbe de l'étape
--    source, et aucun pour une étape neuve). Une étape dont le texte ne change pas garde son verbe si le brouillon
--    n'en porte pas : un brouillon ouvert avant cette migration, ou envoyé par une API d'avant, ne l'efface pas.
--  - Une correction garde les arcs qu'une personne ou un lecteur a posés (`llm`, `confirme`) tant que l'ordre des
--    étapes ne change pas, comme avant ; la chaîne par défaut, elle, se refait toujours d'après les étapes
--    corrigées (avant, elle restait tant que l'ordre ne changeait pas, même quand un préchauffage apparaissait).
-- Rien d'autre ne change ; les deux fonctions sont redites en entier, avec leurs droits.
--
-- NUMÉRO : tranche 0940-0949. 0268 et 0502 ont créé les fonctions ; aucune migration ne les a changées depuis.
-- VERROUS : ceux des fonctions, inchangés. Aucune donnée réécrite : une recette déjà gardée garde sa chaîne et ses
--   étapes sans verbe jusqu'à sa prochaine correction (une étape réécrite y reçoit son verbe).
-- DROITS : `private.enchaine_les_etapes`, à personne (les deux fonctions, `security definer`, l'appellent).
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; une API d'avant n'envoie pas `verb` : une étape neuve ou
--   réécrite s'écrit sans verbe, comme avant, une étape inchangée garde le sien, et sans verbe la chaîne est celle
--   d'avant.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_garde_une_recette` de 0268 et `public.cuisiner_garde_une_correction` de
--   0502 (en `create or replace`, avec leurs `revoke` et `grant`), puis
--   `drop function private.enchaine_les_etapes(uuid);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

/* Les arcs d'une recette que personne n'a enchaînée : chaque étape attend celle d'avant, sauf un préchauffage (le
   verbe « préchauffer », avec son appareil) : il attend celle d'avant, mais seule la première étape suivante qui se
   sert du même appareil l'attend, en plus de celle d'avant. On prépare pendant que le four chauffe. C'est la règle
   de `_parents` (`domain/recipes/servings.py`) et de `private.temps_en_tout` (0942) pour une recette sans arc,
   écrite en arcs : une recette gardée en a toujours. */
create function private.enchaine_les_etapes(p_recipe uuid)
returns void
language plpgsql
set search_path = ''
as $$
declare
  v_step record;
  v_previous uuid;
  v_heating jsonb := '{}';  -- l'appareil qui préchauffe, et son préchauffage
  v_preheat uuid;
begin
  for v_step in
    select s.id, s.verb, s.appliance_type from public.recipe_step s where s.recipe_id = p_recipe order by s.ordinal
  loop
    if v_previous is not null then
      insert into public.recipe_step_dependency (before_id, after_id, origin) values (v_previous, v_step.id, 'defaut');
    end if;
    if v_step.verb = 'préchauffer' and v_step.appliance_type is not null then
      v_heating := v_heating || jsonb_build_object(v_step.appliance_type, v_step.id);
      continue;
    end if;
    v_preheat := (v_heating ->> v_step.appliance_type)::uuid;
    if v_preheat is not null then
      insert into public.recipe_step_dependency (before_id, after_id, origin) values (v_preheat, v_step.id, 'defaut');
      v_heating := v_heating - v_step.appliance_type;
    end if;
    v_previous := v_step.id;
  end loop;
end $$;
revoke all on function private.enchaine_les_etapes(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* `p_recipe` : `{title, servings, servings_origin, plannable, ingredients: [{rank, text, food_id, quantity, unit,
   grams, confidence, state}], steps: [{rank, text, verb, load_type, minutes, time_origin, scale_rule, appliance_type,
   temperature_c, needs_check}], nutrition: null | {grams, kcal, protein_g, fiber_g, carb_g, fat_g, kcal_margin,
   protein_g_margin, coverage}}`, les valeurs par part. Les arcs s'écrivent dans une instruction à part : le
   déclencheur `arc_meme_recette` relit `recipe_step`, et une instruction ne voit pas ses propres insertions. */
create or replace function public.cuisiner_garde_une_recette(p_draft uuid, p_version int, p_recipe jsonb)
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

  insert into public.recipe_step (recipe_id, ordinal, text, verb, load_type, duration_min, time_origin, scale_rule,
                                  appliance_type, temperature_c, needs_check)
  select v_recipe, step.rank, step.text, step.verb, step.load_type, step.minutes, step.time_origin, step.scale_rule,
         step.appliance_type, step.temperature_c, coalesce(step.needs_check, false)
    from jsonb_to_recordset(p_recipe -> 'steps') as step(
           rank int, text text, verb text, load_type text, minutes numeric, time_origin text, scale_rule text,
           appliance_type text, temperature_c int, needs_check boolean);

  perform private.enchaine_les_etapes(v_recipe);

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

create or replace function public.cuisiner_garde_une_correction(p_draft uuid, p_version int, p_recipe jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_draft public.recipe_draft;
  v_source public.recipe;
  v_recipe uuid;
  v_copy uuid;
  v_sessions uuid[];
  v_lines jsonb;
  v_steps jsonb;
  v_kept_arcs boolean;
  v_ids jsonb;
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
     or coalesce(jsonb_typeof(p_recipe -> 'nutrition'), 'null') not in ('null', 'object')
     or exists (select 1 from jsonb_array_elements(p_recipe -> 'ingredients') e(item)
                 where jsonb_typeof(e.item -> 'id') is distinct from 'string')
     or exists (select 1 from jsonb_array_elements(p_recipe -> 'steps') e(item)
                 where jsonb_typeof(e.item -> 'id') is distinct from 'string') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform public.verrou_du_foyer(v_household);
  select * into v_draft from public.recipe_draft
   where id = p_draft and person_id = v_person and household_id = v_household and expires_at > public.maintenant()
     for update;
  if not found then
    return jsonb_build_object('status', 'brouillon_introuvable');
  end if;
  if v_draft.state = 'kept' and v_draft.kept_recipe_id is not null then
    return jsonb_build_object('status', 'deja_gardee', 'recipe_id', v_draft.kept_recipe_id, 'version', v_draft.version);
  end if;
  if v_draft.state <> 'ready' or v_draft.source_kind <> 'correction' then
    return jsonb_build_object('status', 'transition_refusee', 'state', v_draft.state, 'version', v_draft.version);
  end if;
  if v_draft.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'state', v_draft.state, 'version', v_draft.version);
  end if;
  v_recipe := v_draft.replaces_recipe_id;
  v_lines := p_recipe -> 'ingredients';
  v_steps := p_recipe -> 'steps';
  -- Les arcs qu'une personne ou un lecteur a posés restent tant que l'ordre des étapes ne change pas ; la chaîne
  -- par défaut se refait toujours, d'après les étapes corrigées.
  v_kept_arcs := (select coalesce(array_agg(s.id order by s.ordinal), '{}') from public.recipe_step s
                   where s.recipe_id = v_recipe)
                 = (select coalesce(array_agg((e.item ->> 'id')::uuid order by e.rank), '{}')
                      from jsonb_array_elements(v_steps) with ordinality e(item, rank))
                 and exists (select 1 from public.recipe_step_dependency d
                               join public.recipe_step s on s.id = d.after_id
                              where s.recipe_id = v_recipe and d.origin <> 'defaut');

  -- Le propriétaire d'une recette ne change jamais (`tg_recipe_proprietaire`) : il se lit sans verrou.
  if (select r.owner_household_id from public.recipe r where r.id = v_recipe) is null then
    select * into v_source from public.recipe r where r.id = v_recipe for key share;
    if v_source.version <> v_draft.replaces_version then
      return jsonb_build_object('status', 'recette_modifiee');
    end if;
    select o.recipe_id into v_copy from public.household_recipe_override o
     where o.household_id = v_household and o.catalogue_recipe_id = v_recipe;
    if found then
      return jsonb_build_object('status', 'deja_remplacee', 'recipe_id', v_copy);
    end if;

    insert into public.recipe (origin, owner_household_id, visibility, title, yield_servings, servings_origin,
                               plannable, freezable, source_name, license_note, created_by)
    values (case when v_source.origin = 'generee' then 'generee' else 'manuelle' end, v_household, 'privee',
            p_recipe ->> 'title', (p_recipe ->> 'servings')::int, p_recipe ->> 'servings_origin',
            (p_recipe ->> 'plannable')::boolean, v_source.freezable, v_source.source_name, v_source.license_note,
            v_person)
    returning id into v_copy;

    -- Chaque ligne et chaque étape reçoit un identifiant neuf ; la correspondance garde le lien à la source.
    v_ids := (select jsonb_object_agg(e.item ->> 'id', gen_random_uuid())
                from jsonb_array_elements(v_lines || v_steps) e(item));

    insert into public.recipe_ingredient (id, recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference,
                                          resolution_source, confidence, state, container_g)
    select (v_ids ->> line.id::text)::uuid, v_copy, line.rank, line.text, line.food_id, line.quantity, line.unit,
           line.grams, case when line.food_id is null then 'aucune' else 'reference' end, line.confidence,
           line.state, source.container_g
      from jsonb_to_recordset(v_lines) as line(
             id uuid, rank int, text text, food_id uuid, quantity numeric, unit text, grams numeric,
             confidence numeric, state text)
      left join public.recipe_ingredient source on source.id = line.id and source.recipe_id = v_recipe;

    insert into public.recipe_step (id, recipe_id, ordinal, text, load_type, duration_min, time_origin, scale_rule,
                                    appliance_type, temperature_c, needs_check, verb, quantity_g, gesture_min,
                                    food_id, cut, chained)
    select (v_ids ->> step.id::text)::uuid, v_copy, step.rank, step.text, step.load_type,
           case when private.minutes_ecrites(source.duration_min) is not distinct from step.minutes
                then source.duration_min else step.minutes end,
           step.time_origin, step.scale_rule, step.appliance_type, step.temperature_c,
           coalesce(step.needs_check, false),
           case when step.text = source.text then coalesce(step.verb, source.verb) else step.verb end,
           source.quantity_g, source.gesture_min, source.food_id, source.cut, coalesce(source.chained, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, verb text, load_type text, minutes numeric, time_origin text,
             scale_rule text, appliance_type text, temperature_c int, needs_check boolean)
      left join public.recipe_step source on source.id = step.id and source.recipe_id = v_recipe;

    insert into public.recipe_step_ingredient (step_id, ingredient_id)
    select (v_ids ->> l.step_id::text)::uuid, (v_ids ->> l.ingredient_id::text)::uuid
      from public.recipe_step_ingredient l
      join public.recipe_step s on s.id = l.step_id and s.recipe_id = v_recipe
     where v_ids ? l.step_id::text and v_ids ? l.ingredient_id::text;

    if v_kept_arcs then
      insert into public.recipe_step_dependency (before_id, after_id, origin)
      select (v_ids ->> d.before_id::text)::uuid, (v_ids ->> d.after_id::text)::uuid, d.origin
        from public.recipe_step_dependency d
        join public.recipe_step s on s.id = d.after_id and s.recipe_id = v_recipe;
    else
      perform private.enchaine_les_etapes(v_copy);
    end if;

    insert into public.household_step_duration (household_id, recipe_step_id, minutes, origin, learned_from,
                                                updated_at)
    select h.household_id, (v_ids ->> source.id::text)::uuid, h.minutes, h.origin, h.learned_from, h.updated_at
      from public.household_step_duration h
      join public.recipe_step source on source.id = h.recipe_step_id and source.recipe_id = v_recipe
      join jsonb_to_recordset(v_steps) as step(id uuid, minutes numeric) on step.id = source.id
     where h.household_id = v_household
       and private.minutes_ecrites(source.duration_min) is not distinct from step.minutes;

    insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id)
    values (v_household, v_recipe, v_copy);
    insert into public.recipe_preference (household_id, recipe_id, kind, set_by)
    select p.household_id, v_copy, p.kind, p.set_by
      from public.recipe_preference p
     where p.household_id = v_household and p.recipe_id = v_recipe;
    v_recipe := v_copy;
  else
    select array_agg(s.id order by s.id) into v_sessions
      from public.cook_session s
     where s.household_id = v_household
       and exists (select 1 from public.cook_session_recipe c
                    where c.session_id = s.id and c.recipe_id = v_recipe and c.dropped_at is null);
    perform 1 from public.cook_session s where s.id = any(v_sessions) order by s.id for update;
    select * into v_source from public.recipe r where r.id = v_recipe for update;
    -- Une retenue que le verrou de la recette a fait attendre a fini : sa session se relit, et se verrouille.
    select array_agg(s.id order by s.id) into v_sessions
      from public.cook_session s
     where s.household_id = v_household
       and exists (select 1 from public.cook_session_recipe c
                    where c.session_id = s.id and c.recipe_id = v_recipe and c.dropped_at is null);
    perform 1 from public.cook_session s where s.id = any(v_sessions) order by s.id for update;
    if v_source.version <> v_draft.replaces_version then
      return jsonb_build_object('status', 'recette_modifiee');
    end if;
    if exists (select 1 from public.cook_session s where s.id = any(v_sessions) and s.state in ('cooking', 'paused'))
    then
      return jsonb_build_object('status', 'recette_en_cuisine');
    end if;

    update public.recipe
       set title = p_recipe ->> 'title', yield_servings = (p_recipe ->> 'servings')::int,
           servings_origin = p_recipe ->> 'servings_origin', plannable = (p_recipe ->> 'plannable')::boolean
     where id = v_recipe;

    delete from public.recipe_ingredient i
     where i.recipe_id = v_recipe
       and i.id not in (select (e.item ->> 'id')::uuid from jsonb_array_elements(v_lines) e(item));
    update public.recipe_ingredient set ordinal = -ordinal where recipe_id = v_recipe;
    update public.recipe_ingredient i
       set ordinal = line.rank, raw_text = line.text, food_id = line.food_id, qty = line.quantity,
           unit = line.unit, grams_reference = line.grams,
           resolution_source = case when line.food_id is null then 'aucune' else 'reference' end,
           confidence = line.confidence, state = line.state
      from jsonb_to_recordset(v_lines) as line(
             id uuid, rank int, text text, food_id uuid, quantity numeric, unit text, grams numeric,
             confidence numeric, state text)
     where i.id = line.id and i.recipe_id = v_recipe;
    insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference,
                                          resolution_source, confidence, state)
    select v_recipe, line.rank, line.text, line.food_id, line.quantity, line.unit, line.grams,
           case when line.food_id is null then 'aucune' else 'reference' end, line.confidence, line.state
      from jsonb_to_recordset(v_lines) as line(
             id uuid, rank int, text text, food_id uuid, quantity numeric, unit text, grams numeric,
             confidence numeric, state text)
     where not exists (select 1 from public.recipe_ingredient i where i.id = line.id and i.recipe_id = v_recipe);

    -- Ce que le foyer a appris d'une étape valait pour sa durée écrite : il part avec elle.
    with changed as (
      select s.id
        from public.recipe_step s
        join jsonb_to_recordset(v_steps) as step(id uuid, minutes numeric) on step.id = s.id
       where s.recipe_id = v_recipe and step.minutes is distinct from private.minutes_ecrites(s.duration_min)
    ), durations as (
      delete from public.household_step_duration h using changed where h.recipe_step_id = changed.id
    ), samples as (
      delete from public.cook_duration_sample m using changed where m.recipe_step_id = changed.id
    ), extensions as (
      delete from public.cook_extension x using changed where x.recipe_step_id = changed.id
    )
    delete from public.cook_extension_decision d using changed where d.recipe_step_id = changed.id;

    delete from public.recipe_step s
     where s.recipe_id = v_recipe
       and s.id not in (select (e.item ->> 'id')::uuid from jsonb_array_elements(v_steps) e(item));
    update public.recipe_step set ordinal = -ordinal where recipe_id = v_recipe;
    update public.recipe_step s
       set ordinal = step.rank, text = step.text,
           verb = case when step.text = s.text then coalesce(step.verb, s.verb) else step.verb end,
           load_type = step.load_type,
           duration_min = case when private.minutes_ecrites(s.duration_min) is not distinct from step.minutes
                               then s.duration_min else step.minutes end,
           time_origin = step.time_origin, scale_rule = step.scale_rule, appliance_type = step.appliance_type,
           temperature_c = step.temperature_c, needs_check = coalesce(step.needs_check, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, verb text, load_type text, minutes numeric, time_origin text,
             scale_rule text, appliance_type text, temperature_c int, needs_check boolean)
     where s.id = step.id and s.recipe_id = v_recipe;
    insert into public.recipe_step (recipe_id, ordinal, text, verb, load_type, duration_min, time_origin,
                                    scale_rule, appliance_type, temperature_c, needs_check)
    select v_recipe, step.rank, step.text, step.verb, step.load_type, step.minutes, step.time_origin,
           step.scale_rule, step.appliance_type, step.temperature_c, coalesce(step.needs_check, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, verb text, load_type text, minutes numeric, time_origin text,
             scale_rule text, appliance_type text, temperature_c int, needs_check boolean)
     where not exists (select 1 from public.recipe_step s where s.id = step.id and s.recipe_id = v_recipe);

    if not v_kept_arcs then
      delete from public.recipe_step_dependency d
       using public.recipe_step s
       where s.id = d.after_id and s.recipe_id = v_recipe;
      perform private.enchaine_les_etapes(v_recipe);
    end if;

    delete from public.recipe_nutrition n where n.recipe_id = v_recipe;

    perform private.cuisiner_menu_change(s.id)
       from public.cook_session s
      where s.id = any(v_sessions) and s.state in ('menu', 'shopping', 'ready')
      order by s.id;
  end if;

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
  return jsonb_build_object('status', case when v_copy is null then 'corrigee' else 'ok' end,
                            'recipe_id', v_recipe, 'version', v_draft.version);
end $$;
revoke all on function public.cuisiner_garde_une_correction(uuid, integer, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_garde_une_correction(uuid, integer, jsonb) to authenticated;
