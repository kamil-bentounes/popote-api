# Le plan de cuisine

Comment Popote calcule le plan d'une session de cuisine (spec Cuisiner § 10.3). Le code est dans
`src/popote_api/domain/plan/` ; il ne lit ni la base ni l'horloge.

## Les étapes du calcul

1. `scaling.retain` met chaque recette à l'échelle et ajoute les gestes qu'elle ne dit pas (sortir, allumer
   le four) : c'est l'instance.
2. `generator.generate` pose les étapes dans un ordre de priorité, chacune au plus tôt.
3. `search.search` essaie des ordres et des fusions, et garde le meilleur plan ; `validation.validate` juge le
   plan retenu et le plan d'un seul cuisinier. Un plan refusé lève `InvalidPlan` : une erreur, jamais un
   « aucun plan ».

## Ce que la recherche cherche

Le score se compare champ après champ ; le plus petit gagne.

| Ordre | Champ | Ce qu'il mesure |
|---|---|---|
| 1 | `leave` | Le dernier instant où un geste ou une surveillance retient quelqu'un, sorties comprises |
| 2 | `finish` | La fin de la dernière étape |
| 3 | `changed` | Depuis le plan précédent : les étapes qui changent de cuisinier, plus les paires d'étapes dans l'autre ordre |
| 4 | `idle` | Les trous de chaque cuisinier entre son premier début et sa dernière fin |
| 5 | `imbalance` | L'écart de minutes occupées entre le cuisinier le plus chargé et le moins chargé |

`changed` passe avant les deux derniers : à fin égale, le plan change le moins de cartes à venir. Il passe
après `leave` et `finish` : un plan plus court gagne, même s'il change des cartes.

## Les candidats et les essais

Trois candidats sont toujours essayés :

- le plan d'un seul cuisinier, le premier présent, dans l'ordre du menu : le plan rendu n'est jamais plus
  long, et c'est lui que compare « au lieu de » ;
- l'ordre du menu, avec tous les cuisiniers ;
- l'ordre du plan précédent, s'il y en a un, avec ses fusions.

Puis vient un nombre fixé d'essais, jamais borné par l'horloge : `TRIALS_PER_STEP_AND_COOK` par étape et
par cuisinier, au plus `MAX_TRIALS`. Les premiers (`RANDOM_SHARE`) tirent les fusions et un ordre : le plus
long chemin restant d'abord, plus un bruit d'au plus `NOISE_SHARE` du plus long chemin. Les autres échangent
deux étapes voisines du meilleur plan trouvé, toujours depuis le meilleur.

L'appelant donne la graine : les mêmes entrées et la même graine rendent le même plan, quel que soit le
processus.

| Constante | Valeur |
|---|---|
| `TRIALS_PER_STEP_AND_COOK` | 20 |
| `MAX_TRIALS` | 600 |
| `RANDOM_SHARE` | 0,6 |
| `NOISE_SHARE` | 0,5 |

Ce sont des valeurs de départ : la mesure du pire cas les fixe.
