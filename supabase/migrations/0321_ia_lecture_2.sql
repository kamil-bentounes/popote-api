-- ═══════════════════════════════════════════════════════════════════════════
-- 0321 · CE QUE L'ASSISTANT LIT : LE FRIGO, LES COURSES, LES RECETTES, LES ALIMENTS (socle 0.5 IA, I5b)
--
-- Quatre lectures que les outils de l'assistant appelleront sous la session de la personne (`base.personne`) :
--  - `public.ia_lit_le_frigo(lieu)` : les plats en parts et les produits du foyer, par lieu ;
--  - `public.ia_lit_les_courses()` : ce qui reste à prendre sur la liste en cours ;
--  - `public.ia_lit_recettes(recherche)` : les recettes que la personne voit, trouvées comme on les dit ;
--  - `public.ia_lit_aliment(recherche)` : les aliments du foyer et ceux de la table de référence.
--
-- Ces données sont au foyer : la RLS les borne déjà, et le foyer courant est filtré en plus dans chaque requête (un
-- ancien foyer ne remonte pas). `security invoker`, aucun paramètre de personne ni de foyer. Comme en 0320, le JSON ne
-- porte ni prénom ni nom de foyer, ni prix ; les listes et les libellés sont bornés, un total dit ce qu'une liste
-- tronquée laisse de côté, et un libellé sort tel quel (au code de le délimiter). Une recette et un aliment rendent leur
-- identifiant : c'est ce qu'une proposition vise, et le code le remplace par un alias de tour avant le modèle.
--
-- Une recherche se fait comme on parle : sans accents ni majuscules (`nom_comparable`, 0124), au singulier ou au
-- pluriel (texte intégral `french`), avec une faute de frappe (trigrammes, `pg_trgm`, mot le plus proche à 0,6 au moins).
--
-- Le budget n'est pas ici : ses lectures pour l'assistant sont celles du plan Budget (`budget_lit_*`, C12), qui lit
-- tout le budget du foyer (décision du 13/11). Les courses liront `shopping_list` quand le plan Cuisiner la livrera
-- (A26) ; les habitudes s'ajouteront aux aliments avec I5c.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore, une extension, deux index sur
-- `recipe` et un sur `food` (création non `concurrently` : impossible en migration ; quelques milliers de lignes).
--
-- RETOUR ARRIÈRE :
--   drop function public.ia_lit_aliment(text), public.ia_lit_recettes(text), public.ia_lit_les_courses(),
--     public.ia_lit_le_frigo(text), private.ia_recherche_lisible(text), private.ia_lieu_lisible(text);
--   drop index public.recipe_title_search, public.recipe_title_trigram, public.food_name_trigram;
--   (l'extension `pg_trgm` reste : d'autres usages ont pu la prendre depuis.)
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create extension if not exists pg_trgm with schema extensions;

create index recipe_title_search on public.recipe using gin (to_tsvector('french', public.nom_comparable(title)));
create index recipe_title_trigram on public.recipe using gin (public.nom_comparable(title) extensions.gin_trgm_ops);
-- Le texte intégral de `food` a déjà son index (0263) ; sans celui-ci, une recherche parcourrait toute la table (200 ms).
create index food_name_trigram on public.food using gin (public.nom_comparable(name) extensions.gin_trgm_ops);

-- Le lieu demandé (`fridge`, `freezer`, `cupboard`), ou tous sans lieu donné.
create function private.ia_lieu_lisible(p_place text) returns text
language plpgsql immutable set search_path = pg_catalog as $$
begin
  if p_place is not null and p_place not in ('fridge', 'freezer', 'cupboard') then
    raise exception using errcode = '22023', message = 'ia_lieu_inconnu';
  end if;
  return p_place;
end $$;

-- La recherche, comparable aux noms indexés ; sans lettre ni chiffre, ou au-delà de 80 caractères, elle ne veut rien dire.
create function private.ia_recherche_lisible(p_query text) returns text
language plpgsql immutable set search_path = pg_catalog as $$
declare
  recherche text := public.nom_comparable(p_query);
begin
  if recherche is null or recherche !~ '[[:alnum:]]' or char_length(p_query) > 80 then
    raise exception using errcode = '22023', message = 'ia_recherche_invalide';
  end if;
  return recherche;
end $$;

-- `days_left` : les jours qui restent, aujourd'hui compris (1 : à manger aujourd'hui ; 0 ou moins : à jeter), comme en
-- 0320. Une part à jeter est encore dans le frigo et le dit ; une part mangée ou jetée n'y est plus.
create function public.ia_lit_le_frigo(p_place text default null)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with demande as (
    select private.ia_lieu_lisible(p_place) as place
  ), lieux (place, location, rang) as (
    select l.place, l.location, l.rang
      from (values ('fridge', 'frigo', 1), ('freezer', 'congelateur', 2), ('cupboard', 'placard', 3)) l (place, location, rang),
           demande d
     where d.place is null or l.place = d.place
  ), plats as (
    select min(p.label) as label, l.place, l.rang, count(*)::int as portions, p.state = 'decongelee' as taken_out,
           p.due_on - public.aujourdhui() as days_left
      from public.portion p
      join lieux l on l.location = p.location
     where p.household_id = public.current_household() and p.state in ('au_frais', 'decongelee')
     group by p.dish_id, l.place, l.rang, p.due_on, p.state
  ), produits as (
    select s.id, s.label, s.quantity, s.unit, l.place, l.rang,
           -- Le jour où le produit ne se mange plus, calculé comme le `due_on` d'une part (0270).
           ((s.expires_at - interval '1 second') at time zone 'Europe/Paris')::date + 1 - public.aujourdhui() as days_left
      from public.stock_item s
      join lieux l on l.location = s.location
     where s.household_id = public.current_household()
  )
  select jsonb_build_object(
           'place', (select place from demande),
           'dishes', coalesce((select jsonb_agg(jsonb_build_object('dish', left(b.label, 80), 'place', b.place,
                                                                   'portions', b.portions, 'taken_out', b.taken_out,
                                                                   'days_left', b.days_left)
                                                order by b.rang, b.days_left nulls last, b.label)
                                 from (select * from plats order by rang, days_left nulls last, label limit 20) b),
                              '[]'::jsonb),
           'dishes_total', (select count(*)::int from plats),
           'products', coalesce((select jsonb_agg(jsonb_build_object('name', left(b.label, 80), 'quantity', b.quantity,
                                                                     'unit', left(b.unit, 80), 'place', b.place,
                                                                     'days_left', b.days_left)
                                                  order by b.rang, b.days_left nulls last, b.label, b.id)
                                   from (select * from produits order by rang, days_left nulls last, label, id limit 30) b),
                                '[]'::jsonb),
           'products_total', (select count(*)::int from produits))
$$;

-- La liste en cours : les articles du cycle vivant et ceux posés hors cycle (0014) ; ce qui est coché n'est que compté.
create function public.ia_lit_les_courses()
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with liste as (
    select i.id, i.label, i.quantity, i.unit, i.aisle, i.checked_at
      from public.shopping_item i
      left join public.cycle c on c.id = i.cycle_id
     where i.household_id = public.current_household()
       and (i.cycle_id is null or c.state not in ('cloture', 'interrompue'))
  ), a_prendre as (
    select * from liste where checked_at is null
  )
  select jsonb_build_object(
           'items', coalesce((select jsonb_agg(jsonb_build_object('name', left(b.label, 80), 'quantity', b.quantity,
                                                                  'unit', left(b.unit, 80), 'aisle', left(b.aisle, 80))
                                               order by b.aisle nulls last, b.label, b.id)
                                from (select * from a_prendre order by aisle nulls last, label, id limit 50) b),
                             '[]'::jsonb),
           'items_total', (select count(*)::int from a_prendre),
           'checked', (select count(*)::int from liste where checked_at is not null))
$$;

-- Les recettes que la personne voit (celles du foyer, des amis, le catalogue : la RLS de `recipe`), les plus proches
-- de la recherche d'abord. Les deux conditions reprennent mot pour mot les expressions des index.
create function public.ia_lit_recettes(p_query text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with demande as (
    select private.ia_recherche_lisible(p_query) as recherche
  ), trouvees as (
    select r.id, r.title, r.yield_servings, r.total_time_min, r.plannable,
           extensions.word_similarity(d.recherche, public.nom_comparable(r.title)) as proximite
      from public.recipe r, demande d
     where to_tsvector('french', public.nom_comparable(r.title)) @@ plainto_tsquery('french', d.recherche)
        or d.recherche operator(extensions.<%) public.nom_comparable(r.title)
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

-- Nos aliments (ceux que le foyer a appris) et ceux de la table de référence, valeurs pour 100 g.
create function public.ia_lit_aliment(p_query text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with demande as (
    select private.ia_recherche_lisible(p_query) as recherche
  ), nos_aliments as (
    select a.id, a.label, a.kcal_100g, a.protein_100g, a.unite, a.unite_g,
           extensions.word_similarity(d.recherche, public.nom_comparable(a.label)) as proximite
      from public.aliment a, demande d
     where a.household_id = public.current_household()
       and (to_tsvector('french', public.nom_comparable(a.label)) @@ plainto_tsquery('french', d.recherche)
            or d.recherche operator(extensions.<%) public.nom_comparable(a.label))
  ), references_trouvees as (
    select f.id, f.name, f.state, f.nutrients,
           extensions.word_similarity(d.recherche, public.nom_comparable(f.name)) as proximite
      from public.food f, demande d
     where to_tsvector('french', public.nom_comparable(f.name)) @@ plainto_tsquery('french', d.recherche)
        or d.recherche operator(extensions.<%) public.nom_comparable(f.name)
  )
  select jsonb_build_object(
           'ours', coalesce((select jsonb_agg(jsonb_build_object('id', b.id, 'name', left(b.label, 80),
                                                                 'energy_100g', round(b.kcal_100g)::int,
                                                                 'protein_100g', round(b.protein_100g, 1),
                                                                 'unit', left(b.unite, 80), 'unit_grams', b.unite_g)
                                              order by b.proximite desc, b.label, b.id)
                               from (select * from nos_aliments order by proximite desc, label, id limit 5) b),
                            '[]'::jsonb),
           'ours_total', (select count(*)::int from nos_aliments),
           'reference', coalesce((select jsonb_agg(jsonb_build_object(
                                          'id', b.id, 'name', left(b.name, 80),
                                          'state', case b.state when 'cru' then 'raw' when 'cuit' then 'cooked' end,
                                          'energy_100g', round((b.nutrients ->> 'energie_kcal')::numeric)::int,
                                          'protein_100g', round((b.nutrients ->> 'proteines_g')::numeric, 1))
                                        order by b.proximite desc, b.name, b.id)
                                    from (select * from references_trouvees order by proximite desc, name, id limit 10) b),
                                 '[]'::jsonb),
           'reference_total', (select count(*)::int from references_trouvees))
$$;

revoke all on function private.ia_lieu_lisible(text), private.ia_recherche_lisible(text), public.ia_lit_le_frigo(text),
  public.ia_lit_les_courses(), public.ia_lit_recettes(text), public.ia_lit_aliment(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_lieu_lisible(text), private.ia_recherche_lisible(text), public.ia_lit_le_frigo(text),
  public.ia_lit_les_courses(), public.ia_lit_recettes(text), public.ia_lit_aliment(text)
  to authenticated;
