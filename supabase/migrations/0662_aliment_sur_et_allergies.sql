-- ═══════════════════════════════════════════════════════════════════════════
-- 0662 · UN ALIMENT RECONNU SANS CERTITUDE NE GARANTIT AUCUNE ALLERGIE (issue #1150)
--
-- Le menu proposé (`cuisiner_entrees_du_menu`, 0621) et la recherche de l'assistant (`ia_lit_recettes`, 0620) lisaient
-- les allergènes de l'aliment reconnu sur chaque ligne, sans regarder si la reconnaissance était sûre. Une ligne
-- « à confirmer » se fiait donc à un aliment peut-être faux : « beurre de cajou » reconnu « Beurre » passait pour un
-- foyer allergique aux fruits à coque. Ne pas savoir vaut refus (spec Cuisiner § 6.2, comme l'invention) : la ligne
-- compte comme une ligne qu'on ne peut pas vérifier.
--
-- 1. `private.aliment_sur(état, confiance)` : la règle unique, celle de l'écran (`domain/recipes/quantity.py`).
--    L'état écrit sur la ligne prime : la personne a dit l'aliment (reconnu, combien, assaisonnement, sans quantité)
--    ou non (à confirmer, pas reconnu). Sans état écrit, l'aliment est sûr dès 0,80 de confiance ; une confiance
--    absente vaut 1, comme l'écran.
-- 2. `public.cuisiner_entrees_du_menu(uuid)` : 0621, plus `doubtful` sur chaque recette, aligné sur `foods`. L'aliment
--    douteux reste dans `foods` : le filtre « sans tel aliment » l'écarte toujours.
-- 3. `public.ia_lit_recettes(text)` : 0620, et une ligne douteuse écarte la recette quand le foyer a une allergie.
--
-- Pour un foyer qui a dit une allergie, les recettes héritées de l'ancienne appli, dont les lignes sont presque toutes
-- à confirmer, ne sont plus proposées tant que leurs lignes ne sont pas confirmées.
--
-- DROITS : `aliment_sur`, `authenticated` seul (la recherche est `security invoker`) ; les deux fonctions publiques
-- gardent `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; une clé neuve que le code d'avant ignore ; le menu et la
-- recherche ne font que rendre moins de recettes à un foyer qui a une allergie.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_entrees_du_menu(uuid)` de 0621 et `public.ia_lit_recettes(text)` de 0620
--   (`create or replace`, avec leurs `revoke` et `grant`) ; drop function private.aliment_sur(text, numeric);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. La règle ─────────────────────────────────────────────────────────────
create function private.aliment_sur(p_state text, p_confidence numeric) returns boolean
language sql immutable set search_path = '' as $$
  select case when p_state is null then coalesce(p_confidence, 1) >= 0.80
              else p_state in ('recognized', 'how_much', 'seasoning', 'no_quantity') end
$$;

-- ── 2. Les entrées du menu : 0621, plus `doubtful` ─────────────────────────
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
    select r.id, r.title, r.image_url is not null as pictured, r.yield_servings, r.appliances, r.freezable,
           ceil(coalesce(r.active_time_min, r.total_time_min, 0))::int as minutes, n.protein_g, n.kcal,
           preference.kind is not distinct from 'like' as liked
      from public.recipe r
      left join public.recipe_nutrition n on n.recipe_id = r.id
      left join public.recipe_preference preference
             on preference.household_id = v_household and preference.recipe_id = r.id
     where (r.owner_household_id is null or r.owner_household_id = v_household)
       and not exists (select 1 from public.household_recipe_override o
                        where o.household_id = v_household and o.catalogue_recipe_id = r.id)
       and r.plannable and r.yield_servings >= 1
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
           'appliances', to_jsonb(coalesce(o.appliances, '{}'::text[])), 'freezable', o.freezable,
           'minutes', o.minutes, 'protein_g', o.protein_g, 'kcal', o.kcal, 'liked', o.liked,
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

-- ── 3. La recherche de l'assistant : 0620, plus les lignes douteuses ───────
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
     where (to_tsvector('french', public.nom_comparable(r.title)) @@ plainto_tsquery('french', d.recherche)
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

revoke all on function private.aliment_sur(text, numeric), public.cuisiner_entrees_du_menu(uuid),
  public.ia_lit_recettes(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.aliment_sur(text, numeric), public.cuisiner_entrees_du_menu(uuid),
  public.ia_lit_recettes(text)
  to authenticated;
