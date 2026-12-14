-- ═══════════════════════════════════════════════════════════════════════════
-- 0329 · LES ALLERGIES DU FOYER DANS CE QUE L'ASSISTANT LIT (plan socle 0.5 IA, I17f ; « 0178 » du plan)
--
-- Une allergie est absolue : l'assistant la lit à chaque tour, et ne trouve jamais une recette qui la contient.
--
-- 1. `private.ia_allergies_du_contexte()` : les allergènes que le foyer de la personne a dits, triés, sans doublon ni
--    prénom. Elle ne prend aucun foyer : `current_household()` le donne, et personne ne lit celui d'un autre.
--    `security definer`, parce que `private.allergies_du_foyer` (0265) n'est ouverte à aucun rôle. Elle ne lit que
--    ce que `allergies_du_foyer` rend : une allergie enregistrée avec l'accord du foyer (vide en attendant la décision
--    du propriétaire, 0265), et ne se fie à aucun texte écrit dans le chat.
-- 2. `public.ia_lit_contexte()` gagne la clé `allergies` (codes de `food_allergen`) ; l'API la passe en classe D5.
-- 3. `public.ia_lit_recettes(text)` écarte, avant de les rendre, les recettes qu'un allergène dit empêche, comme
--    `domain/allergens.verify` : un ingrédient qui le contient, et un ingrédient qu'on ne peut pas vérifier (sans
--    aliment reconnu, sans ligne `food_allergen`, ou qui ne peut pas l'exclure). Ne pas savoir vaut refus.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve ; `ia_lit_contexte` ajoute une clé que le code d'avant
-- ignore ; `ia_lit_recettes` garde sa forme et ne fait que rendre moins de recettes à un foyer allergique.
--
-- RETOUR ARRIÈRE :
--   rejouer `public.ia_lit_contexte` de 0324 et `public.ia_lit_recettes` de 0321 ;
--   drop function private.ia_allergies_du_contexte();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.ia_allergies_du_contexte()
returns text[]
language sql stable security definer set search_path = '' as $$
  select coalesce(pg_catalog.array_agg(distinct a.allergen order by a.allergen), '{}')
    from private.allergies_du_foyer(public.current_household()) a
   where a.allergen is not null
$$;

revoke all on function private.ia_allergies_du_contexte()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_allergies_du_contexte() to authenticated;

-- 0324, plus `allergies`.
create or replace function public.ia_lit_contexte()
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with plats as (
    select min(p.label) as label, count(*)::int as portions, p.state = 'decongelee' as taken_out,
           p.due_on - public.aujourdhui() as days_left
      from public.portion p
     where p.household_id = public.current_household() and p.location = 'frigo'
       and p.state in ('au_frais', 'decongelee')
       and p.due_on - public.aujourdhui() between 1 and 2
     group by p.dish_id, p.due_on, p.state
  ),
  faits as (
    select f.categorie, left(d.name, 80) as food, f.valeur,
           case when f.person_id is null then 'household' else 'mine' end as scope, f.modifie_le, f.id
      from public.ia_fait f
      left join public.food d on d.id = f.food_id
     where f.household_id = public.current_household() and (f.person_id is null or f.person_id = auth.uid())
  )
  select jsonb_build_object(
           'today', public.ia_lit_ma_journee(),
           'expiring', coalesce((select jsonb_agg(jsonb_build_object('dish', left(b.label, 80), 'portions', b.portions,
                                                                     'taken_out', b.taken_out, 'days_left', b.days_left)
                                                  order by b.days_left, b.portions desc, b.label)
                                   from (select * from plats order by days_left, portions desc, label limit 5) b),
                                '[]'::jsonb),
           'expiring_total', (select count(*)::int from plats),
           'facts', coalesce((select jsonb_agg(jsonb_build_object('category', r.categorie, 'food', r.food,
                                                                  'value', r.valeur, 'scope', r.scope)
                                               order by r.modifie_le desc, r.id)
                                from (select * from faits order by modifie_le desc, id limit 10) r),
                             '[]'::jsonb),
           'facts_total', (select count(*)::int from faits),
           'allergies', to_jsonb(private.ia_allergies_du_contexte()))
$$;

-- 0321, plus le filtre des allergies.
create or replace function public.ia_lit_recettes(p_query text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with demande as (
    select private.ia_recherche_lisible(p_query) as recherche, private.ia_allergies_du_contexte() as allergies
  ), trouvees as (
    select r.id, r.title, r.yield_servings, r.total_time_min, r.plannable,
           extensions.word_similarity(d.recherche, public.nom_comparable(r.title)) as proximite
      from public.recipe r, demande d
     where (to_tsvector('french', public.nom_comparable(r.title)) @@ plainto_tsquery('french', d.recherche)
            or d.recherche operator(extensions.<%) public.nom_comparable(r.title))
       and not exists (select from public.recipe_ingredient i
                         left join public.food_allergen a on a.food_id = i.food_id
                        where i.recipe_id = r.id and d.allergies <> '{}'
                          and (a.food_id is null or a.contains && d.allergies or a.unverifiable && d.allergies))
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

-- `create or replace` garde les droits de 0321 et 0324 ; ils sont redits ici, comme toute fonction que la migration
-- écrit.
revoke all on function public.ia_lit_contexte(), public.ia_lit_recettes(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_lit_contexte(), public.ia_lit_recettes(text) to authenticated;
