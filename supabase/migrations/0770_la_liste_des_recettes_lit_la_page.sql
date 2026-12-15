-- ═══════════════════════════════════════════════════════════════════════════
-- 0770 · LA LISTE DES RECETTES LIT SA PAGE, PAS LE CATALOGUE (Cuisiner R12 ; issue #1240)
--
-- Mesuré sur l'essai le 15/12/2026 (`ops/mesure_recettes.py`, 1 426 recettes de plus que son catalogue) : « Avec mon
-- frigo » 181,8 ms au p95 côté base, la recherche 120,4 ms, pour une borne de 100 ms. `cuisiner_recettes` tourne en
-- plan générique (`force_generic_plan`) : le planificateur ne connaît ni les filtres ni les mots, et il a choisi des
-- boucles imbriquées là où la page ne garde que 10 recettes :
-- 1. la nutrition de chaque recette visible, jointe avant la page, sondée une à une, chaque sonde payant la RLS de
--    `recipe_nutrition` (une sonde de `recipe` de plus) : 1 406 sondes de chaque table pour une page de 10 ;
-- 2. « Avec mon frigo » : le stock et les assaisonnements rejoints à chaque ligne de recette ;
-- 3. la recherche : pour chaque mot et chaque recette, ses lignes cherchées par l'index, chacune sous la RLS de
--    `recipe_ingredient` (1 469 sondes des lignes et 3 191 de `recipe` pour « aliment 7 »).
--
-- Le remède, à résultats égaux (les mêmes lignes rendues, dans le même ordre, sur le volume de la mesure) :
-- 1. la nutrition n'est lue que pour la page ; le filtre « Protéiné » la demande par `exists`. Les recettes du
--    catalogue que le foyer a remplacées par sa copie se lisent avant la requête : sans la nutrition jointe, le
--    plan générique sondait `household_recipe_override` à chaque recette ;
-- 2. le frigo se calcule avant la requête, en trois tables de correspondance (`jsonb`) : le stock du foyer, les
--    assaisonnements, puis les manquants de chaque recette, que la liste lit par clé ;
-- 3. `recipe.comparable_ingredients` tient les textes comparables de ses lignes (`recipe_ingredient.comparable_text`,
--    0721) joints par une espace : un mot cherché trouve sa recette sans lire ses lignes. `nom_cherchable` ramène tout
--    blanc à une espace et les mots cherchés sont coupés aux espaces : un mot ne tient jamais à cheval sur deux
--    lignes. Le déclencheur `recipe_comparable_ingredients` la recalcule à chaque écriture de la recette ; chaque
--    écriture d'une ligne en est une (`recipe_ingredient_version`, 0260). Il la recalcule aussi quand un foyer
--    l'écrit : sinon il ferait trouver une recette du catalogue, qu'il peut modifier, par un mot qu'elle ne contient
--    pas, chez tous les foyers. Deux écritures concurrentes de lignes d'une recette s'attendent sur sa ligne : la
--    seconde la recalcule après la première validée.
--    Une migration qui change l'expression de `comparable_text` doit recalculer `comparable_ingredients` : réécrire
--    une colonne générée ne déclenche rien.
-- Une page sonde désormais chaque table au plus une fois par recette montrée
-- (`tests/integration/test_recettes_perf.py`).
--
-- VERROUS : `access exclusive` sur `recipe` le temps d'ajouter la colonne (sans réécriture : son défaut est une
--   constante) et de suspendre deux déclencheurs, puis une écriture de chaque recette qui a des lignes (environ
--   1 400, moins d'une seconde) ; `lock_timeout` de 3 s. Le rattrapage suspend la garde de la classe B (elle
--   marquerait chaque recette « corrigée par un foyer ») et la version de la fiche (ses lignes n'ont pas changé :
--   une correction en cours ne doit pas devenir périmée).
-- DROITS : la colonne suit ceux de `recipe` (la liste la lit sous la RLS de l'appelant ; une écriture est
--   recalculée) ; `private.ingredients_comparables` et `private.tg_recette_ingredients_comparables`, à personne ;
--   `public.cuisiner_recettes`, `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : une colonne qu'elle ne lit ni n'écrit, la même fonction (mêmes paramètres,
--   mêmes colonnes rendues).
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_recettes` de 0723 (avec ses `revoke` et `grant`) ; puis
--   `drop trigger recipe_comparable_ingredients on public.recipe;`,
--   `drop function private.tg_recette_ingredients_comparables();`,
--   `drop function private.ingredients_comparables(uuid);` et
--   `alter table public.recipe drop column comparable_ingredients;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1 · Les ingrédients cherchables, sur la recette ─────────────────────────
alter table public.recipe add column comparable_ingredients text not null default '';

create function private.ingredients_comparables(p_recipe uuid)
returns text
language sql
stable
set search_path = ''
as $$
  select coalesce(string_agg(i.comparable_text, ' ' order by i.ordinal), '')
    from public.recipe_ingredient i
   where i.recipe_id = p_recipe
$$;
revoke all on function private.ingredients_comparables(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* `security definer` : toutes les lignes de la recette, quel que soit celui qui l'écrit. */
create function private.tg_recette_ingredients_comparables()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  new.comparable_ingredients := private.ingredients_comparables(new.id);
  return new;
end;
$$;
revoke all on function private.tg_recette_ingredients_comparables()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

alter table public.recipe disable trigger class_b_guard;
alter table public.recipe disable trigger recipe_version;
update public.recipe r set comparable_ingredients = private.ingredients_comparables(r.id)
 where exists (select 1 from public.recipe_ingredient i where i.recipe_id = r.id);
alter table public.recipe enable trigger recipe_version;
alter table public.recipe enable trigger class_b_guard;

create trigger recipe_comparable_ingredients before insert or update on public.recipe
  for each row execute function private.tg_recette_ingredients_comparables();

-- ── 2 · La liste : le corps de 0723, la page lue seule ─────────────────────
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
  v_pantry jsonb;
  v_seasonings jsonb;
  v_fridge jsonb;
  v_replaced jsonb;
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

  /* Lues une fois : en plan générique, la liste les sondait à chaque recette. */
  v_replaced := coalesce((select jsonb_object_agg(o.catalogue_recipe_id::text, true)
                            from public.household_recipe_override o
                           where o.household_id = v_household), '{}');
  /* Calculés une fois, lus par clé : en plan générique, une jointure les reprenait à chaque ligne de recette. Le stock
     d'un aliment vaut null quand une de ses unités n'est pas le gramme : on ne sait pas s'il suffit. */
  if 'with_fridge' = any(v_filters) then
    v_pantry := coalesce((select jsonb_object_agg(s.food_id::text, case when s.all_grams then s.grams end)
                            from (select food_id, sum(quantity) as grams,
                                         bool_and(coalesce(unit = 'g' and quantity is not null, false)) as all_grams
                                    from public.stock_item
                                   where household_id = v_household and food_id is not null
                                   group by food_id) s), '{}');
    v_seasonings := coalesce((select jsonb_object_agg(f.id::text, true) from public.food f
                               where f.ciqual_subgroup in ('sels', 'épices', 'herbes')), '{}');
    v_fridge := coalesce((
      select jsonb_object_agg(counted.recipe_id::text, counted.missing)
        from (select i.recipe_id,
                     count(*) filter (where not (v_pantry ? i.food_id::text)
                                         or (i.unit in ('mg', 'g', 'kg') and i.qty is not null
                                             and (v_pantry ->> i.food_id::text)::numeric
                                                 < i.qty * case i.unit when 'mg' then 0.001 when 'kg' then 1000
                                                                       else 1 end)) as missing
                from public.recipe_ingredient i
               where i.food_id is not null
                 and case when i.state is not null then i.state not in ('seasoning', 'not_recognized')
                          else i.unit is distinct from 'pincée'
                               and (i.grams_reference is not null or not (v_seasonings ? i.food_id::text)) end
               group by i.recipe_id) counted
       where counted.missing <= 2), '{}');
  end if;

  return query
  with visible as (
    select r.id, r.title, r.image_url, r.for_you_min as active_time_min, r.freezable, r.origin,
           r.owner_household_id is not null as own, preference.kind as preference,
           not exists (select 1 from public.cook_session_recipe sr join public.cook_session s on s.id = sr.session_id
                        where sr.recipe_id = r.id and sr.dropped_at is null and s.state = 'stored'
                          and s.household_id = v_household)
           and not exists (select 1 from public.portion p
                            where p.household_id = v_household and p.recipe_id = r.id and p.source = 'session')
             as never_cooked,
           (select count(*) from unnest(v_words) w where strpos(r.comparable_title, w) > 0)
             as relevance
      from public.recipe r
      left join public.recipe_preference preference
             on preference.household_id = v_household and preference.recipe_id = r.id
     where (r.owner_household_id = v_household or (r.owner_household_id is null and r.yield_servings >= 1))
       and not (v_replaced ? r.id::text)
       and (preference.kind is distinct from 'never' or 'mine' = any(v_filters))
       and ('mine' <> all(v_filters) or r.owner_household_id = v_household)
       and ('quick' <> all(v_filters) or r.for_you_min <= 20)
       and ('protein' <> all(v_filters)
            or exists (select 1 from public.recipe_nutrition n where n.recipe_id = r.id and n.protein_g_min >= 30))
       and ('freezable' <> all(v_filters) or r.freezable is true)
       and ('liked' <> all(v_filters) or preference.kind = 'like')
       and ('with_fridge' <> all(v_filters) or v_fridge ? r.id::text)
       and not exists (select 1 from unnest(v_words) w
                        where strpos(r.comparable_title, w) = 0 and strpos(r.comparable_ingredients, w) = 0)
  ),
  keyed as (
    select v.*, (v_fridge ->> v.id::text)::int as missing,
           case when v.preference = 'like' then 0 when v.never_cooked then 1 else 2 end as bucket,
           v.active_time_min is null as untimed,
           case when v_search then -v.relevance
                else case when v.preference = 'like' then 0 when v.never_cooked then 1 else 2 end end as key_rank,
           case when v_search then 0 else (v.active_time_min is null)::int end as key_untimed,
           case when v_search then 0 else coalesce(v.active_time_min, 0) end as key_time,
           coalesce(v.title, '') as key_title
      from visible v
     where ('never_cooked' <> all(v_filters) or v.never_cooked)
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
  select c.id, c.title, c.image_url, c.active_time_min, n.kcal, n.protein_g, c.freezable,
         case when 'with_fridge' = any(v_filters) then c.missing::int end, c.origin, c.own,
         case when v_search then jsonb_build_object('relevance', c.relevance, 'title', c.key_title, 'id', c.id)
              else jsonb_build_object('bucket', c.bucket, 'untimed', c.untimed, 'time', c.key_time,
                                      'title', c.key_title, 'id', c.id) end,
         c.more
    from counted c
    -- la nutrition de la page seule
    left join public.recipe_nutrition n on n.recipe_id = c.id
   where c.position <= p_limit
   order by c.position;
end $$;

revoke all on function public.cuisiner_recettes(text, text[], jsonb, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_recettes(text, text[], jsonb, integer) to authenticated;
