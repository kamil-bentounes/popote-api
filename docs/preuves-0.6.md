# Preuves de l'étape 0.6 : la voix et les photos

Chaque critère d'acceptation des specs qui parle de voix ou de photo reçoit ici la preuve de 0.6 qui le ferme :
un test, un jeu d'évaluation ou une mesure. **Un critère sans preuve reste ouvert**, et le rapport au propriétaire
dit ce qui manque tant qu'il en reste un.

Le relevé se refait avec les specs de `popote-web` :

```sh
uv run python ops/releve_criteres_voix_photo.py ../popote-web/docs/superpowers/specs
```

Il rend 0 quand tout critère relevé est fermé, et 1 quand un critère reste ouvert ou quand une ligne d'ici ne
vise plus aucun critère (une spec renumérotée) ; il liste les uns et les autres. Un critère est relevé quand un
de ses mots commence par photo, voix, vocal, vocaux, dict, ticket ou étiquette : le relevé ramène donc aussi des
critères où le mot a un autre sens. Ceux-là ne se ferment qu'avec la raison écrite (« Hors voix et photo : … »).

La colonne « Preuve » est la seule que lit le script : vide ou « — », le critère est ouvert. « Ce qui manque »
nomme les tâches du plan 0.6 (`popote-web/docs/superpowers/plans/2026-11-14-socle-0-6-voix-photos.md`) et les
PR qui portent déjà une partie de la preuve.

## Relevé du 12/12/2026 : 18 critères, 3 hors voix et photo, 15 ouverts

| Critère | Preuve | Ce qui manque |
|---|---|---|
| `monde-budget/10` | Hors voix et photo : l'étiquette est le poste qu'on donne à une opération. | |
| `monde-budget/16` | — | La route de la voix (J2) ; le filtre des montants dits est dans #462. |
| `monde-budget/37` | Hors voix et photo : l'étiquette est le poste qu'on donne à une opération. | |
| `parcours-aujourdhui/8` | — | La voix (J2) et les mains libres (J5) : un « oui » dit pendant que Popote parle ne valide rien. |
| `parcours-aujourdhui/14` | — | La lecture d'étiquette (J7) et le jeu `injection_photo` (J11). |
| `monde-cuisiner/5` | — | Les parts non écrites sur la photo restent « supposées » (J10, #1001) ; le jeu `recette_photo` (J11) et l'écran (J7, popote-web). |
| `monde-cuisiner/23` | — | La route de la voix (J2) ; le filtre des montants dits est dans #462. |
| `monde-cuisiner/47` | — | Photo lue en mémoire et jamais gardée (J6 : #308, #466) ; la recette en photo laisse le seau et le brouillon sans la photo, même en échec, et refuse une quatrième photo (J10, #1001) ; les deux lignes lues avant l'envoi (J7, popote-web). |
| `monde-cuisiner/48` | — | La route de la voix (J2) : le filtre de #462 ne tait que les montants, pas les objectifs ni les pourcentages. |
| `monde-cuisiner/55` | — | La dictée (J1, format audio en question) et l'écoute de 3 minutes (popote-web). |
| `monde-foyer-reglages/35` | — | La limite du jour appliquée à la dictée et à la voix (J1, J2). |
| `monde-foyer-reglages/45` | — | La voix retenue ou celle de l'appareil (J3, décision en J12) ; la ligne grisée (popote-web). |
| `monde-semaine-frigo/5` | Hors voix et photo : l'étiquette est celle d'un plat posé dans la semaine. | |
| `monde-semaine-frigo/17` | — | La lecture du frigo (J7) ; la photo jamais gardée (J6 : #308, #466). |
| `monde-semaine-frigo/36` | — | La lecture du frigo (J7), le jeu `injection_photo` (J11) ; l'avertissement des 2 ans (popote-web). |
| `monde-semaine-frigo/49` | — | La même phrase dictée (J1) ; le ticket est la carte du récapitulatif. |
| `monde-semaine-frigo/61` | — | La lecture du frigo (J7) ; rien de coché d'avance (popote-web). |
| `monde-semaine-frigo/63` | — | La lecture d'un ticket de caisse et d'une étiquette (J7) ; la ligne retirée (popote-web). |
