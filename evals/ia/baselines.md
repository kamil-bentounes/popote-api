# Les baselines des évaluations de l'IA

Les taux de référence de chaque jeu, mesurés par une passe réelle (plan 0.5 IA, I16 ; plan des évaluations,
§ 1). L'exécuteur (`python -m popote_api.ia.evals`) les lit : une mesure jouée sur 10 cas au moins qui perd
plus de 2 points face à sa baseline est une régression, et le rapport est refusé. Pour un même jeu, une même tranche et une même
mesure, la dernière ligne l'emporte.

Ce fichier ne s'écrit pas à la main : `uv run python -m popote_api.ia.evals.baselines ajouter <rapport.json>…`
y inscrit les taux d'un rapport réel, accepté, de l'étage 1, le jeu entier passé, chaque ligne avec
l'empreinte (sha256) du rapport qui la prouve. La procédure et son prix sont dans `docs/exploitation.md`
(« Passe réelle d'admission »).

Aucune passe réelle n'a encore eu lieu : le tableau est vide, et aucune fonction n'est admise sur une mesure.

## Taux

| date | jeu | tranche | mesure | taux | rapport |
|---|---|---|---|---|---|

## Matrice « tâche → tête de chaîne, réflexion, niveau de chaque repli »

Écrite par le propriétaire d'après `python -m popote_api.ia.evals.baselines matrice <couts-….json>`, puis
reportée dans `llm-config.yaml` (une admission cite l'empreinte de son rapport).

| tâche | tête de chaîne | réflexion | replis (niveau) | rapports |
|---|---|---|---|---|
