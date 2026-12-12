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

L'appelant donne la graine (voir « La version et la graine ») : les mêmes entrées et la même graine rendent
le même plan, quel que soit le processus.

| Constante | Valeur |
|---|---|
| `TRIALS_PER_STEP_AND_COOK` | 20 |
| `MAX_TRIALS` | 600 |
| `RANDOM_SHARE` | 0,6 |
| `NOISE_SHARE` | 0,5 |

Ce sont des valeurs de départ : la mesure du pire cas les fixe.

## Les bornes basses

À taille réelle, on ne prouve pas que le plan est le meilleur. `bounds.bounds` donne des bornes sous
lesquelles aucun plan ne passe ; un test par propriétés le vérifie sur des menus tirés au hasard.

| Borne | Ce qu'elle mesure | Sous |
|---|---|---|
| `critical_path` | Le plus long chemin d'étapes qui s'attendent, liens, dépendances et sorties compris | `finish` |
| `held_path` | Le plus long de ces chemins qui finit par un geste ou une surveillance | `leave` |
| `hands_per_cook` | Les minutes de gestes et de surveillance divisées par le nombre de cuisiniers, arrondies au-dessus | `leave` |
| `appliance_load` | Par appareil, la somme durée × places de ses plats divisée par ses places, arrondie au-dessus | `finish` |

Les bornes se calculent sur l'instance du plan rendu, fusions comprises : une fusion raccourcit les gestes,
et la borne de l'instance sans fusion peut dépasser le plan.

## La version et la graine

- `fingerprint.fingerprint(instance)` est la version du plan : les 16 premiers octets, en hexadécimal, du
  SHA-256 du JSON canonique (clés triées, séparateurs fixes) de `PLAN_ALGO_VERSION` et de toute l'instance :
  étapes à l'échelle, liens, dépendances, rangs des cuisiniers, appareils et places, écart d'enchaînement.
  Un cuisinier y est un rang : aucun prénom, aucun identifiant de personne.
- `PLAN_ALGO_VERSION` augmente quand la recherche change : les mêmes entrées ne rendent plus le même plan.
  Un test épingle la version d'une instance : la changer est une décision.
- `fingerprint.inputs_hash(version, base_version)` sont les entrées d'un calcul : la version voulue et celle
  du plan d'où part un recalcul (nulle pour un premier plan). Mêmes entrées et même plan de départ, même plan.
- `fingerprint.plan_seed(session_id, inputs_hash)` est la graine de la recherche : les 8 premiers octets du
  SHA-256 de la session et des entrées. Jamais `hash()`, qui change d'un processus à l'autre.

## Ce que le plan dit

`sentences.sentences(instance, plan)` rend ce que le plan a gagné : des phrases d'une liste fermée, remplies de
codes et de nombres, trois au plus, dans cet ordre. L'écran compose le texte ; un cuisinier y est un rang.

| Phrase | Dite quand | Exemple à l'écran |
|---|---|---|
| `Merged(recipes, gesture, food)` | Le plan a gardé une fusion ; celle qui sert le plus de recettes | J'émince les oignons des 3 recettes en une fois. |
| `OvenChain(recipes)` | Deux plats de recettes différentes passent l'un après l'autre au four ; les plus tôt | Le four enchaîne : lasagnes, puis gratin. |
| `DuringCooking(cooking_recipe, working_recipe)` | Le plus long geste d'une recette tient tout entier dans la cuisson d'une autre | Pendant que le curry mijote, vous montez les lasagnes. |
| `SharedWork(cooks, minutes)` | Deux cuisiniers au moins ont des minutes de gestes | 52 min de gestes pour toi, 49 pour l'autre. |
| `LongestFirst(recipe)` | La recette la plus longue commence la première alors que le menu la met plus loin | On commence par le curry : c'est lui le plus long. |

Les gestes ajoutés par le plan (sortir, allumer le four) et le préchauffage ne font pas de phrase.

- **Au lieu de** : `sentences.instead_of(result)` rend le `leave` du plan d'un seul cuisinier quand il y en a
  un et que le plan rendu gagne au moins `INSTEAD_OF_MIN_GAIN` (10) minutes sur lui ; sinon rien.
- **Le goulot** : `sentences.bottleneck(instance, plan, seed=…)` prend, parmi les appareils qui manquent à un
  moment de place pour leur plus petit plat, le plus chargé (`appliance_load`), et rejoue la recherche avec la
  même graine et une place de plus. Une carte n'est rendue que si le gain atteint `BOTTLENECK_MIN_GAIN` (5)
  minutes, et jamais pour un appareil qui a déjà `MAX_APPLIANCE_PLACES` (8) places.
