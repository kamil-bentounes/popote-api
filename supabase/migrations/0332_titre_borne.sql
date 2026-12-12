-- ═══════════════════════════════════════════════════════════════════════════
-- 0332 · LE TITRE D'UNE RECETTE TIENT EN 200 CARACTÈRES (voie R, R3c ; normes de l'API § 3.4)
--
-- La liste des recettes trie sur le titre, et son curseur le porte : un texte qui sert de clé de tri est borné à 200
-- caractères, pour que le curseur reste court. Un titre nul reste permis. Le plus long titre du catalogue semé en
-- compte 31 ; si une base en portait un plus long, l'ajout de la contrainte échouerait et rien ne serait écrit.
-- Compatibilité : l'appli en ligne n'écrit pas de titre plus long ; un import qui en porterait un serait refusé.
-- La vérification parcourt la table sous verrou exclusif : quelques milliers de lignes, sous `lock_timeout`.
--
-- RETOUR ARRIÈRE : `alter table public.recipe drop constraint recipe_title_length;`.
-- ═══════════════════════════════════════════════════════════════════════════

set local lock_timeout = '3s';

alter table public.recipe add constraint recipe_title_length check (char_length(title) <= 200);
