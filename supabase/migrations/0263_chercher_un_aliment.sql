-- ═══════════════════════════════════════════════════════════════════════════
-- 0263 · CHERCHER UN ALIMENT SANS SES ACCENTS (plan Cuisiner, voie recettes, R9d ; spec § 8.3, K6)
--
-- `GET /api/v1/food-references?q=` cherche un aliment de `food` par son nom, accents ignorés : « creme » trouve
-- « Crème ». L'index de 0002 ne le peut pas : `to_tsvector('french', name)` garde les accents (« fraîch » n'est pas
-- « fraich ») et `unaccent` n'est pas installé. Celui-ci indexe le nom passé par `public.nom_comparable` (0124 :
-- sans accents, en minuscules, `immutable`), l'expression exacte que la route compare.
--
-- COMPATIBLE avec l'appli en ligne : un index de plus, rien ne change dans ce qu'elle lit ou écrit. Un index n'a pas
-- de droits.
-- RETOUR ARRIÈRE : `drop index public.food_name_comparable_search;`
-- ═══════════════════════════════════════════════════════════════════════════

create index food_name_comparable_search
  on public.food using gin (to_tsvector('french', public.nom_comparable(name)));
