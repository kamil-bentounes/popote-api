-- ═══════════════════════════════════════════════════════════════════════════
-- 0371 · LES BESOINS DES SESSIONS (plan Cuisiner, voie courses, C2b ; spec § 9.1)
--
-- `private.cuisiner_besoins(foyer, hypothèse)` : ce que chaque session active du foyer demande, une ligne par
-- (session, aliment, unité de la liste), avant le placard. La liste (C2c) répartit ensuite le placard dans l'ordre du
-- rang ; l'estimation d'un menu proposé (S6) passe une hypothèse.
--  - Sessions actives : `menu`, `shopping`, `ready`, et `cooking`, `paused`, `to_store` qui gardent leurs besoins
--    jusqu'au débit du placard (C7). Rang 0 pour la session en cuisine (une seule par foyer), puis 1, 2, … par
--    création parmi les autres : le placard sert d'abord celle qui cuisine.
--  - Une recette retenue, ni retirée ni disparue, du catalogue ou du foyer ; quantité × parts retenues ÷ parts de la
--    recette (une recette sans parts compte telle qu'elle est écrite, comme 0120).
--  - Unités de la liste (A19 : un besoin garde son unité d'origine) : une masse en `g`, un volume en `cl`, une pièce
--    (sans unité, ou `u`) en `piece` ; toute autre unité compte ses grammes de référence, sinon ses pièces (« 2 pots
--    de crème » sans poids connu : « Crème : 2 », plutôt qu'oubliée).
--  - Ne demandent rien : un ingrédient sans aliment (aucune fusion possible, A3), un assaisonnement, un ingrédient
--    sans quantité. L'état écrit (`state`) prime ; nul (tout le catalogue, A3), il se dérive comme
--    `domain/recipes/quantity.py` (`catalogue_weight`) : une pincée, ou une épice, un sel, une herbe sans poids.
--  - « Remplacer » : la quantité proposée remplace l'aliment dans sa recette, telle quelle (elle est déjà à l'échelle
--    du menu) ; un remplaçant disparu est ignoré. « On fait sans » retire l'aliment de la session, remplaçant
--    compris. « Je les ai » et « Garde-les » se jugent contre la liste (C2c), pas ici.
--  - L'hypothèse `{session_id, recipes: [{recipe_id, servings}]}` remplace les recettes de la session nommée, si
--    c'est une session active du foyer, sans rien écrire ; des parts hors des bornes d'une recette retenue (1 à 20)
--    ne demandent rien.
--
-- Écarts au plan (relecture A27, issue #565) : unités de la liste plutôt que des grammes partout (A19) ; contenant
-- sans poids compté en pièces ; l'hypothèse nomme sa session ; rang des sessions hors cuisine à partir de 1.
--
-- `security invoker`, appelée par les fonctions `security definer` de la liste et du menu : exécutable par aucun rôle
-- de l'application. Elle lit le foyer passé en paramètre, que ces fonctions tiennent de `current_household()`.
-- VERROUS : aucun, une lecture.
-- `private.cuisiner_en_unite_de_liste(quantité, unité)` : la table des mesures, que le placard lit aussi (C2c).
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function private.cuisiner_besoins(uuid, jsonb);
--   drop function private.cuisiner_en_unite_de_liste(numeric, text);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Une quantité dans l'unité de la liste ; aucune ligne pour une unité sans mesure (« pot », « boîte »).
create function private.cuisiner_en_unite_de_liste(p_amount numeric, p_unit text)
returns table (amount numeric, unit text)
language sql immutable set search_path = '' as $$
  select p_amount * measure.factor, measure.unit
    from (values ('mg', 0.001, 'g'), ('g', 1, 'g'), ('kg', 1000, 'g'),
                 ('ml', 0.1, 'cl'), ('cl', 1, 'cl'), ('dl', 10, 'cl'), ('l', 100, 'cl'),
                 ('u', 1, 'piece')) as measure (label, factor, unit)
   where measure.label = coalesce(p_unit, 'u')
$$;

create function private.cuisiner_besoins(p_household uuid, p_hypothese jsonb default null)
returns table (session_id uuid, rank int, food_id uuid, amount numeric, unit text, recipe_ids uuid[])
language sql stable set search_path = '' as $$
  with active as (
    select s.id, s.state in ('cooking', 'paused', 'to_store') as in_kitchen, s.created_at
      from public.cook_session s
     where s.household_id = p_household
       and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
  ),
  ranked as (
    select a.id,
           case when a.in_kitchen then 0
                else row_number() over (partition by a.in_kitchen order by a.created_at, a.id) end::int as rank
      from active a
  ),
  hypothesis as (
    select r.id as session_id
      from ranked r
     where r.id = (p_hypothese ->> 'session_id')::uuid
  ),
  menu as (
    select m.session_id, m.recipe_id, m.servings
      from public.cook_session_recipe m
      join ranked r on r.id = m.session_id
     where m.dropped_at is null
       and not exists (select 1 from hypothesis h where h.session_id = m.session_id)
    union all
    select h.session_id, (proposed ->> 'recipe_id')::uuid, (proposed ->> 'servings')::int
      from hypothesis h
     cross join jsonb_array_elements(p_hypothese -> 'recipes') proposed
     where (proposed ->> 'servings')::int between 1 and 20
  ),
  ingredient_needs as (
    select m.session_id, m.recipe_id, i.food_id, quantity.amount, quantity.unit
      from menu m
      join public.recipe r on r.id = m.recipe_id
                          and (r.owner_household_id is null or r.owner_household_id = p_household)
      join public.recipe_ingredient i on i.recipe_id = r.id
      join public.food f on f.id = i.food_id
      left join lateral private.cuisiner_en_unite_de_liste(i.qty, i.unit) measure on true
     cross join lateral (
       -- La première lecture qui donne une quantité : la mesure ou la pièce, les grammes de référence, le compte.
       select candidate.amount * m.servings / coalesce(r.yield_servings, m.servings) as amount, candidate.unit
         from (values (1, measure.amount, measure.unit),
                      (2, i.grams_reference, 'g'),
                      (3, i.qty, 'piece')) as candidate (priority, amount, unit)
        where candidate.amount > 0
        order by candidate.priority
        limit 1
     ) quantity
     where case when i.state is not null then i.state not in ('seasoning', 'no_quantity', 'not_recognized')
                else i.unit is distinct from 'pincée'
                     and (i.grams_reference is not null
                          or coalesce(f.ciqual_subgroup, '') not in ('sels', 'épices', 'herbes')) end
  ),
  substitutions as (
    select c.session_id, c.recipe_id, c.from_food_id, c.to_food_id, c.to_amount, c.to_unit
      from public.cook_substitution c
      join public.food f on f.id = c.to_food_id
     where exists (select 1 from ingredient_needs n
                    where n.session_id = c.session_id and n.recipe_id = c.recipe_id and n.food_id = c.from_food_id)
  ),
  needs as (
    select n.session_id, n.recipe_id, n.food_id, n.amount, n.unit
      from ingredient_needs n
     where not exists (select 1 from substitutions c
                        where c.session_id = n.session_id and c.recipe_id = n.recipe_id
                          and c.from_food_id = n.food_id)
    union all
    select c.session_id, c.recipe_id, c.to_food_id, c.to_amount, c.to_unit
      from substitutions c
  )
  select n.session_id, r.rank, n.food_id, sum(n.amount), n.unit, array_agg(distinct n.recipe_id order by n.recipe_id)
    from needs n
    join ranked r on r.id = n.session_id
   where not exists (select 1 from public.cook_need_override o
                      where o.session_id = n.session_id and o.food_id = n.food_id and o.mode = 'without')
   group by n.session_id, r.rank, n.food_id, n.unit
$$;

revoke all on function private.cuisiner_besoins(uuid, jsonb), private.cuisiner_en_unite_de_liste(numeric, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
