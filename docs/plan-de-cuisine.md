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
4. `exact.exact_plan` reprend les menus d'au plus six blocs : un plan plus court, ou la preuve qu'il n'y en
   a pas.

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

Puis viennent les essais, bornés par un budget d'unités de travail et jamais par l'horloge : une unité est un
début essayé pour une étape par le générateur, et un essai qui a un plan précédent paie en plus une unité par
étape pour compter ses changements. Le budget vaut `UNITS_PER_STEP` par étape, pour au plus `MAX_TRIALS`
essais. Les premiers essais, jusqu'à la part `RANDOM_SHARE` des essais permis ou des unités, tirent les
fusions et un ordre : le plus long chemin restant d'abord, plus un bruit d'au plus `NOISE_SHARE` du plus long
chemin. Les autres échangent deux étapes voisines du meilleur plan trouvé, toujours depuis le meilleur. Un
essai abandonne dès qu'un groupe posé retient un cuisinier au-delà du `leave` du meilleur plan : il ne
pourrait plus gagner. Les candidats obligatoires ne dépensent pas d'unités et ne sont jamais abandonnés : le
plan rendu n'est jamais plus long que le leur, quel que soit le budget.

Seuls le plan retenu et le plan d'un seul cuisinier passent par `validate` ; les tests font juger chaque plan
offert (`check_every_plan`).

L'appelant donne la graine (voir « La version et la graine ») : les mêmes entrées et la même graine rendent
le même plan, quel que soit le processus.

| Constante | Valeur |
|---|---|
| `UNITS_PER_STEP` | 2 000 |
| `MAX_TRIALS` | 600 |
| `RANDOM_SHARE` | 0,6 |
| `NOISE_SHARE` | 0,5 |
| `ATTEMPTS_PER_STEP` (un appel du générateur) | 1 000 |

Ce sont des valeurs de départ : la mesure du pire cas les fixe.

### Les propriétés

`tests/unit/test_plan_properties.py` tire 500 menus à graine fixe (de 1 à 6 recettes, de 1 à 4 cuisiniers,
un four et de 0 à 3 autres appareils) et vérifie sur chacun : chaque plan offert est valide ; deux appels
rendent le même résultat ; le plan ne passe sous aucune borne basse ; il n'est jamais plus long que celui
d'un seul cuisinier. Le même menu, où une étape s'intercale entre les deux bouts d'un lien et dure plus que
son écart permis, n'a aucun plan. Qu'un cuisinier de plus n'allonge pas le plan n'est qu'une tendance : la
recherche n'est pas exacte. Ces propriétés valent pour tout budget : le test en prend de petits.

## La recherche exacte

Le générateur pose chaque bloc (des étapes reliées par des liens) d'un coup, au plus tôt. Il manque donc les
plans où une étape attend une minute de plus pour laisser passer le geste d'un autre bloc : un seul
cuisinier émince en 3 minutes pendant que le riz cuit, si la sortie du riz attend une minute ; posés au plus
tôt, les deux blocs prennent 15 minutes au lieu de 13.

Sur un menu d'au plus `MAX_BLOCKS` blocs, la recherche exacte essaie, sous chaque choix de fusions, chaque
minute de début et chaque cuisinier de chaque étape, et fait juger chaque plan complet par `validate`. Elle
coupe ce qui ne peut plus passer sous sa limite : le meilleur `leave` moins une minute, ou `HORIZON` quand
la recherche n'a rien trouvé. Un budget de `UNITS` unités (un début et un cuisinier essayés, ou un plan
jugé) la borne sans horloge.

Sans plan, la réponse dit pourquoi :

- `proved_impossible` : la recherche exacte a tout essayé, aucun plan ne tient en `HORIZON` minutes ;
- `not_found` : elle s'est arrêtée au bout de son budget, ou le menu a plus de `MAX_BLOCKS` blocs. Ce n'est
  jamais présenté comme une preuve.

| Constante | Valeur |
|---|---|
| `MAX_BLOCKS` | 6 |
| `HORIZON` | 120 minutes |
| `UNITS` | 250 000 (environ 1,3 s) |

## Les cas de référence

Quarante menus mesurent la recherche (`tests/unit/test_plan_reference.py`) : six écrits à la main (l'exemple
de la spec avec lasagnes, curry et gratin ; le plan emboîté ; un changement de four ; une fusion ; deux
cuisiniers ; un appareil goulot) et 34 fabriqués à graine fixe. Une empreinte fige les cas fabriqués ; un cas
qui fait échouer la recherche reste dans la liste. Deux oracles, propres aux tests, donnent la référence :

- l'oracle de la grille, pour les petits menus (au plus 5 blocs, une dizaine d'étapes de 6 minutes au plus,
  24 minutes en tout) : il avance minute après minute et essaie de lancer ou non chaque étape prête. Il donne
  le plus petit `leave` de tous les plans, et la recherche doit l'atteindre ;
- l'oracle des ordres, pour les menus de 6 à 8 blocs et l'exemple de la spec : il essaie le générateur sur
  chaque ordre des blocs et chaque choix de fusions. La recherche doit finir à 5 % au plus de son meilleur
  `leave`, arrondi à la minute du dessus.

`UNITS` vient de ces cas : sur l'un d'eux, les essais du générateur restent à 56 minutes quand 52 sont
possibles, et seule la recherche exacte, avec 133 000 unités, trouve les 52.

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
