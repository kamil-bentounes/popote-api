-- ═══════════════════════════════════════════════════════════════════════════
-- 1190 · UNE ÉTAPE SANS TOI GARDE LES GESTES ÉCRITS AVANT SON ATTENTE (issue #1614)
--
-- Trouvé par verif-monde-recettes : « Coupez les courgettes, mettez-les au plat et enfournez 40 min » se lisait 40 min
-- « sans toi », et la fiche disait « 0 min pour toi », « 40 min en tout ». Décision (superviseur) : l'étape ne se
-- découpe pas, elle porte une seconde durée. `recipe_step.hands_min` : les gestes qu'une étape « sans toi »
-- (`passif`) écrit avant son attente ; `duration_min` reste l'attente seule. Nulle sans gestes, toujours nulle pour
-- une autre nature (`recipe_step_hands_min_passif`).
--
--  - `private.temps_pour_toi` (0721) compte aussi ces gestes, chacun arrondi à la minute (« 6 min pour toi ») ;
--  - `private.temps_en_tout` (0942) : la personne fait les gestes, puis l'étape attend sans elle (« 46 min en
--    tout ») ; ce qui suit peut se faire pendant l'attente, pas pendant les gestes ;
--  - `public.cuisiner_garde_une_recette` et `public.cuisiner_garde_une_correction` (0943) écrivent
--    `steps[].hands_minutes`, à chaque étape gardée, corrigée en place, neuve, ou copiée du catalogue.
-- C'est la règle de `recipe_times` (`domain/recipes/servings.py`). `active_time_min` (0092) ne change pas : l'ancien
-- front la lit et la recalcule à l'identique (`tests/db/front-fige`). Les fonctions sont redites en entier, avec
-- leurs droits.
--
-- NUMÉRO : tranche 1190-1199. 0721 a créé `private.temps_pour_toi`, 0942 a changé en dernier `private.temps_en_tout`,
--   0943 les deux fonctions de garde ; aucune migration ne les a changées depuis.
-- VERROUS : `access exclusive` sur `recipe_step` le temps d'ajouter la colonne et de vérifier ses contraintes sur les
--   lignes présentes (toutes nulles, moins d'une seconde) ; `lock_timeout` de 3 s. Aucune donnée réécrite : aucune
--   étape n'a encore de gestes, aucun temps ne change.
-- DROITS : les deux fonctions privées, à personne ; les deux fonctions de garde, `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : une colonne nulle qu'elle ne lit ni n'écrit, mêmes signatures ; une API d'avant
--   n'envoie pas `hands_minutes`, et l'étape s'écrit sans gestes, comme avant.
-- RETOUR ARRIÈRE : rejouer `private.temps_pour_toi` de 0721, `private.temps_en_tout` de 0942,
--   `public.cuisiner_garde_une_recette` et `public.cuisiner_garde_une_correction` de 0943 (en `create or replace`,
--   avec leurs `revoke` et `grant`), puis `alter table public.recipe_step drop column hands_min;` (les temps des
--   recettes qui en avaient se recalculent à leur prochaine écriture).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.recipe_step
  add column hands_min numeric constraint recipe_step_hands_min_positive check (hands_min > 0),
  add constraint recipe_step_hands_min_passif check (hands_min is null or load_type = 'passif');

comment on column public.recipe_step.hands_min is
  'Les minutes de gestes qu''une étape « sans toi » écrit avant son attente (« Coupez…, enfournez 40 min ») ; '
  '`duration_min` est l''attente seule. Nulle sans gestes et pour une autre nature.';

/* 0721, plus les gestes d'une étape « sans toi » : « N min pour toi » à la recette écrite, la règle de `recipe_times`
   (`domain/recipes/servings.py`) : `round` arrondit la demie vers le haut, comme `rounded_minutes`. Nul sans rien qui
   prenne le cuisinier. */
create or replace function private.temps_pour_toi(p_recipe uuid)
returns numeric
language sql
stable
set search_path = ''
as $$
  select case when bool_or(s.load_type is null)
                   or bool_or(s.load_type in ('actif', 'bloquant') and s.duration_min is null) then null
              else sum(greatest(1, round(case when s.load_type in ('actif', 'bloquant') then s.duration_min
                                              else s.hands_min end)))
                     filter (where s.load_type in ('actif', 'bloquant') or s.hands_min is not null) end
    from public.recipe_step s
   where s.recipe_id = p_recipe
$$;
revoke all on function private.temps_pour_toi(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* 0942, plus les gestes d'une étape « sans toi » (`v_hands`, 0 sans eux) : la personne les fait d'abord, puis l'étape
   attend sans elle. `_cooked_alone` de `domain/recipes/servings.py`, à la recette écrite : `round` arrondit la demie
   vers le haut, comme `rounded_minutes`. Les étapes sont numérotées de 1 à n dans l'ordre de la recette ;
   `v_parents[i]` liste celles que l'étape i attend, `v_arcs[i]` celles que ses arcs écrits disent (nul sans arc). */
create or replace function private.temps_en_tout(p_recipe uuid)
returns numeric
language plpgsql
stable
set search_path = ''
as $$
declare
  v_minutes int[];
  v_hands int[];
  v_occupying boolean[];
  v_arcs jsonb[];
  v_preheats text[];
  v_appliances text[];
  v_parents jsonb[];
  v_heating jsonb := '{}';
  v_previous int;
  v_before jsonb;
  v_preheat int;
  v_ends int[];
  v_count int;
  v_cook_free int := 0;
  v_best int;
  v_best_start int;
  v_start int;
  v_ready int;
  v_parent int;
  v_waiting boolean;
begin
  with steps as (
    select s.id, s.load_type, s.duration_min, s.hands_min, s.verb, s.appliance_type,
           row_number() over (order by s.ordinal)::int as position
      from public.recipe_step s
     where s.recipe_id = p_recipe
  )
  select array_agg(greatest(1, round(s.duration_min))::int order by s.position),
         -- `greatest` ignore un nul : sans le `case`, chaque étape aurait une minute de gestes.
         array_agg(case when s.hands_min is null then 0 else greatest(1, round(s.hands_min))::int end
                   order by s.position),
         array_agg(s.load_type in ('actif', 'bloquant') order by s.position),
         array_agg((select jsonb_agg(b.position order by b.position)
                      from public.recipe_step_dependency d
                      join steps b on b.id = d.before_id
                     where d.after_id = s.id)
                   order by s.position),
         array_agg(case when s.verb = 'préchauffer' then s.appliance_type end order by s.position),
         array_agg(s.appliance_type order by s.position),
         count(*)
    into v_minutes, v_hands, v_occupying, v_arcs, v_preheats, v_appliances, v_count
    from steps s
  having bool_and(s.load_type is not null and s.duration_min is not null);
  if coalesce(v_count, 0) = 0 then
    return null;
  end if;

  -- `v_heating` : l'appareil qui préchauffe, et la position de son préchauffage.
  v_parents := array_fill(null::jsonb, array[v_count]);
  for v_step in 1 .. v_count loop
    v_before := case when v_previous is null then '[]'::jsonb else jsonb_build_array(v_previous) end;
    if v_preheats[v_step] is not null then
      v_parents[v_step] := coalesce(v_arcs[v_step], v_before);
      v_heating := v_heating || jsonb_build_object(v_preheats[v_step], v_step);
      continue;
    end if;
    v_preheat := (v_heating ->> v_appliances[v_step])::int;
    if v_preheat is not null then
      v_heating := v_heating - v_appliances[v_step];
      v_before := v_before || jsonb_build_array(v_preheat);
    end if;
    v_parents[v_step] := coalesce(v_arcs[v_step], v_before);
    v_previous := v_step;
  end loop;

  v_ends := array_fill(null::int, array[v_count]);
  for v_round in 1 .. v_count loop
    v_best := null;
    for v_step in 1 .. v_count loop
      continue when v_ends[v_step] is not null;
      v_ready := 0;
      v_waiting := false;
      for v_parent in select value::int from jsonb_array_elements_text(v_parents[v_step]) loop
        if v_ends[v_parent] is null then
          v_waiting := true;
          exit;
        end if;
        v_ready := greatest(v_ready, v_ends[v_parent]);
      end loop;
      continue when v_waiting;
      v_start := case when v_occupying[v_step] or v_hands[v_step] > 0 then greatest(v_ready, v_cook_free)
                      else v_ready end;
      if v_best is null or v_start < v_best_start then
        v_best := v_step;
        v_best_start := v_start;
      end if;
    end loop;
    if v_best is null then
      return null;
    end if;
    v_ends[v_best] := v_best_start + v_hands[v_best] + v_minutes[v_best];
    if v_occupying[v_best] then
      v_cook_free := v_ends[v_best];
    elsif v_hands[v_best] > 0 then
      v_cook_free := v_best_start + v_hands[v_best];
    end if;
  end loop;
  return (select max(e) from unnest(v_ends) e);
end $$;
revoke all on function private.temps_en_tout(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* `p_recipe` : `{title, servings, servings_origin, plannable, ingredients: [{rank, text, food_id, quantity, unit,
   grams, confidence, state}], steps: [{rank, text, verb, load_type, minutes, time_origin, scale_rule, appliance_type,
   temperature_c, hands_minutes, needs_check}], nutrition: null | {grams, kcal, protein_g, fiber_g, carb_g, fat_g,
   kcal_margin, protein_g_margin, coverage}}`, les valeurs par part. Les arcs s'écrivent dans une instruction à
   part : le déclencheur `arc_meme_recette` relit `recipe_step`, et une instruction ne voit pas ses propres
   insertions. */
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
                                  appliance_type, temperature_c, hands_min, needs_check)
  select v_recipe, step.rank, step.text, step.verb, step.load_type, step.minutes, step.time_origin, step.scale_rule,
         step.appliance_type, step.temperature_c, step.hands_minutes, coalesce(step.needs_check, false)
    from jsonb_to_recordset(p_recipe -> 'steps') as step(
           rank int, text text, verb text, load_type text, minutes numeric, time_origin text, scale_rule text,
           appliance_type text, temperature_c int, hands_minutes numeric, needs_check boolean);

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
                                    appliance_type, temperature_c, hands_min, needs_check, verb, quantity_g,
                                    gesture_min, food_id, cut, chained)
    select (v_ids ->> step.id::text)::uuid, v_copy, step.rank, step.text, step.load_type,
           case when private.minutes_ecrites(source.duration_min) is not distinct from step.minutes
                then source.duration_min else step.minutes end,
           step.time_origin, step.scale_rule, step.appliance_type, step.temperature_c, step.hands_minutes,
           coalesce(step.needs_check, false),
           case when step.text = source.text then coalesce(step.verb, source.verb) else step.verb end,
           source.quantity_g, source.gesture_min, source.food_id, source.cut, coalesce(source.chained, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, verb text, load_type text, minutes numeric, time_origin text,
             scale_rule text, appliance_type text, temperature_c int, hands_minutes numeric,
             needs_check boolean)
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
           temperature_c = step.temperature_c, hands_min = step.hands_minutes,
           needs_check = coalesce(step.needs_check, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, verb text, load_type text, minutes numeric, time_origin text,
             scale_rule text, appliance_type text, temperature_c int, hands_minutes numeric,
             needs_check boolean)
     where s.id = step.id and s.recipe_id = v_recipe;
    insert into public.recipe_step (recipe_id, ordinal, text, verb, load_type, duration_min, time_origin,
                                    scale_rule, appliance_type, temperature_c, hands_min, needs_check)
    select v_recipe, step.rank, step.text, step.verb, step.load_type, step.minutes, step.time_origin,
           step.scale_rule, step.appliance_type, step.temperature_c, step.hands_minutes,
           coalesce(step.needs_check, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, verb text, load_type text, minutes numeric, time_origin text,
             scale_rule text, appliance_type text, temperature_c int, hands_minutes numeric,
             needs_check boolean)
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
