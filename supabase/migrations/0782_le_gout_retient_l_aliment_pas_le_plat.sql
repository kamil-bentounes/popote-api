-- ═══════════════════════════════════════════════════════════════════════════
-- 0782 · L'ALIMENT QUE LE NOM DÉSIGNE, AVANT LES PLATS QUI LE CONTIENNENT (défaut passe2, issue #1264)
--
-- « Je n'aime pas les champignons » retenait « Champignons à la grecque » : `proposer_fait` prend le premier aliment
-- de référence de `public.ia_lit_aliment`, qui les classait par `word_similarity` seule. Tout nom qui contient
-- « champignons » au pluriel y vaut 1 ; « Champignon, tout type, cru » ne vaut que 0,83, et les dix premiers
-- étaient des plats.
--
-- 1. `private.mots_sans_article(texte)` : les mots dits, sans article, comme `_words` (`ia/rapprochement.py`) ;
--    `private.mots_sans_pluriel(texte)`, sans marque du pluriel en plus, comme `_stems` : « les champignons » et
--    « Champignon » se valent.
-- 2. `public.ia_lit_aliment(text)` : les aliments de référence se classent d'abord par ce que le nom désigne :
--    celui dont la tête (le nom jusqu'à la première virgule, que le CIQUAL réserve à l'aliment) est ce qui est dit ;
--    puis celui dont le nom commence par ce qui est dit ; puis le plus général (« tout type », « aliment moyen »,
--    « sans précision ») ; puis le plus court, ce qui écarte la sauce et le coulis ; la proximité ne départage
--    qu'ensuite. La recherche laisse tomber les articles, pour nos aliments comme pour la référence ; le reste de
--    la lecture ne change pas.
--
-- DROITS : `mots_sans_article` et `mots_sans_pluriel`, `authenticated` seul, comme `ia_recherche_lisible` qu'ils
-- accompagnent ; `ia_lit_aliment` garde `authenticated` seul, redit ici.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes clés ; l'ordre des aliments de référence change, et
-- un article ne cache plus un aliment.
-- RETOUR ARRIÈRE :
--   rejouer `public.ia_lit_aliment(text)` de 0321 (`create or replace`, avec son `revoke` et son `grant`) ;
--   drop function private.mots_sans_pluriel(text), private.mots_sans_article(text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les mots dits ─────────────────────────────────────────────────────────
-- La ponctuation sépare les mots (« chou-fleur », « l'ail ») et les articles tombent : la recherche en texte
-- intégral de « les champignons » voulait le mot « le » dans le nom de l'aliment.
create function private.mots_sans_article(p_text text) returns text
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(string_agg(m.mot, ' ' order by m.rang), '')
    from regexp_split_to_table(public.nom_comparable(p_text), '[^[:alnum:]œæ]+') with ordinality as m(mot, rang)
   where m.mot <> '' and m.mot not in ('le', 'la', 'les', 'l', 'un', 'une', 'du', 'de', 'des', 'd', 'mon', 'ma', 'mes')
$$;

-- Un mot de plus de trois lettres perd son « s » ou son « x » final, des deux côtés de la comparaison : « noix »
-- devient « noi » partout.
create function private.mots_sans_pluriel(p_text text) returns text
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(string_agg(case when char_length(m.mot) > 3 and right(m.mot, 1) in ('s', 'x')
                                  then left(m.mot, -1) else m.mot end,
                             ' ' order by m.rang), '')
    from regexp_split_to_table(private.mots_sans_article(p_text), ' ') with ordinality as m(mot, rang)
   where m.mot <> ''
$$;

-- ── 2. La lecture des aliments : 0321, classée par ce que le nom désigne ─────
create or replace function public.ia_lit_aliment(p_query text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with demande as (
    select private.mots_sans_article(private.ia_recherche_lisible(p_query)) as recherche,
           private.mots_sans_pluriel(p_query) as mots
  ), nos_aliments as (
    select a.id, a.label, a.kcal_100g, a.protein_100g, a.unite, a.unite_g,
           extensions.word_similarity(d.recherche, public.nom_comparable(a.label)) as proximite
      from public.aliment a, demande d
     where a.household_id = public.current_household()
       and (to_tsvector('french', public.nom_comparable(a.label)) @@ plainto_tsquery('french', d.recherche)
            or d.recherche operator(extensions.<%) public.nom_comparable(a.label))
  ), references_trouvees as (
    select f.id, f.name, f.state, f.nutrients,
           private.mots_sans_pluriel(split_part(f.name, ',', 1)) = d.mots as designe,
           starts_with(private.mots_sans_pluriel(f.name), d.mots) as commence,
           public.nom_comparable(f.name) ~ '\m(tout type|aliment moyen|sans precision)\M' as general,
           extensions.word_similarity(d.recherche, public.nom_comparable(f.name)) as proximite
      from public.food f, demande d
     where to_tsvector('french', public.nom_comparable(f.name)) @@ plainto_tsquery('french', d.recherche)
        or d.recherche operator(extensions.<%) public.nom_comparable(f.name)
  ), references_classees as (
    select r.*, row_number() over (order by r.designe desc, r.commence desc, r.general desc, char_length(r.name),
                                            r.proximite desc, r.name, r.id) as rang
      from references_trouvees r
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
                                        order by b.rang)
                                    from references_classees b where b.rang <= 10),
                                 '[]'::jsonb),
           'reference_total', (select count(*)::int from references_trouvees))
$$;

revoke all on function private.mots_sans_article(text), private.mots_sans_pluriel(text), public.ia_lit_aliment(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.mots_sans_article(text), private.mots_sans_pluriel(text), public.ia_lit_aliment(text)
  to authenticated;
