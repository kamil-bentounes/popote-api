-- ═══════════════════════════════════════════════════════════════════════════
-- 0460 · « AUJOURD'HUI » RETIRE L'ANCIEN RÈGLEMENT DES CHOSES (plan Semaine et Frigo, W17, MS11 ; le « contract » de
-- 0459)
--
-- Depuis 0459, l'écran lit les règles du frigo et règle ses choses par ses gestes. Restaient, pour l'API d'avant :
--  - `public.regle_une_chose` à quatre paramètres et `public.annule_un_jete` (0239), avec leur journal
--    `public.chore_resolution` et `public.chore_resolution_portion`, et le déclencheur `portion_quitte_jetee` qui en
--    oubliait une part ;
--  - les règles provisoires du frigo (C5) : `private.seuils_du_frigo` et `private.parts_du_frigo` (0232), et
--    `private.case_du_repas` (0233), que plus aucune fonction n'appelle.
--
-- À DÉPLOYER APRÈS l'API de 0459, qui n'appelle plus que `regle_une_chose` à cinq paramètres et
-- `annule_un_reglement`. Une fonction de l'ancien chemin restée en place contournerait les gestes du frigo : elle
-- jette sans la règle « un plat » ni la confirmation d'une part liée à un repas passé.
--
-- Irréversible : corriger en avant. Les « Jeté » réglés ne servaient qu'à les annuler pendant 30 s et ne se
-- reconstruisent pas ; ce qu'ils disaient (la part jetée, puis rendue) reste dans `public.portion_event`. Remettre
-- l'ancien chemin, ce serait rejouer 0239 (§ 1, 2, 5 et 6), `seuils_du_frigo` et `parts_du_frigo` de 0232, et
-- `case_du_repas` de 0233.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

drop trigger portion_quitte_jetee on public.portion;
drop function private.oublie_le_jete();

drop function public.regle_une_chose(text, uuid[], date, text);
drop function public.annule_un_jete(uuid, date, text);
drop table public.chore_resolution_portion;
drop table public.chore_resolution;

drop function private.parts_du_frigo(uuid, timestamptz, date);
drop function private.seuils_du_frigo();
drop function private.case_du_repas(uuid, uuid, date, text);
