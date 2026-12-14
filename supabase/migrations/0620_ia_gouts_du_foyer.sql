-- ═══════════════════════════════════════════════════════════════════════════
-- 0620 · LES GOÛTS DU FOYER DANS CE QUE L'ASSISTANT LIT (plan socle 0.5 IA, amendement n° 14 ; questions #1081, #1063)
--
-- « Végétarien » et « plus protéiné » (0350) n'étaient lus par aucune fonction de l'assistant. Végétarien refuse la
-- viande, le poisson, les fruits de mer et ce qui en est fait ; plus protéiné n'est qu'une préférence, qui ne refuse
-- rien. Pour le foyer, c'est l'union des membres présents, comme les allergies.
--
-- 1. `private.aliment_avec_chair(nom, sous_groupe)` : la règle unique, que l'API, la recherche et le menu partagent.
--    Un aliment est de la chair si son sous-groupe CIQUAL l'est, ou si son nom porte un mot de chair ; un nom qui se
--    dit végétarien, végétal ou « sans viande » n'en est pas (« Steak haché végétal »), pas plus que les faux amis
--    (« lait de poule », « tomate cœur de bœuf », « œuf de caille »). Elle ne juge que ce qu'elle reconnaît : un
--    aliment qu'elle ne connaît pas n'est pas refusé. Les œufs et les laitages restent permis (ovo-lacto).
-- 2. `private.gouts_du_foyer(foyer)` : l'union des goûts des membres présents. À personne : ses appelants sont
--    `security definer`.
-- 3. `private.ia_gouts_du_contexte()` : ceux du foyer de la session, sans prendre de foyer. `security definer`,
--    parce que `person_food_preference` n'est ouverte à aucun rôle ; rien de neuf n'est exposé, chaque membre voit
--    déjà les goûts de chacun (`ce_que_mange_le_foyer`, 0350).
-- 4. `public.ia_lit_contexte()` gagne `tastes` ; ce n'est pas une donnée de santé, le tour ne passe pas en D5.
-- 5. `public.ia_lit_recettes(text)` écarte, pour un foyer végétarien, une recette dont le titre, un aliment ou le
--    texte d'une ligne est de la chair. Les étapes du catalogue ne sont pas lues.
-- 6. `public.cuisiner_allergies_du_foyer()` gagne `vegetarian` et `more_protein`, que l'invention tient.
--
-- DROITS : `aliment_avec_chair` et `ia_gouts_du_contexte`, `authenticated` seul ; `gouts_du_foyer`, à personne ; les
-- trois fonctions publiques gardent `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; des clés neuves que le code d'avant ignore ; la recherche ne
-- fait que rendre moins de recettes à un foyer végétarien.
-- RETOUR ARRIÈRE :
--   rejouer `public.ia_lit_contexte()` de 0582, `public.ia_lit_recettes(text)` de 0329 et
--   `public.cuisiner_allergies_du_foyer()` de 0500 (`create or replace`, avec leurs `revoke` et `grant`) ;
--   drop function private.ia_gouts_du_contexte(), private.gouts_du_foyer(uuid), private.aliment_avec_chair(text, text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. La règle de la chair ─────────────────────────────────────────────────
-- Les mots se comparent sur `nom_comparable` (minuscules, sans accent ; « œ » reste). Ceux qui ont un sens sans chair
-- ne sont pas dans la liste (« poule » seul : lait de poule ; « blanquette » : de Limoux ; « bar », « sole », « raie »,
-- « steak », « escalope », « nuggets », « lasagnes », « quenelle ») : un faux refus vide le menu d'un foyer, et le
-- sous-groupe CIQUAL rattrape l'aliment du référentiel que la liste laisse passer. « Végétal » ne nie que le plat :
-- « lait végétal », « crème végétale » ou « huile végétale » ne retirent pas la volaille qui les accompagne.
create function private.aliment_avec_chair(p_name text, p_subgroup text) returns boolean
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(case
    when n ~ ('\m(vegetari|vegetali|vegan|veggie)'
              || '|(?<!lait )(?<!huile )(?<!creme )(?<!boisson )(?<!graisse )\mvegeta(l|ux)')
      then false
    when p_subgroup in ('viandes crues', 'viandes cuites', 'autres produits à base de viande',
                        'charcuteries et assimilés', 'poissons crus', 'poissons cuits',
                        'produits à base de poissons et produits de la mer', 'mollusques et crustacés crus',
                        'mollusques et crustacés cuits', 'huiles de poissons')
      then true
    else n ~ ('\m(' ||
      -- viandes, volailles, gibier
      'viandes?|b(oe|œ)ufs?|veaux?|porcs?|poulets?|poule au pot|volailles?|dindes?|dindonneau|canards?|' ||
      'agneaux?|moutons?|chevreau|lapins?|magrets?|cailles?|pintades?|pigeons?|oies?|gibier|chevreuil|' ||
      'sanglier|cerf|lievre|autruche|cheval|kangourou|cuisses? de grenouilles?|escargots?|' ||
      -- charcuteries
      'jambons?|jambonneau|lardons?|bacon|saucisses?|saucissons?|salami|mortadelle|pancetta|coppa|' ||
      'bresaola|corned[- ]beef|chorizos?|merguez|knacks?|chipolatas?|cervelas|steaks? haches?|' ||
      'pates? de campagne|terrine de campagne|pates? de foie|pate en croute|foie gras|rillettes|' ||
      -- abats
      'gesiers?|foies?|rognons?|abats?|andouillettes?|andouilles?|boudins?|tripes|' ||
      -- poissons
      'poissons?|thon|saumons?|cabillaud|colin|morue|merlan|eglefin|lieu noir|lotte|espadon|turbot|' ||
      'fletan|anguilles?|brochet|carpe|sardines?|maquereaux?|anchois|truites?|daurades?|dorades?|merlu|' ||
      'haddock|harengs?|surimi|tarama|brandade|' ||
      -- fruits de mer
      'crevettes?|moules|saint-jacques|calmars?|encornets?|poulpes?|seiches?|crabes?|homards?|' ||
      'langoustines?|petoncles|huitres?|bulots?|bigorneaux|ecrevisses?|langoustes?|fruits de mer|' ||
      -- ce qui en est fait
      'gelatine|saindoux|nuoc[- ]mam|dashi|fumet|bouillon de (viande|volaille|poule|b(oe|œ)uf|veau)|' ||
      'fond de (veau|volaille)|graisses? de (canard|oie|poulet|dinde)|' ||
      -- plats qui en portent toujours
      'bolognaise|carbonara|kebab|cassoulet|choucroute garnie|hachis parmentier|croque[- ]monsieur|' ||
      'quiche lorraine|paella|pot[- ]au[- ]feu|bourguignon|tartiflette|bouillabaisse' ||
      ')\M')
      and n !~ ('sans (viande|poisson)|court-bouillon|c(oe|œ)ur de b(oe|œ)uf|groseille a maquereau'
                || '|^(oe|œ)ufs? d(e |'')(poule|caille|cane|oie|dinde)')
  end, false)
    from (select public.nom_comparable(p_name) as n) nom
$$;

-- ── 2 et 3. Les goûts du foyer ──────────────────────────────────────────────
-- Seuls les membres présents comptent : une personne partie emporte ses goûts hors de son ancien foyer.
create function private.gouts_du_foyer(p_household uuid) returns table (vegetarian boolean, more_protein boolean)
language sql stable set search_path = '' as $$
  select coalesce(bool_or(f.vegetarian), false), coalesce(bool_or(f.more_protein), false)
    from public.user_profile p
    join public.person_food_preference f on f.person_id = p.id
   where p.household_id = p_household
$$;

create function private.ia_gouts_du_contexte() returns jsonb
language sql stable security definer set search_path = '' as $$
  select pg_catalog.jsonb_build_object('vegetarian', g.vegetarian, 'more_protein', g.more_protein)
    from private.gouts_du_foyer(public.current_household()) g
$$;

-- ── 4. Le contexte du tour : 0582, plus `tastes` ────────────────────────────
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
  ),
  habitudes as (
    select h.id, h.name, h.times_used
      from public.habit h
     where h.person_id = auth.uid() and h.household_id = public.current_household()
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
           'allergies', to_jsonb(private.ia_allergies_du_contexte()),
           'tastes', private.ia_gouts_du_contexte(),
           'habits', coalesce((select jsonb_agg(jsonb_build_object(
                                        'name', b.name,
                                        'items', coalesce((select jsonb_agg(jsonb_build_object(
                                                           'food', i.name, 'quantity', i.usual_quantity::int,
                                                           'unit', case i.mode when 'gram' then 'g' else i.unit_label end)
                                                         order by i.position)
                                                    from public.habit_item i where i.habit_id = b.id), '[]'::jsonb))
                                      order by b.times_used desc, b.name, b.id)
                                 from (select * from habitudes order by times_used desc, name, id limit 20) b),
                              '[]'::jsonb),
           'habits_total', (select count(*)::int from habitudes))
$$;

-- ── 5. La recherche de l'assistant : 0329, plus le régime végétarien ───────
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
                          and (a.food_id is null or a.contains && d.allergies or a.unverifiable && d.allergies))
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

-- ── 6. Ce qu'une invention doit tenir : 0500, plus les goûts ───────────────
create or replace function public.cuisiner_allergies_du_foyer() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  return (
    select jsonb_build_object(
      'status', 'ok',
      'known', private.allergies_connues(v_household),
      'allergens', coalesce(
        (select jsonb_agg(a.allergen order by pg_catalog.array_position(private.allergenes(), a.allergen))
           from private.allergies_du_foyer(v_household) a),
        '[]'::jsonb),
      'vegetarian', g.vegetarian,
      'more_protein', g.more_protein)
      from private.gouts_du_foyer(v_household) g);
end $$;

revoke all on function private.aliment_avec_chair(text, text), private.gouts_du_foyer(uuid),
  private.ia_gouts_du_contexte(), public.ia_lit_contexte(), public.ia_lit_recettes(text),
  public.cuisiner_allergies_du_foyer()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.aliment_avec_chair(text, text), private.ia_gouts_du_contexte(),
  public.ia_lit_contexte(), public.ia_lit_recettes(text), public.cuisiner_allergies_du_foyer()
  to authenticated;
