-- ═══════════════════════════════════════════════════════════════════════════
-- 0921 · L'ESTIMATION DES COURSES ATTEND LE PRIX DE CHAQUE ARTICLE ALIMENTAIRE (défaut du test du monde
-- Cuisiner, popote-api #1391)
--
-- `public.cuisiner_lit_la_liste` (le corps de 0781) ne donnait à `private.cuisiner_estimation` que les lignes d'un
-- aliment : un article écrit à la main (`label:…`), qui n'a jamais de prix, n'y entrait pas. « 24 articles, environ
-- 5 € » ne comptait alors que les 5 aliments reconnus, sur 18 à prendre. La spec (Cuisiner § 13) ne dit
-- l'estimation que si chaque article alimentaire à acheter a un prix connu : un article écrit à la main, hors des
-- rayons ménage et hygiène, y entre désormais, et son prix inconnu rend l'estimation nulle. Le rayon « autre »
-- compte comme alimentaire : on n'y sait pas ce qu'est l'article, et mieux vaut ne rien dire que sous-estimer.
-- `private.cuisiner_estimation` ne change pas : une ligne sans aliment n'y trouve aucun prix.
--
-- DROITS : `authenticated` seul, redit ici.
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; `estimate_cents` est nul plus souvent.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_lit_la_liste` de 0781 (`create or replace`, avec son `revoke` et son
--   `grant`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.cuisiner_lit_la_liste() returns jsonb
language sql stable security definer set search_path = '' as $$
  with household as materialized (
    select public.current_household() as id
  ),
  line as materialized (
    select l.*, s.added_by, s.checked_aisle
      from household h
     cross join lateral private.cuisiner_liste(h.id) l
      left join public.shopping_line s on s.household_id = h.id and s.line_key = l.line_key
  ),
  shown as (
    select l.state, l.aisle, l.label, l.line_key,
           jsonb_build_object(
             'line_key', l.line_key, 'name', l.label, 'state', l.state, 'to_buy', to_buy.quantities,
             'at_home', at_home.quantities, 'at_home_unknown', l.at_home_unknown, 'taken', l.taken,
             'checked_by', l.checked_by, 'added_by', l.added_by, 'needs', needs.list,
             'for', jsonb_build_object('recipes', recipes.list, 'manual', l.manual),
             'recurring', l.recurring, 'last_price_age_days', price.age_days, 'version', l.version) as body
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
       select coalesce(jsonb_agg(n.need order by n.position), '[]') as list
         from jsonb_array_elements(l.needs) with ordinality as n (need, position)
        where (n.need ->> 'session_id')::uuid <> all(l.covered)) needs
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
     cross join lateral (
       select private.jour_de_paris(public.maintenant()) - private.jour_de_paris(max(p.last_seen_at)) as age_days
         from public.household_price p
        where p.household_id = h.id and p.food_id = l.food_id
          and p.last_seen_at > public.maintenant() - interval '12 months') price
  ),
  aisle as (
    select s.aisle,
           jsonb_agg(s.body order by s.state = 'checked', lower(s.label), s.line_key) as lines,
           array_position(array['produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory', 'dry_sweet', 'drinks',
                                'cleaning', 'hygiene', 'other'], s.aisle) as spec_rank
      from shown s
     where s.state <> 'at_home'
     group by s.aisle
  )
  select jsonb_build_object(
           'aisles', (select coalesce(jsonb_agg(jsonb_build_object('aisle', a.aisle, 'lines', a.lines)
                                                order by coalesce(o.position, a.spec_rank), a.spec_rank), '[]')
                        from aisle a
                        left join public.store st on st.household_id = h.id and st.is_default
                        left join public.aisle_order o on o.store_id = st.id and o.aisle = a.aisle),
           'at_home', (select coalesce(jsonb_agg(s.body order by lower(s.label), s.line_key), '[]')
                         from shown s where s.state = 'at_home'),
           'counts', (select jsonb_build_object('done', count(*) filter (where l.state = 'checked'),
                                                'total', count(*) filter (where l.state <> 'at_home'))
                        from line l),
           'estimate_cents', private.cuisiner_estimation(h.id,
             (select coalesce(jsonb_agg(jsonb_build_object('food_id', l.food_id, 'to_buy', l.to_buy,
                                                           'piece_grams', l.piece_grams)), '[]')
                from line l
               where (l.food_id is not null or l.aisle not in ('cleaning', 'hygiene'))
                 and l.state in ('to_buy', 'to_resume', 'partly'))),
           'checked_by', (select coalesce(jsonb_object_agg(p.id, jsonb_build_object('name', p.display_name)), '{}')
                            from public.user_profile p
                           where p.id in (select l.checked_by from line l)),
           'added_by', (select coalesce(jsonb_object_agg(p.id, jsonb_build_object('name', p.display_name)), '{}')
                          from public.user_profile p
                         where p.id in (select l.added_by from line l)),
           'last_aisle_of_other', (select jsonb_build_object('person_id', l.checked_by,
                                                             'aisle', coalesce(l.checked_aisle, l.aisle),
                                                             'checked_at', l.checked_at)
                                     from line l
                                    where l.checked_by <> auth.uid()
                                      and l.checked_at > public.maintenant() - interval '15 minutes'
                                    order by l.checked_at desc, l.line_key
                                    limit 1))
    from household h
   where h.id is not null
$$;

revoke all on function public.cuisiner_lit_la_liste()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lit_la_liste() to authenticated;
