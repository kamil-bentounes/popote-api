-- ═══════════════════════════════════════════════════════════════════════════
-- 0661 · LES ARTICLES À PRENDRE ET LES BARQUETTES À RANGER (spec Cuisiner § 5, § 9.2, § 12.1 ; 0344)
--
-- 0344 a posé deux corps provisoires, à remplacer « sans toucher à la lecture » quand la liste et le dressage
-- seraient là ; ils le sont (0372, 0410) et les corps étaient restés :
--  - `private.cuisiner_articles_a_prendre(foyer)` comptait les aliments des recettes des sessions aux courses :
--    l'essai disait « 32 articles à prendre » quand la liste en montrait 28, le placard couvrant le reste. Il compte
--    désormais les lignes de la liste du foyer qui restent à prendre (`to_buy`, `to_resume`, `partly`), celles que
--    l'écran des courses n'a pas encore cochées ;
--  - `private.cuisiner_barquettes_a_ranger(session)` rendait les parts retenues : il rend les barquettes du dressage
--    des recettes cuisinées, celles que l'écran du rangement propose de ranger.
-- La bulle du monde Cuisiner (0344), la tuile et la chose à faire d'« Aujourd'hui » (0580) les lisent sans changer.
--
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'appli en ligne : deux corps remplacés, mêmes signatures, mêmes droits.
-- RETOUR ARRIÈRE : rejouer les deux corps de 0344.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_articles_a_prendre(p_household uuid) returns int
language sql stable set search_path = '' as $$
  select count(*)::int
    from private.cuisiner_liste(p_household) l
   where l.state in ('to_buy', 'to_resume', 'partly')
$$;

create or replace function private.cuisiner_barquettes_a_ranger(p_session uuid) returns int
language sql stable set search_path = '' as $$
  select coalesce(sum(d.containers), 0)::int
    from public.cook_dressing_recipe d
   where d.session_id = p_session and d.cooked
$$;
