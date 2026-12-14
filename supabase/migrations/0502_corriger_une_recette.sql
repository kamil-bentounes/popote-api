-- ═══════════════════════════════════════════════════════════════════════════
-- 0502 · CORRIGER UNE RECETTE (plan Cuisiner, voie recettes, R9c ; spec § 8.4, K6)
--
-- « Corriger » ouvre un brouillon prérempli de la recette lue (`source_kind = 'correction'`), à la version lue ; le
-- garder écrit la correction :
--  - une recette du foyer se met à jour en place, sous son identifiant : chaque ligne et chaque étape gardée sous le
--    sien reste la même ligne (les pesées, les durées apprises et les rallonges qui la nomment la suivent) ; ce qui
--    n'est plus dans le brouillon est supprimé, ce qui est neuf est ajouté ;
--  - une recette du catalogue n'est jamais touchée : le foyer en reçoit une copie corrigée, privée, qui la remplace
--    pour lui seul (`household_recipe_override`) ; sa préférence et ses durées la suivent.
--
--  - `recipe_draft.replaces_version` : la version de la recette que la correction a lue. La garder exige que la
--    recette n'ait pas changé depuis (`recette_modifiee`) : deux membres qui corrigent ensemble, le second relit.
--  - `public.cuisiner_ouvre_une_correction(p_draft, p_recipe, p_version, p_content)` : statuts `ouvert` (la
--    version du brouillon), `deja_ouvert` (le même brouillon, pour la même recette : rejeu, double appui),
--    `identifiant_pris`, `recette_introuvable` (inconnue, ou d'un autre foyer : la même réponse), `version_perimee`
--    (avec la version courante), `deja_remplacee` (une recette du catalogue que le foyer a déjà corrigée : sa
--    copie), `parametre_invalide`, `aucun_foyer`. L'API a lu la recette et construit `p_content`.
--  - `public.cuisiner_garde_une_correction(p_draft, p_version, p_recipe)` : la forme de `p_recipe` de 0268, plus
--    l'identifiant du brouillon de chaque ligne et de chaque étape (`id`). Statuts : `ok` (la copie du catalogue),
--    `corrigee` (la recette du foyer, en place), `deja_gardee`, `version_perimee`, `transition_refusee`,
--    `brouillon_introuvable`, `recette_modifiee`, `recette_en_cuisine` (une session la cuisine : la cuisine copie
--    ses étapes, et une étape supprimée en route casserait ce qu'elle apprend), `deja_remplacee`,
--    `parametre_invalide`, `aucun_foyer`.
--  - `public.tg_class_b_guard` (0006) ne refuse plus une ligne sûre (confiance de 0.8 ou plus) d'une recette DU
--    FOYER : `docs/schema.md` la dit déjà de classe C, et le foyer pouvait déjà supprimer puis réinsérer ses lignes
--    (politiques `*_sienne`, 0033). Le catalogue reste protégé comme avant.
--
-- Choix pris seuls, écrits :
--  - Une étape dont la durée écrite change perd ce que le foyer en a appris ou dit (`household_step_duration`), ses
--    mesures (`cook_duration_sample`) et ses rallonges (`cook_extension`, `cook_extension_decision`) : elles
--    valaient pour l'ancienne durée (0398 renvoyait cette remise à zéro ici). Une étape dont seuls le texte ou la
--    nature changent les garde.
--  - Les arcs restent tant que la suite des étapes ne change pas ; sinon ils redeviennent la chaîne dans l'ordre
--    (`defaut`), comme une recette gardée (0268).
--  - La copie du catalogue prend la source (`source_name`, `license_note`), pas l'adresse (`source_url` est unique)
--    ni la photo (seul le service en pose une). Elle reprend, pour chaque ligne ou étape gardée sous son
--    identifiant, ce que le brouillon ne porte pas (`container_g`, le geste d'une étape) et les liens
--    étape-ingrédient. Elle reçoit les durées du foyer pour les étapes dont la durée écrite ne change pas ; pas
--    ses mesures (elles nomment des étapes de sessions passées), la prochaine les reprend de zéro.
--  - L'origine de la copie est `generee` si le catalogue l'est, `manuelle` sinon : la politique d'insertion d'un
--    foyer (0033) n'en admet pas d'autre.
--
-- VERROUS : le foyer (`public.verrou_du_foyer`, comme le lancement d'une session et la suppression, 0333), puis le
-- brouillon, puis les sessions qui retiennent la recette (dans l'ordre des identifiants, avant la recette : l'ordre
-- de `cuisiner_retient_une_recette`, 0335), puis la recette (`for update` : une retenue en cours attend la fin, et
-- les sessions qu'elle a retenues entre-temps se relisent et se verrouillent ensuite) ; pour le catalogue, la
-- recette seule, `for key share`. L'ouverture ne verrouille rien : elle lit la version.
--
-- COMPATIBLE avec l'appli en ligne : une colonne nullable que rien ne lit, des fonctions neuves, et une garde qui
-- refuse moins. Le contrôle neuf ne vaut que pour `source_kind = 'correction'`, que rien n'écrit encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_garde_une_correction(uuid, integer, jsonb),
--   public.cuisiner_ouvre_une_correction(uuid, uuid, integer, jsonb), private.minutes_ecrites(numeric);`
--   `alter table public.recipe_draft drop constraint recipe_draft_correction_lue,
--   drop column replaces_version;` puis recréer `public.tg_class_b_guard` de 0006 (et ses droits d'avant).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.recipe_draft add column replaces_version int;
alter table public.recipe_draft add constraint recipe_draft_correction_lue
  check (source_kind <> 'correction' or (replaces_recipe_id is not null and replaces_version is not null));

-- ── La garde de la classe B ─────────────────────────────────────────────────
create or replace function public.tg_class_b_guard()
returns trigger language plpgsql set search_path = '' as $$
declare old_conf numeric;
begin
  if public.is_service_role() then
    return new;
  end if;

  if to_jsonb(old) ? 'confidence' then
    old_conf := nullif(to_jsonb(old) ->> 'confidence', '')::numeric;
    if old_conf is not null and old_conf >= 0.8
       and not exists (select 1 from public.recipe r
                        where r.id = (to_jsonb(old) ->> 'recipe_id')::uuid
                          and r.owner_household_id = public.current_household()) then
      raise exception 'ligne à confiance élevée (%), non modifiable par un foyer', old_conf
        using errcode = 'check_violation';
    end if;
  end if;

  new.edited_by_household_id := public.current_household();
  new.edited_at := now();
  return new;
end $$;
revoke all on function public.tg_class_b_guard() from public, anon, authenticated, service_role, popote_api,
  popote_internal;

-- ── Les minutes que la correction montre ────────────────────────────────────
/* La règle du préremplissage (`correction_draft`, côté API) : des minutes entières, une au moins. Une étape dont
   le brouillon garde ces minutes n'a pas changé de durée : la durée écrite reste telle quelle (12,5 ne devient pas
   13), et ce que le foyer en a appris aussi. */
create function private.minutes_ecrites(p_duration numeric) returns numeric
language sql immutable set search_path = '' as $$
  select case when p_duration is null then null else greatest(1, ceil(p_duration)) end
$$;
revoke all on function private.minutes_ecrites(numeric)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── Ouvrir une correction ───────────────────────────────────────────────────
/* L'insertion d'abord, comme `cuisiner_ouvre_un_brouillon` (0262) : deux ouvertures du même identifiant se
   sérialisent sur la clé primaire. Le brouillon échu de la personne repart du contenu lu, sa version continue. */
create function public.cuisiner_ouvre_une_correction(p_draft uuid, p_recipe uuid, p_version int, p_content jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_owner uuid;
  v_version int;
  v_copy uuid;
  v_draft public.recipe_draft;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_draft is null or p_recipe is null or p_version is null or p_content is null
     or jsonb_typeof(p_content) <> 'object' then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  select r.owner_household_id, r.version into v_owner, v_version
    from public.recipe r
   where r.id = p_recipe and (r.owner_household_id is null or r.owner_household_id = v_household);
  if not found then
    return jsonb_build_object('status', 'recette_introuvable');
  end if;
  if v_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_version);
  end if;
  if v_owner is null then
    select o.recipe_id into v_copy from public.household_recipe_override o
     where o.household_id = v_household and o.catalogue_recipe_id = p_recipe;
    if found then
      return jsonb_build_object('status', 'deja_remplacee', 'recipe_id', v_copy);
    end if;
  end if;

  loop
    insert into public.recipe_draft (id, household_id, person_id, state, source_kind, content, replaces_recipe_id,
                                     replaces_version, created_at, expires_at)
    values (p_draft, v_household, v_person, 'ready', 'correction', p_content, p_recipe, p_version, v_now,
            v_now + interval '7 days')
    on conflict (id) do nothing
    returning * into v_draft;
    if found then
      return jsonb_build_object('status', 'ouvert', 'version', v_draft.version);
    end if;
    select * into v_draft from public.recipe_draft where id = p_draft for update;
    exit when found;
  end loop;

  if v_draft.person_id <> v_person or v_draft.household_id <> v_household then
    return jsonb_build_object('status', 'identifiant_pris');
  end if;
  if v_draft.expires_at <= v_now then
    update public.recipe_draft
       set state = 'ready', source_kind = 'correction', content = p_content, version = version + 1,
           lease_until = null, kept_recipe_id = null, replaces_recipe_id = p_recipe, replaces_version = p_version,
           created_at = v_now, expires_at = v_now + interval '7 days'
     where id = p_draft
    returning * into v_draft;
    return jsonb_build_object('status', 'ouvert', 'version', v_draft.version);
  end if;
  if v_draft.source_kind = 'correction' and v_draft.replaces_recipe_id = p_recipe and v_draft.state = 'ready' then
    return jsonb_build_object('status', 'deja_ouvert', 'version', v_draft.version);
  end if;
  return jsonb_build_object('status', 'identifiant_pris');
end $$;
revoke all on function public.cuisiner_ouvre_une_correction(uuid, uuid, integer, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ouvre_une_correction(uuid, uuid, integer, jsonb) to authenticated;

-- ── Garder une correction ───────────────────────────────────────────────────
/* `p_recipe` : la forme de 0268, chaque ligne et chaque étape avec son `id` dans le brouillon. Une ligne ou une étape
   dont l'`id` n'est pas celui d'une ligne de la recette corrigée est neuve : elle reçoit un identifiant neuf, jamais
   celui que le client a choisi. Les rangs passent d'abord en négatif : `(recipe_id, ordinal)` est unique et non
   différable, et une permutation se ferait sinon sur un rang encore pris. Les arcs s'écrivent dans une instruction
   à part (le déclencheur `arc_meme_recette` relit les étapes, 0268). */
create function public.cuisiner_garde_une_correction(p_draft uuid, p_version int, p_recipe jsonb)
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
  v_same_steps boolean;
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
  v_same_steps := (select coalesce(array_agg(s.id order by s.ordinal), '{}') from public.recipe_step s
                    where s.recipe_id = v_recipe)
                  = (select coalesce(array_agg((e.item ->> 'id')::uuid order by e.rank), '{}')
                       from jsonb_array_elements(v_steps) with ordinality e(item, rank));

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
           coalesce(step.needs_check, false), source.verb, source.quantity_g, source.gesture_min, source.food_id,
           source.cut, coalesce(source.chained, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, load_type text, minutes numeric, time_origin text, scale_rule text,
             appliance_type text, temperature_c int, needs_check boolean)
      left join public.recipe_step source on source.id = step.id and source.recipe_id = v_recipe;

    insert into public.recipe_step_ingredient (step_id, ingredient_id)
    select (v_ids ->> l.step_id::text)::uuid, (v_ids ->> l.ingredient_id::text)::uuid
      from public.recipe_step_ingredient l
      join public.recipe_step s on s.id = l.step_id and s.recipe_id = v_recipe
     where v_ids ? l.step_id::text and v_ids ? l.ingredient_id::text;

    if v_same_steps then
      insert into public.recipe_step_dependency (before_id, after_id, origin)
      select (v_ids ->> d.before_id::text)::uuid, (v_ids ->> d.after_id::text)::uuid, d.origin
        from public.recipe_step_dependency d
        join public.recipe_step s on s.id = d.after_id and s.recipe_id = v_recipe;
    else
      insert into public.recipe_step_dependency (before_id, after_id, origin)
      select chain.before_id, chain.id, 'defaut'
        from (select s.id, lag(s.id) over (order by s.ordinal) as before_id
                from public.recipe_step s where s.recipe_id = v_copy) chain
       where chain.before_id is not null;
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
       set ordinal = step.rank, text = step.text, load_type = step.load_type,
           duration_min = case when private.minutes_ecrites(s.duration_min) is not distinct from step.minutes
                               then s.duration_min else step.minutes end,
           time_origin = step.time_origin, scale_rule = step.scale_rule, appliance_type = step.appliance_type,
           temperature_c = step.temperature_c, needs_check = coalesce(step.needs_check, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, load_type text, minutes numeric, time_origin text, scale_rule text,
             appliance_type text, temperature_c int, needs_check boolean)
     where s.id = step.id and s.recipe_id = v_recipe;
    insert into public.recipe_step (recipe_id, ordinal, text, load_type, duration_min, time_origin, scale_rule,
                                    appliance_type, temperature_c, needs_check)
    select v_recipe, step.rank, step.text, step.load_type, step.minutes, step.time_origin, step.scale_rule,
           step.appliance_type, step.temperature_c, coalesce(step.needs_check, false)
      from jsonb_to_recordset(v_steps) as step(
             id uuid, rank int, text text, load_type text, minutes numeric, time_origin text, scale_rule text,
             appliance_type text, temperature_c int, needs_check boolean)
     where not exists (select 1 from public.recipe_step s where s.id = step.id and s.recipe_id = v_recipe);

    if not v_same_steps then
      delete from public.recipe_step_dependency d
       using public.recipe_step s
       where s.id = d.after_id and s.recipe_id = v_recipe;
      insert into public.recipe_step_dependency (before_id, after_id, origin)
      select chain.before_id, chain.id, 'defaut'
        from (select s.id, lag(s.id) over (order by s.ordinal) as before_id
                from public.recipe_step s where s.recipe_id = v_recipe) chain
       where chain.before_id is not null;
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
