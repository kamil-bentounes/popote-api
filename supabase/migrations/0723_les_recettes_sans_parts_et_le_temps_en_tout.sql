-- ═══════════════════════════════════════════════════════════════════════════
-- 0723 · LES RECETTES SANS PARTS SE TAISENT, LE MENU LIT LE TEMPS EN TOUT (spec Cuisiner § 6.2, § 7.1)
--
-- Deux écarts vus au test total de l'essai.
--
-- 1. Huit recettes du catalogue hérité n'écrivent pas leurs parts : leur fiche ne se lit que telle qu'elle est
--    écrite, aucun menu ne les prend (0662 exige des parts), et pourtant la liste et la recherche de l'assistant les
--    montraient. Décision (superviseur, 14/12) : les cacher des listes, des recherches et des propositions, sans les
--    effacer. `public.cuisiner_recettes` et `public.ia_lit_recettes` ne rendent plus une recette du catalogue sans
--    parts ; une recette du foyer reste visible (il peut la compléter), et la fiche s'ouvre toujours par son
--    identifiant (une semaine, une session ou une part qui la cite la lit encore).
--
-- 2. « Prête en 20 min » au plus proposait une terrine de 3 h 16 (4 min pour toi, 2 h de bain-marie, 1 h au
--    frais) : `cuisiner_entrees_du_menu` ne rendait qu'un temps, `active_time_min`, qui servait au filtre de temps
--    du menu et à la raison « Prête en N min ». La spec (§ 6.2) dit « Prête en N min » : le temps en tout de la
--    fiche (§ 4.3), du premier geste à la fin de la dernière étape, cuisinée seule.
--    - `recipe.in_all_min` tient ce temps à la recette écrite, la règle de `recipe_times` (`_cooked_alone`,
--      `domain/recipes/servings.py`) : chaque étape arrondie à la minute (une au moins), dans l'ordre de ses arcs
--      (sans arc, après l'étape précédente) ; la personne prend, parmi les étapes prêtes, celle qui peut commencer
--      le plus tôt, puis la première de la recette ; une étape « sans toi » ne l'occupe pas. Nulle quand on ne sait
--      pas : sans étape, une étape sans nature ou sans durée, ou des arcs en boucle. `tg_recipe_agrege` la recalcule
--      à chaque écriture d'une étape, et `tg_recette_version_par_ses_arcs` à chaque écriture d'un arc.
--    - `cuisiner_entrees_du_menu` rend `ready` : ce temps, ou à défaut le temps total écrit par la source ; et
--      `minutes` (le poids du temps, « Jamais essayée, N min pour toi ») lit d'abord `for_you_min`, comme la tuile
--      et la fiche (0721).
--    Le filtre « Rapide » de la liste reste « 20 min pour toi au plus » (spec § 7.1).
--
-- VERROUS : `access exclusive` sur `recipe` le temps d'ajouter la colonne et de suspendre deux déclencheurs, puis
--   une écriture de chaque recette qui a des étapes (environ 1 400, moins d'une seconde) ; `lock_timeout` de 3 s.
--   Le rattrapage suspend la garde de la classe B (elle marquerait chaque recette « corrigée par un foyer ») et la
--   version de la fiche (le temps en tout n'y change rien : une correction en cours ne doit pas devenir périmée).
-- DROITS : `private.temps_en_tout` et `private.tg_recette_version_par_ses_arcs`, à personne ; les trois fonctions
--   publiques, `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : une colonne qu'elle ne lit ni n'écrit, mêmes signatures, mêmes colonnes
--   rendues, une clé neuve (`ready`) qu'elle ignore ; elle ne voit plus les huit recettes sans parts.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_recettes` de 0721, `public.ia_lit_recettes` de 0662,
--   `public.cuisiner_entrees_du_menu` de 0720, `public.tg_recipe_agrege` de 0721 et
--   `private.tg_recette_version_par_ses_arcs` de 0260 (`create or replace`, avec leurs `revoke` et `grant`) ; puis
--   `alter table public.recipe drop column in_all_min;` et `drop function private.temps_en_tout(uuid);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1 · Le temps en tout ────────────────────────────────────────────────────
alter table public.recipe add column in_all_min numeric check (in_all_min > 0);

/* `_cooked_alone` de `domain/recipes/servings.py`, à la recette écrite : `round` arrondit la demie vers le haut, comme
   `rounded_minutes`. Les étapes sont numérotées de 1 à n dans l'ordre de la recette ; `v_parents[i]` liste celles
   que l'étape i attend. */
create function private.temps_en_tout(p_recipe uuid)
returns numeric
language plpgsql
stable
set search_path = ''
as $$
declare
  v_minutes int[];
  v_occupying boolean[];
  v_parents jsonb[];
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
    select s.id, s.load_type, s.duration_min, row_number() over (order by s.ordinal)::int as position
      from public.recipe_step s
     where s.recipe_id = p_recipe
  )
  select array_agg(greatest(1, round(s.duration_min))::int order by s.position),
         array_agg(s.load_type in ('actif', 'bloquant') order by s.position),
         array_agg(coalesce(
                     (select jsonb_agg(b.position order by b.position)
                        from public.recipe_step_dependency d
                        join steps b on b.id = d.before_id
                       where d.after_id = s.id),
                     case when s.position = 1 then '[]'::jsonb else jsonb_build_array(s.position - 1) end)
                   order by s.position),
         count(*)
    into v_minutes, v_occupying, v_parents, v_count
    from steps s
  having bool_and(s.load_type is not null and s.duration_min is not null);
  if coalesce(v_count, 0) = 0 then
    return null;
  end if;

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
      v_start := case when v_occupying[v_step] then greatest(v_ready, v_cook_free) else v_ready end;
      if v_best is null or v_start < v_best_start then
        v_best := v_step;
        v_best_start := v_start;
      end if;
    end loop;
    if v_best is null then
      return null;
    end if;
    v_ends[v_best] := v_best_start + v_minutes[v_best];
    if v_occupying[v_best] then
      v_cook_free := v_ends[v_best];
    end if;
  end loop;
  return (select max(e) from unnest(v_ends) e);
end $$;
revoke all on function private.temps_en_tout(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* 0721, plus `in_all_min`. */
create or replace function public.tg_recipe_agrege()
returns trigger language plpgsql security definer set search_path = public as $$
declare r uuid := coalesce(new.recipe_id, old.recipe_id);
begin
  update public.recipe set
    active_time_min = (
      select nullif(sum(case
               when load_type in ('actif', 'bloquant')
                 then greatest(coalesce(duration_min, 0), coalesce(gesture_min, 0))
               else coalesce(gesture_min, 0)
             end), 0)
      from public.recipe_step where recipe_id = r),
    for_you_min = private.temps_pour_toi(r),
    in_all_min = private.temps_en_tout(r),
    appliances = (
      select coalesce(array_agg(distinct appliance_type), '{}')
      from public.recipe_step
      where recipe_id = r and appliance_type is not null),
    step_count = (select count(*) from public.recipe_step where recipe_id = r)
  where id = r;
  return null;
end $$;

/* 0260, plus `in_all_min` : un arc change l'ordre des étapes, donc le temps en tout. La même écriture avance la
   version une seule fois. Un arc supprimé avec son étape ne trouve plus l'étape : le recalcul de
   `tg_recipe_agrege` sur l'étape suffit. */
create or replace function private.tg_recette_version_par_ses_arcs()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.recipe r set version = r.version + 1, in_all_min = private.temps_en_tout(r.id)
  where r.id in (select s.recipe_id from public.recipe_step s where s.id in (old.after_id, new.after_id));
  return null;
end;
$$;
revoke all on function private.tg_recette_version_par_ses_arcs()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

alter table public.recipe disable trigger class_b_guard;
alter table public.recipe disable trigger recipe_version;
update public.recipe r set in_all_min = t.minutes
  from (select id, private.temps_en_tout(id) as minutes from public.recipe) t
 where t.id = r.id and t.minutes is not null;
alter table public.recipe enable trigger recipe_version;
alter table public.recipe enable trigger class_b_guard;

-- ── 2 · Le menu : 0720, plus `ready`, et `minutes` lit d'abord `for_you_min` ──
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
           ceil(coalesce(r.for_you_min, r.active_time_min, r.total_time_min, 0))::int as minutes,
           ceil(coalesce(r.in_all_min, r.total_time_min, r.for_you_min, r.active_time_min, 0))::int as ready,
           n.protein_g, n.kcal,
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
           'minutes', o.minutes, 'ready', o.ready, 'protein_g', o.protein_g, 'kcal', o.kcal, 'liked', o.liked,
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

revoke all on function public.cuisiner_entrees_du_menu(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_entrees_du_menu(uuid) to authenticated;

-- ── 3 · La liste : 0721, sans les recettes du catalogue sans parts ─────────
create or replace function public.cuisiner_recettes(p_query text, p_filters text[], p_after jsonb, p_limit int)
returns table (id uuid, title text, image_url text, active_time_min numeric, kcal numeric, protein_g numeric,
               freezable boolean, missing_count int, origin text, own boolean, sort_key jsonb, has_more boolean)
language plpgsql stable security invoker set search_path = '' set plan_cache_mode = force_generic_plan
as $$
#variable_conflict use_column
declare
  v_household constant uuid := public.current_household();
  v_filters constant text[] := coalesce(p_filters, '{}');
  v_words text[];
  v_search boolean;
  v_uuid constant text := '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$';
begin
  if p_limit is null or p_limit not between 1 and 10 then
    raise exception 'une page compte de 1 à 10 recettes' using errcode = 'invalid_parameter_value';
  end if;
  if char_length(p_query) > 100 then
    raise exception 'une recherche tient en 100 caractères' using errcode = 'invalid_parameter_value';
  end if;
  if exists (select 1 from unnest(v_filters) f
              where f is null
                 or f not in ('quick', 'protein', 'freezable', 'with_fridge', 'never_cooked', 'liked', 'mine')) then
    raise exception 'filtre inconnu' using errcode = 'invalid_parameter_value';
  end if;
  v_words := array(select distinct w from unnest(string_to_array(public.nom_cherchable(p_query), ' ')) w
                    where w <> '');
  v_search := cardinality(v_words) > 0;
  if p_after is not null and not coalesce(
       jsonb_typeof(p_after -> 'title') = 'string' and (p_after ->> 'id') ~ v_uuid
       and case when v_search then jsonb_typeof(p_after -> 'relevance') = 'number'
                else jsonb_typeof(p_after -> 'bucket') = 'number' and jsonb_typeof(p_after -> 'untimed') = 'boolean'
                     and jsonb_typeof(p_after -> 'time') = 'number' end, false) then
    raise exception 'curseur invalide' using errcode = 'invalid_parameter_value';
  end if;

  return query
  with pantry as (
    select s.food_id, sum(s.quantity) as grams, bool_and(coalesce(s.unit = 'g' and s.quantity is not null, false))
             as all_grams
      from public.stock_item s
     where 'with_fridge' = any(v_filters) and s.household_id = v_household and s.food_id is not null
     group by s.food_id
  ),
  visible as (
    select r.id, r.title, r.image_url, r.for_you_min as active_time_min, r.freezable, r.origin,
           r.owner_household_id is not null as own, n.kcal, n.protein_g, preference.kind as preference,
           not exists (select 1 from public.cook_session_recipe sr join public.cook_session s on s.id = sr.session_id
                        where sr.recipe_id = r.id and sr.dropped_at is null and s.state = 'stored'
                          and s.household_id = v_household)
           and not exists (select 1 from public.portion p
                            where p.household_id = v_household and p.recipe_id = r.id and p.source = 'session')
             as never_cooked,
           (select count(*) from unnest(v_words) w where strpos(r.comparable_title, w) > 0)
             as relevance
      from public.recipe r
      left join public.recipe_nutrition n on n.recipe_id = r.id
      left join public.recipe_preference preference
             on preference.household_id = v_household and preference.recipe_id = r.id
     where (r.owner_household_id = v_household or (r.owner_household_id is null and r.yield_servings >= 1))
       and not exists (select 1 from public.household_recipe_override o
                        where o.household_id = v_household and o.catalogue_recipe_id = r.id)
       and (preference.kind is distinct from 'never' or 'mine' = any(v_filters))
       and ('mine' <> all(v_filters) or r.owner_household_id = v_household)
       and ('quick' <> all(v_filters) or r.for_you_min <= 20)
       and ('protein' <> all(v_filters) or n.protein_g_min >= 30)
       and ('freezable' <> all(v_filters) or r.freezable is true)
       and ('liked' <> all(v_filters) or preference.kind = 'like')
       and not exists (
         select 1 from unnest(v_words) w
          where strpos(r.comparable_title, w) = 0
            and not exists (select 1 from public.recipe_ingredient i
                             where i.recipe_id = r.id and strpos(i.comparable_text, w) > 0))
  ),
  fridge as (
    select i.recipe_id, count(*) as counted,
           count(*) filter (where p.food_id is null
                               or (i.unit in ('mg', 'g', 'kg') and i.qty is not null and p.all_grams
                                   and p.grams < i.qty * case i.unit when 'mg' then 0.001
                                                                     when 'kg' then 1000 else 1 end)) as missing
      from public.recipe_ingredient i
      left join public.food f on f.id = i.food_id
      left join pantry p on p.food_id = i.food_id
     where 'with_fridge' = any(v_filters) and i.food_id is not null
       and case when i.state is not null then i.state not in ('seasoning', 'not_recognized')
                else i.unit is distinct from 'pincée'
                     and (i.grams_reference is not null or f.ciqual_subgroup is null
                          or f.ciqual_subgroup not in ('sels', 'épices', 'herbes')) end
     group by i.recipe_id
  ),
  keyed as (
    select v.*, fridge.missing,
           case when v.preference = 'like' then 0 when v.never_cooked then 1 else 2 end as bucket,
           v.active_time_min is null as untimed,
           case when v_search then -v.relevance
                else case when v.preference = 'like' then 0 when v.never_cooked then 1 else 2 end end as key_rank,
           case when v_search then 0 else (v.active_time_min is null)::int end as key_untimed,
           case when v_search then 0 else coalesce(v.active_time_min, 0) end as key_time,
           coalesce(v.title, '') as key_title
      from visible v
      left join fridge on fridge.recipe_id = v.id
     where ('never_cooked' <> all(v_filters) or v.never_cooked)
       and ('with_fridge' <> all(v_filters) or (fridge.counted > 0 and fridge.missing <= 2))
  ),
  page as (
    select k.*
      from keyed k
     where p_after is null
        or (k.key_rank, k.key_untimed, k.key_time, k.key_title, k.id) > (
             case when v_search then -(p_after ->> 'relevance')::numeric else (p_after ->> 'bucket')::numeric end,
             case when v_search then 0 else (p_after ->> 'untimed')::boolean::int end,
             case when v_search then 0 else (p_after ->> 'time')::numeric end,
             p_after ->> 'title',
             (p_after ->> 'id')::uuid)
     order by k.key_rank, k.key_untimed, k.key_time, k.key_title, k.id
     limit p_limit + 1
  ),
  counted as (
    select page.*, row_number() over (order by page.key_rank, page.key_untimed, page.key_time, page.key_title, page.id)
             as position,
           count(*) over () > p_limit as more
      from page
  )
  select c.id, c.title, c.image_url, c.active_time_min, c.kcal, c.protein_g, c.freezable,
         case when 'with_fridge' = any(v_filters) then c.missing::int end, c.origin, c.own,
         case when v_search then jsonb_build_object('relevance', c.relevance, 'title', c.key_title, 'id', c.id)
              else jsonb_build_object('bucket', c.bucket, 'untimed', c.untimed, 'time', c.key_time,
                                      'title', c.key_title, 'id', c.id) end,
         c.more
    from counted c
   where c.position <= p_limit
   order by c.position;
end $$;

revoke all on function public.cuisiner_recettes(text, text[], jsonb, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_recettes(text, text[], jsonb, integer) to authenticated;

-- ── 4 · La recherche de l'assistant : 0662, sans les recettes du catalogue sans parts ──
create or replace function public.ia_lit_recettes(p_query text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with demande as (
    select private.ia_recherche_lisible(p_query) as recherche, private.ia_allergies_du_contexte() as allergies,
           (private.ia_gouts_du_contexte() ->> 'vegetarian')::boolean as vegetarien
  ), trouvees as (
    select r.id, r.title, r.yield_servings, r.total_time_min, r.plannable,
           extensions.word_similarity(d.recherche, public.nom_comparable(r.title)) as proximite
      from public.recipe r, demande d
     where (r.owner_household_id is not null or r.yield_servings >= 1)
       and (to_tsvector('french', public.nom_comparable(r.title)) @@ plainto_tsquery('french', d.recherche)
            or d.recherche operator(extensions.<%) public.nom_comparable(r.title))
       and not exists (select from public.recipe_ingredient i
                         left join public.food_allergen a on a.food_id = i.food_id
                        where i.recipe_id = r.id and d.allergies <> '{}'
                          and (a.food_id is null or not private.aliment_sur(i.state, i.confidence)
                               or a.contains && d.allergies or a.unverifiable && d.allergies))
       and not (d.vegetarien
                and (private.aliment_avec_chair(r.title, null)
                     or exists (select from public.recipe_ingredient i
                                  left join public.food f on f.id = i.food_id
                                 where i.recipe_id = r.id
                                   and (private.aliment_avec_chair(f.name, f.ciqual_subgroup)
                                        or private.aliment_avec_chair(i.raw_text, null)))))
  )
  select jsonb_build_object(
           'recipes', coalesce((select jsonb_agg(jsonb_build_object('id', b.id, 'title', left(b.title, 80),
                                                                    'servings', b.yield_servings,
                                                                    'total_time', round(b.total_time_min)::int,
                                                                    'plannable', b.plannable)
                                                 order by b.proximite desc, b.title, b.id)
                                  from (select * from trouvees order by proximite desc, title, id limit 10) b),
                               '[]'::jsonb),
           'total', (select count(*)::int from trouvees))
$$;

revoke all on function public.ia_lit_recettes(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_lit_recettes(text) to authenticated;
