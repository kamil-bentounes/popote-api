-- ═══════════════════════════════════════════════════════════════════════════
-- 0463 · LES PRODUITS PAR NOM COMPARABLE (plan Semaine et Frigo, W16a)
--
-- Le déclencheur `aliment_lie_les_produits` (0452) cherche les produits du foyer par `nom_comparable(label)` à chaque
-- aliment appris ou renommé : sans index, il lit tout le stock du foyer et calcule le nom de chaque ligne, et un
-- import d'aliments devient quadratique (2 000 aliments sur 2 000 produits : 38 s).
--
-- COMPATIBLE avec l'appli en ligne : un index seul, qui ne change aucune réponse.
--
-- Retour arrière :
--   drop index public.stock_item_par_nom;
-- ═══════════════════════════════════════════════════════════════════════════

create index stock_item_par_nom on public.stock_item (household_id, public.nom_comparable(label));
