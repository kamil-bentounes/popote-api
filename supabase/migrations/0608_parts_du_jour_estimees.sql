-- ═══════════════════════════════════════════════════════════════════════════
-- 0608 · LES PARTS D'UN FOYER SONT ESTIMÉES À QUELQUES DIZAINES (finitions API, point 1 ; suite de 0607)
--
-- Les tâches du jour d'« Aujourd'hui » joignent les parts d'un foyer (`private.parts_*`, 0272) aux cases et aux
-- barquettes. Comptées 1 000 lignes, comme toute fonction qui rend une table, elles faisaient hacher toutes les cases
-- de la base, tous foyers confondus. Un foyer a quelques dizaines de parts au plus : l'estimation le dit, et la
-- jointure passe par les clés. `tests/integration/test_today_perf.py` compte, table par table, les lignes lues par
-- l'écran, seul puis avec des voisins.
--
-- Un `create or replace` de l'une de ces fonctions remettrait son estimation à 1 000 : il doit redire `rows 20`.
-- DROITS : inchangés (`alter function … rows` ne touche pas aux privilèges).
-- COMPATIBLE avec l'appli en ligne : mêmes fonctions, mêmes lignes ; seul le plan change.
-- RETOUR ARRIÈRE : `alter function … rows 1000` pour chacune des quatre fonctions.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter function private.parts_reservees(uuid, timestamptz) rows 20;
alter function private.parts_a_jeter_liees(uuid, timestamptz) rows 20;
alter function private.parts_a_sortir(uuid, timestamptz) rows 20;
alter function private.parts_a_manger_aujourdhui(uuid, timestamptz) rows 20;
