-- ═══════════════════════════════════════════════════════════════════════════
-- 0308 · L'EXPORT DU FOYER : LES TABLES DES PLANS FUSIONNÉS AVANT LUI (Foyer et réglages G20b, amendement E-A2)
--
-- 0295 a inscrit les tables du foyer qu'il connaissait. Les plans « Aujourd'hui », Budget et Cuisiner en ont créé
-- d'autres avant lui (0211 à 0271) sans pouvoir s'y inscrire : elles entrent ici, rangées au foyer dans le registre
-- de l'API (`domain/export_registry.py`), que `test_export_du_foyer.py` compare à `private.export_tables`. Chacune
-- porte `household_id`, se lit sous la RLS du foyer et a une clé d'uuid ou de texte : la condition par défaut de
-- `private.inscrit_a_export` la cadre, et l'inscription vérifie le reste.
-- Les tables du plan Cuisiner nées après 0308 (0330 à 0349, puis la liste de courses de 0370) n'existent pas encore
-- quand cette migration passe sur une base neuve : leur inscription revient à une migration du plan Cuisiner.
--
-- DROITS : aucun objet neuf ; des lignes de plus dans `private.export_tables`, qui n'est ouverte à aucun rôle.
--
-- COMPATIBLE avec l'appli en ligne : des sections `foyer.<table>` de plus, que seule l'API sert.
--
-- RETOUR ARRIÈRE : retirer d'abord ces tables du registre de l'API, puis :
--   delete from private.export_tables where tab = any (array['public.budget_review', 'public.budget_transfer_claim',
--     'public.budget_month_total', 'public.budget_setting', 'public.budget_leftover', 'public.budget_leftover_share',
--     'public.recipe_preference', 'public.household_recipe_override', 'public.household_container_weight',
--     'public.household_declared_weight', 'public.household_term_food', 'public.part_fate_pending',
--     'public.placement_state']::regclass[]);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

select private.inscrit_a_export(t)
  from pg_catalog.unnest(array[
    'public.budget_review', 'public.budget_transfer_claim', 'public.budget_month_total', 'public.budget_setting',
    'public.budget_leftover', 'public.budget_leftover_share', 'public.recipe_preference',
    'public.household_recipe_override', 'public.household_container_weight', 'public.household_declared_weight',
    'public.household_term_food', 'public.part_fate_pending', 'public.placement_state'
  ]::regclass[]) t;
