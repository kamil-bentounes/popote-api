-- ═══════════════════════════════════════════════════════════════════════════
-- 0373 · LIRE LA LISTE (plan Cuisiner, voie courses, C2d ; spec § 9.2, § 13 ; critères 8, 11, 26, 27, 46)
--
-- Ce que l'écran de la liste lit, en un appel :
--  - `public.cuisiner_lit_la_liste()` : la liste du foyer (0372) rangée par rayon, dans l'ordre du magasin (fixe
--    jusqu'à C9, qui l'apprendra des cochages) ; dans un rayon, une ligne cochée glisse en bas. « Déjà chez toi » à
--    part. Les compteurs (A19 : le total compte les lignes cochées encore visibles), l'estimation, le nom de chaque
--    personne qui a coché, et le rayon où une autre personne que soi a coché en dernier (« Léa est à la
--    boucherie »). Nulle pour une personne sans foyer.
--  - `private.cuisiner_estimation(foyer, articles)` : pour chaque quantité à acheter, le dernier prix du foyer pour
--    l'aliment (`household_price`, vu il y a moins de 12 mois) ramené à la quantité, parmi les prix qui s'y
--    ramènent : g ← kg, ou ← u par le poids d'une pièce ; cl ← l ; pièce ← u, ou ← kg par le poids d'une pièce. La
--    somme, arrondie une fois, en centimes. Nulle dès qu'une quantité n'a pas de prix, qu'un article n'a pas de
--    quantité, qu'il n'y a rien à acheter, ou qu'elle dépasse l'entier : l'écran n'affiche alors rien (§ 13).
--
-- Écarts au chapeau, relus (issue #579) : pas de `version` de la liste, son `ETag` en tient lieu ; `for` porte le
-- titre que la session a copié de chaque recette.
--
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_lit_la_liste(), private.cuisiner_estimation(uuid, jsonb);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- `p_articles` : [{food_id, to_buy: {unité: quantité}, piece_grams}], les articles alimentaires à acheter.
create function private.cuisiner_estimation(p_household uuid, p_articles jsonb) returns int
language sql stable set search_path = '' as $$
  with quantity as (
    select a.food_id, q.unit, q.amount::numeric as amount, nullif(a.piece_grams, 0) as piece_grams
      from jsonb_to_recordset(p_articles) as a (food_id uuid, to_buy jsonb, piece_grams numeric)
      left join lateral jsonb_each_text(a.to_buy) as q (unit, amount) on true
  ),
  priced as (
    select (select c.factor * p.last_price_eur
              from public.household_price p
             cross join lateral (select case
                      when q.unit = 'g' and p.unit = 'kg' then q.amount / 1000
                      when q.unit = 'g' and p.unit = 'u' then q.amount / q.piece_grams
                      when q.unit = 'cl' and p.unit = 'l' then q.amount / 100
                      when q.unit = 'piece' and p.unit = 'u' then q.amount
                      when q.unit = 'piece' and p.unit = 'kg' then q.amount * q.piece_grams / 1000
                    end as factor) c
             where p.household_id = p_household and p.food_id = q.food_id and c.factor is not null
               and p.last_seen_at > public.maintenant() - interval '12 months'
             order by p.last_seen_at desc, p.id
             limit 1) as euros
      from quantity q
  )
  -- Hors de l'entier (une quantité démesurée), ce n'est pas une estimation : nulle plutôt qu'une erreur qui
  -- empêcherait de lire la liste.
  select case when cents <= 2147483647 then cents::int end
    from (select case when count(*) > 0 and bool_and(euros is not null) then round(sum(euros) * 100) end as cents
            from priced) total
$$;

create function public.cuisiner_lit_la_liste() returns jsonb
language sql stable security definer set search_path = '' as $$
  with household as materialized (
    select public.current_household() as id
  ),
  line as materialized (
    select l.* from household h cross join lateral private.cuisiner_liste(h.id) l
  ),
  shown as (
    select l.state, l.aisle, l.label, l.line_key,
           jsonb_build_object(
             'line_key', l.line_key, 'name', l.label, 'state', l.state, 'to_buy', to_buy.quantities,
             'at_home', at_home.quantities, 'at_home_unknown', l.at_home_unknown, 'taken', l.taken,
             'checked_by', l.checked_by, 'needs', l.needs,
             'for', jsonb_build_object('recipes', recipes.list, 'manual', l.manual),
             'recurring', l.recurring, 'version', l.version) as body
      from line l
     cross join household h
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('amount', q.value, 'unit', q.key)
                                 order by array_position(array['g', 'cl', 'piece'], q.key)), '[]') as quantities
         from jsonb_each(l.to_buy) q) to_buy
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('amount', q.value, 'unit', q.key)
                                 order by array_position(array['g', 'cl', 'piece'], q.key)), '[]') as quantities
         from jsonb_each(l.at_home) q) at_home
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('recipe_id', r.recipe_id, 'title', r.title)
                                 order by r.title, r.recipe_id), '[]') as list
         from unnest(l.recipe_ids) as x (recipe_id)
        cross join lateral (
          select x.recipe_id,
                 (select c.title_copy
                    from public.cook_session_recipe c
                    join public.cook_session s on s.id = c.session_id
                   where s.household_id = h.id and c.recipe_id = x.recipe_id
                   order by s.created_at desc, s.id
                   limit 1) as title) r) recipes
  ),
  aisle as (
    select s.aisle,
           jsonb_agg(s.body order by s.state = 'checked', lower(s.label), s.line_key) as lines
      from shown s
     where s.state <> 'at_home'
     group by s.aisle
  )
  select jsonb_build_object(
           'aisles', (select coalesce(jsonb_agg(jsonb_build_object('aisle', a.aisle, 'lines', a.lines)
                                                order by array_position(array['produce', 'butcher_fish', 'chilled',
                                                  'frozen', 'dry_savory', 'dry_sweet', 'drinks', 'cleaning', 'hygiene',
                                                  'other'], a.aisle)), '[]')
                        from aisle a),
           'at_home', (select coalesce(jsonb_agg(s.body order by lower(s.label), s.line_key), '[]')
                         from shown s where s.state = 'at_home'),
           'counts', (select jsonb_build_object('done', count(*) filter (where l.state = 'checked'),
                                                'total', count(*) filter (where l.state <> 'at_home'))
                        from line l),
           'estimate_cents', private.cuisiner_estimation(h.id,
             (select coalesce(jsonb_agg(jsonb_build_object('food_id', l.food_id, 'to_buy', l.to_buy,
                                                           'piece_grams', l.piece_grams)), '[]')
                from line l
               where l.food_id is not null and l.state in ('to_buy', 'to_resume', 'partly'))),
           'checked_by', (select coalesce(jsonb_object_agg(p.id, jsonb_build_object('name', p.display_name)), '{}')
                            from public.user_profile p
                           where p.id in (select l.checked_by from line l)),
           'last_aisle_of_other', (select jsonb_build_object('person_id', l.checked_by, 'aisle', l.aisle,
                                                             'checked_at', l.checked_at)
                                     from line l
                                    where l.checked_by <> auth.uid()
                                    order by l.checked_at desc, l.line_key
                                    limit 1))
    from household h
   where h.id is not null
$$;

revoke all on function private.cuisiner_estimation(uuid, jsonb), public.cuisiner_lit_la_liste()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lit_la_liste() to authenticated;
