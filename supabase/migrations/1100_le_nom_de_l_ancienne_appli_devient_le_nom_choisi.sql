-- ═══════════════════════════════════════════════════════════════════════════
-- 1100 · LE NOM QUE L'ANCIENNE APPLI A DONNÉ AU FOYER DEVIENT SON NOM CHOISI
--
-- Un foyer créé par l'ancienne appli porte le nom qu'on y a tapé dans `household.name` ; 0303 n'a pas reporté ces noms
-- dans `custom_name`. La nouvelle appli, qui n'affiche que `custom_name`, ne montre donc pas ce nom et ne peut pas
-- l'effacer. Ce nom est celui que le foyer a choisi : il est reporté dans `custom_name`, pour qu'il s'affiche et
-- puisse être changé.
--
-- Seul un foyer dont `custom_name` est nul et dont `name` n'est ni le nom par défaut de la création (« Mon foyer »,
-- 0091) ni hors de la forme `public.nom_de_foyer` (même règle que `private.tg_household_version`, qui rogne et
-- vérifie de la même façon) est touché. Le déclencheur `household_version` fait avancer `name_version`.
-- Une seconde passe ne trouve plus rien : la migration est idempotente.
--
-- COMPATIBLE avec l'appli en ligne : aucune structure ne change, `name` garde son sens (hors espaces autour).
-- RETOUR ARRIÈRE : irréversible : corriger en avant. Rien ne distingue un nom reporté d'un nom choisi ensuite ;
--   un foyer qui ne veut plus de nom l'efface par `public.renomme_le_foyer(null, …)`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

update public.household
   set custom_name = btrim(name)
 where custom_name is null
   and btrim(name) <> 'Mon foyer'
   and pg_input_is_valid(btrim(name), 'public.nom_de_foyer');
