# La CI

Le compte gratuit fait tourner 20 jobs à la fois, pour `popote-api` et `popote-web` ensemble ; une dizaine de
chantiers poussent en même temps. Ce qui compte n'est donc pas la durée d'un run, mais le nombre de jobs
multiplié par leur durée (les minutes-jobs) : c'est elle qui fait la file d'attente.

## Ce qui tourne, et quand

| Job (`ci.yml`, `workflows.yml`, `codeql.yml`) | Brouillon | Prête, `main` |
|---|---|---|
| `python` : ruff, mypy, tests unitaires (`-n auto`, puis ceux marqués `serie`), pip-audit | oui | oui |
| `secrets` : gitleaks (dépôt public : un secret poussé est exposé tout de suite) | oui | oui |
| `base` : réussi quand ses parts ont réussi, chacune sur sa pile Supabase : Vitest, et deux moitiés des tests d'intégration (quatre processus, puis ceux marqués `serie`) | non | oui |
| `contrat`, `image` (trivy), `semgrep`, `workflows` (actionlint, zizmor), `dependances` | non | oui |
| `analyse` (CodeQL : actions, JavaScript et TypeScript, Python) | non | `main` et chaque lundi seulement |
| `migre-essai`, `deploie-essai` | non | `main` seulement |

Le passage en prêt (`ready_for_review`) lance la CI complète et annule celle du brouillon (`concurrency`).
Chaque nuit (`schedule`, 01:23 UTC), `ci.yml` joue aussi sur `main`, comme un envoi, sans `migre-essai` ni
`deploie-essai`. Sur une demande ordinaire, les tests unitaires et `base` ne jouent que les tests liés aux fichiers
changés (ci-dessous, « Ne jouer que les tests liés »).
CodeQL tourne dans `codeql.yml`, un seul job pour les trois langages, et plus dans la configuration par défaut
du dépôt : elle lançait trois jobs à chaque poussée, brouillons compris (2,9 minutes-jobs). Il ne tourne plus sur
une demande de fusion, prête ou non : `semgrep` couvre le code de la demande, CodeQL relit `main`. Les deux ne
coexistent pas : GitHub refuse les analyses d'un workflow tant que la configuration par défaut est active.
Les workflows de sauvegarde, de restauration et de réveil de l'essai ne changent pas.

Aucune image ne vient de Docker Hub : les exécuteurs de GitHub partagent leurs adresses, et Docker Hub y refusait
des tirages anonymes (429, puis 401), ce qui faisait tomber `image` et `semgrep` sur plusieurs demandes à la fois
(16/12). La syntaxe et la base du `Dockerfile` et l'image de `semgrep` passent par `mirror.gcr.io`, le miroir de
Google, sans compte et avec les mêmes empreintes ; `uv` et Supabase viennent déjà de `ghcr.io`.
`tests/unit/test_architecture.py` refuse une image sans registre nommé.

## Pourquoi un brouillon ne peut pas être fusionné sans la CI complète

La protection de `main` exige `base`, `secrets`, `semgrep`, `python`, `image`, `contrat`, `workflows` et
`dependances`. Un job sauté par `if:` compte comme **réussi** pour elle. Sur un brouillon, chaque job sauté
porte donc un autre nom : GitHub n'évalue pas le `name:` d'un job sauté et affiche l'expression brute,
`github.event.pull_request.draft && 'base (au passage en prêt)' || 'base'`. Le contrôle requis `base` reste
absent, et la fusion bloquée, tant que la CI complète n'a pas réussi sur le dernier commit (un brouillon ne se
fusionne pas, et une demande prête rejoue tout à chaque poussée).

Les scripts de fusion des intégrateurs (`file.sh`, `fusionne.py`, hors dépôt) passent la demande en prêt,
attendent la CI complète, et refusent de fusionner tant qu'un contrôle requis par la protection n'a pas
réussi sur ce commit. Ils ne s'en remettent pas à GitHub : leur jeton est celui d'un administrateur, et la
protection ne s'applique pas aux administrateurs.

## Mesures

Relevées par l'API REST (runs, puis jobs, puis étapes ; `started_at` → `completed_at`), avec
`outils-orchestration/mesure-ci.py`, hors dépôt. Une minute-job est une minute d'un runner occupé.

Avant : les 50 derniers runs de chaque workflow au matin du 12/12. Après : les runs de la demande #567.

| Par poussée | Avant | Après, brouillon | Après, prête ou `main` |
|---|---|---|---|
| `ci.yml` + `workflows.yml` | 20,1 min-jobs, 8 jobs | 2,5 min-jobs, 2 jobs | ≈ 20 min-jobs, 8 jobs (inchangé) |
| CodeQL | 2,9 min-jobs, 3 jobs | rien | rien (1 job sur `main` et le lundi) |

| Job ou étape (médiane, minutes) | Avant | Après |
|---|---|---|
| `python` | 3,8 | 2,4 |
| › tests unitaires (`-n auto`) | 3,4 | 2,0 |
| `base` | 14,0 | inchangé (en série, de 11 à 17 selon le run) |
| › tests d'intégration | 8,5 | inchangé |
| › Vitest | 3,4 | inchangé |
| › démarrage de la pile Supabase | 1,2 | inchangé |
| `image`, `semgrep`, `contrat`, `secrets` | 0,8 ; 0,6 ; 0,3 ; 0,2 | identiques |
| `workflows`, `dependances` | 0,2 ; 0,1 | identiques |

Run complet de #567 (12/12) : 22,4 minutes-jobs, dont `base` 17,4. Le même matin, sans changement de code
du job, `base` a duré de 11,2 à 17,4 minutes selon les demandes : la durée d'un run complet varie plus que ce
que cette demande y change.

94 des 100 derniers runs de `ci.yml` venaient d'un brouillon : une poussée coûte en moyenne
0,94 × 2,5 + 0,06 × 23 ≈ 3,7 minutes-jobs, CodeQL compris, au lieu de 23.

Tests d'intégration sous `-n 4` (essai du 12/12) : 5,1 minutes au lieu de 8,5, mais dix-neuf tests tombent ; ils
comptent des lignes de toute la base (départs, mails sortants, plafond de défis vivants) et voient celles des
autres processus. Ils restent en série tant qu'ils ne sont pas rendus sûrs en parallèle.

Le soir du 12/12, `base` dure de 22 à 24 minutes sur une demande prête, dont 17 à 18 pour les tests
d'intégration (1012 à 1082 s) : son délai passe de 25 à 40 minutes, après deux runs coupés au délai (#423, #389).
Le 13/12, `base` dure de 25 à plus de 40 minutes (vitest 4 à 6, intégration 16 à 33, en série) et trois
demandes saines sont coupées à 40 minutes : le délai passe à 60, le temps de rendre le job plus court.

### Les tests d'intégration en deux phases (13/12)

Mesurés en série sur une pile locale : 2980 s pour 7265 tests, sans test dominant (0,4 s en moyenne, dont
0,3 s pour construire l'application de chaque test HTTP). Le plus gros fichier, la matrice d'autorisation,
prend 426 s : distribué fichier par fichier (`--dist loadfile`), il fixe à lui seul le plancher de la phase.
Ses tests sont indépendants : ils sont distribués un par un (`--dist worksteal`).

Une base clonée d'un modèle par processus n'est pas possible : `create database … template` exige qu'aucune
connexion ne soit ouverte sur le modèle, `pg_cron` ne connaît que la base `postgres`, et le nom de la base est
écrit en dur dans la pile. Les quatre processus partagent donc la même base.

Un test est marqué `serie("raison")` quand il touche ou lit un état commun à toute la base, ou mesure une
durée : purges, file des mails (`vide_la_file` prend toutes les lignes), coupe-circuit global des mails,
plafond des défis vivants, catalogue commun des appareils et des aliments, verrous de table et déclencheurs validés, calendrier du budget, propriétaire unique.
La CI les joue seuls après la phase parallèle ; `python` fait de même pour les tests unitaires `serie`, qui
mesurent une durée (les processus voisins gonflaient jusqu'au temps de calcul : 51 ms en CI pour un classement
des menus qui en prend 15 sur un poste). La collecte refuse un `serie` sans raison, et un test
`integration` et `perf` qui n'est pas `serie` (`tests/conftest.py`). Une requête d'administrateur qui ne filtre pas par foyer lit les
lignes des autres processus : elle se corrige plutôt que de se marquer. De même, un nettoyage ne retire que
ce que son test a posé : un `delete` sur une portée entière (créneaux d'invitation, défis de connexion
anonymes) efface ceux d'un test voisin, qui voit alors sa limite ou son défi disparaître. Les réglages de
l'instance et le miroir des chaînes de l'assistant ne se marquent pas : leurs fixtures (`tests/integration/_ia.py`)
prennent un même verrou consultatif, et les tests qui les posent passent un à un. Le catalogue des recettes non plus :
un foyer de test qui l'écarte de ses menus (« Plus jamais » à tout le catalogue) et un test qui y pose une recette
planifiable prennent un même verrou consultatif, partagé pour le premier, exclusif pour le second
(`tests/integration/_catalogue.py`) : sans lui, la recette posée entre dans les menus voisins. Le coupe-circuit global des mails
(60 par heure) est remis à zéro par les tests qui l'éprouvent ; relevé pendant une phase parallèle, il n'a pas
dépassé 9. Le pool des tests attend une connexion 10 s au lieu des 2 s de la production : sous la charge, la
première connexion dépassait parfois ce délai, et le test prenait un 503 `base_indisponible` qui n'était pas
le sien.

Un test HTTP passait la moitié de son temps à construire l'application. FastAPI 0.162, quand il inclut un
routeur sans préfixe, prépare le contexte de chaque route (un `TypeAdapter` pydantic par paramètre) pour vérifier
qu'aucun chemin n'est vide, puis le jette : la première requête le refait. Passer `/api/v1` à l'inclusion
(`main.py`) saute cette vérification : `create_app` passe de 0,7 à 0,065 s, deux modules HTTP de 184 à 82 s en
local. `tests/unit/test_application.py` garde qu'aucune route n'est préparée à la construction.

Vitest reste en série : `tests/db/helpers/horloge.ts` règle l'heure de toute la base
(`alter database … set popote.maintenant`) et ne peut donc pas partager la sienne avec pytest. Il a sa propre
pile, démarrée avec la première par `ops/pile-vitest.sh` : même `supabase/`, projet `popote-vitest`, ports 553xx
(la CLI lit `SUPABASE_PROJECT_ID`, `SUPABASE_API_PORT`… à la place des clés de `config.toml`). Il tourne en
arrière-plan pendant les tests d'intégration, et une dernière étape attend sa fin, affiche son journal et rend
son code. En local, la même commande sert à jouer vitest sans toucher la pile partagée :
`bash ops/pile-vitest.sh npx supabase start`, puis `bash ops/pile-vitest.sh bash ops/env-local.sh <fichier>`.
Les ports des deux piles (5432x, 5532x) sont dans la plage éphémère de Linux : le job les réserve
(`net.ipv4.ip_local_reserved_ports`) pour qu'une connexion sortante des téléchargements d'images ne prenne pas
un port que Docker doit lier.

| Étape de `base` (minutes) | Avant (13/12, en série) | Après |
|---|---|---|
| tests d'intégration | 16 à 35 | 10 à 17 (8 à 14 en parallèle, puis 2 à 3 en série) |
| Vitest | 4 à 6, avant les tests d'intégration | 6 à 9, pendant eux |
| `base` en entier | 25 à 43 | 11 à 18 (selon le runner) |

Le délai de `base` repasse de 60 à 30 minutes.

### `base` en trois parts (14/12)

Dans la nuit du 13 au 14/12, `base` dure de 27 à plus de 30 minutes (10 102 tests en parallèle en 20 minutes, 4 en
série, 5 de démarrage) et le délai coupe des demandes saines (#973, #1005). Il joue maintenant en trois parts, sur
trois runners : Vitest, puis deux moitiés des fichiers de tests, un fichier sur deux dans l'ordre des noms. Chaque
part n'a qu'une pile Supabase ; `ops/pile-vitest.sh` ne sert plus qu'en local. Le job `base`, seul requis par la
protection, attend les trois et échoue si l'une d'elles n'a pas réussi.

Le run de `main` du 13/12 qui a tenu plus d'une heure (124 minutes) n'a travaillé que 31 minutes, dans `base` :
27 minutes d'attente derrière le run précédent de `main` (`concurrency`), 34 minutes de file avant `base`, puis
27 minutes de file avant `migre-essai`.

`base` ne dépend pas de `python` : un job qui en attend un autre n'entre dans la file qu'à sa fin, et la file
dure plus que `python` (mesuré : `base` est entré dans la file 36 minutes après le reste du run).

### Moins de minutes-jobs (16/12)

Mesure (`mesure-ci.py`, durée de chaque job, de son début à sa fin) : avant, les 20 derniers runs de `main` (15 et 16/12),
médianes ; après, le run complet de #1464. `migre-essai` et `deploie-essai` (6,8 minutes) ne jouent que sur `main` : ils
sont retirés de l'avant pour comparer les mêmes jobs.

| Minutes-jobs | Avant (médiane de 20) | Après (1 run) |
|---|---|---|
| `base, part pytest 2` | 21,5 (intégration en parallèle 16,8) | 17,9 (14,3) |
| `base, part pytest 1` | 11,1 (7,2) | 13,3 (9,2) |
| `base, part vitest` | 9,8 (vitest 8,2) | 9,2 (7,8) ; environ 0,2 (estimé) si la demande ne change que du Python |
| `python` | 7,4 | 10,9 |
| les autres | 3,1 | 2,8 |
| run complet, mêmes jobs | 53,0 | 54,1 |

Ce qui a changé :
- **Base sans durabilité** : la pile d'un runner est jetée à la fin du job ; `fsync`, `synchronous_commit` et
  `full_page_writes` y sont coupés (réglages `sighup`, relus sans redémarrer). La fabrique des tests écrit en
  autocommit : un commit, donc une écriture sur le disque, par ligne.
- **Les parts pytest sans edge-runtime ni historique** : elles n'appellent aucune fonction Edge et ne lisent pas
  `git log`.
- **Vitest choisi dans sa part** : sur une demande qui ne change que du code Python ou ce qui n'est lu que par lui (`src/`,
  `*.py`, `pyproject.toml`, `uv.lock`, `openapi.json`, `Dockerfile`), la part s'arrête après sa première étape, réussie ; sur
  `main` et sur une demande `chore(train)`, tout joue. Une étape plutôt qu'un job : les parts qui dépendraient d'un job de
  sélection n'entreraient dans la file qu'à sa fin. Sur les 100 dernières demandes fusionnées, 20 l'auraient sautée.

Les durées d'un même job varient beaucoup d'un runner à l'autre (`python` : médiane 7,4 minutes, une sur dix au-delà
de 10,7) : sur un seul run, les gains techniques ne se distinguent pas de ce bruit. La division par deux des
minutes-jobs n'est pas à portée sans jouer moins de tests sur une demande : `base` et `python` (52 minutes) sont des
tests, l'installation n'y pèse que 5 minutes.

### Ne jouer que les tests liés (17/12)

`scripts/choisit_les_tests.py` choisit, dans une étape « Choisir » de `python` et de chaque part de `base`, les
fichiers de la suite à jouer (`unit` : `tests/unit` et `tests/contract` ; `integration` : les autres `test_*.py`
de `tests/`, en deux moitiés ; `vitest` : les dossiers de `vitest.config.ts`). `scripts/joue_pytest.sh` les passe
à pytest ; une sélection sans test du marqueur demandé (`serie`) y réussit, pas toute la suite.

**Toute la suite joue** sur un envoi sur `main`, la nuit, une demande dont le titre commence par `chore(train)`, et
une demande qui change ce que lisent tous les tests (`FULL_SUITE_CHANGES`) : `.github/`, le choix lui-même, les
réglages (`pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json`, `deno.lock`, `vitest.config.ts`, les
`conftest.py`, `supabase/config.toml`, `src/popote_api/config.py`, `llm-config.yaml`, `ops/env-local.sh`), les
migrations et les référentiels (`seed/`, `scripts/seed.mjs`). Rien n'entre donc dans `main` sans que le
train qui l'y porte ait tout joué. Le contrat (`openapi.json`) n'en est plus depuis le 16/12 (décision de
Kamil) : le job `contrat` le régénère et le compare à `main` en entier, et les tests qui le lisent jouent
(ci-dessous).

**Sinon, la première part joue** :
- les fichiers de tests que la demande change ;
- ceux qui importent un fichier changé, directement ou par une aide (`import _client`, `from './helpers/db'`,
  `import('../src/ingere.ts')`), même au-delà du plafond : une aide commune à toute la suite la fait presque
  toute jouer ;
- ceux qui nomment un fichier changé dans une chaîne (`ROOT / "openapi.json"`, `'../../openapi.json'`), et
  ceux qui importent ces lecteurs : 11 tests lisent le contrat, dont `test_ruptures_admises.py` ;
- puis, jusqu'à un quart de la suite, les plus liés aux autres changements : les mots communs de leurs chemins
  (six lettres, ceux d'un quart des tests ou plus ignorés) et les commits des 300 derniers de `main` qui les ont
  changés ensemble, chacun pesant l'inverse de sa taille.

La seconde part d'intégration, et une part sans test lié, s'arrêtent après « Choisir », réussies : les noms des
contrôles ne changent pas. Une sélection vide ne joue pas : Vitest ne lit ni `src/` ni le Python ni le
`Dockerfile`.

Rejoué sur les 300 derniers commits de `main` : 207 auraient joué toute la suite (les migrations et `openapi.json`
en font l'essentiel). Pour les 93 autres, la part des tests changés par la demande que le choix retrouve à partir
de ses seuls autres fichiers : 0,94 en unitaire (60 demandes), 0,86 en intégration (31), 1,00 en Vitest (4). Le
choix joue en moyenne 43 fichiers unitaires sur 290, 54 d'intégration sur 337 et 18 de Vitest sur 185 ; 38 de ces
demandes ne jouent aucun test Vitest. Un test oublié par le choix tombe au plus tard dans le train.

**Mesure** (`mesure-ci.py` et durées des jobs, 16/12) : avant, la médiane des runs complets de `main` ; après, la
demande d'essai #1469 (un commentaire dans `budget_avances.py`), en brouillon puis prête. Elle a joué 11 fichiers
unitaires (368 tests en 14 s) et 75 d'intégration dans la première part ; la seconde part et Vitest se sont
arrêtés après « Choisir ».

| Minutes-jobs | Avant | Après, brouillon | Après, prête |
|---|---|---|---|
| `python` | 9,8 | 1,2 | 1,4 |
| `base, part pytest 1` | 11,7 | sauté | 11,3 |
| `base, part pytest 2` | 21,0 | sauté | 0,3 |
| `base, part vitest` | 9,8 | sauté | 0,2 |
| les autres | 4,2 | 0,3 | 3,3 |
| run | **56,5** | **1,5** | **16,5** |

Avant, un brouillon coûtait 10,1 minutes-jobs (`python` et `secrets`). Un train, `main` et la nuit jouent toujours
la suite complète : 56,5 minutes-jobs, comme avant.

## Le dépôt en privé

Tant que le dépôt est public, rien de ce qui suit ne joue. En privé, le compte gratuit n'a plus que 2 000 minutes
par mois pour les deux dépôts ensemble, chaque job arrondi à la minute ; les crons en coûtaient à eux seuls près de
4 250 (relevé du 14/12). Chaque workflow se décide donc à l'exécution par `github.event.repository.private`,
présent dans la charge de chaque événement, `schedule` et `workflow_dispatch` compris
(`tests/unit/test_private_mode.py` le vérifie pour chaque événement, dans les deux visibilités).

| En privé | Ce qui joue | Coût estimé |
|---|---|---|
| Brouillon | `secrets` ; `python` est sauté sous le nom `python (au passage en prêt)` | 1 minute-job |
| Demande prête | `python`, `contrat`, `image`, `secrets`, `semgrep`, `workflows` : `base` et `dependances` sautés | 15 minutes-jobs |
| `main` | tout, puis `migre-essai` et `deploie-essai`, comme en public | 65 minutes-jobs |
| La nuit, CodeQL | rien | 0 |
| Crons | `sauvegarde.yml` (une par jour, inchangée), `restauration.yml` (mensuelle), `quotidien-prive.yml` | 300 minutes par mois |

- **`quotidien-prive.yml`** remplace `departs.yml`, `push-veille.yml`, `budget-lectures.yml`, `reveil-essai.yml`
  et `reveil-prod.yml`, sautés en privé : un seul job le matin (réveil, départs, veille, lectures), un le soir
  (lectures, leur second créneau). Les passes sont celles des workflows publics (`ops/reveille.sh`,
  `ops/passe_interne.sh`, `ops/traite_les_departs.py`) ; la prod n'y joue que si `PROD_ACTIVE` vaut `oui`.
- **`base` ne joue plus que sur `main`** : une demande prête n'a plus ses tests d'intégration, `main` les rejoue
  tous et un rouge s'y corrige en avant. **CodeQL et `dependances`** exigent Code Security, payant, en privé ;
  `semgrep` et `pip-audit` restent.
- **Les environnements n'ont plus ni secrets ni variables** (offre gratuite) : ils restent nommés dans les
  workflows, mais chaque valeur vient d'un secret ou d'une variable du dépôt. Les noms déjà propres à une cible
  (`ESSAI_*`, `PROD_PG*`, `SCW_*`, `AGE_ESSAI_KEY`…) se recopient tels quels ; ceux que les deux environnements
  partagent prennent un préfixe : `ESSAI_` ou `PROD_` devant `POPOTE_INTERNAL_SECRET`, `S3_BUCKET`,
  `S3_ACCESS_KEY`, `S3_SECRET_KEY` et `SONDE_SAUVEGARDE_URL`. Ne jamais créer au niveau du dépôt ces cinq noms
  sans préfixe, ni `POPOTE_API_URL` : ils rempliraient en silence un environnement qui ne les a pas (une
  sauvegarde de prod dans le seau de l'essai ;
  `departs.yml` échoue déjà chaque jour sur l'essai faute de `POPOTE_API_URL`, et il est remplacé en privé).
- **Risque accepté en privé** : les secrets de prod, isolés aujourd'hui dans des environnements limités aux branches
  protégées, deviennent lisibles par tout workflow de toute branche du dépôt ; et la protection de `main` disparaît
  (`fusionne-prive.py`, hors dépôt, porte la liste des contrôles requis). Seuls ceux qui ont le droit d'écrire dans
  le dépôt peuvent en profiter.

## Ce qui n'a pas été fait, et pourquoi

- **Filtres de chemins** sur le workflow (docs seules → pas de tests) : des tests lisent `docs/` (`aide.test.ts`,
  `allergenes-regles.test.ts`, `test_moi`, ruptures admises), et un workflow filtré ne rapporte pas ses contrôles
  requis : la demande ne se fusionne plus. La sélection se fait par part, dans `base` (ci-dessus).
- **Sauter les parts pytest entières** : sur les 150 dernières demandes fusionnées, aucune ne laissait intactes
  toutes leurs entrées (code, migrations, `docs/`, référentiels). Elles jouent donc les tests liés (ci-dessus).
- **Regrouper les petits jobs** (`contrat`, `image`, `semgrep`, `secrets`, `workflows`, `dependances`) en
  un seul : six places de moins par run complet, mais les noms des contrôles requis changent ; c'est un
  réglage de la protection, à décider par Kamil.
- **Cache des images Docker de Supabase** : le démarrage prend 1,2 minute et tire de `ghcr.io` ; un cache de
  plusieurs gigaoctets se restaure à peine plus vite et chasse les caches `uv` et `npm` (10 Go par dépôt).
- **uv, npm, ruff, mypy** : déjà en cache, chaque étape dure moins de 5 secondes.
