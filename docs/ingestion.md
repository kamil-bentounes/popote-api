# Ingestion

Remplit le catalogue de recettes. **Aucun modèle** : ce qui n'est pas trouvé
reste `null`, et la recette est marquée non planifiable plutôt que complétée
au jugé.

```bash
npm run ingest -- <url> [<url>…]
npm run ingest -- --fichier urls.txt
npm run ingest -- --sitemap https://site.fr/sitemap.xml --limite 50
npm run ingest -- --prod --fichier urls.txt
```

Idempotent (clé `source_url`). Une page par seconde, en série : c'est une
bibliothèque personnelle, pas du scraping.

Il faut `POPOTE_ADMIN_DSN` (la chaîne `postgres` de la base visée, dans `.env` ou
`.env.production`) et `uv` : les recettes écrites sont ensuite relues par
`ops/relit_les_recettes_heritees.py --ecrit --recette <id>…`, la lecture de l'API
(voir [`exploitation.md`](exploitation.md), « Relire leurs ingrédients et leurs
étapes »). Sans cette relecture, la carte (`recipe_nutrition`, les étapes lues
ici) ne dirait pas ce que dit la fiche, qui calcule en Python. Si elle échoue, la
commande sort en 1 et dit de la relancer.

## La chaîne

| Étape | Module | Ce qu'elle fait |
|---|---|---|
| 1 | `worker/src/jsonld.ts` | Lit le bloc `application/ld+json` `schema.org/Recipe`. Jamais le HTML. Prend aussi la photo (`image`), en lien. |
| 2 | `worker/src/ingredient.ts` | Découpe une ligne d'ingrédient : quantité, unité, aliment, préparation |
| 3 | `worker/src/aliment.ts` | Rattache à CIQUAL (Jaccard pondéré, seuil 0,34). Refuse plutôt que de se tromper |
| 4 | `worker/src/etape.ts` | Verbe, appareil, durée, température, charge, gestes |
| 5 | `worker/src/ingere.ts` | Assemble, décide `plannable`, construit le graphe |
| 6 | `ops/relit_les_recettes_heritees.py` | Relit lignes et étapes comme l'API, recalcule `recipe_nutrition` |

L'API lit les recettes de Cuisiner avec le portage Python des étapes 2 et 3
(`domain/recipes/ingredient_line.py`, `domain/recipes/food_recognition.py`). Le
rattachement rend le même aliment et la même confiance que `aliment.ts`, plus
deux autres candidats : `tests/fixtures/generees/reconnaissance.mts` fige les
réponses de l'original. La lecture de ligne corrige quatre défauts de
`ingredient.ts`, écrits dans ses tests : « 11/2 », les accents en bord de mot,
« fond de veau » et « crème fraîche ». Elle lit aussi, pour une ligne écrite à
la main, la quantité placée après le nom (« Salade verte, 100 g ») quand une
unité la suit et finit la ligne ; sans unité, le nombre reste dans le nom
(« Chocolat noir 70 »).

## Mesuré sur 25 recettes réelles

167 étapes, 200 lignes d'ingrédients.

| Grandeur | Résultat |
|---|---|
| Pages exploitables | 25 / 25 |
| Recettes planifiables | **25 / 25** |
| Étapes retenues, datées | **100 %** |
| Étapes retenues, avec verbe reconnu | **100 %** |
| Étapes avec quantité déduite | 54 % |
| Ingrédients rattachés à CIQUAL | **97 %** |
| Ingrédients convertis en grammes | 65 % |

Ces deux chiffres datent d'avant le 16/12 : une phrase sans verbe ni durée
n'était pas une étape. Depuis, comme l'API (`reading.read_step`), elle en reste une,
à sa place, aux mains (« Mettre la farine dans une terrine et former un puits »,
« Parfumer de rhum ») : sans elle, la recette perdait une étape. Elle n'a ni verbe
ni durée et ne compte pas pour `plannable` (ci-dessous). Seuls un texte vide, un
intertitre (« Pour la pâte : ») ou une phrase de `non_action_pattern` ne sont pas
des étapes.

## Les règles qui comptent

| Règle | Pourquoi |
|---|---|
| **Le verbe qui mobilise un appareil gagne** sur celui de tête de phrase | « Ajoutez le poulet et faites-le dorer » est une action de poêle. Retenir « ajouter » libérerait le feu dans le plan — bien pire qu'une minute mal comptée |
| À défaut, **le verbe de tête** | « Ajoutez les poivrons coupés en lanières » décrit des poivrons, elle ne demande pas de couper |
| **Poêle et casserole → `plaques`** | On coche « plaques de cuisson », pas « poêle ». Chacune occupe un feu, et il y en a quatre |
| **Un compte reste `null`** (« 2 oignons ») | `unit_weight` n'est pas rempli. Un poids inventé vaut moins qu'une fourchette assumée (D18) |
| **CIQUAL se charge par pages de 1000** | PostgREST plafonne à `db.max-rows` **sans le dire**. Un `.limit(5000)` rend 1000 lignes et zéro erreur — c'est ce qui faisait tomber le rattachement à 52 % |

## La photo, le titre, les gestes (spec du 19/10/2026, migration 0092)

| Quoi | Où | La règle |
|---|---|---|
| La photo | `jsonld.ts` (`photo()`) → `recipe.image_url` | Un **lien** vers la photo du site, jamais une copie : la première adresse utilisable de `image` (adresse, liste, `ImageObject` par `url` puis `contentUrl`, renvoi `@id` suivi dans tout le graphe de la page), résolue contre la page, passée en https, 2 048 caractères au plus. Seul le rôle de service l'écrit (trigger `recipe_photo`, voir [`schema.md`](schema.md)) |
| Le titre | `worker/src/partage/texte.ts` (`titrePropre`), porté dans `domain/recipes/titles.py` pour un lien lu par l'API | Retire la réclame (« : la meilleure recette », « - Recette Ptitchef », « \| Recette \| Marmiton »), une parenthèse finale qui parle de recette, une marque seule en fin (« - Cookeo », « - CookExpert »), un slogan qui commence par un article (« : la gourmandise caramélisée… », « - Le classique », jamais après une virgule), « Recette de… », « La meilleure recette de… » ou « Recette express de… » en tête, un pseudonyme en minuscules après une parenthèse (« (machine à pain) de fanny ») ; décode les entités (« &amp;amp; » compris) ; rend l'accent perdu (« a l' » → « à l' »). Rejoué jusqu'à ce que le titre ne bouge plus ; sous trois caractères, le titre d'origine reste |
| Les gestes | `etape.ts` (`gestesMin`) → `recipe_step.gesture_min` | Les minutes de chaque verbe de main que l'étape **conjugue** — ni participe (« les poivrons coupés »), ni nom (« le beurre »), ni infinitif nié ou remis à plus tard (« sans les éplucher »). Un verbe qui mobilise un appareil n'en est pas un : « mixez » ne compte pas, « versez le lait dans le blender » si. `null` quand aucun. Le temps actif compte, par étape, au moins ses gestes |
| Les macros | `src/lib/nutrition/macros.ts` (`plausible`) | Une part impossible n'a pas de macros : plus de 900 kcal/100 g, plus de 1,5 kg, moins de 20 ou plus de 2 000 kcal. Une valeur fausse servirait à filtrer, et elle est pire qu'aucune |

Une part écartée **ne rend pas la recette non planifiable** (`plannable` ne dépend que des
étapes) : elle n'a simplement pas de macros, et le journal le dit. Le motif
`macros écartées : <kcal> kcal pour <g> g la part` s'ajoute à ceux du refus dans
`ingestion_job.error`.

Une ré-ingestion réécrit `image_url` avec ce que la page publie ce jour-là.

La recette **collée** (`importer`, voir [`api.md`](api.md)) suit les mêmes règles : ses
étapes portent `gesture_min`, et ses macros ne sont écrites que si la part est plausible.

## Rattraper les recettes déjà en base

Un trigger ne rattrape pas le passé : deux scripts, dans cet ordre. Le premier ne
retélécharge rien (tout est déjà en base), le second relit les pages des sites.

```bash
npm run recalcule -- --prod --sec      # lire le relevé : titres, 0 min, hausses, macros écartées
npm run recalcule -- --prod
npm run relis-photos -- --prod --sec --limite 20
npm run relis-photos -- --prod         # 35 à 50 min, reprend où il s'arrête
```

Sans `--prod`, les deux visent la base locale (`.env`) ; `--prod` lit `.env.production`.
Ils refusent une option inconnue, sans valeur ou illisible **avant** tout appel réseau, et
acceptent `--clé valeur` comme `--clé=valeur`.

### `scripts/recalcule.mjs`

| Option | Effet |
|---|---|
| `--prod` | Cible la production |
| `--sec` | N'écrit rien et dit tout : chaque titre qui change, les recettes à 0 min avant et après, celles dont le total passe sous le temps actif (nommées, avant et après), les dix plus fortes hausses, les macros écartées, les lignes de macros périmées |
| `--limite N` | Les N premières recettes seulement, pour regarder avant |
| `--recette <uuid>` | Une seule recette |
| `--sans-rattachement` | Saute la passe 0 |

Les passes, dans cet ordre parce qu'elles dépendent l'une de l'autre :

| Passe | Ce qu'elle refait |
|---|---|
| **T** | Les titres du catalogue **ingéré** (`titrePropre`). Un titre de foyer, quelqu'un l'a écrit |
| **0** | Le rattachement à CIQUAL, sur les lignes que l'ingestion a rattachées ou laissées (jamais une correction de foyer) |
| **1** | Les grammes des lignes au compte (« 2 oignons »), depuis les poids unitaires |
| **2** | Les macros par part ; efface celles d'une recette devenue trop incomplète ou impossible |
| **G** | `gesture_min` de chaque étape, à partir de son texte décodé. Une durée **confirmée** ou corrigée par un foyer fait foi : son `gesture_min` reste `null`, pas de plancher par-dessus |
| **3** | Les agrégats (`active_time_min`, appareils, nombre d'étapes), en réécrivant une étape par recette pour rejouer `tg_recipe_agrege` |

La passe 3 reste après la G : la G réécrit les étapes par paquets de deux cents en
parallèle, et deux étapes d'une même recette réécrites en même temps peuvent laisser un
`active_time_min` périmé. Après le recalcul, la requête de cohérence de
[`schema.md`](schema.md) doit rendre 0.

### `scripts/relis-photos.mjs`

Relit **une fois** la page de chaque recette importée sans photo (`image_url is null`, sans
foyer propriétaire, avec une `source_url`) et n'écrit que `image_url` — ni titre, ni étapes,
ni l'image elle-même. Elle ne remplace jamais une photo déjà posée. Elle se fie à `source_url`,
que `tg_recipe_source` ferme aux foyers sur le catalogue : seul le rôle de service
l'écrit (voir [`schema.md`](schema.md)).

| Option | Effet |
|---|---|
| `--prod` | Cible la production |
| `--sec` | N'écrit rien, ni en base ni dans l'état. **Les pages sont quand même demandées** : à sec ne veut pas dire hors réseau, d'où `--limite` |
| `--limite N` | Les N premières pages, après l'état et le filtre de domaine |
| `--domaine <hôte>` | Se limite à cet hôte (`www.a.fr`, `127.0.0.1:8787`) ; répétable. **Obligatoire en local** : les adresses de la base locale sont des adresses de test, les relire serait frapper chez des inconnus |
| `--tout` | Relit aussi ce que l'état dit réglé |

**Durée.** 1 426 pages à 1,1 s font 26 min d'attente pure ; avec la latence de chaque site
(0,3 à 1,5 s par page), compter **35 à 50 minutes**.

**Reprise.** `.relis-photos.etat.json` (à la racine, hors git) note les recettes réglées —
`photo`, `sans-photo`, `disparue` (404, 410), `interdite` (par `robots.txt`) — avec leur
issue et leur date, par base cible (les identifiants du local ne sont pas ceux de la prod).
Relancer les saute ; une page en refus ou en erreur n'y est pas, elle sera relue. Pour tout
relire : `--tout`, ou `rm .relis-photos.etat.json`. Un fichier illisible ou d'une autre
forme arrête le script avant tout réseau : le jeter en silence, ce serait tout relire chez
des tiers. L'ordre des pages est mélangé à chaque passage, pour qu'une page morte en tête
d'un site ne le fasse pas abandonner à chaque relance.

À la fin, un bilan par domaine : statut de `robots.txt`, pages lues, issues, pages laissées,
durée.

## Ce que le robot s'interdit

On lit le travail d'autrui, chez lui : la relecture est polie, et elle ne contourne rien.
L'ingestion et la sonde partagent l'agent et la lecture de `robots.txt` (`worker/src/sitemap.ts`) ;
`relis-photos` y ajoute les arrêts ci-dessous.

| Règle | Détail |
|---|---|
| **Agent** | `batchcooking-perso/1.0 (usage domestique ; contact via github.com/kamil-bentounes)`. Jamais un navigateur imité. Le jeton `batchcooking-perso` est celui qu'un `robots.txt` peut nommer |
| **Une requête par seconde et par site** | 1,1 s entre deux requêtes au même site, `robots.txt` et chaque redirection comprises. `a.fr` et `www.a.fr` n'en font qu'un |
| **`robots.txt`, RFC 9309** | Lu **une fois** par hôte. Le groupe à notre nom (les groupes à notre nom se cumulent), sinon celui de `*`. `Allow` et `Disallow`, jokers `*`, `$` final, chaîne de requête comprise ; le motif le plus long gagne, à égalité `Allow`. Échappements `%xx` normalisés (`%2F` n'est pas `/`), UTF-8. Comparé sans expression régulière : un motif hostile ne coûte pas plus qu'un autre. Un chemin interdit n'est jamais demandé |
| **`robots.txt` en 2xx** | On le suit |
| **`robots.txt` en 404 et autres 4xx** | Rien n'est interdit |
| **`robots.txt` en 401, 403, 429, 5xx ou injoignable** | Un refus, peut-être un défi, ou un site en panne : tout permettre, ce serait passer outre. Le domaine est laissé pour ce passage |
| **`Crawl-delay`** | Respecté s'il dépasse notre pause. Au-delà de 30 s, le domaine est laissé : le site n'a pas voulu qu'on le relise |
| **Aucun contournement anti-robot** | Un 429, ou un défi reconnu (en-tête `cf-mitigated`, ou un 403 ou 503 dont le début du corps dit « Just a moment », « Attention Required » ou `cf-chl`) : le site est laissé **dès la première réponse**, sans second essai, `Retry-After` ou pas |
| **Autres refus** | Trois de suite (401, 403, 503 ordinaires, page de défi sans recette) : le site est laissé pour ce passage |
| **Un site en panne** | Cinq erreurs de suite (5xx autres que 503, réseau, délai de 30 s) : idem, il n'est pas martelé |
| **Corps plafonné** | 2 Mo par page, le flux est coupé au-delà (une page coupée sans JSON-LD est `sans-recette`). Le début d'un refus (64 Kio) n'est lu que pour reconnaître un défi |
| **Redirections dans le site** | Trois au plus, seulement vers le même hôte ou le même au `www.` près, après la pause **et** le `robots.txt` de l'hôte d'arrivée. Autre site, adresse privée, autre schéma, identité dans l'adresse : la page compte pour une erreur |

Ce qu'une page laisse comme issue : `photo`, `sans-photo`, `sans-recette`, `disparue`,
`refusee`, `bloquee`, `erreur`, `interdite`. La photo n'est jamais téléchargée : le navigateur
de chacun la charge chez le site, c'est pourquoi seul le service peut en écrire l'adresse.

## Quels sites — mesuré, pas supposé

`npm run sonde` interroge un site sans rien écrire : publie-t-il du
`schema.org/Recipe` ? ses étapes sont-elles datables ? ses ingrédients se
rattachent-ils à CIQUAL ? que dit son robots.txt ?

Sondé le 18 septembre 2026, 4 pages par site, une requête par seconde.

| Site | Recettes lues | Étapes datées | Ingr. → CIQUAL | Verdict |
|---|:-:|:-:|:-:|---|
| **marmiton.org** | 4/4 | 100 % | 95 % | ✅ le plus gros catalogue |
| **cuisineaz.com** | 4/4 | 100 % | 90 % | ✅ |
| **cuisine.journaldesfemmes.fr** | 4/4 | 100 % | **100 %** | ✅ |
| **jow.fr** | 4/4 | 100 % | **100 %** | ✅ quantités très propres |
| **ptitchef.com** | 4/4 | 100 % | 90 % | ✅ |
| **cuisineactuelle.fr** | 4/4 | 100 % | 83 % | ✅ |
| **recetteproteine.fr** | 4/4 | 100 % | 91 % | ✅ **protéiné** |
| chefsimon.com | 1/4 | 100 % | 100 % | ⚠️ beaucoup de pages hors recettes |
| fitnessmith.fr | 1/4 | 100 % | 100 % | ⚠️ idem, mais **musculation** |
| 750g.com | 2/3 | 100 % | 100 % | ⚠️ publie bien, mais **aucun sitemap** : pas d'URL à ingérer |
| quitoque.fr | 2/4 | 100 % | 86 % | ⚠️ paniers, pas recettes |
| recettes.de · croquonslavie.fr · mangerbouger.fr | 0/4 | — | — | ❌ aucun `schema.org/Recipe` |
| papillesetpupilles.fr · odelices.com · atelierdeschefs.fr · natura-force.com | — | — | — | ❓ **bloquent notre robot** — non concluant, pas « ne publie rien » |

Ce que la mesure a appris et qu'aucun article ne disait :

- **750g publie bien des données structurées, mais ne déclare aucun sitemap.**
  Premier verdict de la sonde : « n'en publie pas ». Faux — elle cherchait au
  mauvais endroit. Un outil de mesure se trompe aussi, et il faut le vérifier.
- **Un site déclare dix sitemaps** (news, images, vidéos, tags…). Prendre les
  premiers, c'est sonder les vidéos et conclure qu'il n'y a pas de recettes —
  c'est ce que faisait la sonde à son premier jet, et elle donnait Marmiton
  pour inexploitable.
- **Quatre sites renvoient une page de challenge** à notre agent. On ne
  contourne pas : on les note indéterminés.
- **Le repli par la page d'accueil ne sert qu'à SONDER.** Il ramène des pages de
  catégorie dont le JSON-LD porte la recette mise en avant : bon pour répondre
  « ce site publie-t-il ? », désastreux pour ingérer — le catalogue hériterait
  d'une recette intitulée « Cuisine minceur ».

## `plannable`

Une recette n'entre au choix du mercredi que si son plan ne mentira pas :

| Condition | Seuil |
|---|---|
| Étapes exploitables | ≥ 2 |
| Étapes datées | ≥ 80 % |

Seules les étapes au verbe reconnu ou à la durée écrite comptent : un geste
inconnu gardé (ci-dessus) ne fait ni passer ni tomber la recette.

Le refus est **motivé** (`ingestion_job.error`) : un rejet muet ne se corrige
pas. `state` ∈ `ready` · `needs_review` · `failed`.

## Attribution

On republie le travail d'autrui : `license_note` porte la licence déclarée, ou
à défaut la source et l'URL. Jamais vide.

## Ce qui reste au modèle

Le déterministe couvre 96 % des verbes. Le reste — étapes sans verbe reconnu,
dépendances non séquentielles, quantités par compte — est le domaine du
raffinement LLM (D20-D22), qui n'intervient **que là où le déterministe a rendu
`null`**.

## La même lecture côté API

Une recette lue par l'API (texte collé, lien, dictée) passe ses étapes par
`domain/recipes/step_reading.py`, port de `analyserEtape` sur les mêmes
référentiels (`default_duration`, `verbe_alias`, `non_action_pattern`). Le jeu
`tests/fixtures/generees/etapes.json` (régénéré par `etapes.mts` depuis
`worker/src/etape.ts`) garde les deux lectures d'accord, comme
`titres.json` (régénéré par `titres.mts`) celles du titre ; les écarts voulus
sont écrits en tête du module, et les étapes du jeu qu'ils changent sont
nommées dans `_DEVIATIONS` (`tests/unit/test_recipe_step_reading.py`) avec la
lecture de l'API. Toucher à l'une, c'est régénérer le jeu et corriger l'autre,
ou écrire l'écart. Ce que la lecture d'une étape écarte faute de verbe connu, la
recette le garde (`reading._step`) : un geste inconnu (« Flambez au
cognac », « Abricotez la tarte ») reste une étape aux mains dont le brouillon
demande la durée ; seuls un texte vide, un intertitre (« Pour la garniture : »)
ou une phrase de `non_action_pattern` ne sont pas des étapes.

Le modèle ne recopie jamais la recette : `domain/recipes/reading.py` coupe la
source en segments numérotés (une ligne, chaque élément d'une liste numérotée
écrite sur une ligne, « Étapes : 1. … 2. … », ou les phrases d'une ligne de plus
de 300 caractères), et le nœud `cuisiner_lire`
(`ia/graphes/lire_une_recette.py`) rend des pointeurs : pour chaque ingrédient,
son segment et ses mots ; pour chaque étape, une plage de segments. Le serveur ne
garde un ingrédient que si ses mots sont dans son segment, à des frontières de
mots ; un modèle qui obéit à une consigne cachée n'ajoute donc ni aliment, ni
quantité, ni étape. Des parts que la source n'écrit pas sont « supposées ». Une
page qui publie sa recette en JSON-LD se lit sans modèle. Quantités, aliments
(un mot que le foyer a rattaché à un aliment d'abord), durées et appareils se
lisent ensuite par le serveur, comme pour une recette écrite à la main. Une
étape perd le numéro qui l'ouvre (« 1. », « 2) », « Étape 3 : »), d'où qu'elle
vienne : l'ordre des étapes le dit déjà.

Un texte qui donne plusieurs recettes (une tarte et sa pâte) rend aussi, au
plus, trois parties : le titre et le premier segment de chacune. Le serveur range chaque ligne et chaque étape dans la partie où elle
commence et renonce à séparer si les départs ne se suivent pas ou si une partie
reste vide. Le brouillon `ready` montre ces parties (`parts`) et ne se corrige,
ne s'ajuste, ne se complète ni ne se garde tant que la personne n'a pas choisi
(`409 plusieurs_recettes`) : `POST /api/v1/recipe-drafts/{id}/splits`
(`If-Match`, `Idempotency-Key`) les garde ensemble (`together`) ou ouvre un
brouillon par partie (`apart`, le premier reste le brouillon lu), sans nouvel
usage du mois.

Limite connue : un texte injecté qui écrit lui-même « 1 kg de caviar » peut être
désigné, puisque c'est dans la source ; la garantie est « rien hors de la
source », et la personne relit le brouillon avant de le garder.

Une recette en photos (1 à 3 pages d'un livre, d'une fiche) n'a pas de texte où
pointer : le nœud `cuisiner_lire_photo` (`read_photos`, tâche
`lire_recette_photo`) recopie le titre, les parts écrites, les lignes
d'ingrédients et les étapes, que le serveur lit ensuite comme un texte collé.
Rien n'y borne le modèle à la source ; la garantie se réduit à la relecture du
brouillon par la personne, et des parts non écrites restent « supposées ». Les
photos sont ré-encodées sans métadonnées par `infra/photos.py`, envoyées au
modèle puis oubliées : ni la base ni le stockage n'en gardent rien. La photo
d'un plat, elle, part du client vers le seau `photos-des-plats`.

La route `POST /api/v1/recipe-readings` (`api/recipe_readings.py`) enchaîne :
ouvrir le brouillon tiré par le client (son bail de 90 s fait l'idempotence),
prendre un usage du mois (`quota_cuisiner`, rendu si la lecture n'aboutit pas),
lire hors de toute transaction, puis écrire le brouillon `ready`. Ce qui ne tient
pas dans les bornes du brouillon est retiré et sera demandé (une quantité, une
durée, une température hors borne) ; ce qui ne tiendrait qu'en tronquant rend
`422 recette_trop_grande`. Toute lecture arrêtée, quota épuisé ou délai de la
requête compris, écrit le brouillon `failed` avec sa raison : la même demande le
relit aussitôt, sans attendre la fin du bail. Le texte source n'est pas gardé.

`POST /api/v1/recipe-inventions` (`api/recipe_inventions.py`) ouvre, paie et
écrit son brouillon de la même façon. Le modèle écrit une recette pour l'envie,
avec le nom des aliments de la cuisine ; le serveur la lit comme une recette
collée, puis la juge (`domain/recipes/invention.py`) : tout lu, aucun allergène
du foyer, pas plus de courses que le périmètre n'en permet, des parts
vraisemblables. Les allergènes se cherchent dans les lignes, mais aussi dans les
aliments que le titre ou une étape nomme sans les reprendre d'une ligne
(`named_in_text`, par la même table que les lignes, mais sur des noms entiers :
« sans lait » ou « lait de coco » ne sont pas du lait) ; un plat composé ainsi
nommé (« Démoulez le gâteau ») ne compte que par ce qu'il contient sûrement. Ce qui ne tient pas est redemandé une fois avec sa raison et
l'aliment en cause (ou, si la lecture est incomplète, la première ligne ou étape non lue), puis refusé (`409 invention_non_tenue`).
L'aliment qui manque et que l'envie nomme par la tête de son nom (`named_by_head` : « pommes » nomme la
pomme, pas la pomme de terre) est refusé d'emblée, sans reprise : une autre recette ne serait plus l'envie. Les allergies ne
partent jamais au modèle : seul l'aliment écarté est nommé. « Autre idée » est
une nouvelle invention, avec les titres déjà proposés (`exclude_titles`, dix au
plus).

`POST /api/v1/recipe-drafts/{id}/adjustments` (`api/recipe_adjustments.py`)
dit ce qui ne va pas dans un brouillon prêt, en parlant (« Sans crème », « Tu as
coupé l'étape 1 en deux ») : la recette du brouillon et la phrase partent comme
des données. Une recette inventée se réinvente, et la réponse se juge comme une
invention, dans le périmètre retenu à l'ouverture (0501), sous un usage
d'invention. Toute autre recette (lue, corrigée) est corrigée par le modèle
(`cuisiner_corriger`), puis relue par le serveur comme une lecture, sous un usage
de lecture ; ce qui n'a pas changé reste tel que la personne l'a laissé (l'aliment
choisi, la durée dite, et l'étape que la relecture écarterait), une étape neuve
que le serveur ne lit pas n'entre pas, et les parts restent celles du brouillon.
Le correcteur qui ne rend rien de lisible donne `422 remarque_refusee`, un
brouillon vide `409 brouillon_vide`. La réponse remplace la version lue
(`If-Match`) et dit ce qui a changé (`changes` : le titre, chaque ligne ajoutée,
modifiée ou retirée, avec son `id`) ; ce qui n'aboutit pas laisse la recette telle
qu'elle était. L'`id` de l'ajustement, tiré par le client, rejoue sa version et
son récapitulatif sans rappeler le modèle (0504). Une recette trop longue pour
l'entrée de la tâche rend `422 recette_trop_grande`.
