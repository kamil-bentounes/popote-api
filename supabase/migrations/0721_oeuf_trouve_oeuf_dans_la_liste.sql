-- ═══════════════════════════════════════════════════════════════════════════
-- 0721 · « OEUF » TROUVE « ŒUF » DANS LA LISTE DES RECETTES (spec Cuisiner § 7.1 ; issue #1181)
--
-- Le catalogue écrit « Bœuf » et « Boeuf », « œufs » et « oeufs » : la recette copiée d'un site garde son
-- orthographe. `public.nom_comparable` (0124) ôte accents et casse, mais garde les ligatures : « oeuf » ne trouvait
-- que les « oeuf », et « œuf » que les « œuf ».
--
-- `public.nom_cherchable` : le nom comparable, ligatures écrites en deux lettres (« œ » en « oe », « æ » en « ae »),
-- comme le référentiel des aliments les écrit (`api/food_references.py`). La liste s'en sert des deux côtés : les
-- colonnes `recipe.comparable_title` et `recipe_ingredient.comparable_text` (0503), recalculées ici, et les mots
-- cherchés par `public.cuisiner_recettes` (le corps de 0503, seule la ligne de `v_words` change).
-- `nom_comparable` ne change pas : des index d'unicité en dépendent (un aliment du foyer, une habitude), et deux noms
-- qu'il distinguait aujourd'hui (« Œuf » et « Oeuf ») pourraient s'y heurter.
--
-- VERROUS : `access exclusive` sur `recipe` puis `recipe_ingredient` le temps de recalculer leur colonne (environ
--   1 400 et 14 000 lignes, comme 0503 : moins d'une seconde) ; `lock_timeout` de 3 s, la migration échoue plutôt
--   que d'attendre.
-- COMPATIBLE avec l'appli en ligne : deux colonnes que l'appli ne lit ni n'écrit, et la même fonction (mêmes
--   paramètres, mêmes colonnes rendues).
-- RETOUR ARRIÈRE : rejouer le `create or replace function public.cuisiner_recettes` de 0503, puis
--   `alter table public.recipe alter column comparable_title set expression as
--      (public.nom_comparable(coalesce(title, '')));`,
--   `alter table public.recipe_ingredient alter column comparable_text set expression as
--      (public.nom_comparable(raw_text));` et `drop function public.nom_cherchable(text);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

/* Le nom comparable de 0124, ligatures écrites en deux lettres. Après `lower` : « Œ » y est déjà « œ ».
   `immutable`, comme `nom_comparable` : une colonne générée l'exige. */
create function public.nom_cherchable(t text)
 returns text
 language sql
 immutable parallel safe
 set search_path to 'pg_catalog'
as $$
  select replace(replace(public.nom_comparable(t), 'œ', 'oe'), 'æ', 'ae')
$$;

alter table public.recipe
  alter column comparable_title set expression as (public.nom_cherchable(coalesce(title, '')));
alter table public.recipe_ingredient
  alter column comparable_text set expression as (public.nom_cherchable(raw_text));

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
    select r.id, r.title, r.image_url, r.active_time_min, r.freezable, r.origin,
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
     where (r.owner_household_id is null or r.owner_household_id = v_household)
       and not exists (select 1 from public.household_recipe_override o
                        where o.household_id = v_household and o.catalogue_recipe_id = r.id)
       and (preference.kind is distinct from 'never' or 'mine' = any(v_filters))
       and ('mine' <> all(v_filters) or r.owner_household_id = v_household)
       and ('quick' <> all(v_filters) or r.active_time_min <= 20)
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
