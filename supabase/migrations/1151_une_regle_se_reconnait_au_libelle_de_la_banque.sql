-- ═══════════════════════════════════════════════════════════════════════════
-- 1151 · UNE RÈGLE SE RECONNAÎT AU LIBELLÉ DE LA BANQUE (vérification finale, verif-monde-budget : spec Budget
--        l.457, « Compris. Burger Express, c'est fast-food »)
--
-- « Ce que j'ai retenu » et la bulle d'après un rangement citaient le motif normalisé d'une règle (« prlv edf clients
-- particuliers ») : des minuscules sans accent que personne n'a jamais lues. `/budget/label-rules` rend désormais
-- `example_label`, le libellé de la dernière opération que la règle reconnaît, tel que la banque l'écrit, lu dans le
-- même périmètre qu'elle (le joint pour une règle du foyer, le perso de son titulaire pour une règle perso).
--
-- La lecture cherche, pour chaque règle, l'opération la plus récente dont le motif est le sien. Le motif de chaque
-- opération est une colonne calculée (`label_pattern`), indexée : la lecture ne calcule rien, et la personne lit cette
-- colonne comme le libellé dont elle vient, sans droit sur `private.budget_motif`. Redéfinir `private.budget_motif`
-- demandera de recalculer la colonne.
--
-- NUMÉRO : tranche 1150-1159 (0910-0919 pleine).
-- DROITS : `select (label_pattern)` à `authenticated`, comme `label` ; la RLS de la table s'applique (l'historique
--   d'avant la mise en place ne nomme donc aucune règle). Le calcul demande le droit d'exécuter `private.budget_motif` :
--   seules des fonctions `security definer` écrivent la table, c'est le leur.
-- VERROUS : `access exclusive` sur `budget_operation` le temps de la réécrire : les lectures et les écritures attendent,
--   la table est petite.
-- COMPATIBLE avec l'appli en ligne : une colonne en plus, qu'aucune écriture ne pose (Postgres la calcule).
-- RETOUR ARRIÈRE : `alter table public.budget_operation drop column label_pattern` (l'index part avec elle).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_operation
  add column label_pattern text generated always as (private.budget_motif(label)) stored;
create index budget_operation_motif_idx on public.budget_operation (household_id, scope, label_pattern, op_date desc);
grant select (label_pattern) on table public.budget_operation to authenticated;
