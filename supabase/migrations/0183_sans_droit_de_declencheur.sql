-- ═══════════════════════════════════════════════════════════════════════════
-- 0183 · `authenticated` ET `anon` N'ONT PLUS `trigger`, `truncate` NI `references` SUR AUCUNE TABLE
--
-- Pourquoi : Supabase accorde par défaut `arwdDxtm` aux rôles de l'API sur toute table de `public`. Le droit `trigger`
-- laisse un membre connecté créer un déclencheur sur une table qu'il peut modifier : le code du déclencheur s'exécute avec
-- les droits de celui qui écrit, et, quand l'écriture passe par une fonction `security definer`, avec ceux du propriétaire.
-- Trouvé en revue de 0.4ter F2 sur `user_profile` : un membre aurait contourné la garde du rôle du foyer. `truncate` vide
-- une table sans passer par la RLS ; `references` crée des clés étrangères qui bloquent la suppression d'une ligne.
-- Aucune route ni aucune fonction de l'appli n'en a besoin (l'appli en ligne non plus : `select`, `insert`, `update`,
-- `delete` seulement).
--
-- Les privilèges par défaut du propriétaire des migrations (`postgres`) sont retirés aussi : une table créée plus tard naît
-- sans ces trois droits. Ceux de `supabase_admin` (tables créées depuis le tableau de bord) ne sont pas à nous : le test de
-- surface (`tests/integration/test_surface.py`) échoue si une table en porte.
--
-- COMPATIBLE avec l'appli en ligne : aucun droit utile retiré. RETOUR ARRIÈRE :
--   grant trigger, truncate, references on all tables in schema public to anon, authenticated;
--   alter default privileges for role postgres in schema public grant trigger, truncate, references on tables
--     to anon, authenticated;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

revoke trigger, truncate, references on all tables in schema public from anon, authenticated;

alter default privileges for role postgres in schema public
  revoke trigger, truncate, references on tables from anon, authenticated;
