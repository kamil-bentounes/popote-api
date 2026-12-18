# Le plan de cuisine

Comment Popote calcule le plan d'une session de cuisine (spec Cuisiner § 10.3). Le code est dans
`src/popote_api/domain/plan/` ; il ne lit ni la base ni l'horloge.

## Les étapes du calcul

1. `scaling.retain` met chaque recette à l'échelle et ajoute les gestes qu'elle ne dit pas (sortir, allumer
   le four) : c'est l'instance. Une étape de nature inconnue (« je ne sais pas » d'une recette du foyer) y
   entre comme un geste des mains, qui retient un cuisinier. Une étape du four sans température prend celle
   que sa recette a donnée au four plus tôt (« Enfournez » après « Préchauffez à 200 °C » cuit à 200 °C).
   L'étape « Préchauffez » elle-même ne cuit rien et personne ne la sort : le plan pose son propre
   préchauffage, et ce qui la suivait n'attend que ce qu'elle attendait. « Allumer le four » porte le four
   et la température de son préchauffage, pour la carte, sans tenir le four : le geste se fait pendant la
   dernière minute du plat d'avant. Les gestes qu'une étape sans toi écrit avant son attente (`hands_minutes`,
   « coupez les courgettes et enfournez 40 min ») sont une étape des mains à part, `<recette>:<rang>:hands`,
   mise à l'échelle comme un geste : ce qui précédait l'étape mène à eux, et ils lancent l'attente sans écart.
   Ils ne fusionnent pas (le verbe de l'étape dit son attente) ; d'un « Préchauffez » de la recette, il ne
   reste qu'eux. La cuisine en lit le texte et les lignes à son rang, comme pour l'étape. Une étape sans toi
   que rien ne précède (sinon un « Préchauffez ») reçoit cette étape des mains même sans `hands_minutes`,
   d'une minute : quelqu'un met le plat en route, et ce geste lance le minuteur, pas « C'est parti ».
2. `generator.generate` pose les étapes dans un ordre de priorité, chacune au plus tôt. Un préchauffage
   règle le four pour le premier plat qui commence après lui, à 10 °C près (`validate` le juge) : le
   générateur le pose avec le premier plat qui l'attend, au plus tard avant lui, pour qu'un plat d'une
   autre température ne passe pas entre eux et que le four ne chauffe pas pour rien.
3. `search.search` essaie des ordres et des fusions, et garde le meilleur plan ; `validation.validate` juge le
   plan retenu et le plan d'un seul cuisinier. Un plan refusé lève `InvalidPlan` : une erreur, jamais un
   « aucun plan ».
4. `exact.exact_plan` reprend les menus d'au plus six blocs et 24 étapes : un plan plus court, ou la preuve
   qu'il n'y en a pas.
5. Le meilleur plan donne enfin à un autre cuisinier, libre au même instant, chaque étape qui améliore ainsi
   le score, une après l'autre. Un essai change l'ordre des étapes, jamais le seul cuisinier d'une étape : le
   plan d'un seul cuisinier, quand il gagne, laisserait sinon l'autre sans rien faire.
6. Le plan posé (`computation.posed`) fait attendre à chaque allumage du four les plats d'une autre
   température cuits avant lui : la cuisine donne une carte dès que ce qu'elle attend est fini. Le recalcul
   ne garde pas ces attentes et choisit de nouveau l'ordre du four.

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

La mesure du pire cas fixe `UNITS_PER_STEP` (voir « Le pire cas »).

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

Sur un menu d'au plus `MAX_BLOCKS` blocs et `MAX_EXACT_STEPS` étapes, la recherche exacte essaie, sous chaque choix de fusions, chaque
minute de début et chaque cuisinier de chaque étape, et fait juger chaque plan complet par `validate`. Elle
coupe ce qui ne peut plus passer sous sa limite : le meilleur `leave` moins une minute, ou `HORIZON` quand
la recherche n'a rien trouvé. La grille tient elle-même chaque règle que `validate` jugerait sur la feuille,
pour que chaque plan complet jugé soit valide et abaisse la limite : une étape épinglée commence à 0 avec son
cuisinier, une cuisson que personne ne sort coupe tout d'emblée, et l'écart du four entre deux plats voisins
se juge dès le dernier plat posé (plus tôt, un plat à venir pourrait encore s'intercaler), comme le plat
que règle chaque préchauffage. Sans cela, un recalcul avec deux températures de four usait tout son budget à
juger des plans refusés : plus de 100 s pour un départ de 23 étapes. Un budget de `UNITS` unités (un début
et un cuisinier essayés, ou un plan jugé) la borne sans horloge. Une unité coûte d'autant plus que le menu a d'étapes : 250 000 unités prenaient
environ 5 s sur 10 étapes et 50 s sur 144. `MAX_EXACT_STEPS` garde la recherche exacte sous le pire cas mesuré ; les
cas de référence qu'elle améliore ont au plus 10 étapes.

Sans plan, la réponse dit pourquoi :

- `proved_impossible` : la recherche exacte a tout essayé, aucun plan ne tient en `HORIZON` minutes ;
- `not_found` : elle s'est arrêtée au bout de son budget, ou le menu a trop de blocs ou d'étapes pour elle. Ce
  n'est jamais présenté comme une preuve.

| Constante | Valeur |
|---|---|
| `MAX_BLOCKS` | 6 |
| `MAX_EXACT_STEPS` | 24 |
| `HORIZON` | 120 minutes |
| `UNITS` | 150 000 |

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

## Le pire cas

Le calcul d'un plan est la recherche, puis les bornes, les phrases et le goulot, qui rejoue la recherche avec
une place de plus. Règle : le pire cas mesuré sur le conteneur d'essai tient en 30 s. Sinon, `UNITS_PER_STEP`
baisse d'abord (les cas de référence revérifient la qualité), puis `MAX_PLAN_STEPS`.

`uv run python ops/measure_plan.py` mesure, à graine fixe, avec 4 cuisiniers et 3 appareils :

- le menu maximal de la spec (8 recettes de 40 étapes), coupé à 50, 100, 150, 200 et 320 étapes de recette ;
- le plus long de ses débuts que `check_size` accepte ;
- six recettes de gestes enchaînés, `MAX_EXACT_STEPS` étapes en six blocs, où la recherche exacte va au bout
  de son budget.

Le script sort en erreur si un menu accepté dépasse 30 s ; `uv run pytest -m perf` le lance (pas en CI).
`tests/unit/test_measure_plan.py` épingle les limites sur ce tableau : en changer une fait échouer le test
jusqu'à ce que la mesure suive.

| Limite | Valeur |
|---|---|
| `MAX_PLAN_STEPS` (gestes ajoutés compris) | 150 |
| `UNITS_PER_STEP` | 2 000 |
| `MAX_EXACT_STEPS` | 24 |
| `UNITS` (recherche exacte) | 150 000 |

Mesure locale (Intel Core Ultra 7 165H, Python 3.13) :

| Menu | Étapes du plan | Blocs | Accepté | Durée | Essais |
|---|---|---|---|---|---|
| 50 étapes de recette | 61 | 29 | oui | 1,6 s | 602 |
| 100 étapes de recette | 120 | 53 | oui | 4,2 s | 602 |
| 150 étapes de recette | 176 | 85 | non | 5,8 s | 380 |
| 200 étapes de recette | 236 | 111 | non | 6,7 s | 270 |
| 320 étapes de recette | 374 | 180 | non | 9,4 s | 137 |
| le plus grand accepté | 150 | 70 | oui | 2,9 s | 159 |
| recherche exacte (`UNITS` à 250 000) | 24 | 6 | oui | 8,1 s | 353 |

Le pire cas accepté est celui de la recherche exacte : 8,1 s ici avec 250 000 unités. `MAX_PLAN_STEPS` est le
repli « 5 recettes » de la décision D1.

Sur le conteneur d'essai (15/12/2026, 280 mCPU), par les routes (la session posée en base, le plan demandé, le
travail relu toutes les 2 s ; `ops/preuve_cuisine.py` pour le plus grand accepté, le même menu que la recherche
exacte pour celle-ci), trois fois chacun :

| Menu | Ici | Conteneur d'essai |
|---|---|---|
| le plus grand accepté | 2,9 s | 10,5 à 14,9 s |
| recherche exacte, `UNITS` à 250 000 | 8,1 s | 38,6 à 38,8 s |

Le conteneur est environ 4,8 fois plus lent qu'ici : la recherche exacte passait les 30 s. `UNITS` descend à
150 000, au-dessus des 133 000 qu'exige le cas de référence que seule elle améliore (« Les cas de référence »).
Une partie du calcul ne dépend pas de `UNITS` : sur ce poste chargé, mesurés côte à côte, 250 000 unités
prennent 10,7 et 11,9 s, 150 000 en prennent 7,6 et 7,7 s, soit environ 26 s attendues sur le conteneur. À
remesurer sur l'essai une fois déployé. Le menu maximal de la spec (9,4 s ici) y passerait les 30 s :
`MAX_PLAN_STEPS` reste à 150.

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
  étapes à l'échelle, liens, dépendances, rangs des cuisiniers, appareils et places, écart d'enchaînement,
  épingles d'un recalcul. Un cuisinier y est un rang : aucun prénom, aucun identifiant de personne. Une
  instance sans épingle n'en écrit pas la clé : les versions d'avant les épingles restent les mêmes.
- `PLAN_ALGO_VERSION` augmente quand la recherche change : les mêmes entrées ne rendent plus le même plan.
  Un test épingle la version d'une instance : la changer est une décision.
- `fingerprint.inputs_hash(version, base_version)` sont les entrées d'un calcul : la version voulue et celle
  du plan d'où part un recalcul (nulle pour un premier plan). Mêmes entrées et même plan de départ, même plan.
- `fingerprint.plan_seed(session_id, inputs_hash)` est la graine de la recherche : les 8 premiers octets du
  SHA-256 de la session et des entrées. Jamais `hash()`, qui change d'un processus à l'autre.

## Le recalcul en cours de cuisine

`replan.compute_replan(inputs)` replanifie ce qui reste quand la cuisine s'écarte du plan (tâche S13). Ses
entrées sont les étapes pas encore finies, telles que le plan courant les a posées (l'instantané de chaque
étape porte ses places et le lien qui la tient à la précédente, `link`), et pour celles en cours les minutes
qui leur restent :

- une étape en cours, tenue par un cuisinier encore là (ou par personne, une étape « sans toi »), devient une
  **épingle** : elle commence à l'instant 0, avec ce cuisinier, pour ce qui lui reste. Le générateur pose
  d'abord les groupes qui en tiennent une, ne lui essaie que ce début et ce cuisinier, même quand le plan est
  réservé à un seul cuisinier ; `validate` refuse un plan qui la déplace (`Rule.PIN`) ; elle ne fusionne
  pas. Une étape en cours dont le cuisinier est parti repart de zéro chez un autre ;
- un lien ou une dépendance vers une étape finie tombe ; une étape en cours qui attend encore une étape pas
  finie contredit les entrées (`entree_invalide`) ;
- les étapes restantes n'ont plus d'aliment ni de geste : la fusion s'est jouée au premier plan ;
- la version est l'empreinte de ce qui reste, la graine sort aussi de la version du plan d'où il part, et le
  plan courant est le `previous` de la recherche : à fin égale, elle garde le plan qui change le moins de
  cartes ;
- aucun plan (un appareil devenu indisponible, des épingles qui se gênent) : `sans_plan`, et la cuisine garde
  son plan.

Ce qui le met en file (migration 0400) : une étape finie à plus de 5 minutes de son plan, une étape passée ou
ratée, un départ, une arrivée, une panne, la reprise après une pause, « + 5 min » qui finit une cuisson à plus
de 5 minutes de son plan, une recette retirée en cuisine. Un seul attend par session ; rien n'est mis en file
en pause, la reprise en met un. Le départ, l'arrivée et la panne le lancent après leur réponse : celui qui part
ne relit plus sa cuisine. Pour les autres gestes, l'écran qui relit sa cuisine le lance ; `pg_cron` le reprend
sinon.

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

## Le calcul d'un travail

Une demande de plan est un travail (`cook_job`, migrations 0337 et 0338). `infra/plan_worker.py` le mène au
bout :

1. `cuisiner_prend_un_travail` le prend sous un bail de `LEASE_S` (90 s), seulement quand un processus de
   calcul est libre (`min(2, usable_cpus())`, les CPU entiers du quota du conteneur, au moins un : sous
   0,28 CPU, deux calculs ensemble passeraient chacun la garde de `JOB_MAX_S`) : un travail qui attend sa
   place n'use ni bail ni essai, et son foyer n'a aucun travail en cours.
2. `cuisiner_lit_les_entrees` rend le menu, les cuisiniers présents et les appareils, en une transaction.
   Chaque étape porte aussi `household_minutes` (0398), la durée apprise ou dite du foyer pour les parts
   écrites : le calcul la met à l'échelle à la place de la durée écrite.
3. `computation.compute_within(inputs, JOB_MAX_S)` tourne dans un processus à part (`spawn`) : la boucle
   d'événements continue de répondre. `compute` lit les entrées, met à l'échelle, contrôle la taille, puis
   cherche avec la graine de la session ; il rend les dix clés que la pose attend. Le bail est renouvelé
   toutes les `RENEW_EVERY_S` (30 s) pendant le calcul.
4. `cuisiner_pose_le_plan` pose le plan ; si les entrées ont changé pendant le calcul, le travail est
   `superseded` et rien n'est posé.

Le temps d'un menu proposé (« 1 h 50 à deux », 0402) suit le même chemin dans un travail `preview` : ses
entrées sont le menu proposé (`menu_hash`), avec les cuisiniers et les appareils de la session, sinon de la
dernière, sinon du foyer (`private.cuisiner_entrees_d_un_apercu`) ; la pose garde `finish_min` dans
`preview_minutes`, sans toucher à la session.

Un échec connu abandonne le travail avec son code (`cuisiner_abandonne_le_travail`) : `trop_gros` au-delà de
`MAX_PLAN_STEPS`, `entree_invalide` pour une recette disparue, une durée manquante, un appareil
absent ou trop petit, une boucle, aucun cuisinier ; `calcul_trop_long` au-delà de `JOB_MAX_S` (60 s), une
garde qui ne sert qu'à ne jamais pendre. Si le processus du calcul meurt, le pool est recréé et le travail
reste en cours jusqu'à l'échéance de son bail ; repris, il donne le même plan. Une autre erreur remonte :
le travail est repris à l'échéance, puis abandonné (`calcul_abandonne`) après trois essais.

## La reprise d'un travail

Le conteneur de l'API dort quand personne ne s'en sert, et rien ne garantit qu'il calcule après avoir répondu.
Un travail en attente ou au bail échu est donc repris de deux façons :

- **par la lecture qui le suit** : elle mène le travail lu (`run(job)`) ;
- **par `pg_cron`** (migration 0339) : chaque minute, `private.cuisiner_reveille_les_travaux` regarde s'il existe
  un travail dû, celui que `cuisiner_prend_un_travail` prendrait. Seulement alors, elle appelle
  `POST /internal/cooking/jobs/resume`, signé, par `pg_net`. Elle n'appelle jamais deux fois en 55 s, et elle
  attend 5 minutes après un appel refusé ou resté sans réponse. Chaque passe qui avait du travail laisse une
  ligne dans `private.cook_job_wakeup`.

La route lance un vidage par processus de calcul, et seulement s'il n'en tourne pas déjà : un vidage prend
des travaux tant qu'il en reste. Elle attend les vidages au plus `RESUME_WAIT_S` (20 s, sous le délai de
25 s d'une requête), puis rend `{"draining": n}`, le nombre de vidages encore en cours. Ces vidages
appartiennent au `PlanWorker` et continuent après la réponse ; l'arrêt de l'API les annule. Un travail
interrompu ainsi reste en cours jusqu'à l'échéance de son bail, puis il est repris.

Une purge de nuit (`private.cuisiner_purge_les_travaux`, 03 h 31 UTC) retire les travaux finis depuis
7 jours, dont le plan reste, et les passes du réveil de plus de 30 jours. Elle saute les lignes qu'une autre
transaction tient.
