# Schéma

64 tables, trois classes d'isolation. Toute policy RLS découle de la classe.

| Classe | Règle | Tables |
|---|---|---|
| **A — référentiel** | Lecture : tout authentifié. Écriture : rôle de service. | `food`, `food_yield_factor`, `unit_weight`, `unit_conversion`, `density`, `default_temperature`, `default_duration`, `typical_quantity`, `appliance_catalog`, `ingestion_job`, `instance_setting`, `non_action_pattern`, `suggested_item`, `cycle_transition`, `food_allergen` |
| **B — catalogue partagé** | Lecture : tous. `UPDATE` tracé, refusé si `confidence >= 0.8`, et **seulement sur ce que personne ne possède** (`owner_household_id is null`) ou sur ce qui est à soi — 0036/0038. Ni `INSERT` ni `DELETE`. | `recipe`, `recipe_ingredient`, `recipe_step`, `recipe_step_dependency`, `recipe_step_ingredient`, `recipe_nutrition` |

`portion` porte `source` (`session` · `manuel` · `achete`, migration 0046) : une
barquette peut naître sans session de cuisine — un plat tout prêt acheté dehors
est un REPAS, il se mange depuis la semaine et pèse dans les calories du jour.
Sa provenance est gelée par `tg_portion_source`, sans quoi le bilan mélangerait
ce qu'on a cuisiné et ce qu'on a acheté. `stock_item` porte désormais
`frozen_at` comme `portion`, et une `version` comme elle (migration 0452).

La péremption (D29) reste de quatre jours au frigo et trois mois au
congélateur, mais elle ne s'applique plus que faute de mieux : une date donnée à
l'insertion — celle imprimée sur un emballage — est respectée (0047). Elle était
écrasée en silence.

Depuis 0270, une part se compte en **jours de Paris**, jamais en heures : `due_on`
est le jour AVANT lequel elle se mange (exclu) — cuisson + 4 au frigo, mise au
froid + 90 au congélateur, sortie (`taken_out_on`) + 2 ; une date donnée est
inclusive (« jusqu'au 20/11 » : `due_on` 21/11). Les durées vivent dans
`private.durees_de_garde()` et nulle part ailleurs. `cooked_on`, `dish_id` (les
parts d'une même cuisson), `discarded_at` et `state_before_discard` sont posés par
les déclencheurs ; `version` monte d'un à chaque changement de la ligne, jamais
écrite par un client ; `reservation_seq` monte quand la part est posée sur une
case ou la quitte. `expires_at` reste celui de l'ancienne appli.

Depuis 0271, une case (`meal_slot`) porte sa `version`, qui ne monte que si la
ligne change ; `extras_seq` monte quand un de ses extras est posé, changé, retiré
ou déplacé (un extra déplacé fait monter ses deux cases). `away` (« pas là ») est
une prévision, jamais une note, et `catchup_skipped` éteint la carte de
rattrapage : l'une et l'autre retombent à faux dès que la part ou l'état
changent. `set_by` dit qui a posé la case ou, depuis 1270, qui l'a notée (une
saisie, « Rien » du rattrapage ; « Je ne sais plus » ne la remplit pas). Six
tables neuves, lues par leur
propriétaire et écrites seulement par fonction (RLS forcée, `select` seul pour
`authenticated`) : `meal_fill_setting` (les repas qu'une personne remplit),
`placement_state` (la bascule des parts « neuves », par foyer), `week_operation`
(l'unité du rejeu : un identifiant client et l'empreinte du contenu),
`part_fate_pending` (« Et ta part ? » en attente, au foyer), `day_not_noted`
(« Je ne note pas ce jour », à la personne) et `portion_taken_notice` (« Sam a
mangé ta part », à celui qui perd son repas). `export_my_data` les rend toutes,
sans l'empreinte.

`recipe_nutrition` fait exception à la traçabilité : elle n'a ni
`edited_by_household_id` ni garde de classe B, donc une correction des macros du
catalogue mutualisé y reste anonyme (0039).

Une recette peut désormais APPARTENIR à un foyer (`owner_household_id`, 0034) :
collée, inventée ou importée. Elle n'est alors plus de la classe B mais de la C,
et sa colonne `visibility` (`privee` / `partagee` / `publique`, 0035) décide qui
la lit. C'est une colonne de DROITS : seul le foyer propriétaire y touche, et
`created_by` non plus ne se réécrit pas.

`recipe_step` porte `verb` et `quantity_g` (migration 0019) : la fusion des
gestes entre recettes (D35) compare des verbes, pas des phrases, et la mesure
des durées (D48) s'agrège par verbe — une étape n'est jamais refaite, un verbe
l'est toutes les semaines. Remplis par l'ingestion, voir [`ingestion.md`](ingestion.md).

`recipe_step.gesture_min` (0092, `numeric`, `>= 0`) : les minutes de gestes que l'étape
conjugue, quel que soit le verbe retenu ; `NULL` = non mesuré, l'étape compte comme avant.
`tg_recipe_agrege` compte, par étape, le plus grand de sa durée et de ses gestes (active ou
bloquante), ou ses gestes seuls (passive). Le monde Cuisiner ne le lit pas : il lit `hands_min` (1190,
`numeric`, `> 0`), les gestes qu'une étape « sans toi » écrit avant son attente (« Coupez…, enfournez
40 min ») ; `duration_min` y reste l'attente seule, et `hands_min` est nulle sans gestes et pour toute
autre nature (`recipe_step_hands_min_passif`). `recipe.image_url` (0092, `https://`, 2 048
caractères au plus) : la photo du site, en lien, écrite par le rôle de service seul
(`tg_recipe_photo`). La source qui la pilote (`source_url`, `source_name`) est figée de
même sur les recettes du catalogue (`tg_recipe_source`) : le crawler de photos se fie à
`source_url`, la changer ferait écrire par le service la photo de la page de son choix.
Une recette de foyer garde sa source modifiable par son foyer.

`recipe.image_path` (0269, 200 caractères au plus) : le chemin de l'image dans le stockage,
`<foyer>/<fichier>` (la photo du plat, seau `photos-des-plats`) ou `catalogue/<fichier>`
(l'image d'un site, seau privé `images-des-sites`). Hors rôle de service, `tg_recipe_image_path`
ne laisse poser ou retirer que la photo d'une recette de son foyer, dans son dossier ; une
nouvelle photo remplit aussi `image_url` pour l'ancienne appli (`securite.md` § 6.2).

Les colonnes du monde Cuisiner (0260), toutes nulles ou à défaut : l'appli en ligne
écrit sans les connaître. `recipe_ingredient.state` (`recognized` · `to_confirm` ·
`how_much` · `seasoning` · `no_quantity` · `not_recognized`) et `container_g` (le poids
d'un contenant écrit par la recette, `> 0`) ; `recipe_step.scale_rule` (`linear` ·
`sqrt` · `fixed`), `chained`, `needs_check`, `time_origin` (`written` · `estimated` ·
`said` · `learned`), `food_id` et `cut` (ce que l'étape découpe ; nuls, le plan les lit dans son texte, 0784) ;
`recipe.servings_origin` (`written` · `assumed`). Sur les recettes déjà là elles restent
nulles, et `domain/recipes` les dérive à la lecture (`grams_reference` et `confidence`,
`load_type`, `duration_source`) : `tg_class_b_guard` refuserait un rattrapage des lignes
sûres. `recipe.version` sert l'`ETag` de la fiche et l'`If-Match` qui la corrige ; seuls
les déclencheurs l'écrivent (voir ci-dessous). `recipe.title` tient en 200 caractères
(0332, `recipe_title_length`) : la liste trie sur lui et son curseur le porte.
`recipe.comparable_title` et `recipe_ingredient.comparable_text` (0503, puis 0721) : le
titre et le texte d'une ligne passés par `nom_cherchable` (`nom_comparable`, ligatures
écrites en deux lettres : « œuf » se cherche « oeuf »), colonnes générées que la base
recalcule à chaque écriture ; la recherche de la liste les lit au lieu de recalculer chaque
ligne. Changer `nom_cherchable` ou `nom_comparable` demande de les recalculer.
`recipe.for_you_min` (0721, `> 0`) : le temps « pour toi » de la fiche à la recette écrite
(spec Cuisiner § 4.3) — la somme des étapes `actif` et `bloquant` et des gestes `hands_min` (1190),
chacun arrondi à la minute, au moins une ; `NULL` sans étape, avec une étape sans nature, une étape qui prend
le cuisinier sans durée, ou aucune qui le prenne. `tg_recipe_agrege` la tient
(`private.temps_pour_toi`) ; la liste la lit pour la tuile, « Rapide » et l'ordre.
`active_time_min` garde la règle de l'ancienne appli (0092) : l'ancien front la lit, et
« Propose-moi » à défaut de `for_you_min`.
`recipe.in_all_min` (0723, `> 0`) : le temps « en tout » de la fiche à la recette écrite
(spec Cuisiner § 4.3, `_cooked_alone` de `domain/recipes/servings.py`) — la fin de la
dernière étape quand une seule personne cuisine, chaque étape arrondie à la minute (une au
moins), dans l'ordre de ses arcs (sans arc, après la précédente ; 0942 : un préchauffage n'est
pas « la précédente », seule la première étape qui se sert de son appareil l'attend ; 1190 : une
étape « sans toi » commence par ses gestes `hands_min`, que rien ne fait pendant) ; `NULL` sans étape, avec
une étape sans nature ou sans durée, ou des arcs en boucle. `tg_recipe_agrege` et
`recipe_step_dependency_version` la tiennent (`private.temps_en_tout`) ; le menu proposé la
lit pour son filtre de temps et « Prête en N min ».

Ce que le foyer garde de ses recettes (0261), quatre tables de classe C que le foyer
lit et qu'aucun rôle de l'appli n'écrit (`select` seul à `authenticated`, sans
politique d'écriture) : seules des fonctions `security definer` y écrivent.
`recipe_preference` (`like` · `never`, versionnée : sans ligne, la version attendue est
0) ; `household_recipe_override` (la copie du foyer qui remplace une recette du
catalogue pour ce foyer ; une copie ne remplace qu'une recette) ;
`household_container_weight` (le poids d'un contenant, `pot` · `box` · `can` · `bag` ·
`pack` · `bottle` · `jar`, par aliment, de 0 exclu à 5 kg) ; `cook_quota` (le compteur du
mois par sorte de lecture, `read` · `invent` · `ticket`). Les quatre sont dans l'export.
`private.cuisiner_prend_un_quota(foyer, sorte, plafond, mois)` compte un usage sous le plafond en
une seule écriture (rend `(ok, used)`) et `private.cuisiner_rend_un_quota(foyer, sorte, mois)`
le rend après un échec du modèle (0267) : `popote_api` seul ; le plafond vient de la configuration
de l'API (`POPOTE_CUISINER_*_PAR_MOIS`), le mois est celui de Paris.

La session de cuisine (0330), de la même forme : le foyer lit, des fonctions écriront.
`cook_session` (du menu au rangement : `menu` · `shopping` · `ready` · `cooking` ·
`paused` · `to_store` · `stored`, ou `stopped` · `cancelled` ; l'identifiant vient du
client ; `version` sert l'`ETag`, `inputs_epoch` avance à chaque entrée du plan qui
change ; `hands_free_device` et `hands_free_until`, 0520, l'appareil qui écoute en mains
libres et la fin de son bail, sans clé étrangère, et qui ne font pas avancer `version` ; une seule session `cooking`, `paused` ou `to_store` par foyer, index
`cook_session_une_active`) ; `cook_session_recipe` (les recettes retenues, 1 à 20 parts,
`recipe_id` sans clé étrangère et le titre copié : l'ancienne appli supprime ses
recettes librement ; `dropped_at` pour une recette retirée, `operation_id` le geste qui
l'a retenue, 0335 ; `cooked`, nul pendant la cuisine, puis vrai pour une recette cuite et
faux pour une recette laissée tomber, 0390, ou dite pas cuite à « Terminer quand même »,
0391) ; `cook_session_cook` (quatre au plus : un membre du foyer, un nom
sans compte, ou un départ) ; `cook_session_appliance` (les places d'un appareil, 1 à 8,
`appliance_code` validé par la fonction qui l'écrit) ; `cook_session_transition` (la
machine à états, lue par sa garde seule). Les quatre premières sont dans l'export.
`cook_dressing_recipe` (0410, le dressage d'une session à ranger) : une ligne par recette
retenue, posée à la fin de la cuisine, avec `cooked`, le nombre de barquettes (1 à 40, les
parts par défaut), leur partage (`split`, des membres vers un nombre, nul pour des parts
égales), le poids pesé (1 g à 50 kg), où ranger (`freezer`, 0881 : des membres vers le
nombre de leurs barquettes au congélateur, le reste au frigo ; nul : la proposition de
l'API) et l'instantané (`snapshot`) : le titre, les parts,
les parts écrites et les lignes avec leurs nutriments et leur rendement de cuisson à ce
moment, d'où le poids et les valeurs se dérivent à la lecture sans bouger quand la recette
change. Le foyer lit ; `cuisiner_dresse` et `cuisiner_pese` (0411) et
`cuisiner_place_les_barquettes` (0881) écrivent, sous le verrou de la session, et avancent
`cook_session.dressing_version` quand elles changent quelque chose. Changer le nombre ou le
partage d'une recette efface ses places (déclencheur `cuisiner_oublie_les_places`, 0881).
`cook_storage` (0412) : le rangement d'une session, une fois (sa clé, les barquettes créées,
qui a rangé) ; `cook_pantry_debit` (0412) : ce que la session a retiré du placard, par aliment, en
grammes (`mass`) ou en pièces (`count`). Le foyer lit ; `cuisiner_range_la_session` écrit.

Le brouillon d'une recette lue (0262), `recipe_draft` : une ligne, son contenu en
`jsonb` (200 Ko au plus, la forme est celle de l'API ; le texte source n'y est jamais),
à la personne qui a lu et dans le foyer où elle a lu (RLS sur les deux : un autre membre
ne le lit pas). Identifiant choisi par le client ; `state` `reading` (sous un bail,
`lease_until`) · `ready` · `failed` · `kept` ; `version` pour `If-Match`. Sept jours,
puis la purge de la nuit (`recipe-draft-purge`, 03 h 23 UTC) ; il part avec le compte de
la personne. `select` seul à `authenticated` : deux fonctions l'écrivent (ci-dessous).
Dans l'export, les brouillons de la personne seule. Une correction (`source_kind`
`correction`, 0502) nomme la recette corrigée (`replaces_recipe_id`) et la version lue
(`replaces_version`) ; gardée, elle met à jour la recette du foyer
(`cuisiner_garde_une_correction`), ou crée sa copie d'une recette du catalogue et la
remplace pour le foyer (`household_recipe_override`). Supprimée entre-temps, la recette
laisse la correction sans `replaces_recipe_id` (1241), qui se garde alors comme une recette
neuve (`cuisiner_garde_une_recette`). Une étape dont la durée écrite change
perd ses durées apprises, ses mesures et ses rallonges. Une recette inventée (0501) garde
son périmètre (`invention_scope`), pour que l'ajustement se juge comme elle, et
l'identifiant du dernier ajustement écrit (`adjusted_by`), pour qu'il se rejoue sans
réinventer : `cuisiner_ouvre_une_invention` et `cuisiner_ajuste_une_invention` l'écrivent.
Depuis 0504, tout brouillon prêt s'ajuste par `cuisiner_ajuste_un_brouillon`, qui écrit
aussi ce qui a changé (`adjusted_changes`), rendu tel quel au rejeu ; un brouillon rouvert
(`created_at` neuf) oublie l'un et l'autre (`private.cuisiner_oublie_l_ajustement`).

Ce que le foyer apprend (0266), deux tables de la même forme : le foyer lit, des
fonctions écrivent. `household_declared_weight` (le poids d'une pièce que le foyer a
dit, par aliment, de 0 exclu à 5 kg ; une seule réponse suffit, à côté de
`household_unit_weight`, que la pesée réécrit) ; `household_term_food` (l'aliment que le
foyer a choisi pour un mot, rangé sous `nom_comparable`, 80 caractères au plus ; depuis
0791, `word` garde le mot tel qu'il a été écrit la dernière fois, blancs resserrés, nul
pour un mot appris avant). Les deux sont dans l'export.

La liste du foyer (0370), de la même forme : la liste est dérivée des sessions et du
placard, ces tables n'en gardent que l'état. `shopping_line` (une ligne par
`line_key`, `food:<aliment>` ou `label:<nom>` : la quantité prise `taken`, qui l'a
cochée, détachée, « Je repasserai », « Toujours », retirée ; `version` sert l'`ETag` ;
`operation_id`, le dernier ajout à la main, rejoué sans effet : 0376 ; seule une ligne
`label:` se retire, seule une ligne détachée est « Toujours », et un index partiel sert
leur retour : 0377 ; `added_by`, qui l'a ajoutée à la main : 0382 ; `checked_aisle`, le
rayon où elle était à sa coche : 0751) ;
`cook_substitution` (« Remplacer », noté par la recette de la session) ;
`cook_need_override` (`have` · `kept` · `without` d'un aliment de la session). Recettes
et aliments de ces deux dernières sont des identifiants sans clé étrangère. Les trois
sont dans l'export. `stock_item.shopping_line_id` dit quel cochage a fait entrer un
article ; `portion.cook_session_id`, quelle session a rangé une barquette.

Ce que les sessions apprennent des durées (0398), de la même forme : le foyer lit, des
fonctions écrivent. `cook_duration_sample` (une mesure par « Fait » d'une étape de recette
à tes gestes ou à surveiller, clé `(session_id, step_id)` : `recipe_step_id`, le facteur
de la session, la règle de l'étape, `linear` ou `sqrt`, les minutes sans les pauses et
`offline`) ; `household_step_duration` (la durée du foyer pour une étape de recette,
`learned` avec `learned_from`, le nombre de mesures retenues, ou `said` ; la recette
écrite ne change pas). Les deux sont dans l'export.

Le dos de la carte (0403). `recipe_step_ingredient` (clé `(step_id, ingredient_id)`) lie
une étape de recette aux lignes d'ingrédients qu'elle demande, de sa recette seulement
(`private.cuisiner_lien_meme_recette`, pour tous les rôles, comme les arcs). Lu avec la
recette, posé et retiré par le foyer sur les siennes et par le service ; jamais réécrit.
« C'est parti ! » copie dans `cook_step_state.ingredients` les lignes de chaque étape de
recette, dans l'ordre de ses étapes d'origine puis de la recette, avec les parts de la
session et celles de la recette : corriger la recette ensuite ne change pas la cuisine.

Les rallonges (0404), de la même forme. `cook_extension` (clé `(session_id,
recipe_step_id)` : les minutes que les « + 5 min » d'une session ont ajoutées à une étape
de recette, ramenées aux parts écrites) ; `cook_extension_decision` (clé `(household_id,
recipe_step_id)` : le dernier « Oui » ou « Non » du foyer à la durée proposée, `accepted`,
`decided_by`, `decided_at`). Les deux sont dans l'export.

Les menus proposés (0401) : le foyer lit, des fonctions écrivent. `cook_menu_proposal`
(clé `(session_id, hash)` : l'empreinte SHA-256 des lignes `recette:parts` rangées par
recette, le menu, l'époque des entrées de la session lue, une heure de validité ; 20 au
plus par session, tous effacés quand un menu est validé). Hors de l'export : une
proposition ne vit qu'une heure. Son temps (0402) est un travail `cook_job` de genre
`preview` : `menu_hash` (son menu, pour un `preview` seulement) et `preview_minutes`
(le temps du plan, pour un `preview` `done`, nul si aucun plan ne tient) ; un `preview`
fini ne pose aucun plan (`result_plan_id` nul).

`cook_dressing_recipe` (0410, le dressage d'une session à ranger) : une ligne par recette
retenue, posée à la fin de la cuisine, avec `cooked`, le nombre de barquettes (1 à 40, les
parts par défaut), leur partage (`split`, des membres vers un nombre, nul pour des parts
égales), le poids pesé (1 g à 50 kg), où ranger (`freezer`, 0881 : des membres vers le
nombre de leurs barquettes au congélateur, le reste au frigo ; nul : la proposition de
l'API) et l'instantané (`snapshot`) : le titre, les parts,
les parts écrites et les lignes avec leurs nutriments et leur rendement de cuisson à ce
moment, d'où le poids et les valeurs se dérivent à la lecture sans bouger quand la recette
change. Le foyer lit ; `cuisiner_dresse` et `cuisiner_pese` (0411) et
`cuisiner_place_les_barquettes` (0881) écrivent, sous le verrou de la session, et avancent
`cook_session.dressing_version` quand elles changent quelque chose. Changer le nombre ou le
partage d'une recette efface ses places (déclencheur `cuisiner_oublie_les_places`, 0881).
`cook_storage` (0412) : le rangement d'une session, une fois (sa clé, les barquettes créées,
qui a rangé) ; `cook_pantry_debit` (0412) : ce que la session a retiré du placard, par aliment, en
grammes (`mass`) ou en pièces (`count`). Le foyer lit ; `cuisiner_range_la_session` écrit.
Le coût d'une session par la banque (0384), deux tables que le foyer lit et que des
fonctions écrivent. `cook_cost_link` (une opération « Courses » du Budget rattachée à
une session : `operation_id` en clé primaire, donc à une seule session ; ce qu'elle a
coûté `amount_cents`, copié au rattachement ; `approximate`, « environ ») ;
`cook_cost_refusal` (le « Non » d'une session à une opération, qui ne lui est plus
proposée). `operation_id` est un identifiant du Budget, sans clé étrangère : le Budget
ne livre que deux fonctions, `private.operations_de_courses_candidates` et
`private.operation_de_courses_existe`, vides jusqu'à son branchement (il les remplace).
Qui a rattaché ou refusé passe à nul quand son profil part. Aucune fonction lue par
l'assistant (`ia_lit_*`) ne lit ces tables.

La purge de la cuisine (0385) : chaque nuit (`cuisiner-purge`, 04 h 23 UTC), les gestes et
les minuteurs de plus de 90 jours, et les sessions rangées, arrêtées ou annulées depuis
plus de 2 ans avec ce qui les suit par cascade. Une barquette survit à sa session
(`portion.cook_session_id` passe à nul) ; une recette n'y est pas liée. Au départ d'une
personne, rien de plus : ses brouillons partent avec son profil, et chaque trace qu'elle a
laissée au foyer passe à nul par sa clé étrangère.
| **C — foyer** | RLS stricte, trois formes de prédicat. | `household`, `user_profile`, `nutrition_target`, `invitation`, `llm_usage`, `foyer_ami`, `session_convive` + les 18 tables du lot 1 et les 6 des lots 0c et 5 (ci-dessous) |

Deux tables ouvrent une brèche *nommée* dans la classe C, et une seule à la fois :

- `foyer_ami` (0035) — l'amitié entre deux foyers, symétrique et explicite. Elle
  ouvre la LECTURE des recettes `partagee` de l'autre, et rien d'autre.
- `session_convive` (0037, resserrée par 0038) — un foyer ami convié à une
  session de cuisine. Il lit le plan et prend des gestes tant que trois choses
  tiennent ENSEMBLE : il a accepté, le cycle est vivant (`pret`, `en_cuisine`,
  `dressage`) et l'amitié tient encore. Un trigger gèle tout le reste : il
  cuisine, il ne réécrit pas.

`session_task` est publiée en temps réel (`supabase_realtime`, 0037). La RLS
s'applique au flux — sauf aux événements DELETE, que Supabase ne filtre pas ;
leur charge ne porte que l'identifiant.

## Les tables du lot 1

| Domaine | Tables | Ce qu'elles portent |
|---|---|---|
| Le cycle | `cycle`, `cycle_recipe` | L'état de la semaine, les recettes choisies. Voir [`cycle.md`](cycle.md) |
| Les courses | `store`, `aisle_order`, `shopping_item`, `shopping_trip`, `shopping_habit` | Une sortie par magasin, l'ordre des rayons appris du geste |
| La session | `session_task`, `session_task_recipe`, `session_task_dependency`, `session_appliance`, `duration_observation` | Le plan calculé et persisté, les durées mesurées |
| Les barquettes | `portion`, `portion_event` | L'unité de suivi, et son journal |
| La semaine | `meal_slot`, `meal_extra`, `frequent_food` | Ce qui est prévu, ce qui a été mangé en plus |
| L'inventaire | `stock_item` | Frigo, congélateur, placard |
| Nos aliments | `aliment` (0124) | Ce que le foyer mange, avec ses vraies valeurs pour 100 g, l'unité (« pot ») et son poids, le code-barres, la source (`main`, `etiquette`, `code_barres`). Un geste écrit une COPIE d'une unité dans `meal_extra` |

## Les tables des lots 0c, 4, 5 et 6

| Domaine | Tables | Ce qu'elles portent |
|---|---|---|
| Les filtres (lot 4, classe B) | `recipe_nutrition` | Macros **par part**, avec leur marge et leur couverture (D18). `recipe` gagne `active_time_min`, `appliances`, `step_count`, `freezable` — matérialisés par `tg_recipe_agrege` |
| Les prix (lot 5) | `receipt`, `receipt_line`, `household_price` | Le ticket lu, ses lignes, et le prix appris par produit **et par enseigne**. Voir [`prix.md`](prix.md) |
| La pesée (lot 0c) | `weighing`, `household_unit_weight`, `household_ingredient_resolution` | L'observation brute, la médiane retenue, et la correction de rattachement propre au foyer (§5.2.1) |
| Le budget (lot 6) | — | `household.food_budget_eur`, **nullable** : ne pas s'en fixer est un choix. Voir [`suivi.md`](suivi.md) |

`price_knowledge` est une **vue** (`security_invoker`) sur `household_price`
jointe à `store` : elle existe pour que « ignorer les relevés trop vieux » soit
un jour la correction d'une seule ligne.

Les quatre policies (`select`, `insert`, `update`, `delete`) sont écrites
**séparément** sur chacune. Jamais `for all` : la leçon a déjà été payée sur
`household`, où `for all` incluait `DELETE`.

## Les trois prédicats de la classe C

| Forme | Tables | Prédicat |
|---|---|---|
| La clé **est** le foyer | `household` | `id = current_household()` |
| Colonne directe | `user_profile`, `invitation`, `llm_usage` | `household_id = current_household()` |
| Dénormalisée | `nutrition_target` | `household_id`, rempli par trigger depuis `user_profile` |

**Portée personne, pas foyer** — sur `nutrition_target` et `user_profile` la *lecture* est au foyer
(le bilan nutritionnel en a besoin), toute *écriture* exige `= auth.uid()`. Sans cela un membre
effacerait les objectifs de l'autre.

**Aucune policy `DELETE` sur `household` ni `user_profile`** — `for all` inclut `DELETE` : un membre
pourrait supprimer son foyer (la cascade emporte profils et objectifs) ou son propre profil, ce qui
remettrait `current_household()` à `NULL` et lui permettrait de créer un second foyer. On sort par
`delete_my_account()` (qui appelle `efface_mes_donnees()` depuis 0145, puis supprime `auth.users`) pour l'appli en ligne, et par `DELETE /api/v1/me` de l'API (`efface_mes_donnees()`, puis la suppression du compte par Auth), pas autrement.

## Fonctions et triggers

| Objet | Rôle |
|---|---|
| `current_household()` | `SECURITY DEFINER` : contourne la RLS de `user_profile` par *ownership de table*, ce qui évite la récursion de policy. **Ne jamais poser `FORCE ROW LEVEL SECURITY` sur `user_profile`.** |
| `is_service_role()` | `session_user = 'popote_internal'`, ou `session_user = 'authenticator'` avec le claim JWT `role = service_role` (branche retirée à J+2). Voir `docs/securite.md` § 5.1. |
| `mon_email()` | `SECURITY DEFINER`, `search_path = ''`, exécutable par `authenticated` seul (0134). L'adresse de `auth.uid()`, ou `NULL` : `user_profile` n'a pas d'e-mail et `authenticated` ne lit pas `auth.users`. Aucun paramètre : on ne peut demander que la sienne. Sert `GET /api/v1/me`. |
| `session_personne(p_hash bytea)` | `SECURITY DEFINER`, `search_path = ''`, exécutable par `popote_api` **seul** (0133). La personne d'une session de connexion valide, ou `NULL` ; repousse l'échéance au plus une fois toutes les 5 minutes. Table `login_session` : hors des trois classes, RLS activée sans politique, aucun droit à aucun rôle de l'application (seuls les rôles de maintenance de Supabase, qui contournent la RLS, la lisent : elle ne garde que des empreintes SHA-256). Voir `docs/securite.md` § 4. |
| `la_session_est_fermee(p_hash bytea)` | 0524, `SECURITY DEFINER`, `search_path = ''`, exécutable par `popote_api` **seul**, lecture. Vrai si la session de ce jeton a été fermée (`revoked_at`) et que sa personne n'est ni bannie ni supprimée. Remplacée par `raison_du_refus_de_session` (0606) ; gardée pour l'API en ligne jusqu'à la version qui suit. Voir `docs/securite.md` § 4.4. |
| `raison_du_refus_de_session(p_hash bytea)` | 0606, `SECURITY DEFINER`, `search_path = ''`, exécutable par `popote_api` **seul**, lecture. `session_fermee` (comme `la_session_est_fermee`), `compte_supprime` si l'empreinte est dans `private.jeton_de_compte_supprime` (`token_hash` clé primaire, `deleted_at` ; sans personne, RLS forcée, aucun droit : les sessions ouvertes d'un compte au moment de sa suppression, purgées à 30 jours par `purge_login_session`), sinon `NULL`. L'API ne l'appelle que pour une session refusée : `401 session_fermee` ou `401 compte_supprime` au lieu de `401 pas_de_session`. Voir `docs/securite.md` § 4.4. |
| `private.purge_invite_link(p_now, p_lot)` | Efface les liens dont la fin de vie (la première de l'échéance, de la révocation, de l'acceptation) date de plus de 30 jours ; par lots ; `pg_cron` `invite-link-purge` à 03 h 29 UTC, gardé comme 0126. |
| `prend_les_creneaux_de_connexion(p_couple, p_account, p_ip, …)`, `libere_le_couple(p_couple, p_account)` | 0151, 0152 et 0523 (`login_throttle.last_success_at` : couple connu 30 jours, que le compte entier bloqué n'arrête pas), `SECURITY DEFINER`, `search_path = ''`, `popote_api` et `service_role` seuls. Limites de connexion : l'IP, le compte entier lu, le couple (compte, IP) puis le compte entier compté (20 refus en 24 h, puis 60 min qui doublent jusqu'à 24 h : 0523, `private.prend_un_creneau_du_compte_entier`). Scopes `couple` et `compte_entier` ajoutés au CHECK de `login_throttle`. Détail : `docs/securite.md` § 4.3. |
| `consomme_invitation(p_hash)`, `rend_invitation(p_id)`, `termine_invitation(p_id, p_person)`, `reserve_reprise(p_key)`, `libere_reprise(p_key)`, `prend_un_creneau_invitation(p_scope, p_key, p_limit, p_window_s)` | 0144, `SECURITY DEFINER`, `search_path = ''`. Acceptation d'un lien (T13) : `prend_un_creneau_invitation` pour `popote_api` et `service_role`, les autres pour `service_role` seul (`etat_invitation` et `compte_pour_email` sont retirées par 0521). `consomme_invitation` : un seul `update` atomique. Table `reprise_en_cours` (réservation de 60 s par clé HMAC d'adresse), RLS forcée, sans droit. Scopes `invitation_ip` et `invitation_link` ajoutés au CHECK de `login_throttle`. Détail : `docs/securite.md` § 4.10. |
| `journalise(p_kind, p_person, p_session, p_invitation, p_account_key, p_ip_hash, p_request_id)` | `SECURITY DEFINER`, `search_path = ''`, exécutable par `popote_api` et `service_role` (le rôle courant, pas `popote_internal`), jamais par `authenticated` (0136). Écrit une ligne de `security_event` (liste fermée de types ; clés HMAC de 32 octets, jamais d'e-mail ni d'IP). La table : RLS forcée, sans politique, aucun droit. Aide interne `private.ecrit_evenement` et purge `private.purge_journal_securite(p_now, p_lot)` dans le schéma `private`, fermé à tout rôle applicatif ; purge quotidienne par `pg_cron` (échecs de connexion 90 jours, le reste 1 an). Voir `docs/securite.md` § 4.2. |
| `tg_class_b_guard` | `BEFORE UPDATE` sur les 4 tables de classe B. Pose la traçabilité, refuse les lignes sûres d'une recette du catalogue (celles d'une recette du foyer se corrigent, 0502). Générique via `to_jsonb(old) ? 'confidence'`. |
| `tg_nutrition_target_household` | `BEFORE INSERT` : remplit `household_id`. S'exécute avant `NOT NULL` et avant le `WITH CHECK`. |
| `current_cycle()` | Le cycle vivant du foyer, ou `NULL`. |
| `cycle_a_reprendre()` | L'id de la dernière session `interrompue` du foyer dont la semaine est la courante, la dernière ou une à venir (horloge de la base, 0117), sinon `NULL`. L'écran ne calcule plus de date. |
| `open_cycle(week, servings)` | Rend le cycle vivant s'il y en a un, refuse de rouvrir une semaine close — ou interrompue et reprenable (« reprends-la », 0117). |
| `tg_shopping_item_protege` | `BEFORE DELETE` : une ligne cochée ou payée ne se supprime pas. Suppression directe : `restrict_violation` (23001) avec un message lisible ; en cascade (cycle, foyer, `delete_my_account`) la ligne part avec son parent (0117 — avant, elle survivait, orpheline). |
| `tg_cycle_recipe_position` | `BEFORE INSERT` sur `cycle_recipe` : `position = max + 1` du cycle, 0 pour la première (0117). |
| `tg_cycle_transition` | `BEFORE UPDATE OF state` : refuse toute transition absente de `cycle_transition`, horodate `started_at` et `closed_at`. |
| `tg_derive_household` | Générique. Dérive `household_id` du parent (`TG_ARGV`) : RLS empêche d'écrire au nom d'un autre foyer, pas de s'accrocher à SON cycle. |
| `tg_portion_peremption` | Pose `expires_at` selon le lieu : frigo 4 j, congélateur 90 j, décongelée **24 h**. Sortir du congélateur *est* une décongélation. |
| `tg_portion_journal` | `AFTER` : écrit `portion_event`. Le journal n'a ni `INSERT`, ni `UPDATE`, ni `DELETE` pour personne. |
| `private.tg_portion_a_avant_le_donnee`, `private.tg_portion_z_avant_le`, `private.tg_portion_zz_version` | 0270, `SECURITY DEFINER` (l'ancienne appli écrit `portion` en `authenticated`, à qui `private` est fermé), fermés à tout rôle. L'ordre des noms est l'ordre d'exécution : la date **donnée** à l'insertion est retenue avant que `tg_portion_peremption` ne comble `expires_at` ; puis les jours, le plat, la sortie et le jet ; puis la version, sur la ligne finie. Ne lèvent jamais, ne prennent aucun verrou. |
| `private.jour_de_paris`, `durees_de_garde`, `jour_limite`, `plat_par_defaut` | 0270, fermés à tout rôle : les règles des jours d'une part, une seule définition. |
| `private.cuisson_acceptable(p_cooked_on)`, `private.congelabilite_du_plat(p_recipe, p_cooked_on, p_today)`, `private.recette_se_congele(p_recipe)` | 0270, fermés à tout rôle : les gardes de « Tout ranger » (Cuisiner). « Cuit le » au plus 3 jours en arrière ; « Congeler » jusqu'à la cuisson + 2 jours (`yes`, `no`, `check` : la recette ne dit pas, ou pas de recette). |
| `private.deduit_se_congele(p_title, p_lines)` | 0783, 0909, fermée à tout rôle. « Se congèle » déduit du titre et des lignes d'ingrédients, la règle de `seCongele` (worker/src/ingere.ts) : `null` quand rien ne tranche ; la mesure « c. à soupe » est ôtée avant (0909). La réparation des recettes héritées l'applique au catalogue recopié. |
| `private.etat_de_la_part`, `urgence_de_la_part`, `fin_du_repas`, `peut_voir_les_valeurs_de` | 0272, fermés à tout rôle : l'état d'une part (« à jeter » à 0 h le jour de `due_on`) et son mot d'urgence (spec Semaine et Frigo § 4.3) ; la fin d'un repas, le midi à 15 h et le soir à minuit, heure de Paris quel que soit le fuseau de la session ; qui lit les valeurs de qui (le même foyer, faux sans connexion). |
| `private.verrouille_le_repas(p_person, p_day, p_meal)` | 0272, fermé à tout rôle. Le verrou consultatif de `note_un_repas` (« Aujourd'hui »), même clé : une écriture de la semaine et une d'« Aujourd'hui » sur le même repas s'attendent. Pris avant les parts. |
| `private.parts_reservees`, `parts_a_jeter_liees`, `parts_a_sortir`, `parts_a_manger_aujourdhui` | 0272, 0608 (estimées à 20 lignes, pour que les jointures passent par les clés), fermés à tout rôle, reçoivent l'instant (`p_now`). Réservée : bonne et portée par un repas prévu d'hier ou après, ou en attente de devenir (« Et ta part ? ») sans case. Liée : à jeter, portée par un repas prévu passé depuis moins de 7 jours. À sortir : congelée, réservée par un repas de demain, de 17 h à minuit, si elle tient jusqu'au surlendemain. À manger aujourd'hui : au frigo, dernier jour, sans repas d'aujourd'hui encore à venir. |
| `private.repas_effectifs(p_household, p_from, p_to, p_now)` | 0273, 0833, fermé à tout rôle. L'état d'un repas, une seule définition : une ligne par personne du foyer, jour et repas (midi, soir), la case existât-elle ou non (version 0). Une part prévue le prévoit tant qu'elle est bonne, ou à jeter mais liée ; sinon il redevient « rien de prévu ». Puis « pas là », puis le premier extra planifié (« Resto »). « À noter » : passé, ni mangé ni « rien », pas « je ne sais plus », depuis 7 jours au plus, hors d'un jour que sa personne a marqué « je ne note pas ce jour » (comme les cartes du rattrapage) ; « pas là » en fait partie. |
| `private.repas_a_rattraper(p_person, p_now)`, `private.repas_vides(p_person, p_from, p_days, p_now)` | 0273, fermés à tout rôle. Le rattrapage : les repas à noter de la personne, hors des jours marqués « je ne note pas ce jour », du plus ancien au plus récent (bulle 4 et S4 comptent la même chose). Les repas à remplir encore vides : ceux du réglage de la personne (sans réglage, les soirs), pas encore passés, « rien de prévu » ; « Resto » et « pas là » les remplissent. |
| `tg_shopping_check` / `tg_shopping_check_apres` | Cocher = rang + ordre des rayons appris + entrée à l'inventaire + habitude retenue. **En base**, parce que deux téléphones cochent la même liste. Pas d’entrée à l’inventaire pour le non-alimentaire : rayons Entretien et Hygiène (0117) ; « Autre », rayon par défaut des libellés inconnus, se range. Pas de fusion avec une ligne de stock existante : décocher défait exactement ce que cocher a fait, par `shopping_item_id`. |
| `tg_session_task_duree` / `_mesure` | La durée réelle est mesurée entre « je prends » et « c'est fait », jamais demandée. Alimente `duration_observation`. |
| `tg_meal_slot_consomme` | Une case passée à « mangé » consomme sa barquette. |
| `private.tg_meal_slot_garde_neuf`, `private.tg_meal_slot_reservation`, `private.tg_meal_extra_version_de_la_case` | 0271, `SECURITY DEFINER` (l'ancienne appli écrit `meal_slot` et `meal_extra` en `authenticated`), fermés à tout rôle. Avant l'écriture d'une case : `away` et `catchup_skipped` retombent, `version` monte si la ligne change. Après : la part prise, lâchée, ou dont la case change d'état monte son `reservation_seq`, une fois par écriture. Un extra fait monter `extras_seq` et `version` de sa case, ou de ses deux cases s'il est déplacé. Ne lèvent jamais, ne prennent aucun verrou explicite : la part se met à jour sous la case, dans l'ordre de `tg_meal_slot_consomme`. |
| `tables_de_foyer()` | Introspection, rôle de service. Ne liste que des `BASE TABLE` — sinon la vue `price_knowledge` réclamerait un export en plus de la table qu'elle lit. Sert au test qui empêche `export_my_data` de prendre du retard sur le schéma. |
| `tg_recipe_agrege` | `AFTER INSERT/UPDATE/DELETE` sur `recipe_step` : recalcule temps actif (chaque étape compte au moins ses gestes, 0092), temps « pour toi » (`for_you_min`, 0721), temps « en tout » (`in_all_min`, 0723 ; `recipe_step_dependency_version` le recalcule aussi à chaque écriture d'un arc), appareils et nombre d'étapes. **Un trigger ne rattrape pas le passé** — `scripts/recalcule.mjs` existe pour cela. |
| `tg_recipe_photo` | `BEFORE INSERT OR UPDATE OF image_url` sur `recipe` : hors rôle de service, poser ou changer la photo est refusé (`check_violation`). Une adresse posée par un compte ferait charger à tous une image de son choix, et lui dirait qui regarde et quand. Pas `security definer` : `is_service_role()` suffit, et la porte ne disparaît pas en silence le jour où elle le deviendrait. |
| `tg_recipe_image_path` | `BEFORE INSERT OR UPDATE OF image_path` sur `recipe` (0269) : hors rôle de service, poser ou retirer l'image n'est permis que sur une recette de son foyer, et dans le dossier de son foyer (`check_violation` sinon). Une insertion sans image passe. Le catalogue (`catalogue/…`) reste au service. |
| `tg_recipe_source` | `BEFORE UPDATE OF source_url, source_name` sur `recipe` : hors rôle de service, changer la source d'une recette du catalogue (`owner_household_id is null`) est refusé (`check_violation`) ; le titre, les ingrédients et les étapes restent corrigeables. `scripts/relis-photos.mjs` (rôle de service) se fie à `source_url` : sans cette garde, un foyer la redirigerait et ferait poser sa photo dans le catalogue, au mépris de `tg_recipe_photo`. Les recettes de foyer gardent leur source modifiable. Même porte : `is_service_role()`. |
| `private.tg_recette_nouvelle_version` / `_version_par_ses_lignes` / `_version_par_ses_arcs` | 0260. `recipe.version` : `BEFORE INSERT OR UPDATE` sur `recipe`, 1 à la création, un de plus à chaque modification, quoi que le client envoie ; `AFTER INSERT/UPDATE/DELETE` sur `recipe_ingredient` et `recipe_step_dependency` (`security definer`, comme `tg_recipe_agrege`, qui fait déjà avancer la version quand une étape change). La recette se verrouille après la ligne, comme dans `tg_recipe_agrege` : deux écritures concurrentes de la même recette, dont l'une touche plusieurs lignes en plusieurs instructions, peuvent s'interbloquer (`40P01`) ; une fonction qui écrit une recette et ses lignes verrouille la recette d'abord. Exécutables par aucun rôle de l'application. |
| `cuisiner_prefere_une_recette(recipe, kind, version)` | 0261, `security definer`, `authenticated`. Pose « On aime » ou « Plus jamais » sur une recette du catalogue ou du foyer, ou la retire (`kind` nul) ; `set_by` est l'appelant. Rend `ok`, `version_perimee` (avec la sorte et la version courantes), `recette_introuvable` (une recette d'un autre foyer, même publique, répond comme une inconnue), `parametre_invalide` ou `aucun_foyer`. Redemander ce qui est déjà posé est un rejeu, avant la version. Sous le verrou du foyer. |
| `cuisiner_recettes(query, filters, after, limit)` | 0331, puis 0503 (les colonnes comparables, un seul regroupement pour « Avec mon frigo », `plan_cache_mode = force_generic_plan`), puis 0721 (ligatures : « oeuf » trouve « œuf » et l'inverse ; le temps lu est `for_you_min`, rendu sous le nom `active_time_min`), puis 0723 (sans les recettes du catalogue sans parts), puis 0940 (le pluriel ; « Plus jamais » dans `mine`), 0941 (en début de mot), 0945 (« st » se lit « saint »), 0960 (l'eau du robinet ne manque pas au frigo), 1111 (« st » dans un mot composé), 1240 (un emoji) et 1290 (un mot composé trouve les mots séparés), `security invoker`, `authenticated`. La liste des recettes du foyer : le catalogue (sauf celles que le foyer a remplacées, et celles qui n'écrivent pas leurs parts : leur fiche s'ouvre encore par son identifiant) et ses recettes, jamais celles d'un autre foyer ; « Plus jamais » en sort, sauf avec `mine`. Recherche par mots dans le titre ou les ingrédients, chacun en début de mot (« oeuf » ne trouve pas « boeuf », « choco » trouve « chocolat »), et un mot de plus de trois lettres en s ou x aussi sans elle, en mot entier (« choux » trouve « chou », « pois » ne trouve pas « poivre ») ; « st » se cherche aussi comme « saint », « ste » comme « sainte », et l'inverse en mot entier (« saint » trouve « st-jacques »), y compris dans chaque partie d'un mot composé (« st-jacques » trouve « saint-jacques »), dont les parties se suivent par un trait d'union ou une espace (« pommes-de-terre » trouve « pommes de terre ») ; ordre : pertinence (les mots trouvés dans le titre), titre, identifiant ; sans recherche, les aimées, les jamais essayées, puis le reste, par temps « pour toi », titre, identifiant. Filtres `quick` (20 min ou moins pour toi), `protein`, `freezable`, `with_fridge` (au plus deux ingrédients comptés manquants, `missing_count`), `never_cooked`, `liked`, `mine`. Pages de 1 à 10 au curseur `sort_key`, `has_more` ; un paramètre hors liste lève `invalid_parameter_value`. |
| `cuisiner_supprime_une_recette(recipe, version)` | 0333, 0832, `security definer`, `authenticated`. Supprime une recette du foyer que rien n'a cuisinée : aucune `portion` ni `cycle_recipe` ne la nomme, ni aucune session lancée qui l'avait au menu au départ (`dropped_at` vide ou postérieur à `started_at`), quel qu'en soit le foyer ; sinon `deja_cuisinee`. Au menu d'une session qui n'a pas commencé (`menu`, `shopping`, `ready`) : `au_menu`. Une session annulée ou un menu dont elle a été retirée avant le départ ne la retient pas : la ligne de session reste, avec son `title_copy`. Ses lignes, ses préférences et le remplacement qu'elle portait partent avec elle : la recette du catalogue remplacée revient. Rend `ok`, `version_perimee` (avec la version courante), `deja_cuisinee`, `au_menu`, `recette_du_catalogue`, `recette_introuvable` (une recette d'un autre foyer, même publique, répond comme une inconnue), `parametre_invalide` ou `aucun_foyer`. Sous le verrou du foyer, puis de la recette. |
| `cuisiner_cree_une_session(id, target, day, reuse)` | 0334, `security definer`, `authenticated`. Ouvre une session au menu (cible 1 à 40, jour à venir ou nul), toujours possible ; un menu en cours du foyer rend `session_au_menu_existe` et le plus récent, sauf `reuse = false`. L'identifiant du client déjà pris par le foyer rend `replay`, par un autre `identifiant_pris`. Sous le verrou du foyer : deux créations simultanées n'ouvrent qu'un menu. Rend aussi `parametre_invalide` ou `aucun_foyer`. Les succès rendent `{status, id, version, state}`. |
| `cuisiner_regle_la_session(id, version, target, day)` | 0334, `security definer`, `authenticated`. Change la cible et le jour d'une session `menu`, `shopping` ou `ready`, à la version lue ; un jour passé déjà posé se garde, un nouveau est refusé. Oublie le plan (`plan_version`, `current_plan_id`) et avance `inputs_epoch`. Rend `ok`, `version_perimee` (avec la version courante), `session_etat_incompatible` (avec l'état), `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session. |
| `cuisiner_annule_la_session(id)` | 0334, `security definer`, `authenticated`. Annule une session `menu`, `shopping` ou `ready` (`ended_at`) après `private.cuisiner_libere_les_besoins` ; déjà annulée, `replay`. Rend aussi `session_etat_incompatible`, `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session. |
| `private.cuisiner_statut_de_session(status, session)` | 0334. `{status, id, version, state}` d'une session, la réponse des écritures de session. |
| `private.cuisiner_derniere_activite(last)` | 0334. L'instant d'activité à écrire : `maintenant()` si le dernier date d'au moins cinq minutes, sinon le même. |
| `private.cuisiner_libere_les_besoins(session)` | 0334, 1271. Une session annulée quitte la liste d'elle-même ; ôte la marque « à reprendre » (`resume_later`) des lignes non détachées qu'aucune autre session ne demande. Une ligne détachée reste « à reprendre » (§ 9.5). |
| `cuisiner_retient_une_recette(op, session, recipe, servings)` | 0335, `security definer`, `authenticated` ; la fonction d'un bloc « recette » de Popote. Ajoute une recette du foyer ou du catalogue au menu d'une session `menu`, `shopping` ou `ready` (1 à 20 parts, 8 recettes au plus, une recette non planifiable acceptée) ; une recette retirée revient à la fin. Rend `ok`, `replay` (le même `op`, même après un retrait), `recette_deja_retenue` (avec ses parts), `recette_sans_parts` (`yield_servings` nul), `recette_ecartee` (« Plus jamais »), `trop_de_recettes` (avec `max`), `recette_introuvable` (aussi d'un autre foyer), `session_etat_incompatible`, `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis la recette en `for key share` (sa suppression attend). |
| `cuisiner_regle_les_parts(session, version, recipe, servings)` | 0335, `security definer`, `authenticated`. Change les parts (1 à 20) d'une recette retenue, avant la cuisine, à la version lue de la session. Rend `ok`, `version_perimee`, `recette_introuvable` (absente ou retirée), `session_etat_incompatible`, `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. |
| `cuisiner_retire_une_recette(session, version, recipe)` | 0335, `security definer`, `authenticated`. Retire une recette du menu (`dropped_at`) avant la cuisine, à la version lue de la session ; mêmes statuts que `cuisiner_regle_les_parts`. Depuis 0400, aussi en cuisine (`cooking`, pas en pause), sous le verrou de la session puis de toutes ses étapes : `recette_commencee` si une étape de la recette est `done`, en main (`private.cuisiner_cartes_en_cours`) ou au minuteur `running` ; sinon `private.cuisiner_laisse_tomber`, les minuteurs libérés démarrent, `inputs_epoch + 1`, puis `private.cuisiner_finit_la_cuisson`, ou `private.cuisiner_clot_la_cuisine` (`stopped`) si plus aucune recette ne reste, et un recalcul en file (`retiree`). |
| `private.cuisiner_menu_change(session)` | 0335. Après un changement du menu : oublie le plan, avance `inputs_epoch`, note l'activité, recalcule l'état. |
| `private.cuisiner_recalcule_l_etat(session)` | 0335, sous le verrou de la session. Une session `shopping` ou `ready`, ou au menu validé, devient `ready` si ses besoins sont couverts, sinon `shopping`. |
| `private.cuisiner_besoins_couverts(session)` | 0335, corps de 0372. Vrai quand chaque ligne de la liste qui nomme la session la couvre (critère 27) ; vrai pour une session qui ne demande rien. |
| `cuisiner_pose_l_equipage(session, version, cooks, appliances)` | 0340 (0895), `security definer`, `authenticated`. Remplace les cuisiniers et les appareils d'une session `menu`, `shopping` ou `ready`, à la version lue : un à quatre cuisiniers, chacun `{person_id}` (un membre du foyer, une fois) ou `{name}` (1 à 40 caractères, espaces du bord retirés), dans l'ordre de l'écran (`rank`) ; un invité ne porte pas le prénom d'un autre cuisinier de l'équipage, membre ou invité, comparé par `nom_comparable` (0895) ; des appareils du catalogue, chacun une fois, `{code, places (1 à 8), available}`. Oublie le plan et avance `inputs_epoch` ; l'état ne change pas. Le même équipage est un rejeu, avant la version et l'état. Rend `ok`, `version_perimee` (avec la version courante), `session_etat_incompatible` (avec l'état), `cuisinier_hors_du_foyer`, `prenom_deja_la`, `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou du foyer, puis de la session. |
| `private.cuisiner_equipage_lu(cooks, appliances)` | 0340. L'équipage demandé sous sa forme normale (`{cooks: [{person_id, name}], appliances: {code: {places, available}}}`), ou nul s'il est mal formé. |
| `private.cuisiner_equipage_de(session)` | 0340. L'équipage posé d'une session sous la même forme normale, pour reconnaître un rejeu. |
| `cuisiner_lance_la_session(session, plan_version, inputs_version)` | 0342, `security definer`, `authenticated`. « C'est parti ! » : une session `ready` passe en cuisine à `maintenant()` (`started_at`), sur son plan courant, si `plan_version` le nomme et que `inputs_version` (la version que l'appelant a recalculée depuis les entrées courantes) est la même ; le plan est copié dans `cook_step_state`, le texte d'une étape de recette lu dans sa première étape d'origine, ses lignes d'ingrédients dans toutes (0403), sauf celles d'un aliment dont la session fait sans (`cook_need_override` `without`, 0985). Une session déjà lancée rend `replay` et son état, avant tout autre contrôle. Rend aussi `session_etat_incompatible` (avec l'état), `autre_session_en_cuisine` (avec l'`id` de la session du foyer en cuisine, en pause ou à ranger), `plan_perime` (aussi quand une étape d'origine a disparu : rien n'est copié), `aucun_plan`, `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Les succès rendent `{status, id, version, state, started_at}` ; les minuteurs des étapes « sans toi » qui n'attendent rien démarrent au départ (0343). Sous le verrou du foyer, puis de la session. |
| `private.cuisiner_demarre_les_minuteurs(session, at, by)` | 0343, sous la ligne de la session que tient l'appelant. Chaque étape `alone` à faire, sans minuteur en cours, dont toutes les dépendances sont faites et, depuis 0740, dont l'appareil n'est pas en panne (`cook_session_appliance.available` faux) et, depuis 1321, a la place (les `places` des étapes dont le minuteur tourne encore, même s'il sonne, plus celles des étapes prêtes avant elle dans l'ordre du plan et les siennes, chacune au plus les `places` de l'appareil, tiennent dans l'appareil ; « Sorti » libère la place ; un appareil sans ligne dans la session reste sans limite) reçoit son minuteur `step` (créé par `by`) : il commence à `at`, ou plus tard si une dépendance a été faite après (un geste hors ligne rejoué en retard), et finit `duration_min` plus tard. Un minuteur en cours ne finit pas son étape : ce qui la suit attend « Sorti ». |
| `private.cuisiner_etapes_finies(session, now)` | 0346, lecture. Les étapes finies et l'heure de leur fin : une étape `done` à son `done_at` ; une étape `alone` à faire que personne ne sort (sans appareil, ou ajoutée par le plan comme le préchauffage) à la fin de son minuteur en cours, si elle est passée. |
| `private.cuisiner_cartes_en_cours(session, now)` | 0346, lecture. La carte en cours de chaque cuisinier (`cook_index`), dérivée et jamais stockée : sa première étape `todo`, par `rank`, dont toutes les dépendances sont finies ; `given_at`, la plus tardive de `started_at`, de la fin de ses dépendances et du dernier `done_at` du cuisinier. Depuis 0899, une étape qui attend un appareil pris (`private.cuisiner_attend_un_appareil`) n'est pas donnée : la suivante vient à sa place. Une étape `skipped` n'y est jamais : `private.cuisiner_cartes_montrees` (1260) l'ajoute pour l'écran et « Fait » seulement. |
| `private.cuisiner_cartes_montrees(session, now)` | 1260, lecture, sans droit pour personne. Les cartes montrées : celles de `private.cuisiner_cartes_en_cours`, plus, pour un cuisinier qui n'a plus aucune étape `todo`, sa première étape `skipped` par `rank` dont toutes les dépendances sont finies et dont l'appareil n'est pas pris ; `given_at`, la plus tardive de `started_at`, de la fin de ses dépendances et du dernier `done_at` du cuisinier. Une étape passée est remise à plus tard, pas perdue ; elle reste `skipped` pour toutes les autres lectures (arrêt, retrait d'une recette, recalcul, aide, appareils pris, annuler un « Fait », « Terminer quand même »). Lue par `private.cuisiner_cuisine`, `private.cuisiner_fait` et `private.cuisiner_passe`. |
| `private.cuisiner_attend_un_appareil(step)` | 0899, lecture, exécutable par aucun rôle de l'application. Vrai quand un appareil de la session est en panne (`cook_session_appliance.available` faux) et que l'étape s'en sert, ou lance (`link_kind = 'launch'`) une étape qui s'en sert : « Allumer le four » attend le four rendu. |
| `private.cuisiner_carte(step)` | 0346, lecture. Une étape en carte : ses champs copiés et `passable` (aucune étape `todo` ne la nomme dans `depends_on`) ; depuis 0403, `ingredients`, les lignes copiées avec leur aliment lu à l'heure de la lecture, que l'API met aux parts de la session ; depuis 0898, l'aliment porte aussi `everyday_name` (`private.cuisiner_nom_d_un_aliment`). |
| `private.cuisiner_cuisine(session, cook, reader, now)` | 0346, lecture. L'écran du cuisinier de rang `cook` (nul : aucune carte) : `current` (avec `given_at`), `waiting_for` (sans carte en cours : les dépendances pas finies de sa prochaine étape, `ready_in_min` jusqu'à la fin de leur minuteur, nul sans minuteur), `ahead` (six étapes `todo` au plus, avec `not_before`), `progress` (depuis 0740, `done` ne compte que les étapes faites : une étape passée reste à finir), `finish_at` (`started_at` + `finish_min` du plan courant + les pauses), `others` (les cuisiniers présents ; `display_name` seulement pour un cuisinier sans compte ajouté par `reader` ; depuis 1120, `name` : le prénom de tout cuisinier sans compte, nul pour un membre), `others_todo` (0349 : les étapes `todo` des autres cuisiniers présents dont les dépendances sont finies, sauf leur carte en cours, dans l'ordre du plan : `cook_id`, `step_id`, `label_code`, `text`) et `timers` (en cours, `ringing` dès `ends_at`). Depuis 1110, ni `ahead` ni `others_todo` ne proposent une étape qui attend un appareil pris (`private.cuisiner_attend_un_appareil`). Depuis 1194, `not_before` compte aussi une étape qui se fera seule sans minuteur encore : la fin la plus tôt de ce qu'elle attend, d'après les minuteurs en cours, plus sa durée (jamais d'après `now` : l'ETag reste stable). Depuis 1250, `after_done_min` : les minutes au moins entre le « Fait » de la carte en cours et la carte, quand ce qu'elle attend se fait seul après ce « Fait » (nul sinon, et pour une carte qui n'attend que ce « Fait »). Depuis 1260, `current` et la carte en cours des autres viennent de `private.cuisiner_cartes_montrees` : une étape passée revient quand le cuisinier n'a plus rien d'autre à faire. |
| `cuisiner_cuisine(session, cook_id)` | 0346, `security definer`, `authenticated`. La cuisine à `maintenant()`, rendue avec `server_now` : le cuisinier de l'appelant, ou `cook_id` s'il est le sien, celui d'un autre membre (0924) ou un cuisinier sans compte qu'il a ajouté (sinon `geste_d_un_autre_compte`, aussi pour un cuisinier inconnu ; 0347 lit ce rang par `private.cuisiner_rang_du_cuisinier`). Depuis 0406, la cuisine porte `my_cook_id`, ce cuisinier s'il est présent (`present` et `departed_at` nul), nul hors de l'équipage ou une fois parti : « Je m'en vais » depuis son téléphone ; depuis 0520, `my_absent_cook_id`, le même s'il n'est pas en cuisine (parti, ou décoché au départ) : « Je suis là ! » depuis son téléphone. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. Aucun verrou. |
| `private.cuisiner_l_ecoute(session, household, now)` | 0520, lecture. L'appareil qui écoute en mains libres la session du foyer, et sa personne (`device`, `person_id`), ou aucune ligne : seulement en `cooking` ou `paused`, avant `hands_free_until`, tant que la session de connexion `hands_free_device` est vivante (ni révoquée ni échue) et que sa personne est du foyer. |
| `cuisiner_prend_l_ecoute(session, device)` | 0520, `security definer`, `authenticated`. L'appareil `device`, une session de connexion vivante de l'appelant (sinon `session_inconnue`), écoute la session pour 60 s à `maintenant()` : `{status: ok, outcome: taken | renewed, expires_at}` (`renewed` : il écoutait déjà). Un autre appareil qui écoute encore (`private.cuisiner_l_ecoute`) : `mains_libres_prises` avec `listener {person_id, mine: false}`, sans rien écrire. Hors de `cooking` et `paused` : `session_etat_incompatible` (avec `state`). Écrit `hands_free_device` et `hands_free_until` seuls : ni `version`, ni `inputs_epoch`, ni `last_activity_at` ne bougent. Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session seul. |
| `cuisiner_rend_l_ecoute(session, device)` | 0520, `security definer`, `authenticated`. Dans tout état : si `device` (une session de connexion de l'appelant, vivante ou non ; sinon `session_inconnue`) tient l'écoute, l'efface (`released`), sinon ne fait rien (`already_done`). Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session seul. |
| `cuisiner_qui_ecoute(session, device)` | 0520, `security definer`, `authenticated`, lecture. `{person_id, mine}` de l'appareil qui écoute (`private.cuisiner_l_ecoute`), `mine` vrai si c'est `device` ; nul si aucun n'écoute, sans foyer ou hors du foyer. Aucun verrou. |
| `private.cuisiner_rang_du_cuisinier(session, cook_id, person)` | 0347, lecture. Le rang du cuisinier que `person` fait agir : le sien (`cook_id` nul), ou `cook_id` s'il est celui d'un membre, le sien compris (0924 : l'écran partagé), ou un cuisinier sans compte qu'elle a ajouté ; nul sinon. Chaque appelant a déjà refusé une session hors du foyer de `person`. |
| `private.cuisiner_fait(session, cook, step, by, at, offline)` | 0347, sous les verrous de l'appelant. « Fait » : si `step` est la carte en cours du cuisinier de rang `cook` à `at`, l'étape passe `done` (`done_at = at`, `done_by = by`) et, depuis 0398, se mesure (`private.cuisiner_mesure` depuis le `given_at` de la carte ; `offline`, faux par défaut, vrai pour le geste hors ligne), les minuteurs qu'elle libère démarrent (`cuisiner_demarre_les_minuteurs`), la session avance `inputs_epoch` (un recalcul lu avant ne se pose plus), `last_gesture_at` et `last_activity_at` ; rend `{status: ok, step_id, done_at}`. Sinon rien n'est écrit : `etape_deja_prise` pour une étape d'un autre cuisinier, `plan_perime` pour toute autre (inconnue, sans cuisinier, à lui mais pas en cours, déjà faite). Depuis 1260, la carte en cours est celle de `private.cuisiner_cartes_montrees` : « Fait » finit aussi une étape passée revenue. |
| `cuisiner_fait(session, key, cook_id, step)` | 0347, `security definer`, `authenticated`. Le « Fait » en ligne, à `maintenant()`, sur le cuisinier de l'appelant ou `cook_id` (`private.cuisiner_rang_du_cuisinier`). Une `key` déjà vue dans `cook_gesture`, avant tout autre contrôle : rend son résultat gardé à la même personne, `geste_d_un_autre_compte` à une autre, `identifiant_pris` pour un autre geste. Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, `geste_d_un_autre_compte` pour un cuisinier qu'elle ne fait pas agir, et les refus de `private.cuisiner_fait` ; un succès écrit son geste (`kind = done`, `offline = false`, `result`), un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_annule_le_fait(session, step, at)` | 0348, sous les verrous de l'appelant. Annule le « Fait » de `step` si l'étape est `done` et qu'aucune étape qui en dépend, même de loin (`depends_on`, de proche en proche), n'est `done`, `skipped` ni la carte en cours d'un cuisinier à `at` (donnée, même pas commencée, critère 31) : l'étape redevient `todo` (`done_at` et `done_by` nuls), les minuteurs en cours de ces étapes passent `cancelled`, la session avance `inputs_epoch` et `last_activity_at` ; rend `{status: ok, step_id, cancelled_at}`. Sinon rien n'est écrit : `annulation_impossible`. |
| `cuisiner_annule_un_fait(session, key)` | 0348, `security definer`, `authenticated`. L'annulation en ligne, à `maintenant()`, du « Fait » gardé sous `key` (`cook_gesture`, `kind = done`) : `geste_introuvable` sans lui, `geste_d_un_autre_compte` s'il est d'une autre personne ; déjà annulé (`cook_gesture.cancelled_at`, 0348), il rend le même accusé sans rien écrire, avant le contrôle de l'état. Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, et `private.cuisiner_annule_le_fait` ; un succès écrit `cancelled_at`. `annulation_impossible` porte `cook_id`, le cuisinier de l'étape si l'appelant le fait agir (`private.cuisiner_rang_du_cuisinier`), nul sinon. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_bilan(session)` | 0390, lecture. Le bilan d'une session cuite (`to_store` ou `stored` depuis 0391 ; une session arrêtée n'en a pas), nul avant : `real_min` (de `started_at` à `ended_at`, moins les pauses coupées à cet intervalle, arrondi à la minute), `planned_min` (`finish_min` du plan courant), `delta_min` (`real_min - planned_min`), `proposals` (`private.cuisiner_propositions_de_duree`, depuis 0404). |
| `private.cuisiner_finit_la_cuisson(session, at)` | 0390, sous les verrous de l'appelant (la session, puis ses étapes). Rien, et rend nul, hors de `cooking`, sans étape gardée, ou si une étape non `dropped` n'est pas finie à `at` (`private.cuisiner_etapes_finies` : une étape `skipped` ou un plat pas sorti ne l'est pas). Sinon, depuis 0391, `private.cuisiner_clot_la_cuisine(session, at, ended_at, '{}')` avec `ended_at` à la dernière fin d'étape : la session passe `to_store` et rend `private.cuisiner_bilan`. Les minuteurs à la demande continuent. 0390 la fait appeler par `private.cuisiner_fait`, qui ajoute alors `finished` à son résultat (gardé avec le geste), et `public.cuisiner_cuisine` rend `finished` (nul avant la fin). |
| `private.cuisiner_finit_les_cuissons(now)` | 0390, `pg_cron` chaque minute (`cuisiner-fin-des-cuissons`, à `maintenant()`). Pour chaque session `cooking` dont un minuteur d'étape a fini, prise `for update skip locked` puis ses étapes par `step_id` : `private.cuisiner_finit_la_cuisson` ; rend le nombre de sessions finies. Une session tenue par un geste est reprise la minute suivante. |
| `private.cuisiner_reste_a_finir(session, now)` | 0391, lecture. « Terminer quand même » : `{steps, recipe_ids}`, les étapes non `dropped` qui ne sont pas finies à `now` (`skipped` comprises ; `{step_id, label_code, text, recipe_ids}`, par `rank`) et les recettes non retirées qu'elles touchent (par `position`). Nul hors de `cooking`, quand tout est fini, quand un cuisinier a une carte en cours `todo` (`private.cuisiner_cartes_en_cours` : une étape passée revenue comme carte, depuis 1260, ne bloque pas) ou quand une de ces étapes a un minuteur `running` (qui tourne ou sonne : un plat pas sorti). `public.cuisiner_cuisine` le rend (`forced_finish`). |
| `private.cuisiner_clot_la_cuisine(session, now, ended_at, cooked)` | 0391, sous les verrous de l'appelant (la session, puis ses étapes). Les étapes « sans toi » finies par leur minuteur à `now` passent `done` à sa fin (`done_by` nul) et ces minuteurs `done` ; `cooked` sur les recettes (faux si retirée, sinon la réponse de `cooked`, un objet `{recipe_id: boolean}`, vrai sans réponse) ; la session passe `to_store` si une recette est cuite, `stopped` sinon, avec `ended_at` ; `private.cuisiner_prepare_le_dressage` pour `to_store` ; rend `private.cuisiner_bilan` (nul pour `stopped`). Les autres étapes gardent leur état, les minuteurs à la demande continuent. |
| `cuisiner_termine_quand_meme(session, cooked)` | 0391, `security definer`, `authenticated`. « Terminer quand même », à `maintenant()`, par tout membre du foyer : `parametre_invalide` si `cooked` n'est pas un objet de booléens ; `session_etat_incompatible` (avec `state`) hors de `cooking` ; `terminer_impossible` si `private.cuisiner_reste_a_finir` est nul ; `recettes_a_revoir` si les clés de `cooked` ne sont pas exactement ses `recipe_ids` ; sinon `private.cuisiner_clot_la_cuisine(session, now, now, cooked)` et `{status: ok, state, finished}`. Un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id` : de deux envois simultanés, le second trouve la session finie. Le placard n'est pas débité. |
| `private.cuisiner_geste_de_minuteur(session, kind, timer, by, at)` | 0392, sous les verrous de l'appelant. « Sorti » (`out`) ou « + 5 min » (`plus5`) sur le minuteur `timer` de la session, sous son verrou : `minuteur_introuvable` pour un autre ; `{status: ok, outcome: already_done}` sans rien écrire pour un minuteur déjà arrêté ou, en `plus5`, une étape que `cuisiner_etapes_finies` dit finie à `at` (un repos à son minuteur) ; `session_etat_incompatible` (avec `state`) pour le minuteur d'une étape hors de `cooking` et `paused` (un minuteur `custom` se touche dans tout état). `plus5` : `generation + 1`, `ends_at = greatest(ends_at, at) + 5 min`, rend `ends_at` ; sur le minuteur d'une étape, `private.cuisiner_rallonge` (0404). `out` : le minuteur passe `done` ; pour une étape, elle passe `done` (`done_by = by`), avec son geste de sortie (`exit_take_out`, `exit_turn_off`) si ses autres dépendances sont finies, puis `cuisiner_demarre_les_minuteurs` et `cuisiner_finit_la_cuisson` (`finished`) ; `done_at` est la fin d'un repos déjà fini à son minuteur, `at` sinon. Avance `inputs_epoch` pour le minuteur d'une étape, `last_gesture_at` et `last_activity_at`. |
| `cuisiner_geste_de_minuteur(session, key, kind, timer)` | 0392, `security definer`, `authenticated`. Le geste sur un minuteur en ligne, à `maintenant()`, par tout membre du foyer. Une `key` déjà vue dans `cook_gesture` : son résultat gardé à la même personne, `geste_d_un_autre_compte` à une autre, `identifiant_pris` pour un autre `kind` ou un autre minuteur. Puis `private.cuisiner_geste_de_minuteur` ; un succès (`already_done` compris) écrit son geste (`kind`, `target_id` = le minuteur, `result`), un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`, puis du minuteur. |
| `cuisiner_lance_un_minuteur(session, timer, minutes, label_code)` | 0392, `security definer`, `authenticated`. Un minuteur à la demande (`kind = custom`, sans étape), à `maintenant()`, de 1 à 600 minutes, `label_code` nul ou `^[a-z][a-z_]{0,39}$` (sinon `parametre_invalide`). Un `timer` déjà pris rend le même minuteur s'il est de la personne, dans la session, avec les mêmes minutes et le même libellé, `identifiant_pris` sinon. Puis `session_etat_incompatible` (avec `state`) hors de `cooking` et `paused`, `trop_de_minuteurs` à 10 minuteurs à la demande en cours ; rend `{status: ok, timer: {id, minutes, label_code, started_at, ends_at}}`. Rend aussi `session_introuvable` ou `aucun_foyer`. Sous le verrou de la session. |
| `private.cuisiner_geste_rejoue(session, key, person, kind, target)` | 0393. Le geste gardé sous `key` dans `cook_gesture` : nul si la clé est neuve, `geste_d_un_autre_compte` si elle est à une autre personne, `identifiant_pris` pour un autre `kind` ou une autre cible (`is distinct from` : la cible d'une pause est nulle), le résultat gardé sinon. |
| `private.cuisiner_passe(session, cook, step, at)` | 0393, sous les verrous de l'appelant. « Passer » l'étape `step` du cuisinier de rang `cook` : elle doit être `todo` et à lui, sinon `etape_deja_prise` (l'étape d'un autre cuisinier) ou `plan_perime` (inconnue, sans cuisinier, faite ou déjà passée). Si une étape `todo` la nomme dans `depends_on` : `{status: etape_non_passable, needed_by: [{step_id, label_code, text, recipe_ids}]}` par rang, sans rien écrire. Sinon elle passe `skipped` (`done_at` nul), `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at` ; rend `{status: ok, step_id}`. Ne finit jamais la cuisine : une étape passée bloque la fin normale. Depuis 1260, passer l'étape `skipped` revenue comme carte en cours du cuisinier rend `{status: ok, step_id}` sans rien écrire : elle reste sa carte. |
| `private.cuisiner_met_en_pause(session, at)` | 0393, sous les verrous de l'appelant. Une session `paused` rend `{status: ok, outcome: already_done, paused_at}` (le début de la pause ouverte), sans rien écrire ; hors de `cooking`, `session_etat_incompatible` (avec `state`). Sinon : `state = paused`, `last_gesture_at` et `last_activity_at` (`inputs_epoch` ne bouge pas), une pause ouverte à `at` dans `cook_pause` (une pause vide [at, at] laissée par une reprise au même instant se rouvre) ; rend `{status: ok, outcome: applied, paused_at: at}`. |
| `cuisiner_passe(session, key, cook, step)` | 0393, `security definer`, `authenticated`. « Passer » en ligne, à `maintenant()`, pour le cuisinier de la personne ou `cook` (`private.cuisiner_rang_du_cuisinier`). Une `key` déjà vue : `private.cuisiner_geste_rejoue`. Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, `geste_d_un_autre_compte` pour un cuisinier qu'elle ne fait pas agir, puis `private.cuisiner_passe` ; un succès écrit son geste (`kind = skip`, `target_id` = l'étape), un refus n'écrit rien. Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `cuisiner_met_en_pause(session, key)` | 0393, `security definer`, `authenticated`. « Pause » en ligne, à `maintenant()`, par tout membre du foyer. Une `key` déjà vue : `private.cuisiner_geste_rejoue`. Puis `private.cuisiner_met_en_pause` ; un succès (`already_done` compris) écrit son geste (`kind = pause`, `target_id` nul). Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session. |
| `cuisiner_reprend(session)` | 0393, `security definer`, `authenticated`. « Reprendre », à `maintenant()`, par tout membre du foyer, sans clé (la route est idempotente par `Idempotency-Key`). Une session `cooking` rend `{status: ok, state: cooking, finished: null}` sans rien écrire ; hors de `paused`, `session_etat_incompatible` (avec `state`). Sinon : la pause ouverte se ferme (`to_at = greatest(from_at, maintenant())`), `state = cooking`, `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at`, puis `cuisiner_finit_la_cuisson` ; rend `{status: ok, state, finished}`, `to_store` et le bilan si la dernière étape a fini pendant la pause. Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `cuisiner_geste_hors_ligne(person, session, key, kind, target, cook, at)` | 0394, `security definer`, `popote_api` seul (aucun rôle de personne ne donne une heure). Un geste de la file hors ligne (`done`, `skip`, `out`, `plus5`, `pause`) à l'heure `at` que l'API a recalculée du jeton de synchro ; `person` est celle de la session de l'API. `parametre_invalide` pour un geste mal formé (`target` nul seulement pour `pause`, un minuteur pour `out` et `plus5`, `cook` seulement pour `done` et `skip`) ; `aucun_foyer` ; `session_introuvable` hors du foyer de `person`. Une `key` déjà vue : `private.cuisiner_geste_rejoue`, avant toute borne. `session_etat_incompatible` pour `done` et `skip` hors de `cooking` ; `geste_d_un_autre_compte` pour un cuisinier qu'elle ne fait pas agir (`private.cuisiner_rang_du_cuisinier`). Puis les bornes, à `maintenant()` : `at` pas plus de 2 s dans le futur, pas plus vieille que 12 h, pas avant `started_at` ; `done` et `skip`, pas avant la dernière étape faite du cuisinier ; `done`, pas avant le `given_at` de la carte ; `out` et `plus5`, pas avant le départ du minuteur ; `pause`, pas avant la fin de la dernière pause : sinon `geste_hors_bornes`, sans rien écrire. Puis `private.cuisiner_fait`, `cuisiner_passe`, `cuisiner_met_en_pause` ou `cuisiner_geste_de_minuteur` à `at` ; un succès écrit son geste (`offline = true`, `at`) et `last_gesture_at` ne recule pas. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_mesure(session, step, given_at, at, offline)` | 0398, sous les verrous de l'appelant. La mesure d'une étape faite, si elle vient d'une seule étape de recette (ni fusionnée ni ajoutée par le plan) dont la règle, écrite ou par sa nature (`hands` : `linear`, `watch` : `sqrt`), n'est pas fixe, et si la recette a ses parts écrites : `at − given_at` moins le recouvrement des pauses, au facteur parts de la session sur parts écrites, dans `cook_duration_sample` ; puis `private.cuisiner_apprend`. |
| `private.cuisiner_duree_apprise(household, recipe_step)` | 0398, lecture. Les mesures du foyer pour l'étape, hors ligne écartées, chacune ramenée aux parts écrites par son propre facteur (`private.cuisiner_multiplicateur`, les bornes de `domain/recipes/durations`) ; celles sous le quart ou au-delà du quadruple de la durée écrite sont écartées. À partir de trois retenues : leur médiane en `numeric`, arrondie à la minute, demi vers le haut, au moins une (`minutes`), et leur nombre (`learned_from`) ; aucune ligne sinon. |
| `private.cuisiner_apprend(household, recipe_step)` | 0398, sous les verrous de l'appelant. Pose dans `household_step_duration` la durée de `private.cuisiner_duree_apprise` (`learned`), ou retire la durée apprise s'il n'y en a plus ; une durée `said` ne change jamais. |
| Trigger `cook_step_state_oublie_la_mesure` | 0398, `AFTER UPDATE OF state` sur `cook_step_state`. Une étape `done` qui ne l'est plus (« Annuler », « Raté » refaire) perd sa mesure, et `private.cuisiner_apprend` recalcule la durée apprise. |
| `cuisiner_change_de_presence(session, cook, present)` | 0396, `security definer`, `authenticated`. « Je m'en vais » (`present = false`) ou l'arrivée (`true`) d'un cuisinier de la session, à `maintenant()`, par tout membre du foyer, sans clé (la route est idempotente par `Idempotency-Key`). Un cuisinier d'une autre session : `cuisinier_introuvable` ; hors de `cooking` et `paused` : `session_etat_incompatible` (avec `state`) ; un cuisinier déjà dans l'état demandé (présent : `present and departed_at is null`) rend `{status: ok, outcome: already_done, cook_id, present, state}` sans rien écrire. L'arrivée d'un compte qui n'est plus du foyer, ou supprimé, rend `cuisinier_hors_du_foyer`. Sinon : `present`, `departed_at` (`maintenant()` au départ, nul à l'arrivée), `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at` ; le dernier départ d'une session `cooking` la met en pause (`private.cuisiner_met_en_pause`). Ni étape ni minuteur ne changent. Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou du foyer, puis de la session, puis du cuisinier. |
| `cuisiner_arrive(session)` | 0885, `security definer`, `authenticated`. « Je suis là ! » de l'appelant, pendant `cooking` ou `paused` : son cuisinier dans la session revient (`present`, `departed_at` nul) ; sans cuisinier, l'appelant, membre du foyer laissé hors de l'équipage, y entre (`person_id` et `added_by` à lui, rang suivant le dernier), `equipage_complet` si la session a déjà quatre cuisiniers. Puis `inputs_epoch + 1`, `last_gesture_at`, `last_activity_at` et un recalcul en file (`arrivee`). Déjà en cuisine : `outcome: already_done` sans rien écrire. Rend `{status: ok, outcome, cook_id, present, state}`, ou `session_introuvable`, `session_etat_incompatible` (avec `state`), `aucun_foyer`. L'arrivée ne reprend pas une pause. Sous le verrou du foyer, puis de la session, puis du cuisinier. |
| `cuisiner_signale_une_panne(session, appliance)` | 0396, `security definer`, `authenticated`. « Le four est pris » : `available = false` sur l'appareil de la session, `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at`, par tout membre du foyer. `appareil_introuvable` pour un appareil que la session n'a pas ; hors de `cooking` et `paused`, `session_etat_incompatible` (avec `state`) ; un appareil déjà indisponible rend `outcome: already_done` sans rien écrire. Rend `{status: ok, outcome, appliance}`, ou `session_introuvable`, `parametre_invalide`, `aucun_foyer`. Sous le verrou de la session, puis de l'appareil. |
| `cuisiner_rend_un_appareil(session, appliance)` | 0923, `security definer`, `authenticated`. « Le four est libre » : un appareil pris (`out_since` posé) redevient `available`, `inputs_epoch + 1` (recalcul `retour`) ; depuis 1121, les étapes `alone` qui n'attendaient plus que lui reçoivent leur minuteur (`private.cuisiner_demarre_les_minuteurs`, même en pause). `already_done` pour un appareil déjà là ; `appareil_introuvable` pour un appareil que la session n'a pas, ou éteint au plan ; hors de `cooking` et `paused`, `session_etat_incompatible` (avec `state`). |
| `private.cuisiner_rate(session, step, choice, by, at)` | 0397, sous les verrous de l'appelant. « Raté » sur une étape : `plan_perime` si elle est inconnue, `dropped` ou si aucune de ses recettes ne reste au menu ; `etape_pas_commencee` si elle n'est ni `done`, ni une carte en cours (`private.cuisiner_cartes_en_cours`), ni au minuteur `running` (une étape `skipped` n'est pas commencée). `redo` : l'étape et ses dépendantes, même de loin, `done`, en main ou au minuteur, repassent `todo` (`done_at`, `done_by` nuls), leurs minuteurs `running` passent `cancelled`. `drop` : `cook_session_recipe.dropped_at = at` pour les recettes de l'étape encore au menu ; les étapes `todo` ou `skipped` sans recette gardée passent `dropped`, leurs minuteurs `cancelled`, et sortent du `depends_on` des étapes gardées. Puis `private.cuisiner_demarre_les_minuteurs`, `inputs_epoch + 1`, `last_gesture_at`, `last_activity_at` ; après `drop`, `private.cuisiner_finit_la_cuisson`, ou `private.cuisiner_clot_la_cuisine` à `at` (`stopped`) si plus aucune recette ne reste. Rend `{status: ok, step_id, choice, redo, dropped_recipe_ids, state, finished}`. |
| `private.cuisiner_rallonge(session, step)` | 0404, sous les verrous de l'appelant. Ajoute 5 minutes, ramenées aux parts écrites (`private.cuisiner_multiplicateur`), à `cook_extension` pour l'étape de recette d'une étape de la session, si elle vient d'une seule (ni fusionnée ni ajoutée par le plan) et que la recette a ses parts écrites ; rien sinon. |
| `private.cuisiner_propositions_de_duree(session)` | 0404, lecture. Les étapes que la session a rallongées dont les trois dernières sessions finies du foyer qui les ont faites (`done`), jusqu'à la fin de celle-ci et après la dernière décision du foyer pour l'étape, ont toutes une rallonge : `{recipe_id, step_rank, new_minutes}`, la durée du foyer (`private.cuisiner_duree_du_foyer`) plus la plus petite des trois rallonges, arrondie, d'une minute au moins ; dans l'ordre du menu, puis des étapes. |
| `private.cuisiner_duree_du_foyer(household, recipe_step)` | 0404, lecture. La durée que le plan lit pour l'étape : celle de `household_step_duration`, sinon l'écrite. |
| `cuisiner_decide_d_une_duree(session, recipe, rank, accept)` | 0404, `security definer`, `authenticated`. « Oui » ou « Non » à une proposition du bilan, par tout membre du foyer, sur une session `to_store` ou `stored` (sinon `session_etat_incompatible` avec `state`). Une décision prise depuis la fin de la session rend `outcome: already_done` avec elle ; une étape que `private.cuisiner_propositions_de_duree` ne propose pas rend `proposition_introuvable`. Sinon la décision s'écrit (`decided_at` jamais avant la fin de la session) et « Oui » pose la durée proposée (`said`) dans `household_step_duration`. Rend `{status: ok, outcome, recipe_id, step_rank, accepted, minutes}`, ou `session_introuvable`, `aucun_foyer`. Sous le verrou du foyer, puis de la session. |
| `cuisiner_donne_un_pouce(session, recipe, kind, reason)` | 0404, `security definer`, `authenticated`. Le pouce de la fin, par tout membre du foyer, sur une recette du menu d'une session `to_store` ou `stored` : `up` pose `like`, `down` + `never` pose `never` (`recipe_preference`, `version + 1`, comme `cuisiner_prefere_une_recette`), `down` + `not_now` n'écrit rien. `parametre_invalide` pour un autre couple ; `session_etat_incompatible` (avec `state`), `recette_introuvable`, `session_introuvable`, `aucun_foyer`. Rend `{status: ok, recipe_id, preference}`. Sous le verrou du foyer. |
| `private.cuisiner_recettes_a_demander(session, at)` | 0405. Les recettes du menu (pas retirées) qu'une étape gardée pas finie touche, dans l'ordre du menu, avec `started` : une étape qui la touche est finie, ou sur la carte d'un cuisinier, ou a un minuteur en marche. |
| `cuisiner_avant_l_arret(session)` | 0405, `security definer`, `authenticated`, lecture. Rend `{status: ok, recipes: [{recipe_id, started}]}` (`private.cuisiner_recettes_a_demander` à `maintenant()`) pour une session `cooking` ou `paused` ; sinon `session_etat_incompatible` (avec `state`), `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. |
| `cuisiner_arrete_la_session(person, session, cooked, debited, debits)` | 0405, `security definer`, `popote_api` seul, au nom de `person`. Arrête la session : sous le verrou du foyer, de la personne, de la session puis de ses étapes. `session_etat_incompatible` (avec `state`) hors de `cooking` et `paused` ; `recettes_a_revoir` si les clés de `cooked` ne sont pas les recettes à demander, ou si `debited` n'est pas exactement les commencées que `cooked` dit pas cuites ; des paramètres mal formés lèvent. Sinon ferme la pause ouverte, retire le placard (`private.cuisiner_debite_le_placard`), clôt la cuisine (`private.cuisiner_clot_la_cuisine`, `to_store` ou `stopped`) et annule les minuteurs en marche ; rend `{status: ok, state, finished}`. Rend aussi `session_introuvable` ou `aucun_foyer`. Tout ou rien. |
| `private.cuisiner_laisse_tomber(session, recipes, at)` | 0400, sous les verrous de l'appelant. Sorti de `private.cuisiner_rate` (`drop`) : `dropped_at = at` pour `recipes` ; les étapes `todo` ou `skipped` sans recette gardée passent `dropped`, leurs minuteurs `cancelled`, et sortent du `depends_on` des étapes gardées. |
| `private.cuisiner_met_en_file_un_recalcul(session, reason)` | 0400. Met un travail `replan` en file (`cook_job.replan_reason = reason`, l'époque courante) pour une session `cooking` qui a un plan ; rien si un recalcul attend déjà (`cook_job_un_en_attente` : la première raison reste). |
| `cuisiner_entrees_du_menu(session)` | 0401, 0621, 0662, 0720, 0723 (`ready`, le temps en tout : `in_all_min`, à défaut le temps total écrit ; `minutes` lit d'abord `for_you_min`), 0894, 0982 (le placard d'une recette ne garde que ce qui reste une fois servies les sessions que la liste sert avant celle-ci : `private.cuisiner_reste_au_placard`), `security definer`, `authenticated`, lecture. Les entrées du classement d'un menu (`domain/menu_proposal.py`) : la cible, l'époque, les membres, les cuisiniers et les appareils disponibles de la dernière session passée par « prête » (`appliances` nul sans elle ou sans appareil : aucun filtre, A18), les objectifs moyens du foyer, ses allergies (nulles tant qu'elles ne sont pas connues), ses goûts (`tastes`, 0621 : `private.gouts_du_foyer`), les recettes visibles, avec des parts et sans « Plus jamais », planifiables ou retenues par la session (0720 : `plannable` dit lesquelles le classement peut proposer ; une recette retenue à la main reste au menu sans être proposée) (aliments, ingrédient principal, placard, dernière cuisine, `doubtful`, aligné sur les aliments, vrai pour une ligne dont l'aliment reconnu n'est pas sûr (`private.aliment_sur`, 0662) et qui ne garantit donc aucune allergie, et `flesh` : pour un foyer végétarien, de la viande ou du poisson dans le titre, un aliment ou le texte d'une ligne, `private.aliment_avec_chair` ; `false` sinon) et leurs aliments. Avant la cuisine seulement (`session_etat_incompatible`). |
| `private.cuisiner_cibles_du_menu(household)` | 0401, lecture. Les moyennes des derniers objectifs du jour des membres (`kcal`, `protein_g`), jamais par personne. |
| `cuisiner_propose_un_menu(session, epoch, menu)` | 0401, `security definer`, `authenticated`. Garde une heure le menu `[{recipe_id, servings}]` (1 à 8 recettes distinctes, 1 à 20 parts) sous l'empreinte qu'elle calcule et l'époque lue ; la session ne change pas. Depuis 0402, sous le verrou de la session, puis des travaux : met en file le calcul de son temps (`cook_job` `preview`, `menu_hash`, l'époque), ou reprend celui du même menu à la même époque en file, en cours ou fini ; remplace un autre `preview` en file de la session ; efface ceux finis depuis plus d'une heure. Rend `{status, hash, preview: {id, state, minutes, to_start}}`, `preview` nul pour une époque dépassée. |
| `cuisiner_menu_a_planifier(household, menu)` | 0402, `security invoker`, `authenticated`, lecture. Le menu `[{recipe_id, servings}]`, dans l'ordre donné, sous la forme que lit le calcul : chaque recette avec ses parts écrites, ses étapes (nature, minutes, règle, appareil, dépendances, `household_minutes` du foyer ; depuis 0784, leur texte ; depuis 1191, `hands_minutes`, les gestes d'avant l'attente d'une étape sans toi) et, depuis 0784, `foods` (l'identifiant et le nom de chaque aliment de ses lignes), pour que le calcul lise l'aliment et la coupe qu'une étape écrit. Une recette d'un autre foyer se lit nulle, même sous `security definer`. `cuisiner_entrees_de_la_session` s'en sert. |
| `private.cuisiner_entrees_d_un_apercu(session, menu_hash)` | 0402, lecture, pour `cuisiner_lit_les_entrees`. Les entrées d'un `preview` : le menu proposé, les cuisiniers présents et les appareils disponibles de la session si elle a son équipage ; sinon tous les cuisiniers et les appareils disponibles de la dernière session passée par « prête » ; sinon un cuisinier par membre et tout le catalogue à sa capacité. Nul quand la proposition est partie. |
| `cuisiner_valide_un_menu(op, session, menu_hash)` | 0401, 0720, `security definer`, `authenticated`. « Ça me va » : sous le verrou de la session, puis des recettes en `for key share`, relit la proposition (même époque, pas expirée) et revérifie chaque recette (planifiable, ou retenue par la session : 0720) ; retire les recettes hors du menu, retient les autres avec leurs parts et `op`, pose `menu_validated_at`, efface les propositions et suit `cuisiner_menu_change`. `menu_perime` sinon ; `replay` pour un `op` déjà retenu. |
| `cuisiner_valide_le_menu_retenu(session, version)` | 0720, `security definer`, `authenticated`. « On passe aux courses » d'un menu choisi à la main (« Je choisis », spec Cuisiner § 6.3), à la cible ou sous elle : sous le verrou de la session et sa version (`version_perimee` avec `version`), pose `menu_validated_at` sur les recettes retenues telles quelles et `last_activity_at`, puis `cuisiner_recalcule_l_etat` (`shopping`, ou `ready` si rien n'est à acheter) ; un menu déjà validé ne s'écrit pas une seconde fois. `menu_vide` sans recette retenue, `session_etat_incompatible` (avec `state`) hors de `menu`, `shopping` et `ready`, `session_introuvable`, `parametre_invalide`. |
| `cuisiner_estime_un_menu(session, menu_hash)` | 0408, `security definer`, `authenticated`, lecture. L'estimation du menu que `cuisiner_propose_un_menu` garde sous `menu_hash` (du foyer, de moins d'une heure ; `menu_perime` sinon) : `{status, estimate_cents}`, par `private.cuisiner_estimation_du_menu`. |
| `private.cuisiner_estimation_du_menu(household, session, menu)` | 0408, exécutable par aucun rôle de l'application. Ce que le menu ajoute à la liste du foyer : les besoins des sessions actives, ceux de la session remplacés par le menu (`cuisiner_besoins` avec l'hypothèse), répartis sur le placard (un article rangé sous une variante compte pour l'aliment qu'il couvre, `cuisiner_aliment_tenu`, depuis 1251) par `cuisiner_repartit`, moins les mêmes sans la session, aliment par aliment (une pièce de poids connu en grammes), estimés par `cuisiner_estimation`. Nulle dès qu'un aliment à acheter n'a pas de prix, ou que le menu ne fait rien acheter. |
| `private.cuisiner_ecart_au_plan(session, step, at)` | 0400. `at` moins la fin de l'étape dans le plan courant (son ancre `origin_at`, plus `start + duration` minutes, plus les pauses depuis l'ancre jusqu'à `at`) ; nul pour une étape que le plan n'a pas ou un plan sans ancre. |
| Triggers du recalcul (`private.tg_cuisiner_met_en_file_un_recalcul`) | 0400, `security definer` (ils partent au commit, sous le rôle de l'appelant), `deferrable initially deferred` : ils voient l'état de la session au commit ; leur condition se lit à l'écriture. Mettent un recalcul en file : une étape passée `done` à plus de 5 minutes de son plan (`ecart`) ; un geste `skip` (`passee`), `redo` ou `drop` (`ratee`) ; un cuisinier qui part (`depart`) ou revient (`arrivee`) ; un appareil indisponible (`panne`) ; une pause fermée (`reprise`) ; un minuteur d'étape repoussé à plus de 5 minutes de son plan (`rallonge`). Un recalcul posé pour une époque passée remet le sien en file (`perimee`). |
| `cuisiner_signale_un_rate(session, key, step, choice)` | 0397, `security definer`, `authenticated`. « Raté » en ligne, à `maintenant()`, par tout membre du foyer : `choice` vaut `redo` ou `drop`, sinon `parametre_invalide`. Une `key` déjà vue : `private.cuisiner_geste_rejoue` (`kind` = `choice`, cible = l'étape). Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, et `private.cuisiner_rate` ; un succès écrit son geste (`cook_gesture.kind` admet `redo` et `drop` depuis 0397), un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `cuisiner_signale_un_manque(session, key, step, food, choice, replacement)` | 0407, `security definer`, `authenticated`. « Il me manque un ingrédient » en ligne, à `maintenant()`, par tout membre du foyer : `choice` nul, `replace` (avec `replacement`, et seulement lui), `without` ou `drop_recipe`, sinon `parametre_invalide`. Une `key` déjà vue : `private.cuisiner_geste_rejoue` (`kind` = `choice` ou `missing`, cible = étape, aliment et remplaçant). Puis `session_etat_incompatible` (avec `state`) hors de `cooking` ; `plan_perime` comme `private.cuisiner_rate` ; `ingredient_hors_etape` si aucune recette de l'étape encore au menu ne demande `food` (dans `recipe_ingredient` sans `cook_substitution` qui le remplace, ou en `to_food_id` d'une `cook_substitution`). Les options : `replacement`, le premier de `private.cuisiner_remplacants` sur la session, sous son nom courant (`private.cuisiner_nom_d_un_aliment`, depuis 1252), avec ses quantités (`private.cuisiner_remplacement`, 0622 ; une pièce ou un contenant entamé compté entier depuis 1252) ; `can_continue_without` si `private.cuisiner_ingredient_mineur` vaut pour chaque besoin de l'aliment ; `can_drop_recipe` si aucune étape de ces recettes n'est `done`, au minuteur `running` ou une carte en cours (l'étape dite exceptée). Sans `choice` : `outcome: options` sans rien écrire, ou `noted` si aucune option. `replace` (`remplacant_refuse` hors des remplaçants) écrit `cook_substitution` comme `cuisiner_remplace` ; `without` (`ingredient_majeur` sinon) écrit `cook_need_override` ; `drop_recipe` (`recette_commencee` sinon) fait comme `cuisiner_retire_une_recette` en cuisine (`retiree`). Tout geste écrit `cook_gesture` (`kind` admet `missing`, `replace`, `without`, `drop_recipe` depuis 0407), `last_gesture_at` et `last_activity_at` ; `replace` et `without` n'avancent pas `inputs_epoch`. Rend `{status: ok, outcome, step_id, food_id, replacement, allergies_known, can_continue_without, can_drop_recipe, recipe_ids, state, finished}`, aussi `session_introuvable` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_rappelle(session, kind, key, send_at, ttl_s, except)` | 0395. Met le push `kind` en file (`private.met_en_file_push`, clé `key`) pour chaque cuisinier présent, avec compte, sans `departed_at` et toujours membre du foyer de la session, sauf `except`. Une ligne déjà échue (`send_at + ttl_s` passé : un geste rejoué tard) n'est pas écrite. |
| `private.cuisiner_retire_de_la_file(kinds, keys)` | 0395. Passe à `dropped` les lignes `queued` de ces types et clés (index `push_outbox_en_file_par_cle`) ; une ligne déjà prise ou partie n'est pas rattrapée. |
| Triggers `cook_timer_rappels` et `cook_session_rappels` | 0395 (S9c), 0831. Un minuteur qui passe `running` (création, ou génération suivante par « + 5 min ») met en file `cook_timer_rang` à `ends_at` et `cook_timer_forgotten` 10 min après (clés `timer:<id>:<génération>` et `…:forgot`, 1 h de vie) ; un minuteur qui quitte `running` ou change de génération retire ceux de l'ancienne, sauf `cook_timer_rang` quand il finit `done` à son terme ou après (`done_at >= ends_at` : il a sonné, même quand sa fin ferme la cuisine). `ready → cooking` : `cook_started` aux autres cuisiniers (clé `start:<session>`, 15 min, pas à `auth.uid()`). `→ to_store` : `cook_to_store` une heure après `ended_at` (ou l'instant du changement), clé `store:<session>`, retiré quand la session quitte `to_store`. |
| `private.cuisiner_prepare_le_dressage(session)` | 0410 (le corps que 0390 attendait), sous le verrou de la session que prend la fin de la cuisine. Une ligne de `cook_dressing_recipe` par recette retenue : `cooked` copié (faux s'il est nul), autant de barquettes que de parts, et l'instantané des entrées du calcul (titre, parts, parts écrites, lignes avec nutriments et rendement de cuisson, gelé pour une recette qui chauffe, 0874 ; sans les lignes d'un aliment dont la session fait sans, 0985). Une ligne déjà posée ne change pas. |
| `cuisiner_cibles_du_dressage(session, person)` | 0410, `security definer`, `popote_api` seul (A22). Les objectifs du jour (`kcal`, `protein_g`, de `nutrition_target_courante`) des membres du foyer de la session, si `person` en est ; rien sinon. Le calcul du dressage les lit ; aucune réponse ne les porte. |
| `cuisiner_dresse(session, version, recipes)` | 0411, `security definer`, `authenticated`. Pose, pour chaque `{recipe_id, containers, split}`, le nombre de barquettes (1 à 40) et leur partage (des membres du foyer, dont la somme fait `containers` ; nul : parts égales). Sous le verrou du foyer puis de la session ; `version_perimee` (avec `version`) si `version` n'est pas `dressing_version`, puis `session_etat_incompatible` (avec `state`) hors de `to_store`, `parametre_invalide`, `partage_hors_du_foyer`, `recette_non_dressee` pour une recette pas cuite : tout se valide avant d'écrire. Avance `dressing_version` si quelque chose change ; rend `{status: ok, version}`. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. |
| `cuisiner_pese(session, recipe, grams)` | 0411, `security definer`, `authenticated`. Pose le poids pesé (1 g à 50 kg) d'une recette cuite, sous le verrou de la session ; mêmes refus que `cuisiner_dresse`, sans la version ni le partage. Avance `dressing_version` si le poids change ; rend `{status: ok, version}`. La confirmation hors de la moitié au double de l'estimation est faite par l'API, qui seule calcule l'estimation. |
| `cuisiner_place_les_barquettes(session, version, places)` | 0881, `security definer`, `authenticated`. Pose où ranger : pour chaque `{recipe_id, person_id, freezer}`, le nombre de barquettes (0 à 40) de ce membre au congélateur, le reste au frigo ; une recette cuite absente rend la main à la proposition (`freezer` nul). `parametre_invalide` (tableau de 1 à 200 places, clés exactes, sans doublon) avant tout verrou ; puis, sous le verrou de la session, `version_perimee` (avec `version`), `session_etat_incompatible` (avec `state`) hors de `to_store`, `recette_non_dressee` pour une recette pas cuite. La cohérence avec le nombre et le partage est vérifiée par l'API, qui seule les lit avec la proposition. Avance `dressing_version` si quelque chose change ; rend `{status: ok, version}`. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. |
| `cuisiner_range_la_session(person, session, key, version, cooked_on, lots, debits)` | 0412, `security definer`, `popote_api` seul, au nom de `person` (`portion_event` dit qui a rangé). « Tout ranger » : sous le verrou du foyer, de la personne puis de la session. Une session déjà rangée rend `replay` avec ses barquettes, quelle que soit la clé ; puis `dressage_change` (avec `version`) si `version` n'est pas `dressing_version` ou qu'une barquette nomme une recette pas cuite ou un non-membre, `session_etat_incompatible` (avec `state`) hors de `to_store`, `cuit_le_invalide` hors des quatre derniers jours à Paris, `barquette_invraisemblable` hors des bornes de 0120 (5 kg, 6 000 kcal, 1 kg par nutriment), une barquette mal formée lève. Sinon crée les barquettes (`source = 'session'`, titre de l'instantané, `values_unknown` de chaque barquette (0891 ; absent : faux), `prepared_at` le jour de cuisson à minuit à Paris, `frozen_at` de même au congélateur), retire le placard (`private.cuisiner_debite_le_placard`), passe la session `stored` et écrit `cook_storage` ; rend `{status: ok, portion_ids}`. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. |
| `private.cuisiner_debite_le_placard(household, session, debits)` | 0412, sous les verrous de l'appelant (les lignes de l'aliment, par identifiant). Par aliment, `consume` retire au plus ce que le placard tient, `set_to` laisse ce que la personne dit qu'il reste (T5) ; ne comptent que les lignes à quantité de la mesure (`mass` : g et ml ; `count` : sans unité ou `u`) ; une ligne de recette à confirmer tient ce que sa ligne de la liste a fait entrer et, depuis 1320, les articles sans aliment de son nom (`cuisiner_nom_a_confirmer`). Les plus anciennes d'abord, une ligne vidée est supprimée ; journal dans `cook_pantry_debit`. Le rangement l'appelle, l'arrêt d'une session aussi (T2). |
| `cuisiner_prend_une_etape(session, step, cook_id, helped_cook_id)` | 0349, `security definer`, `authenticated`. « Aider » : donne `step` au cuisinier de l'appelant ou `cook_id` (`private.cuisiner_rang_du_cuisinier`), à `maintenant()`. `session_etat_incompatible` (avec `state`) hors de `cooking`, `geste_d_un_autre_compte` pour un cuisinier qu'il ne fait pas agir, `plan_perime` pour un `helped_cook_id` hors de la session. Puis, sur l'étape : `plan_perime` si elle est inconnue, `dropped` ou sans cuisinier ; `{status: ok, step_id}` sans rien écrire si elle est déjà à ce cuisinier ; `etape_deja_prise` si elle n'est plus à `helped_cook_id`, n'est plus `todo` ou est sa carte en cours ; `plan_perime` si ses dépendances ne sont pas finies. Sinon `cook_index` passe au cuisinier, la session avance `inputs_epoch` et `last_activity_at` ; rend `{status: ok, step_id}`. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id` : de deux prises simultanées, une seule passe (critère 17). |
| `cuisiner_etat()` | 0344, `security definer` (`authenticated` ne voit pas `private`), `authenticated`. `private.cuisiner_etat` pour le foyer de l'appelant (`current_household()`) à l'heure de la base (`maintenant()`) : le client ne choisit ni l'un ni l'autre. |
| `private.cuisiner_etat(household, now)` | 0344, 0892, `stable`. L'état du monde Cuisiner en une lecture, d'un foyer seulement : les sessions ouvertes (ni `stored`, ni `stopped`, ni `cancelled`) rangées par situation (`cooking`, `to_store`, `paused`, `ready`, `shopping`, `menu`), jour prévu (sinon jour de naissance), création, chacune avec l'instant où elle est née et ses vignettes titrées (0892) ; la bulle (un minuteur qui sonne d'abord, sinon la première session, sinon `nothing`) ; les minuteurs qui tournent et dont `ends_at <= now`. N'écrit rien. |
| `private.cuisiner_articles_a_prendre(household)` | 0344, 0661. Les lignes de la liste du foyer qui restent à prendre (`to_buy`, `to_resume`, `partly`), celles que montre l'écran des courses. |
| `private.cuisiner_barquettes_a_ranger(session)` | 0344, 0661. Les barquettes à ranger d'une session : celles du dressage de ses recettes cuisinées. |
| `private.cuisiner_pause_les_oubliees(now)` | 0345. Met en pause (`paused`, une pause ouverte à `now`) chaque session `cooking` sans activité ni geste depuis 12 heures (`greatest(last_activity_at, last_gesture_at) <= now - 12 h`) et sans minuteur `running`, même échu ; ne touche pas `last_activity_at` ; rend le nombre de sessions mises en pause. Idempotente ; `order by id for update skip locked`, le minuteur relu après le verrou. `pg_cron` `cuisiner-pause-des-oubliees` toutes les 10 minutes à `maintenant()`, gardé comme 0191. Exécutable par aucun rôle de l'application. |
| `private.cuisiner_garde_la_session` | 0330, `BEFORE INSERT OR UPDATE` sur `cook_session`. Une session naît au menu, en version 1 ; chaque modification avance `version` de un, quoi qu'elle écrive, sauf, depuis 0520, celle qui ne change que l'écoute en mains libres (`hands_free_device`, `hands_free_until`) ; `household_id` et `created_on` ne changent pas ; un changement d'état absent de `cook_session_transition` est refusé (`check_violation`). Exécutable par aucun rôle de l'application. |
| `private.cuisiner_garde_une_recette_retenue` | 0330, `BEFORE INSERT OR UPDATE OF session_id` sur `cook_session_recipe`. Une recette n'entre que dans une session `menu`, `shopping` ou `ready`, et n'en change pas ; une session qu'elle ne lit pas refuse (`check_violation`) ; la ligne de session prise en partage fait attendre un départ en cuisine en cours. Exécutable par aucun rôle de l'application. |
| `private.cuisiner_garde_un_cuisinier` | 0330, `BEFORE INSERT OR UPDATE OF person_id, session_id` sur `cook_session_cook`. Un cuisinier ne change pas de session, et une session qu'elle ne lit pas refuse. Sous le verrou du foyer (celui d'un départ) : quatre cuisiniers au plus par session, partis compris, et un cuisinier avec compte est membre du foyer de la session (`check_violation`). Quand la clé étrangère efface la personne, il pose `present = false` et `departed_at`, sans verrou : l'effacement d'un compte n'est jamais refusé. Exécutable par aucun rôle de l'application. |
| `private.cuisiner_garde_une_ligne` | 0370, `BEFORE INSERT OR UPDATE` sur `shopping_line`. Le foyer et la clé ne changent pas ; une clé `food:` porte son aliment, qui ne change pas sauf vers nul quand l'aliment est supprimé ; une ligne naît en version 1, chaque modification avance `version` de un ; `taken` est un tableau de zéro à trois quantités `{amount > 0, unit}` d'unités distinctes, en `g`, `cl` ou `piece` (`check_violation` ; vide et trois unités depuis 0381). Exécutable par aucun rôle de l'application. |
| `private.cuisiner_garde_la_session_d_une_barquette` | 0370, `BEFORE INSERT OR UPDATE OF cook_session_id, household_id` sur `portion`. Une barquette ne suit qu'une session de son foyer (`check_violation`) ; sans session, elle passe. Exécutable par aucun rôle de l'application. |
| `private.cuisiner_besoins(household, hypothesis)` | 0371, `security invoker`, exécutable par aucun rôle de l'application. Ce que chaque session active du foyer demande, avant le placard : une ligne par (session, aliment, unité `g` · `cl` · `piece`) avec `rank` (0 pour la session en cuisine, en pause ou à ranger, puis 1, 2, … par création) et `recipe_ids`. Quantité × parts retenues ÷ parts de la recette ; un assaisonnement (une pincée, sûre ou non) ou un ingrédient sans quantité ne demandent rien ; un ingrédient sans aliment ou pas sûr demande sous la clé de sa ligne de recette (une ligne à confirmer, 0700, 0981), son compte écrit avant les grammes de l'aliment deviné, sauf pour une mesure de cuisine ; « Remplacer » met la quantité proposée à la place de l'aliment dans sa recette, « On fait sans » retire l'aliment de la session. `hypothesis` (`{session_id, recipes: [{recipe_id, servings}]}`) remplace les recettes d'une session active du foyer, sans rien écrire. |
| `private.cuisiner_en_unite_de_liste(amount, unit)` | 0371, exécutable par aucun rôle de l'application. Une quantité dans l'unité de la liste : `mg` · `g` · `kg` en `g`, `ml` · `cl` · `dl` · `l` en `cl`, `u` ou sans unité en `piece` ; aucune ligne pour une autre unité. Les besoins et le placard de la liste la lisent tous deux. |
| `private.cuisiner_liste(household)` | 0372, `security invoker`, exécutable par aucun rôle de l'application. La liste de courses du foyer, dérivée à chaque lecture des besoins (`cuisiner_besoins`), du placard (un article rangé sous une variante compte pour l'aliment qu'il couvre, `cuisiner_aliment_tenu`, depuis 1251) et de `shopping_line` : une ligne par article avec `label`, `aisle`, `state` (`to_buy` · `to_resume` · `partly` · `checked` · `at_home`), `to_buy` et `at_home` en `{unité: quantité}`, `at_home_unknown` (un article du placard sans quantité comparable), `piece_grams` (le poids d'une pièce retenu : appris du foyer, sinon la table), `needs` par session, `recipe_ids`, `sessions` et `covered`, `version` (0 pour une ligne jamais écrite). Une coche vit 24 h, ou tant qu'une session créée avant elle demande l'aliment, puis 24 h après la fin de cette session ; depuis 1220, des courses au menu ou en cours qui ne l'ont pas vue naître et redemandent l'aliment ne la reprennent pas, même si une session aux courses finies née avant elle le demande encore ; morte, une ligne d'aliment redevient à acheter, une ligne détachée disparaît. Depuis 1221, quand le poids retenu pour la pièce porte le nom d'un contenant (« pot de yaourt »), ce contenant se compte en pièces dans les besoins et au placard. Depuis 0751, `label` est le nom courant d'un aliment (`cuisiner_nom_d_un_aliment`, son nom entier si un autre aliment de la liste a le même nom courant), et pour une ligne à confirmer le nom que la recette écrit (`cuisiner_nom_d_une_ligne`, avec son unité quand la ligne se compte dans une unité que la liste ne mesure pas, 0981) ; `manual` dit une clé `label:` qui n'est pas celle d'une ligne à confirmer. Une ligne à confirmer est couverte par ce que sa ligne a fait entrer au placard et, depuis 1320, par un article sans aliment de même nom (`nom_comparable` de son nom sans unité, `cuisiner_nom_a_confirmer`) ; un tel article ne compte que pour une ligne de ce nom, la première par clé, et un article rangé sous un aliment n'en couvre jamais. |
| `private.cuisiner_repartit(needs, pantry, piece_grams, overrides, extras, taken)` | 0372, exécutable par aucun rôle de l'application. Le calcul pur de la liste, en `jsonb`, que l'oracle `tests/unit/_shopping_oracle.py` rejoue : le placard sert les sessions dans l'ordre du rang ; leur manque s'arrondit une fois (50 g, 10 cl, une pièce), puis la quantité des lignes détachées s'y ajoute telle qu'elle est dite (0984) ; une pièce de poids connu se compte en grammes. |
| `private.cuisiner_rayon(name, group, subgroup)` | 0372, exécutable par aucun rôle de l'application. Le rayon d'un aliment deviné de sa famille CIQUAL (`produce`, `butcher_fish`, `chilled`, `frozen`, `dry_savory`, `dry_sweet`, `drinks`, `other`) ; un surgelé va au rayon `frozen`, une herbe séchée en épicerie salée, le lait et la crème de coco aussi, que CIQUAL range parmi les boissons (1211), des pâtes cuites au frais (1280). |
| `cuisiner_lit_la_liste()` | 0373, `security definer`, `authenticated` ; lue par `GET /shopping-list`. La liste du foyer de l'appelant (`cuisiner_liste`) pour l'écran : `aisles` dans l'ordre appris du magasin par défaut (`aisle_order`, 0383 ; un rayon jamais appris à son rang dans l'ordre de la spec, qui départage aussi une égalité), une ligne cochée en bas de son rayon ; `at_home` ; quantités en `[{amount, unit}]` (g, cl, pièces) ; `for` (`recipes` avec le titre copié par la session, `manual`) ; `counts` (`total` compte les lignes cochées visibles, A19 ; depuis 1160, 1193, 1271 et 1281, une coche ne compte, ni ne dit où est l'autre dans `last_aisle_of_other`, que si les courses en cours, celles des sessions au menu ou aux courses, sinon celles qui viennent de finir, l'ont vue naître ; sans courses en cours, si aucune session n'a commencé ni fini depuis ; une ligne à la main ou gardée par « Je repasserai » compte tant qu'elle reste à prendre) ; `estimate_cents` ; `checked_by` (`{personne: {name}}`) ; `added_by` sur chaque ligne et en `{personne: {name}}` (0382) ; `last_price_age_days` sur chaque ligne, l'âge en jours de Paris du dernier prix du foyer de moins de 12 mois pour l'aliment, nul sans prix (0383) ; `last_aisle_of_other` (le rayon où était la dernière coche vivante d'une autre personne, `checked_aisle`, sinon le rayon de la ligne pour une coche d'avant 0751, si elle a moins d'un quart d'heure à l'heure de la base, 0751) ; `needed` sur chaque ligne, ce qu'en demandent les menus, sessions qui font sans exceptées, arrondi au-dessus (0982) ; un besoin pesé s'y dit en pièces quand le placard n'en a qu'en pièces et que la pièce a un poids (1272). Nulle sans foyer. |
| `private.cuisiner_estimation(household, articles)` | 0373, exécutable par aucun rôle de l'application. Ce que coûtent des articles `[{food_id, to_buy, piece_grams}]` d'après le dernier prix du foyer pour chaque aliment (`household_price`, vu il y a moins de 12 mois), parmi ceux qui se ramènent à la quantité (g ← kg, ou ← u par le poids d'une pièce ; cl ← l ; pièce ← u, ou ← kg par le poids d'une pièce) ; la somme arrondie une fois, en centimes. Nulle dès qu'une quantité n'a pas de prix, qu'un article n'a pas de quantité, sans article, ou au-delà de l'entier. |
| `cuisiner_coche(line, taken, version)` | 0374, `security definer`, `authenticated` ; appelée par `PUT /shopping-lines/{line_key}/taken`. Cocher pose un état : même quantité déjà prise → `already_done` (quelle que soit la version) ; autre quantité, version périmée (`version` de la liste, 0 : jamais écrite) ou ligne absente de la liste → `ligne_changee`. Sinon la ligne retient `taken`, `checked_by`, `checked_at` (créée en version 1), l'entrée d'une coche qui ne compte plus est déliée, et l'article entre au placard : une `stock_item` par quantité (`source = 'courses'`, `shopping_line_id`, pièce → `u`), au congélateur pour `frozen` (90 jours), au frigo pour `produce`, `butcher_fish`, `chilled`, au placard sinon ; rien pour `cleaning` et `hygiene`. Puis l'état des sessions de la ligne est recalculé ; rend `{status: ok, version, ready}` (les sessions devenues prêtes). Depuis 0381 : une ligne `partly` se complète de son reste, à sa version (la prise devient la somme par unité, seul le reste entre au placard ; sinon `ligne_changee`) ; une ligne sans quantité à acheter se coche d'une prise vide `[]`, rien n'entre au placard (`[]` sur une ligne qui en demande une → `ligne_changee`). Verrous : sessions actives du foyer par `id`, la ligne, ses `stock_item` par `id`. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_coche_rejouee(line, taken, version)` | 0771, `security definer`, `stable`, `authenticated` ; la route l'appelle avant `cuisiner_coche`, dans la même requête (`coalesce`). Elle dit, sans verrou ni écriture, qu'une coche est rejouée : même quantité déjà prise → `{status: already_done, version}`, la décision de `cuisiner_coche` ; sinon `null` (une ligne `partly` à sa version se complète, une version périmée d'une autre prise change), et `cuisiner_coche` décide sous ses verrous. 25 « Pris » de la même ligne ne font plus la queue derrière les verrous du foyer (C10, #1295). |
| `cuisiner_decoche(line, version)` | 0375, `security definer`, `authenticated` ; appelée par `DELETE /shopping-lines/{line_key}/taken`. Décocher pose un état : ligne non cochée → `already_done` (quelle que soit la version) ; version périmée ou ligne absente de la liste → `ligne_changee`. Sinon `taken` et `checked_at` repassent à nul, `checked_by` retient qui a décoché ; chaque quantité prise sort du placard, jamais plus qu'il n'en reste : l'entrée de la ligne, puis les autres du même aliment des plus récentes aux plus anciennes, ramenées à l'unité de la ligne par `cuisiner_en_unite_de_liste` (ni poids d'une pièce, ni entrée sans quantité) ; une entrée vidée est supprimée, ce qui reste de celle de la ligne est délié. Rien pour `cleaning` et `hygiene`. Puis l'état des sessions de la ligne est recalculé ; rend `{status: ok, version, removed, kept}` (`kept` : ce que le placard n'avait plus). Verrous : sessions actives du foyer par `id`, la ligne, les `stock_item` qu'elle peut vider par `id`. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `private.cuisiner_quantite_prise(taken)` | 0374, exécutable par aucun rôle de l'application. La quantité prise rangée (g, cl, pièce) : une ou deux quantités `{amount, unit}` d'unités distinctes, 0 < `amount` ≤ 100 000 g, 10 000 cl, 1 000 pièces ; nulle sinon. |
| `cuisiner_ajoute_un_article(op, label, quantity)` | 0376, `security definer`, `authenticated` ; appelée par `POST /shopping-lines` et par le bloc `item` de Popote. L'article devient une ligne détachée `label:<clé>` (`cuisiner_cle_d_un_libelle` de son nom de liste), dans le rayon que devine `cuisiner_devine_l_article` ; le nom est gardé tel quel, espaces resserrés (1 à 80 caractères) ; `quantity` facultative, bornée comme une quantité prise. `op` rangé sur la ligne (`operation_id`) : rejoué → `replay`. Article déjà à acheter → `already_done` ; pris ou retiré → à acheter de nouveau avec cette quantité, son rayon gardé, ses `stock_item` déliées. L'ajout et le retour à acheter retiennent l'appelant dans `added_by` (0382). Un nom qui est celui d'une ligne encore à acheter ou à reprendre, que le menu la demande (0751) ou qu'elle ait été ajoutée à la main (0834) (`cuisiner_forme_d_un_nom` : sans accent ni casse, sans s ou x final), rend cette ligne, `already_done` ; cochée ou retirée, elle ne retient rien. Rend `{status, line_key, version}`. Verrous : le verrou consultatif de `op` (0830), puis celui du foyer et de la forme du nom (0834 : deux noms d'une même forme ajoutés à la fois passent l'un après l'autre), puis la ligne, ses `stock_item` par `id`. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_change_le_rayon(line, aisle, version)` | 0376, `security definer`, `authenticated` ; appelée par `PUT /shopping-lines/{line_key}/aisle`. Même rayon → `already_done` (quelle que soit la version) ; version périmée ou ligne absente de la liste → `ligne_changee` ; une ligne jamais écrite naît (version 1) avec ce rayon. Rend `{status, version}`. Verrou : la ligne. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_retire_une_ligne(line, version)` | 0377, `security definer`, `authenticated` ; appelée par `DELETE /shopping-lines/{line_key}`. Ligne absente de la liste → `already_done` (quelle que soit la version) ; version périmée → `ligne_changee` ; un article que des sessions demandent ne se retire pas : `{status: remove_recipe, recipes: [{session_id, recipe_id, title}]}` (dans l'ordre du menu), rien d'écrit. Sinon une ligne `label:` reçoit `removed_at` et n'est plus « Toujours » ; une ligne `food:` est supprimée, ses `stock_item` déliées, pour renaître en version 0. Rend `{status: ok}`. Verrous : la ligne, ses `stock_item` par `id`. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_remet_a_chaque_fois(line, recurring, version)` | 0377, `security definer`, `authenticated` ; appelée par `PUT /shopping-lines/{line_key}/recurring`. Ligne absente de la liste → `ligne_changee` ; même valeur → `already_done` (quelle que soit la version) ; ligne qui n'est pas à la main → `pas_a_la_main` ; version périmée → `ligne_changee`. Sinon pose `recurring` et `recurring_since`. Rend `{status, version}`. Verrou : la ligne. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `private.cuisiner_remet_les_habituelles(now)` | 0377, `security definer`, exécutable par aucun rôle de l'application. Remet à acheter chaque ligne « Toujours » cochée depuis plus de 7 jours (`taken`, `checked_by`, `checked_at` à nul, « Je repasserai » levé, `stock_item` déliées), sans attendre celles qu'un geste tient (`skip locked`) ; rend leur nombre. `pg_cron` `cuisiner-habituelles` à 04 h 13 UTC, gardé comme 0339. |
| `cuisiner_sort_du_placard(line, version)` | 0378, `security definer`, `authenticated` ; appelée par `POST /shopping-lines/{line_key}/at-home-outs` (« Je n'en ai plus »). Rien de l'aliment au placard (ni d'une variante qu'il couvre, `cuisiner_aliment_tenu`, depuis 1251 ; pour une ligne à confirmer, rien de ce que la ligne a fait entrer ni d'article sans aliment de son nom, depuis 1320) ni d'override `have` ou `kept` dans les sessions de la ligne → `already_done` (quelle que soit la version) ; ligne absente de la liste, hors de « Déjà chez toi » ou version périmée → `ligne_changee`. Sinon supprime toutes les `stock_item` du foyer qui couvrent l'aliment (ou la ligne à confirmer), quel que soit leur lieu, et ses overrides `have` et `kept` dans les sessions de la ligne (`without` reste), puis recalcule l'état de ces sessions ; la ligne n'est pas écrite. Rend `{status, version}`. Verrous : sessions actives du foyer par `id`, la ligne, les `stock_item` qui couvrent l'aliment par `id`. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_pas_trouve(line, choice, version)` | 0379, 0622, 0623, `security definer`, `authenticated` ; appelée par `POST /shopping-lines/{line_key}/not-found` (« Pas trouvé »). Pour une ligne à acheter (`to_buy`, `to_resume`, `partly`) et les sessions qu'elle ne couvre pas encore. `replace` n'écrit rien : `{status: ok, proposal, allergies_known}`, `proposal` = `{food_id, name, aisle, quantities}` du premier voisin sûr (`cuisiner_remplacants`) avec ses quantités pour ces sessions (`cuisiner_remplacement`), ou nul. `later` pose `resume_later` (la ligne naît en version 1 si elle n'était pas écrite) et rend `{status: ok, version}` ; déjà « à reprendre » → `already_done` (quelle que soit la version). `without` : ligne absente de la liste → `already_done` ; sans session ouverte, c'est `cuisiner_retire_une_ligne` ; un ingrédient qui compte dans une recette (`cuisiner_ingredient_mineur` faux) → `{status: remove_recipe, recipes}`, rien d'écrit ; sinon un `cook_need_override 'without'` par session et `cuisiner_menu_change`, rend `{status: ok, ready}`. `without_anyway` (0982, « Non, je le fais sans ») fait de même quel que soit le poids de l'ingrédient, pour les sessions ouvertes et celles qui ont gardé la ligne pour plus tard (`kept`, dont le reste gardé quitte la liste sauf ligne habituelle) ; sans aucune → `pas_une_recette`. Ligne absente (hors `without` et `without_anyway`), hors des trois états ou version périmée → `ligne_changee`. Verrous : sessions actives du foyer par `id`, puis la ligne. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_remplace(line, food, version)` | 0379, 0622, 0623, `security definer`, `authenticated` ; appelée par `POST /shopping-lines/{line_key}/substitutions` (« D'accord »). L'aliment doit être un voisin sûr de la ligne, revérifié sous verrou (`remplacant_refuse` sinon). Chaque recette des sessions que la ligne ne couvre pas reçoit son `cook_substitution`, à la quantité de `cuisiner_remplacement` ; remplacer un remplaçant garde `from_food_id`, revenir à l'aliment d'origine supprime le remplacement. Puis `cuisiner_menu_change` par session ; rend `{status: ok, line_key, ready}`. Ligne absente, hors de `to_buy`/`to_resume`/`partly` ou version périmée → `ligne_changee`. Verrous : sessions actives du foyer par `id`, puis la ligne. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_question_de_remplacement(line, version)` | 0623, `security definer`, `authenticated` ; lue par `POST /shopping-lines/{line_key}/replacement-proposals` avant le modèle. Ce que le modèle peut lire, jamais une allergie ni un prénom : `{status: ok, question}`, `question` = `{food, weighed, recipes, vegetarian, more_protein}` (le nom de l'aliment, s'il n'est demandé qu'en grammes, les titres des recettes des sessions que la ligne ne couvre pas, les goûts du foyer de `private.gouts_du_foyer`), nulle pour un aliment de la table (`cuisiner_dans_la_table`), quand rien n'est à remplacer ou quand une recette le demande en plusieurs unités. Ligne absente, hors de `to_buy`/`to_resume`/`partly` ou version périmée → `ligne_changee`. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_retient_un_remplacant(line, version, foods, ratios)` | 0623, `security definer`, `authenticated` ; appelée par `POST /shopping-lines/{line_key}/replacement-proposals` après le modèle. De un à trois aliments reconnus par le serveur, chacun avec son rapport de poids (0,25 à 4, arrondi au centième ; `parametre_invalide` sinon). Oublie les propositions de plus d'une heure du foyer, puis, pour un aliment hors de la table, garde dans `private.remplacant_propose` le premier que `cuisiner_remplacants` accepte (allergies, régime végétarien, une autre quantité seulement en grammes, rien que la session fait sans) et aucun autre. Rend la réponse de `cuisiner_pas_trouve(line, 'replace', version)`. Ligne absente, hors des trois états ou version périmée → `ligne_changee`. Verrous : ceux de `cuisiner_pas_trouve`, sessions actives du foyer par `id`, puis la ligne. Statut : `aucun_foyer`. |
| `cuisiner_finit_les_courses(session, mode)` | 0380, `security definer`, `authenticated` ; appelée par `POST /cooking-sessions/{id}/shopping-completions` (« J'ai fini »). Permis tant que la session est `menu`, `shopping` ou `ready`, même sans reste (`session_etat_incompatible` avec `state` sinon ; une session d'un autre foyer → `session_introuvable`). Les lignes `food:` qui restent à la session (`to_buy`, `to_resume`, `partly`, la session hors de `covered`) : `have_them` les passe dans « Déjà chez toi » (`cook_need_override 'have'`, rien au placard) ; `keep_them` en fait des lignes détachées et « à reprendre », leur quantité restante gardée si elle tient dans une seule unité (nulle sinon), et pose `'kept'` ; `remove` pose `'without'`. Un ingrédient qui compte (`cuisiner_ingredient_mineur` faux) n'est ni gardé ni retiré : il reçoit `resume_later` et reste dans `blocking` ; une ligne `partly` sous `keep_them` aussi. Les lignes ajoutées à la main ne bougent pas. Puis `cuisiner_menu_change` si `remove` a écrit, `cuisiner_recalcule_l_etat` sinon ; rend `{status: ok, state, blocking}`. Verrous : sessions actives du foyer par `id`, les lignes, leurs `stock_item`. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `cuisiner_en_ai(line, version)` | 0380, `security definer`, `authenticated` ; appelée par `PUT /shopping-lines/{line_key}/at-home` (« Non, j'en ai »). Pour une ligne à acheter (`to_buy`, `to_resume`, `partly`) et les sessions qu'elle ne couvre pas : un `cook_need_override 'have'` par session, rien au placard, puis `cuisiner_recalcule_l_etat` par session ; rend `{status: ok, version, ready}`, `ready` les sessions devenues prêtes. Ligne déjà `at_home` → `already_done` (quelle que soit la version) ; aucune session ouverte ne la demande → `pas_une_recette` ; ligne absente, hors des états à acheter ou version périmée → `ligne_changee`. Verrous : sessions actives du foyer par `id`, puis la ligne. Statuts : `aucun_foyer`, `parametre_invalide`. |
| `private.cuisiner_voisins()` | 0379, 0622, exécutable par aucun rôle de l'application. La table des remplacements écrite à la main, `(family, source_code, preference, weight)` par code CIQUAL : un même aliment sous une autre présentation (frais ou surgelé, nature ou fumé, bio), de poids 1 ; ou sec et cuit, le cuit pesant le rendement de cuisson de `seed/conversions.json` (riz, pâtes, lentilles). À poids égal, une famille garde un seul état. |
| `private.cuisiner_aliment_tenu(held, listed)` | 1251, `authenticated` (la carte du placard de « Ranger » la lit). L'aliment de `listed` que couvre l'aliment rangé `held` : lui-même s'il y est, sinon la variante de la même famille la plus proche par son rang (lait de vache entier, demi-écrémé, à 1,2 %, écrémé ; beurre doux ; beurre demi-sel ; farine de blé T45, T55, T65), nul sinon. À part de `cuisiner_voisins()`, qui ferait décider la table seule des remplaçants. La liste, l'estimation du menu et `cuisiner_sort_du_placard` comptent ainsi le placard. |
| `private.cuisiner_nom_a_confirmer(recipe_ingredient)` | 1320, `stable`, `security invoker`, `authenticated` (la carte du placard de « Ranger » la lit ; sous la RLS, elle ne lit que les recettes visibles). Le nom d'une ligne de recette à confirmer tel qu'un article du placard le porte : `nom_comparable(cuisiner_nom_d_une_ligne(raw_text, false))`, nul pour une ligne introuvable. La liste, `cuisiner_sort_du_placard`, `cuisiner_debite_le_placard` et la carte du placard couvrent ainsi une ligne à confirmer par un article sans aliment de son nom. |
| `private.cuisiner_besoins_par_recette(household, hypothese)` | 0379, exécutable par aucun rôle de l'application. Les besoins de 0371 avant leur somme : `(session_id, rank, recipe_id, ingredient_food_id, food_id, amount, unit)`, `ingredient_food_id` étant l'aliment écrit dans la recette avant remplacement. `private.cuisiner_besoins` en est la somme, mêmes lignes qu'en 0371. Sans l'eau du robinet (CIQUAL 18066), qui ne s'achète pas (0751). Les grammes d'une huile (sous-groupe « huiles et graisses végétales », nom en « Huile », hors « Huile ou graisse… » et « Huile ou beurre… ») se disent en centilitres, un millilitre pour un gramme : elle s'achète en bouteille (1131). |
| `private.cuisiner_a_remplacer(household, food, sessions)` | 0379, exécutable par aucun rôle de l'application. Ce que ces sessions demandent de l'aliment, par recette et aliment d'origine : `(session_id, recipe_id, from_food_id, amount, unit)`. |
| `private.cuisiner_remplacants(household, food, sessions)` | 0379, 0622, 0623, exécutable par aucun rôle de l'application. Les voisins sûrs d'un aliment CIQUAL pour ces sessions, par préférence, avec `ratio` (poids du voisin sur celui de l'aliment) : même famille et même sous-groupe ; même état à poids égal, sinon chaque besoin en grammes ; quelque chose à remplacer, d'une seule unité par recette ; aucune session qui fait sans ; si le foyer a dit des allergies, une ligne `food_allergen` qui n'en contient aucune ni ne laisse de doute ; pour un foyer végétarien (`private.gouts_du_foyer`), rien que `private.aliment_avec_chair` juge de la chair. Pour un aliment hors de la table (`cuisiner_dans_la_table` faux), les propositions de `private.remplacant_propose` de moins d'une heure s'y joignent, la plus récente d'abord, avec leur `ratio`, sous les mêmes règles (0623). |
| `private.cuisiner_reste_au_placard(household, session)` | 0982, exécutable par aucun rôle de l'application. Les aliments du placard dont il reste quelque chose pour la session une fois servies celles que la liste sert avant elle (en cuisine, puis les plus anciennes), dimension par dimension, une pièce au poids de la liste ; une session qui fait sans, dit l'avoir ou l'a gardée pour plus tard ne prend rien ; un article sans quantité comparable reste. Lue par `cuisiner_entrees_du_menu` pour « Avec ce qui reste ». |
| `private.cuisiner_remplacement(household, food, sessions, replacement)` | 0622, exécutable par aucun rôle de l'application. Les besoins de `cuisiner_a_remplacer` pour ce remplaçant, la quantité multipliée par son `ratio` et arrondie au gramme (au moins 1) quand il n'est pas 1 ; aucune ligne s'il n'est pas un remplaçant sûr. |
| `private.cuisiner_dans_la_table(food)` | 0623, exécutable par aucun rôle de l'application. Vrai pour un aliment CIQUAL de `cuisiner_voisins()` : la table décide seule de ses remplaçants, sans modèle. |
| `private.remplacant_propose` | 0623, table. `(household_id → household, food_id → food, replacement_id → food)` en clé, `ratio numeric(4,2)` entre 0,25 et 4 (le poids du remplaçant pour un poids de l'aliment), `proposed_at` ; tout part avec le foyer ou l'un des aliments. Les remplaçants nommés par le modèle et revérifiés par le serveur, valables une heure. RLS forcée, aucun droit. |
| `private.cuisiner_ingredient_mineur(recipe, food)` | 0379, exécutable par aucun rôle de l'application. Vrai si chaque ligne de l'aliment dans la recette a un `grams_reference` et que leur somme fait moins de 5 % de celle de la recette. |
| `private.cuisiner_prise_n_est_plus_a_reprendre()` | 0379, déclencheur `shopping_line_prise` (`BEFORE UPDATE OF checked_at`) : une ligne cochée n'est plus « à reprendre » (`resume_later = false`). |
| `private.cuisiner_apprend_l_ordre_des_rayons()` | 0383, `security definer`, déclencheur `shopping_line_apprend_le_rayon` (`AFTER INSERT OR UPDATE OF checked_at`, ligne cochée) : une ligne cochée dans une sortie (les coches du foyer du même jour à Paris) où elle ne l'était pas apprend son rayon (le sien, sinon celui de son aliment), au rang de sa coche dans la sortie, dans le magasin par défaut. Décocher ne désapprend pas. |
| `private.cuisiner_nom_d_un_aliment(name)` · `private.cuisiner_nom_d_une_ligne(raw, with_unit)` · `private.cuisiner_forme_d_un_nom(name)` | 0751 (nom courant : 0884, 0894, 0900, 0981, 1130, 1140, 1221, 1280 ; nom d'une ligne : 0981, 1112, 1291), `immutable`, exécutables par aucun rôle de l'application, sauf le nom courant d'un aliment, exécutable par `authenticated` depuis 0898 (la fiche d'une recette le lit sous le rôle de la personne), et le nom d'une ligne, exécutable par `authenticated` depuis 1320 (la carte du placard le lit par `cuisiner_nom_a_confirmer`). Le nom courant d'un aliment : jusqu'à la première « , » suivie d'une espace, sans parenthèses, sans le taux qui le finit (« à 82% MG », « T55 », « à moins de 70% de cacao ») ni l'autre nom après « ou » (« Citron ou Lime » → « Citron » ; « Tahin ou Purée de sésame » → « Tahin », un synonyme à complément, dont le complément commun reste : « Taboulé ou Salade de couscous au poulet » → « Taboulé au poulet »), œ dans œuf, bœuf et cœur, puis « surgelé », « bio » ou « label rouge » que le référentiel écrit après une virgule (« Oignon, surgelé, cru » → « Oignon surgelé »), et le « cuit » d'un état de cuisson (1140 : « Riz blanc, cuit » → « Riz blanc cuit »), qui fait tomber « sèche(s) » (1280 : « Pâtes sèches standard, cuites » → « Pâtes cuites »), sans le « standard » ni le « vierge extra » finals de la table (« Pâtes sèches standard, crues » → « Pâtes sèches »), sans « de blé tendre ou froment », sans « ou spécialité laitière (type yaourt) » ni « ou assimilé » (1221 : « Yaourt ou spécialité laitière nature » → « Yaourt nature »), « Crème » pour « Crème de lait », « Sucre » pour « Sucre blanc » ; le nom qu'une ligne de recette écrit, sans quantité, unité (même abrégée, 1291 : « cuil. à café », « gou. », « tran. »), parenthèses, « de » (même après le poids du contenant : « 1 boîte (400 g) de tomates » → « Tomates ») ni apprêt après une virgule, une majuscule en tête ; avec `with_unit`, l'unité et son « de » restent (« 12 feuilles de lasagnes » → « Feuilles de lasagnes ») (la lecture de `domain/recipes/ingredient_line.py`, sans sa liste d'apprêts) ; la forme qui rapproche deux noms d'un article (`nom_comparable`, sans s ou x final au-delà de trois lettres). |

| `private.cuisiner_garde_le_rayon_du_cochage()` | 0751, déclencheur `shopping_line_rayon_du_cochage` (`BEFORE INSERT OR UPDATE OF checked_at`) : une coche écrit dans `checked_aisle` le rayon de la ligne (le sien, sinon celui de son aliment) ; décocher l'efface. |
| `private.apprend_le_rayon(store, aisle, rank)` | 0383, exécutable par aucun rôle de l'application. La formule de `tg_shopping_check_apres`, copiée : la position du rayon dans `aisle_order` glisse de 40 % vers le rang observé, ou le prend au premier passage. |
| `private.cuisiner_magasin_du_foyer(household)` | 0383, exécutable par aucun rôle de l'application. Le magasin par défaut du foyer (K-C13) ; à défaut « Mon magasin », créé, ou devenu celui par défaut s'il existait. |
| `cuisiner_candidats_au_cout(session)` | 0384, `security definer`, `authenticated` ; lue par `GET /cooking-sessions/{id}/cost-candidates`. Les opérations « Courses » du Budget depuis la validation du menu (à défaut la création), sans celles déjà rattachées ni celles que la session a refusées : trois au plus, les plus récentes d'abord ; vide pour une session annulée. Statuts : `aucun_foyer`, `session_introuvable`. |
| `cuisiner_rattache_une_operation(session, operation, chosen)` | 0384, `security definer`, `authenticated` ; appelée par `POST /cooking-sessions/{id}/cost-links` (« Oui »). L'opération doit être parmi les 50 dernières « Courses » du Budget depuis le début de la session. Si d'autres sessions du foyer couraient le jour de l'achat (de la validation du menu à la fin, sans celles qui l'ont refusée) et que `chosen` n'en nomme pas une, rend `session_a_preciser` avec `sessions` (`{id, day}`). « Environ » si une ligne cochée ce jour-là à Paris était détachée, sans aliment, ou d'un aliment hors de la session retenue ou d'une autre qui courait. Déjà rattachée à la même session → `ok` sans rien écrire ; à une autre du foyer → `operation_deja_rattachee` (celle d'un autre foyer n'est pas proposée : `operation_introuvable`). L'écriture est `on conflict do nothing` sur la clé primaire, relue ensuite : deux « Oui » simultanés n'en gardent qu'un. Rend `{status, session_id, cents_per_part, approximate}`. Statuts : `aucun_foyer`, `parametre_invalide`, `session_introuvable`, `session_etat_incompatible` (annulée, avec `state`), `operation_introuvable`. |
| `cuisiner_refuse_une_operation(session, operation)` | 0384, `security definer`, `authenticated` ; appelée par `POST /cooking-sessions/{id}/cost-links/refusals` (« Non »). Le refus vaut pour cette session seulement ; dit deux fois, rien de plus. Statuts : `aucun_foyer`, `parametre_invalide`, `session_introuvable`, `operation_introuvable` (inconnue du Budget). |
| `cuisiner_cout_de_la_session(session)` | 0384, `security definer`, `authenticated` ; lue par `GET /cooking-sessions/{id}/cost`. Rend `{status, cents_per_part, approximate}` (`private.cuisiner_cout`). |
| `private.cuisiner_cout(session)` | 0384, exécutable par aucun rôle de l'application. La somme des opérations rattachées ÷ les parts retenues (`cook_session_recipe.servings`, recettes non retirées), arrondie au centime ; nulle sans opération ou sans part. `approximate` si l'une l'est. |
| `private.cuisiner_aliments_de_la_session(session)` · `private.cuisiner_sessions_du_jour(session, day)` | 0384, exécutables par aucun rôle de l'application. Les aliments d'une session (ingrédients de ses recettes gardées et leurs remplaçants) ; les autres sessions non annulées du foyer qui couraient ce jour-là à Paris. |
| `private.operations_de_courses_candidates(household, since, limit)` · `private.operation_de_courses_existe(household, operation)` | 0384, exécutables par aucun rôle de l'application. L'interface figée du Budget (plan principal § 8), vide en attendant que le Budget les remplace. |
| `private.cuisiner_devine_l_article(name)` | 0376, exécutable par aucun rôle de l'application. Le nom de liste et le rayon d'un article dit, cherché aussi au singulier au-delà de trois lettres : un nom courant écrit en dur (« sopalin » → « Essuie-tout ») ; un article de `suggested_item` donne son nom, et son rayon pour Entretien, Maison, Hygiène ; sinon les aliments de `food` du même nom ou qu'il commence (index `food_par_nom_comparable`) : le nom exact l'emporte, sinon le rayon du plus grand nombre (`cuisiner_rayon`) ; sinon la catégorie de l'article (Boissons, Frais du quotidien, Épicerie) ; sinon `other`. |
| `private.cuisiner_cle_d_un_libelle(label)` | 0376, exécutable par aucun rôle de l'application. `label:` et le nom sans accent ni casse, œ → oe, chaque suite d'autres signes devenue un tiret, 80 caractères au plus ; un nom sans lettre ni chiffre prend `x-` et une empreinte. |
| `cuisiner_ouvre_un_brouillon(draft, source_kind)` | 0262, `security definer`, `authenticated`. Prend le bail d'une lecture (90 s). Rend `ouvert` (identifiant neuf, ou lecture reprise après un échec, un bail passé ou l'échéance : contenu vidé, version suivante), `en_cours` (dans son bail), `deja_lu` (avec l'état et la version), `identifiant_pris` (une autre source, ou l'identifiant d'une autre personne : la même réponse), `parametre_invalide` ou `aucun_foyer`. Une correction ne s'ouvre pas ici. |
| `cuisiner_ecrit_un_brouillon(draft, version, state, content)` | 0262, `security definer`, `authenticated`. Écrit le contenu à la version lue : une lecture finit `ready` ou `failed`, un brouillon lu se réécrit `ready`. Rend `ok` (la version suivante), `version_perimee` ou `transition_refusee` (avec l'état et la version courants), `brouillon_introuvable` (inconnu, échu ou d'une autre personne), `parametre_invalide` ou `aucun_foyer`. Verrouille la ligne. |
| `cuisiner_garde_une_recette(draft, version, recipe)` | 0268, 1190 (les gestes `hands_minutes` d'une étape sans toi), `security definer`, `authenticated`. Écrit d'un bloc la recette que l'API a construite d'un brouillon lu : `recipe` privée du foyer (`generee` pour une invention, `manuelle` sinon), ses lignes, ses étapes, les arcs `defaut` qui les enchaînent dans l'ordre et ses valeurs par part si elles sont connues ; puis le brouillon passe `kept`, avec sa recette, et son échéance à 24 h au plus. Rend `ok` (la recette et la version suivante), `deja_gardee` (la recette déjà gardée, quelle que soit la version : un second appui), `version_perimee` ou `transition_refusee` (avec l'état et la version courants), `recette_presente` (une correction dont la recette existe toujours se garde en place ; 1241 : celle dont la recette a été supprimée se garde ici), `brouillon_introuvable`, `parametre_invalide` ou `aucun_foyer`. Verrouille la ligne du brouillon. |
| `cuisiner_allergies_du_foyer()` | 0500, `stable`, `security definer`, `authenticated`. Les allergènes que le foyer de l'appelant a dits (l'union, dans l'ordre du règlement) et s'ils sont connus, lus par `private.allergies_du_foyer` et `private.allergies_connues` : `{status: ok, known, allergens}` ou `aucun_foyer`. Lue par l'invention d'une recette. |
| `cuisiner_ouvre_une_invention(draft, scope)` | 0501, `security definer`, `authenticated`. L'ouverture d'un brouillon (`cuisiner_ouvre_un_brouillon`, source `invented`) qui retient le périmètre (`fridge`, `plus3`, `free`) ; rouvert, le brouillon oublie son dernier ajustement. Mêmes statuts, plus `parametre_invalide`. |
| `cuisiner_ajuste_une_invention(draft, version, adjustment, content)` | 0501, `security definer`, `authenticated`. Remplace le contenu d'une invention lue à `version`, sous le verrou de la ligne. Statuts : `ok` (la version), `deja_ajuste` (le même ajustement, avant tout autre contrôle : la réponse perdue se rejoue), `brouillon_introuvable` (inconnu, échu, d'une autre personne ou d'un autre foyer), `pas_une_invention`, `transition_refusee`, `version_perimee`, `parametre_invalide`, `aucun_foyer`. Remplacée par `cuisiner_ajuste_un_brouillon` (0504), retirée une version plus tard. |
| `cuisiner_ajuste_un_brouillon(draft, version, adjustment, content, changes)` | 0504, `security definer`, `authenticated`. La même écriture pour tout brouillon prêt (lu, écrit, corrigé ou inventé), qui garde aussi ce que l'ajustement a changé (`adjusted_changes`) pour le rejeu. Statuts : `ok`, `deja_ajuste`, `brouillon_introuvable`, `transition_refusee`, `version_perimee`, `parametre_invalide`, `aucun_foyer`. |
| `cuisiner_ouvre_une_correction(draft, recipe, version, content)` | 0502, `security definer`, `authenticated`. Ouvre le brouillon d'une correction, prérempli par l'API de la recette lue à `version`. Statuts : `ouvert`, `deja_ouvert` (le même brouillon pour la même recette), `identifiant_pris`, `recette_introuvable` (inconnue ou d'un autre foyer), `version_perimee`, `deja_remplacee` (la copie du foyer), `parametre_invalide`, `aucun_foyer`. |
| `cuisiner_garde_une_correction(draft, version, recipe)` | 0502, 1190 (de même), 1241 (`recette_supprimee`), `security definer`, `authenticated`. La forme de `cuisiner_garde_une_recette`, plus l'identifiant de chaque ligne et de chaque étape : met à jour en place une recette du foyer (`corrigee`) ou crée la copie du foyer d'une recette du catalogue (`ok`). Refus : `recette_supprimee` (la recette a été supprimée depuis : la correction se garde comme une recette neuve), `recette_modifiee`, `recette_en_cuisine`, `deja_remplacee`, `deja_gardee`, `version_perimee`, `transition_refusee`, `brouillon_introuvable`, `parametre_invalide`, `aucun_foyer`. |
| `private.cuisiner_purge_les_brouillons()` | 0262. Efface les brouillons échus par lots de 1000 et rend leur nombre ; `pg_cron` chaque nuit. Exécutable par aucun rôle de l'application. |
| `private.cuisiner_purge_la_cuisine()` | 0385. Efface par lots, `for update skip locked`, les gestes (`created_at`) et les minuteurs (`ends_at`) de plus de 90 jours, puis les sessions `stored`, `stopped` ou `cancelled` dont `greatest(last_activity_at, ended_at)` a plus de 2 ans ; rend `{gestures, timers, sessions}` et les écrit au journal. `pg_cron` chaque nuit. Exécutable par aucun rôle de l'application. |
| `cuisiner_apprend_un_contenant(food, container, grams)` · `cuisiner_dit_le_poids_d_une_piece(food, grams)` · `cuisiner_choisit_un_aliment(term, food)` | 0266, `security definer`, `authenticated`. Posent pour le foyer de l'appelant le poids d'un contenant (`household_container_weight`), le poids d'une pièce (`household_declared_weight`) ou l'aliment d'un mot (`household_term_food`, le mot rendu sous sa forme rangée) ; redire une valeur la corrige. Rendent `ok`, `aliment_introuvable`, `parametre_invalide` (une contrainte de la table refuse la ligne) ou `aucun_foyer`. |
| `private.poids_de_piece(food, household)` | 0266, `stable`, exécutable par aucun rôle de l'application. Ce que pèse une pièce pour un foyer : le poids dit, sinon le poids appris par les pesées une fois actif, sinon la référence (`unit_weight`), sinon nul. |
| `recettes_faisables()` | `STABLE`, `SECURITY INVOKER`, ids **triés** (`order by r.id`). Les recettes planifiables dont tous les ingrédients reconnus sont au placard du foyer, et qui en ont au moins un. La RLS de `recipe` et de `stock_item` s'applique telle quelle. `authenticated` seul (`revoke … from public, anon`). Voir [`api.md`](api.md) |
| `tg_receipt_line_apprend` | `AFTER INSERT` sur `receipt_line` : apprend le prix (ramené au kilo ou au litre, **médiane mobile**) et reporte `paid_price_eur`. ⚠️ `SECURITY DEFINER`, donc il **vérifie lui-même** le foyer de l'article et du magasin — la RLS ne le protège pas. |
| `tg_pesee_apprend` | `AFTER INSERT/UPDATE/DELETE` sur `weighing` : rejette les aberrantes hors `[0,4× ; 2,5×]` la référence, retient la **médiane**, active à 3 observations (5 sans référence). Repart des observations à chaque fois — une médiane incrémentale serait fausse dès la première suppression. |
| `poids_unitaire(food, unit)` | Le poids appris s'il est actif, sinon la référence, sinon `NULL`. Jamais un chiffre inventé (D18). |
| `llm_consomme(foyer, kind)` | Incrément **atomique** du quota. Le code lisait puis écrivait : un appel simultané sur deux ne comptait pas. Rôle de service seulement. |

### La règle du temps actif, et son contrôle (0092)

| Charge de l'étape | Ce qu'elle compte |
|---|---|
| `actif`, `bloquant` | `greatest(duration_min, gesture_min)`, chacun nul comptant 0 |
| autre (`passif`) | `gesture_min` seul : le four cuit seul, mais quelqu'un a versé la pâte dans le moule |

`recipe.active_time_min` est la somme de ces nombres sur les étapes. Une étape à `gesture_min`
nul compte comme avant la 0092. Une somme nulle, ou une recette sans étape, laisse le temps
**inconnu** (`null`, 0660) : « aucun geste reconnu » n'est pas « zéro minute » (R6), et la
liste range ces recettes après celles qui ont un temps. La même règle est écrite côté client dans
`src/lib/recettes/temps.ts` (`minutesDeMains`), et `tests/recettes.test.ts` vérifie que les
deux disent la même chose : si l'une change, l'autre doit suivre.

Après un recalcul, cette requête doit rendre **0** :

```sql
select count(*) from recipe r
where exists (select 1 from recipe_step s where s.recipe_id = r.id)
  and active_time_min is distinct from (
    select nullif(sum(case when load_type in ('actif','bloquant')
           then greatest(coalesce(duration_min,0), coalesce(gesture_min,0))
           else coalesce(gesture_min,0) end), 0)
    from recipe_step s where s.recipe_id = r.id)
```

### Retour arrière de la 0092

Dans cet ordre, et pas un autre : tant que le corps de `tg_recipe_agrege` lit `gesture_min`,
chaque écriture d'étape échouerait si la colonne n'existait plus.

1. Remettre le corps de la 0023 de `tg_recipe_agrege` :

   ```sql
   create or replace function public.tg_recipe_agrege()
   returns trigger language plpgsql security definer set search_path = public as $$
   declare r uuid := coalesce(new.recipe_id, old.recipe_id);
   begin
     update public.recipe set
       active_time_min = (
         select coalesce(sum(duration_min), 0) from public.recipe_step
         where recipe_id = r and load_type in ('actif', 'bloquant')),
       appliances = (
         select coalesce(array_agg(distinct appliance_type), '{}')
         from public.recipe_step
         where recipe_id = r and appliance_type is not null),
       step_count = (select count(*) from public.recipe_step where recipe_id = r)
     where id = r;
     return null;
   end $$;
   ```

2. `drop trigger recipe_source on public.recipe;` puis `drop function public.tg_recipe_source();`
3. `drop trigger recipe_photo on public.recipe;`
4. `drop function public.tg_recipe_photo();`
5. `drop function public.recettes_faisables();`
6. Et seulement alors : `alter table public.recipe drop column image_url;` et
   `alter table public.recipe_step drop column gesture_min;`.

Les `active_time_min` déjà recalculés gardent les gestes jusqu'à la prochaine écriture de
leurs étapes : la sauvegarde prise avant le recalcul en prod (`recipe` : `id`, `title`,
`active_time_min`, `total_time_min` ; `recipe_nutrition` entier ; `recipe_step` : `id`,
`duration_min`) sert à les remettre. Les photos et les gestes, eux, sont perdus avec leurs
colonnes — ils se relisent par [`ingestion.md`](ingestion.md).

## Budget LLM

| | Plafond | Compteur |
|---|---|---|
| Ingestion, mutualisée entre foyers | `instance_setting.llm_global_monthly_cap_eur` | `llm_usage` où `household_id IS NULL` |
| Vision et propositions | `household.llm_monthly_cap_eur` | `llm_usage` du foyer |

`unique nulls not distinct (household_id, month, kind)` → **PostgreSQL 15+ requis**.

## Mode sur invitation

`create_household()` n'est ouverte que si `instance_setting.allow_household_creation` vaut `true`
(valeur d'amorçage). **La refermer une fois les comptes créés**, sinon toute personne qui s'inscrit
peut se créer un foyer.

## Référentiels chargés (lot 0a-2)

| Table | Lignes | Source |
|---|---|---|
| `food` | **3 185** | CIQUAL 2020 (ANSES) — 14 nutriments retenus sur ~60, groupes et sous-groupes, état cru/cuit déduit du nom |
| `unit_conversion` | 29 | Construite à la main. Cuillères, pincées, poignées → grammes, avec surcharges par sous-groupe (huile 13,5 g la c. à soupe contre 15 g par défaut) |
| `default_duration` | **55** | Construite à la main puis **étendue par mesure** : partie de 35 verbes couvrant 86 % des étapes réelles, portée à 55 pour **98 %**. (verbe, appareil) → durée, `load_type`, `scaling` |
| `default_temperature` | 12 | Construite à la main |
| `typical_quantity` | 9 | Construite à la main. Borne haute des lignes d'ingrédients sans quantité |
| `density` | 41 | Rattachée à un code CIQUAL. Six lignes construites à la main ; les autres (crèmes, laits, bouillons, sauce soja, vins, vinaigres, jus, huiles…) viennent de la mesure ménagère de l'USDA FoodData Central, source notée sur chaque ligne (`_source`) |
| `non_action_pattern` | 16 | Phrases qui ne décrivent aucun geste (« bon appétit », « astuce : »). Sans elles, le plan gagne des minutes fantômes. |
| `appliance_catalog` | 8 | Four, plaques, air fryer, micro-ondes, robot cuiseur, autocuiseur, blender, batteur |

```bash
npm run seed            # base locale
node scripts/seed.mjs --prod   # production
```

Idempotent : rejouable sans effet de bord, tout passe par des `upsert`.

**Attribution obligatoire** : ANSES-CIQUAL, Licence Ouverte Etalab.
La conversion du `.xls` d'origine est un geste ponctuel — `scripts/ciqual-to-json.py`,
à rejouer seulement si l'ANSES publie une nouvelle table.

**0263 (Cuisiner R9d) : chercher un aliment sans ses accents.** Index GIN `food_name_comparable_search` sur
`to_tsvector('french', public.nom_comparable(name))`, l'expression que cherche `GET /api/v1/food-references` ;
l'index de 0002 (`to_tsvector('french', name)`) garde les accents. Un index de plus : compatible avec l'appli
en ligne. Retour arrière : `drop index public.food_name_comparable_search;`.

## Un piège à ne pas réintroduire

`unique (a, b)` **ne contraint pas** les lignes où `b` est `NULL` : Postgres traite chaque
`NULL` comme distinct, donc un `upsert` répété les duplique. Constaté en production —
`default_duration` est montée à 74 lignes au lieu de 55.

La forme correcte, partout où une colonne de la clé peut être nulle :

```sql
unique nulls not distinct (a, b)   -- PostgreSQL 15+
```

Concernées : `default_duration` (`appliance_type`), `unit_conversion` (`ciqual_subgroup`),
`llm_usage` (`household_id`). Un test de non-régression le vérifie
(`tests/referentiels.test.ts`).

## Ce qui existe sans être branché

Relevé honnêtement plutôt que laissé à découvrir. Ces objets sont créés, testés
et documentés, mais **aucun écran ne les lit** :

| Objet | Ce qui manque |
|---|---|
| `household_ingredient_resolution` | La correction d'un rattachement PAR LE FOYER (D3, D16). La table, la RLS et les tests existent ; l'écran qui permettrait de corriger « crème » quand il tombe sur la crème dessert n'est pas écrit. |
| `duration_observation` → `default_duration` | La boucle D48 est à moitié fermée : la durée réelle est bien MESURÉE et consignée à chaque session, mais rien ne la réagrège vers `default_duration`. Les durées par défaut restent donc celles du seed. |
| `poids_unitaire()` | La règle « poids appris s'il est actif, sinon la référence » est appliquée côté client dans `courses.ts`. La fonction SQL dit la même chose et n'a pas d'appelant. |

> Les deux premières lignes sont des fonctionnalités promises par la conception.
> La troisième est une duplication à résorber le jour où la règle bougera.

## Le budget (migrations 0049 à 0057)

| Table | Classe | Ce qu'elle porte |
|---|---|---|
| `compte` | C | Un par vrai compte bancaire. `matelas_cents` : ce qu'on laisse sur le commun, au-dessus de quoi se pose la question de fin de mois. Un compte `perso` a un titulaire, un compte `commun` n'en a pas — la contrainte le dit. |
| `revenu` | C en lecture, **PERSONNE en écriture** | Le net mensuel après impôt, en centimes, daté par `valid_from`. Visible par le foyer (D63), écrit par son seul titulaire — comme `nutrition_target`, et pour la même raison. |
| `regle_partage` | C | `prorata` ou `moitie`, datée. Il n'y a pas de troisième clé globale : « telle chose à 50/50 » se dit sur la charge, « 100 % pour quelqu'un » en ne mettant qu'une personne dans les participants. |
| `catalogue_charge` | A | 52 lignes en 7 sections, proposées à la saisie. `portee` n'est qu'une case pré-cochée, jamais une décision. |

`user_profile.entre_le` décide des mois qu'une personne partage. C'est une
colonne de DROITS, bornée par contrainte : la porter à 2099 faisait disparaître
quelqu'un de tous les mois, sans erreur et sans trace.

`parts_du_foyer(le_mois, le_foyer default null)` rend la part de chacun en
points de base pour un mois donné ; la somme fait exactement 10000, le reliquat
allant au plus gros contributeur. `le_foyer` n'est honoré que pour le rôle de
service — sans quoi un authentifié lirait la clé du voisin. Elle partage à parts
égales tant qu'un présent n'a pas saisi son revenu : ne pas avoir répondu n'est
pas gagner zéro.

### Les charges et les dépenses

| Table | Ce qu'elle porte |
|---|---|
| `charge` | Le modèle récurrent : un montant POUR SA PÉRIODE, une périodicité, une clé facultative qui surcharge celle du foyer, un compte débité, un début et une fin. `archive_le` : une charge qui a produit des dépenses ne se supprime pas (`on delete restrict`), elle s'archive. |
| `charge_participant` | Qui participe. Il n'y a qu'UNE liste de charges par foyer ; « perso » n'est que le cas où il n'y a qu'une personne ici. |
| `depense` | La ligne d'un mois. `unique (charge_id, mois) where source = 'modele'` — partielle, sans quoi la ligne d'ajustement de D62 serait impossible. |
| `depense_part` | La part de chacun, **figée en centimes**. Son `user_profile_id` n'a **pas** de clé étrangère, délibérément : une part figée est un fait comptable, pas un pointeur, et elle survit au départ de la personne. |

`charge.mode` dit comment on la paie (D75) : `fixe`, `facture`, `au_fil` ou
`mis_de_cote` — ce dernier si et seulement si la charge n'est pas mensuelle
(contrainte `charge_mode_periodicite`). `charge.categorie` la range à l'écran
(D74) : elle vient du catalogue par défaut et se change dans « Mes charges ».
`depense.facon` fige la façon de LA LIGNE à sa naissance : la clôture et la garde
des saisies la lisent, jamais celle de la charge, qui a pu changer depuis. Null
pour un ajustement ; toute ligne `modele` en a une (`depense_modele_a_une_facon`).

### Le budget refait (migrations 0093 à 0114, D74 à D80)

| Table | Ce qu'elle porte |
|---|---|
| `saisie` | Une dépense au fil du mois, rattachée à la LIGNE du mois (`depense_id`, en cascade). L'id vient de l'appareil : un renvoi est un succès sans effet. `saisi_par` à null : la saisie d'amorce posée par 0114 pour une ligne déjà confirmée, ou un membre parti. |
| `facture` | Une facture d'une charge mise de côté. Pour une charge et une année, le total payé est la somme de ses factures, aucune autre source. `origine = 'releve'` : un ancien relevé annuel, converti par 0114. |
| `cloture` | Un mois clôturé par foyer (`unique (household_id, mois)`), avec l'heure de la clôture. |
| `cloture_choix` | Le choix de chacun à la clôture : son reste, ce qu'il met de côté, sur quelle poche. `user_profile_id` sans clé étrangère : un fait comptable, qui survit au départ. |

`releve_annuel` ne porte plus que l'année soldée, et son prévu figé
(`prevu_cents`) ; le total payé, ce sont les factures.

**L'heure.** `maintenant()`, `aujourdhui()` et `mois_courant()` donnent l'heure de
Paris ; `popote.maintenant` (réglage de base, superutilisateur seul) la fait jouer
aux bancs. **Le verrou du foyer.** Toute fonction du budget prend
`verrou_du_foyer` avant sa première écriture, et un trigger d'instruction fait de
même pour les écritures du client : une saisie ou une facture qui arrive pendant
une clôture attend sa fin, puis la voit.

`ouvre_le_mois(le_mois, le_foyer default null)` engendre les dépenses des
charges actives et fige les parts. Idempotente — il n'y a pas de `pg_cron`,
donc l'ouverture est paresseuse et le premier qui ouvre l'app le 1er la
déclenche. Elle renormalise les parts sur les seuls participants : sans ça,
celui qui paie seul son crédit auto ne s'en verrait attribuer que sa part de
foyer.

Deux `constraint trigger` différés garantissent que la somme des parts
recompose le montant — au moment de valider, donc supprimer puis reposer des
parts dans une transaction reste possible, mais une somme fausse ne l'est
jamais.

### Les enveloppes, l'épargne et la régularisation

`enveloppe` est un plafond mensuel : aucun argent n'y bouge, et il repart à zéro
chaque mois. `poche_epargne` et `versement_epargne` tiennent l'argent qui
persiste et **le cumul par personne** — sans lui, un livret joint est présumé
moitié-moitié alors que les versements ne l'étaient pas (D64). Le
`user_profile_id` d'un versement n'a pas de clé étrangère, comme
`depense_part` : c'est un fait comptable, pas un pointeur.

`regularise_annuel(charge, annee, reel)` pose la ligne d'ajustement de D62. Elle
ne touche à aucun mois déjà partagé : l'écart se répartit selon ce que chacun a
**porté** sur l'année, donc selon la clé en vigueur chaque mois, sans avoir à la
relire. Quelqu'un arrivé en octobre ne porte que ses trois mois. (Depuis 0113, elle
ne fait plus que refuser : ce sont les factures qui régularisent, D77.)

**`depense.montant_cents` est signé.** Un relevé inférieur à la provision est un
remboursement, pas une anomalie. Le contrôle qui compte reste le même : la somme
des parts recompose le montant, signe compris.

**Ce qui protège le passé n'est pas l'historique des revenus** — il part en
cascade avec le profil, pour que la suppression de compte aboutisse — mais la
part figée en centimes sur chaque dépense (D60).

### `login_code` : les codes de connexion par mail (0147, étape 0.4bis S5)

`id` (l'identifiant de demande `code_request_id`, tiré par l'API : **pas un secret**), `account_key` (HMAC de l'adresse, 32
octets), `person_id` (`auth.users`, cascade, indexée ; **nul pour une ligne factice**, écrite pour une adresse inconnue,
bannie, supprimée ou sans profil), `code_hash` (HMAC du code, jamais le code), `attempts` (0 à 5), `created_at`, `expires_at`
(`CHECK` : 10 minutes au plus), `used_at`, `revoked_at`. Depuis 0160 : `purpose` (`login` ou `reauth`) et `session_id` (le code de réauthentification est lié à la session qui l'a demandé, cascade, indexée) ; un index unique partiel : **un seul code actif par clé de compte et par but**.
Aucun droit, RLS forcée, sans politique. Fonctions, toutes `popote_api` seul : `demande_un_code` (le même travail pour une
adresse connue et inconnue ; un code de moins de 60 s n'est pas remplacé), `prend_les_creneaux_de_demande` (IP, puis
(adresse, IP), puis adresse ; un refus n'use pas les suivants), `prend_un_envoi` (coupe-circuit global de 60 mails par
heure). `private.purge_login_code` : échéance + 1 jour (`pg_cron` `login-code-purge`, 03 h 43 UTC). `login_throttle.scope`
gagne `code_ip`, `code_paire`, `code_compte`, `mail_global` ; `security_event.kind` gagne `code_demande` (90 jours). La
vérification et la session sont S7a (0149, `docs/securite.md` § 4.15 : `login_session.opened_with`, `ouvre_la_session`, `ouvre_une_session_par_code`, `private.personne_peut_entrer`). Objets neufs, deux `CHECK` élargis : compatible avec l'appli en ligne. Retour arrière :
en tête de la migration. Voir `docs/securite.md` § 4.13. La réauthentification (0160, § 4.7) y ajoute `demande_un_code_de_reauth` et `consomme_un_code_de_reauth` (`popote_api` seul, par empreinte du cookie, sous le verrou de personne) et la portée `code_reauth` de `login_throttle` (3 demandes par 15 minutes).

### `webauthn_user`, `webauthn_credential`, `webauthn_challenge` : les clés d'accès (0153, étape 0.4bis S8b)

`webauthn_user` : `person_id` (`auth.users`, cascade), `user_handle` (**64 octets aléatoires, sans donnée personnelle**, unique), `created_at`.
`webauthn_credential` : `id`, `person_id` (`webauthn_user`, cascade, indexée), `credential_id` (**unique pour tout le monde**, 16 à 1023 octets),
`public_key` (COSE), `sign_count` (0 à 2^32-1), `transports` (sept valeurs de WebAuthn), `backup_eligible`, `backup_state` (BS suppose BE),
`uv_initialized`, `aaguid`, `name` (1 à 40 caractères), `created_at`, `last_used_at`. `webauthn_challenge` : `challenge` (32 octets, clé primaire :
pas un secret), `purpose` (`registration` ; `authentication` sans personne ni session depuis 0154 ; `reauthentication` depuis 0160, cinq au plus par session), `person_id` et `session_id` (cascade, indexées), `created_at`, `expires_at` (`CHECK` : 10 minutes au plus).
Aucun droit, RLS forcée, sans politique. Cinq fonctions pour `authenticated` seul (`mon_identifiant_webauthn`, `mes_identifiants_de_cle`,
`cree_un_defi`, `consomme_un_defi`, `enregistre_une_cle`), trois variantes à `p_now` dans `private`. `private.purge_webauthn_challenge` : échéance +
1 jour (`pg_cron` `webauthn-challenge-purge`, 03 h 51 UTC). `security_event.kind` gagne `cle_ajoutee`. Objets neufs, un `CHECK` élargi : compatible
avec l'appli en ligne. Retour arrière : en tête de la migration. Voir `docs/securite.md` § 4.16.

### `invite_link` : les invitations par lien (0142 et 0143, étape 0.4 T12)

`id`, `household_id` (cascade), `created_by` et `accepted_by` (`on delete set null`, indexées : un compte supprimé laisse
le lien vivre son délai), `token_hash` (**SHA-256 du jeton, 32 octets, unique** : le jeton n'est jamais écrit),
`created_at`, `expires_at` (défaut +7 jours, `CHECK` : jamais plus de 7 jours), `revoked_at`, `accepted_at`. Aucun droit,
RLS activée et forcée, sans politique : on n'y passe que par les fonctions `security definer`. Index : `(household_id,
created_at desc)` (quota) et un index partiel des liens en attente (liste de T12b). Table neuve : l'ancienne `invitation`
et les fonctions Edge `invite` / `accept-invite` ne bougent pas jusqu'à la contraction. Retour arrière : en tête de la
migration.

**0161 (0.4bis S12a) : l'invitation par mail.** Colonnes ajoutées à `invite_link`, toutes nulles ou avec défaut :
`invited_first_name` (30 au plus, `CHECK` sans chiffre, `<`, `>`, `@`, `/`, `:`, `\` ni caractère de contrôle, NFC),
`invited_email` (normalisée, 254 au plus, **effacée** à l'acceptation, à la révocation et par la purge sept jours après
l'échéance), `mail_state` (`queued`, `accepted_by_provider`, `failed`), `mail_sent_at`, `last_sent_at`, `resend_count` (0 à 3),
`opened_at`, `delivered_by_host` (faux par défaut), `renewal_requested_at`, `renewal_mail_queued_at`. Index unique partiel
`(household_id, invited_email)` pour les liens ni révoqués ni acceptés : un seul lien en attente par adresse. `CHECK` d'échéance
relâché à 56 jours. Fonctions : `cree_invitation_par_mail(p_hash, p_first_name, p_email)` (`authenticated`),
`note_l_envoi(p_id, p_state)` (`authenticated`), `ouvre_une_invitation(p_hash)` (`popote_api`, `service_role`),
`private.cree_invitation_par_mail(…, p_now)` et `private.places_du_foyer()` (fermées) ; `private.purge_invite_link` efface aussi
les adresses. Détail : `docs/securite.md` § 4.20.

**0164 (0.4bis S12b) : la suite.** Fonctions `liste_les_invitations`, `renvoie_une_invitation`, `donne_un_lien` et `retire_une_invitation` (`authenticated`), variantes à horloge et `private.verrouille_une_invitation` (fermées) ; aucune colonne de plus. Détail : `docs/securite.md` § 4.21.

**0167 (0.4bis S13a) : le code d'invitation et les lectures de l'acceptation.** `login_code.purpose` accepte `invitation` et la colonne nulle `invitation_id` (clé étrangère vers `invite_link`, `on delete cascade`, indexée) lie le code à son lien ; un `CHECK` veut un lien pour ce but et pour lui seul. Fonctions pour `service_role` seul : `lit_une_invitation(p_hash)` (état du lien sans effet, foyer, prénoms, `delivered_by_host`, `foyer_complet`), `demande_un_code_d_invitation(p_hash, p_code_request_id, p_account_key, p_code_hash)`, `verifie_un_code_d_invitation(…)` (sans consommer) et `compte_pour_acceptation(p_adresse)` (`id`, `a_un_profil`, `externe`, `en_suppression`) ; variantes à horloge fermées. `compte_pour_invitation` (0089) est intacte. Objets neufs, une colonne nulle, un `CHECK` élargi : compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.22.

**0168 (0.4bis S13b) : accepter une invitation.** `accepte_invitation(p_hash, p_person, p_first_name, p_session_hash, p_browser, p_os, p_old_hash, p_code_request_id, p_account_key, p_code_hash, p_reprise, p_request_id)` (`service_role` seul, variante à horloge fermée) : en un appel, vérifie le lien, le code d'invitation (quand l'hôte détient le jeton), le profil, les places du foyer et l'adresse du compte, consomme le lien et le code, insère le profil, ouvre la session (`opened_with = 'invitation'`) et écrit les événements ; une reprise ferme aussi les sessions d'Auth du compte. `adresse_d_une_invitation(p_hash)` rend l'adresse d'un lien valide à la route d'acceptation seule. Aucune table ni colonne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.22.

**0171 (0.4bis S14) : supprimer son compte.** `compte_a_supprimer` (`person_id` clé étrangère vers `auth.users` en cascade, `created_at` ; RLS forcée, aucun droit) : les personnes dont les données sont effacées et dont le compte Auth reste à supprimer. `public.efface_mes_donnees()` (signature et droits inchangés) prend les verrous foyer, invitation, personne puis appelle `private.revoque_les_liens_de`, `private.sort_du_foyer` (le corps de 0145) et `private.efface_le_compte` (sessions, codes, défis, clés, idempotence, inscription dans `compte_a_supprimer`). `private.personne_peut_entrer` refuse une personne inscrite ; `compte_pour_acceptation.en_suppression` en vient ; `private.demande_un_code_d_invitation` refuse un sixième code par lien en 24 heures (état `plafond`) ; `public.comptes_a_supprimer(integer)` (`service_role`) liste les plus anciennes. Détail : `docs/securite.md` § 4.11.
**0181 (0.4ter F1b) : la file d'envoi des mails qui comptent.** `mail_outbox` (RLS forcée, aucun droit) : `kind` (`demande_de_lien`, `retrait`, `depart_de_l_autre`, `rappel_d_effacement`), `person_id` (le destinataire, `on delete cascade` ; **aucune adresse**, lue chez Auth à l'envoi), `concerned_persons` (les autres comptes cités dans `params`, 5 au plus), `params` (prénoms et date de leur genre seulement, 2 Kio au plus, `{}` dès la remise), `dedupe_key` (index unique avec `kind` : un seul mail **mis en file** par événement), `deadline_at` (l'échéance utile), `state` (`queued`, `sending`, `sent`, `abandoned`, `dropped`), `attempts`, `next_attempt_at`, `claimed_until`, `claim` (le jeton de la prise), `provider_id`, `requeued_at`, `abandoned_at`, `sent_at`. `private.met_en_file` (appelée dans la transaction de l'effet), `public.prend_les_mails(p_limite, p_indice)` (la **seule** fonction qui rend une adresse), `confirme_l_envoi(id, claim, provider_id)`, `echec_d_envoi(id, claim)`, `remet_en_file`, `remet_en_file_les_abandonnes` : `popote_api` seul ; `private.efface_les_mails_de(p_person)` (appelée par un déclencheur sur `auth.users`) et `private.purge_mail_outbox` (job `mail-outbox-purge`, 03 h 41 UTC). Type d'événement `mail_abandonne`. Table et fonctions neuves, un `CHECK` élargi : compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.25.

**0182 (0.4ter F2) : le rôle du foyer.** `user_profile.role` (`owner` ou `member`, `member` par défaut ; le profil le plus ancien de chaque foyer devient `owner`), index unique partiel `user_profile_un_owner_par_foyer` : un responsable au plus par foyer. Quatre déclencheurs, tous `private.tg_profil_*` : **un seul** `before insert` (verrou du foyer, verrou de la personne, refus `55000` d'une personne de `compte_a_supprimer`, rôle posé quoi qu'on ait écrit ; il remplace `user_profile_refuse_en_suppression` de 0171), **un seul** `before delete` (mêmes verrous), la garde du rôle (`before update`, `security invoker`, refus `42501` sous `authenticated` et `anon` quand le rôle ou `created_at` change ; ces deux rôles perdent `trigger`, `truncate` et `references` sur la table) et le transfert (`after delete`, `security definer` : le plus ancien membre restant devient `owner`, événement `role_transfere`). Un contrôle différé (`23514`) exige exactement un `owner` par foyer non vide, pour tout rôle. Un déclencheur de plus recalcule le rôle quand un profil change de foyer (`service_role` et bancs seulement : la RLS le refuse à `authenticated`). `private.efface_le_compte` appelle `private.efface_les_donnees_push` quand elle existe. `public.places_du_foyer()` (`authenticated`) rend `private.places_du_foyer()`. Colonne neuve avec défaut : compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.24.

**0184 (0.4ter F3a) : la ligne de départ et la copie.** `account_departure` (`person_id` clé primaire vers `auth.users` en cascade, `first_name`, `left_at`, `scheduled_deletion_at` = `left_at + interval '720 hours'` par CHECK, `other_member_id` et `removed_by` vers `user_profile` en `set null` et indexés, `left_reason` dans `left`/`removed`, `removed_by` nul pour `left`, `reminder_queued_at`) et `account_departure_archive` (`person_id` vers `account_departure` en cascade, `section`, `seq`, `payload` ; clé primaire `(person_id, section, seq)`) : RLS forcée, aucun droit. `idempotency_key.person_id` référence `auth.users` au lieu de `user_profile`. `private.export_de_la_personne(uuid)` rend les seules données d'une personne en lignes `(section, seq, payload)` (index neufs : `recipe_created_by_idx`, `versement_epargne_personne_idx`, `cloture_choix_personne_idx`) ; `private.personne_peut_entrer` accepte un profil ou une ligne de départ dont l'échéance n'est pas passée ; `private.efface_le_compte` supprime aussi la ligne de départ. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.29.

**0185 (0.4ter F3b) : quitter le foyer.** `public.quitte_le_foyer()` (verrous foyer, invitation, personne ; ligne de départ, copie, liens révoqués, `sort_du_foyer`, clés d'idempotence effacées, mail `depart_de_l_autre`, événement `foyer_quitte` ; issues `ok`, `aucun_foyer`, `seule_dans_le_foyer`) et `public.ma_sortie()`, `execute` à `authenticated` seul. `private.tg_profil_avant_insertion()` efface la ligne de départ d'un profil recréé. `security_event.kind` gagne `foyer_quitte` (liste lue puis complétée : les types des autres piles restent). Politiques : `versement_epargne_delete` et `_update` passent par le foyer ; les quatre mises à jour du catalogue et `arc_corrigible` exigent un foyer. `tg_recipe_proprietaire` laisse la clé étrangère mettre `recipe.created_by` à nul quand le profil de l'auteure part (bug de 0036). Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.30.

**0186 (0.4ter F8a) : les départs quotidiens.** `public.departs_a_traiter(integer)`, `public.met_en_file_le_rappel_de_depart(uuid)`, `public.efface_un_compte_expire(uuid)` (issues `efface`, `desarme`, `aucun_depart`, `pas_echu`) et `public.etat_des_departs()`, `execute` à `service_role` seul. Réglage `instance_setting.efface_les_departs` (`{"enabled": false}`). `public.depart_passe` (`id` identité, `called_at`, `outcome` dans `sans_extension`/`sans_secret`/`appelee`/`erreur`, `request_id` posé seulement pour `appelee`, `error_code` (SQLSTATE) seulement pour `erreur`, `response_status`, `responded_at`) : RLS forcée, aucun droit, 120 jours. `public.appelle_les_departs()` et `private.releve_les_departs()`, planifiées par `pg_cron` (`departs-quotidiens` 04 h 11 UTC, `departs-releve` 04 h 41 UTC), exécutables par personne d'autre. `security_event.kind` gagne `depart_efface` et `rappel_depart_envoye` (liste lue puis complétée). `private.tg_profil_avant_insertion()` redéfinie : un profil recréé passe aussi le rappel encore en file à `dropped`. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.31.

**0187 (0.4ter F8b) : l'état de la file, pour la passe des départs.** `public.etat_de_la_file()` rend deux nombres, les mails `abandoned` (remisables) et `dropped` de `mail_outbox`, jamais une ligne ; `execute` à `service_role` seul. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` §§ 4.32.

**0250 (0.4ter F5) : retirer l'autre personne du foyer.** `public.retire_un_membre(p_token_hash, p_membre)` (`authenticated` seul ; verrous foyer, invitation, puis la personne retirée une fois reconnue dans ce foyer ; la session du cookie et sa preuve de 300 s relues en base ; réservé au responsable ; ligne de départ `removed`, copie, liens révoqués, clés d'idempotence effacées, toutes ses sessions et ses codes en attente fermés, `sort_du_foyer`, mail `retrait`, événement `membre_retire` ; issues `ok`, `aucun_foyer`, `session_perimee`, `preuve_perimee`, `reserve_au_responsable`, `retrait_de_soi`, `membre_introuvable`) et `private.ferme_toutes_les_sessions_de(p_person)` (fermée à tous les rôles). `security_event.kind` gagne `membre_retire`. Aucune table ni colonne : compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.34.

**0251 (0.4ter F6) : supprimer son compte, avec le bilan.** `public.efface_mes_donnees_avec_bilan()` (`authenticated` seul ; les verrous et les effets de `efface_mes_donnees()`, plus l'effacement des mails adressés à la personne ou qui la citent ; rend `restant_id`, `partant_first_name`, `seule`, sans adresse ; met en file le mail `depart_de_l_autre` pour la personne restée, `concerned_persons` vide, 7 jours, clé de dédoublonnage au hasard). `efface_mes_donnees()` garde sa forme et ses droits et l'appelle. Aucune table ni colonne : compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.35.

**0252 (0.4ter F9) : redemander un lien d'invitation.** `public.demande_un_renouvellement(p_hash, p_ip_key, p_link_key, p_ip_limit, p_link_limit, p_window_s)` (`popote_api` seul) : les créneaux `renouvellement_ip` puis `renouvellement_lien`, puis, pour un lien éligible, `renewal_requested_at`, l'événement `renouvellement_demande` et au plus un mail `demande_de_lien` à l'hôte par 24 heures glissantes (`renewal_mail_queued_at`), mis en file dans la même transaction. `retire_une_invitation` efface aussi `renewal_requested_at`, que `liste_les_invitations` ne rend plus pour une invitation acceptée. Deux scopes et un type d'événement de plus ; aucune table ni colonne. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.37.

**0253 (0.4ter F10a) : télécharger ses données.** Une fonction par section de l'export, `security definer`, cadrée sur `auth.uid()` (`invalid_authorization_specification` sans personne), `execute` à `authenticated` seul et sous la connexion de l'API seule (`session_user = 'popote_api'`, sinon `insufficient_privilege` : pas par PostgREST) : `mon_export_donnees(source, cle, limite)` (avec un profil `export_de_la_personne`, clée par table et empreinte de la clé primaire ; sans profil la copie du départ, clée par `seq`), `mon_export_sessions`, `mon_export_cles`, `mon_export_mails` (clé `(created_at, id)`), `mon_export_evenements` (clé `id`), `mon_export_sortie()`, `mon_export_compte()`, `mon_export_index()` (les comptes). Une page vaut de 1 à 501 lignes (`invalid_parameter_value`). Jamais une empreinte, une clé publique, les paramètres d'un mail ni la donnée d'une autre personne. Aides `private.qui_exporte`, `limite_d_export`, `cle_d_export`, `mes_donnees`, fermées à tout rôle. Fonctions neuves : compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.36.

**0290 (Foyer et réglages G0a, GM0) : `private` ouvert, le registre de l'effacement.** `usage` sur `private` à `authenticated` et `popote_internal` (une fonction `security invoker` des réglages appelle une fonction de `private` avec les droits de son appelant ; le script du propriétaire passe par `popote_internal`) ; chaque fonction de `private` garde son `revoke execute` (`tests/integration/test_surface.py`). `private.efface_registre (tab regclass, col name)`, clé primaire `(tab, col)`, aucun droit : les colonnes `uuid` de personne dont les lignes partent avec le compte ; une migration y inscrit sa table par `private.inscrit_a_efface(table, colonne)` (refus d'une vue, d'une colonne absente ou qui n'est pas `uuid`). `private.efface_les_donnees_reglages(p_person)` supprime les lignes de la personne dans chaque colonne inscrite ; `private.efface_le_compte` l'appelle quand elle existe, même si la suppression du compte Auth échoue ensuite (E-A6). Objets neufs : compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.41.

**0292 (Foyer et réglages G4, GM2) : les préférences de la personne et de l'appareil.** `public.person_setting (person_id uuid pk → auth.users on delete cascade, speak_replies boolean default false, updated_at)` : RLS forcée, aucun droit, inscrite au registre de l'effacement (0290). `login_session.hands_free boolean not null default false` : « Mains libres » vaut pour une session et part avec elle. `public.mes_preferences(p_session)` (faux sans ligne, ou pour une session fermée ou d'un autre), `public.regle_ma_preference(p_session, p_key, p_enabled)` et `public.regle_la_preference_de_l_appareil(p_session, p_key, p_enabled)` : `security definer`, `auth.uid()`, clés fermées (`speak_replies`, `hands_free`), statut `ok`, `session_inconnue` ou `preference_inconnue` ; `execute` à `authenticated` seul. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.43.

**0293 (Foyer et réglages G7, GM4) : la cuisine du foyer.** `public.household_kitchen (household_id pk → household on delete cascade, version integer default 0, supplement_food_id → aliment on delete set null, updated_at)` et `public.household_appliance (household_id → household_kitchen on delete cascade, appliance_code → appliance_catalog(code) on delete cascade, capacity smallint 1 à 8, pk (household_id, appliance_code))` : RLS forcée, `select` du foyer à `authenticated`, aucune écriture. La première écriture crée la cuisine (version 0, portée à 1 par la même écriture) et recopie tout le catalogue ; un appareil éteint est une ligne absente ; sans cuisine, tout le catalogue compte (D5). `aliment.version integer not null default 1`. `private.tg_monte_la_version()` (sur `aliment` et `household_kitchen`) monte la version d'un pas quand une autre colonne que `version` et `updated_at` change, sans suivre la valeur écrite (ni recul ni saut) ; à l'insertion, il pose la version initiale. `private.tg_complement_change()` (`definer`, après `update of label, protein_100g` sur `aliment`) monte la version de la cuisine dont ce produit est le complément. `public.ma_cuisine()` (`invoker`, jsonb `{version, configured, appliances, supplement}`, `null` sans foyer) ; `public.regle_un_appareil(p_code, p_owned, p_capacity, p_version)`, `public.regle_le_complement(p_food, p_version)`, `public.corrige_un_produit(p_id, p_patch, p_version)`, `public.retire_un_produit(p_id, p_version)` (`definer`, `authenticated` seul ; statuts `ok`, `aucun_foyer`, `appareil_inconnu`, `produit_introuvable`, `version_perimee` avec la version courante, `complement_sans_proteines`, `produit_complement`, `aliment_existe`). `private.appareils_du_foyer(p_household)`, la lecture de « Cuisiner » et de « Semaine et Frigo », signature figée par un test. Ni `session_appliance` ni les repas à remplir (à la personne : amendement transverse n° 1). L'export gagne `household_kitchens` et `household_appliances`. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.45.

**0294 (Foyer et réglages G9a, GM5) : ce que Popote a retenu du foyer.** `private.retenu_genre (genre pk, can_forget_all, rang unique)`, rempli par `private.declare_un_genre_retenu(genre, can_forget_all, rang)`, qui refuse un genre sans ses trois fonctions `private.retenu_lit_<genre>(p_person, p_household, p_after, p_limit)` (`id, sort_key, item`, triées par `sort_key`), `private.retenu_oublie_<genre>(p_person, p_household, p_item)` (le tableau des instantanés, null si rien) et `private.retenu_restaure_<genre>(p_person, p_household, p_payload)` (`ok`, `deja_reappris`, `source_disparue`, tout ou rien). Genres posés : `unit_weight` (rang 10, `household_unit_weight` et ses pesées, `piece` ou `container` d'après `private.contenants()`, sans « tout oublier »), `step_duration` (40, `duration_observation`, une seule chose) et `aisle_order` (60, une chose par magasin) ; les rangs 20, 30 et 50 attendent `ingredient_word`, `container_weight` et `bank_label`. Depuis 0752, `unit_weight` lit aussi ce que le foyer a dit (0266) : le poids d'une pièce (`household_declared_weight`, unité « pièce ») et celui d'un contenant (`household_container_weight`, sous le mot que `domain/recipes` reconnaît), chacun avec son identifiant et sa `source` dans l'instantané ; le rang 30 reste libre. `ingredient_word` (rang 20, `household_term_food`, `term`, `word`, `food_id`, `food_name`) : l'aliment d'un mot ; `word` (0791) est le mot tel qu'écrit, sa forme comparable pour un mot appris avant. `private.retenu_oubli (id pk choisi par le client, person_id → auth.users, household_id → household, genre → retenu_genre, item_id null pour « tout », payload jsonb tableau, created_at = maintenant(), undone_at)` : RLS forcée, aucun droit, inscrite au registre de l'effacement, effacée après 15 s par chaque appel de la personne et par `private.purge_retenu_oubli()` (pg_cron `retenu-purge`, `17 3 * * *`, tolérant). `public.retenu_resume()` (jsonb `{total, genres}`, null sans foyer), `public.retenu_page(p_genre, p_after, p_limit 1 à 100)` (`etat, items, suivant`), `public.retenu_oublie(p_id, p_genre, p_item, p_all)` (`etat, count, undo_until` = `created_at` + 10 s) et `public.retenu_annule_l_oubli(p_id)` : `security definer`, `authenticated` seul ; statuts `ok`, `aucun_foyer`, `genre_inconnu`, `identifiant_pris`, `oubli_total_impossible`, `element_introuvable`, `oubli_introuvable`, `annulation_expiree`, `deja_reappris`, `source_disparue`. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.58.

**0350 (amendement n° 14) : ce que je mange.** `public.person_food_preference (person_id pk → auth.users on delete cascade, vegetarian, more_protein boolean default false, updated_at)` et `public.person_allergy (person_id pk → auth.users on delete cascade, allergens text[] contenu dans private.allergenes(), consented_at, updated_at)` : RLS forcée, aucun droit, inscrites au registre de l'effacement. Une ligne d'allergies n'existe qu'avec l'accord explicite de la personne ; la liste vide dit « aucune allergie ». `public.ce_que_mange_le_foyer()`, `public.ce_que_je_mange()` (`member_id, first_name, is_me, vegetarian, more_protein, consented, allergens`), `public.regle_mon_gout(p_session, p_key, p_enabled)`, `public.enregistre_mes_allergies(p_session, p_allergens, p_consent)` et `public.retire_mes_allergies(p_session)` : `security definer`, `auth.uid()`, statut `ok` ou `session_inconnue`, `execute` à `authenticated` seul. Les corps de `private.allergies_du_foyer()` (l'union des membres) et `private.allergies_connues()` (tous ont répondu, ou un allergène est dit) remplacent ceux de 0265 ; `food_allergen` dit ce que contient chaque aliment. `mon_export_reglages` ajoute les deux tables. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.65.

**0540 (Foyer et réglages G9b, GM5c) : ce que Popote a retenu de la personne, et « Tout oublier de moi ».** `private.retenu_genre.portee` (`foyer` par défaut, ou `personne` ; un genre de la personne permet toujours « tout oublier »), posée par le quatrième paramètre de `private.declare_un_genre_retenu`. Genres neufs : `household_fact` (rang 70, les faits `ia_fait` sans personne, un à un), `fact` (110, les faits de portée `moi`) et `habit` (120, les habitudes `habit` et leurs lignes), ces deux derniers de portée `personne` : leurs fonctions ne lisent et n'oublient que ce qui est à `p_person`. Une chose restaurée revient avec sa version ; l'habitude avec ses usages et ses lignes, sans le produit retiré entre-temps. `retenu_oubli.genre` devient nul pour « Tout oublier de moi » (`payload` : `[{genre, items}]`). `public.retenu_oublie_tout_de_moi(p_id)` (`etat, count, undo_until` ; `ok`, `aucun_foyer`, `identifiant_pris`) : `security definer`, `authenticated` seul ; `public.retenu_annule_l_oubli` le remet tout ou rien. Compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Détail : `docs/securite.md` § 4.58.

### La connexion par clé d'accès (0154, étape 0.4bis S9a)

`login_session.opened_with_credential` (uuid, nulle, **sans clé étrangère** : supprimer une clé ferme ses sessions, S10 ; index partiel). `webauthn_challenge` : `person_id` et
`session_id` deviennent nullables, `purpose` accepte `authentication`, un `CHECK` lie but, personne et session (un défi de connexion n'a ni l'une ni l'autre) ; index partiel des
défis de connexion sur `expires_at`. `login_throttle.scope` gagne `cle_ip` et `cle_defi_ip` ; `security_event.kind` gagne `connexion_par_cle` et `cle_suspecte`. Cinq fonctions
publiques pour `popote_api` seul (`cree_un_defi_anonyme`, `consomme_un_defi_anonyme`, `prend_un_creneau_de_cle`, `cle_pour_connexion`, `ouvre_une_session_par_cle`), quatre variantes à
`p_now` et `private.purge_defis_anonymes` dans `private` (pg_cron `webauthn-defis-anonymes-purge`, chaque heure). Objets neufs, trois `CHECK` élargis, une colonne nulle : compatible avec
l'appli en ligne. Retour arrière : en tête de la migration. Voir `docs/securite.md` § 4.17.

## Le Budget neuf (migrations `budget_*` et `banque_*` de 0156 à 0226, puis 0442 et 0443)

Tables et fonctions neuves, préfixe `budget_`, sans lien avec l'ancien budget (qui reste jusqu'à la bascule).

| Objet | Ce qu'il porte |
|---|---|
| `public.budget_*` pures (0156) | Les règles de calcul de la spec, en centimes : `budget_repartit`, `budget_mensualise`, `budget_garde_du_mois`, `budget_reserve`, `budget_manque_d_echeance`, `budget_finir_le_mois`, `budget_virement`, `budget_point`, `budget_parts_du_reste`… `immutable`, sans table ni horloge ; domaines `budget_centimes` (10^10 au plus) et `budget_periode`. Un oracle Python indépendant les éprouve (`tests/unit/oracle_budget.py`). |
| `budget_plan` | Un plan par foyer : `drafting`, `posed`, `paused` (transitions gardées), `version` (+1 à chaque changement utile), `author_id` (celui qui a posé), dates figées. |
| `budget_seat` | Deux places par foyer ; `person_id` nul tant que l'autre n'a pas rejoint le foyer ; revenu, accords (`income_confirmed_at`, `share_accepted_at`). |
| `budget_charge` | Une charge « à deux » (`shared`) ou à une place (`seat`), `natural_key` (identité ; celle d'une charge sans pastille suit son renommage), `version`, `last_block_id`, `from_forgotten` (posée depuis la carte « On oublie souvent », qui la garde ; 1152). |
| `budget_plan_baseline` (0162) | Un instantané par foyer du dernier plan accepté : places et revenus, charges à deux, règle de partage. Écrit à la validation puis à chaque « D'accord » ; les virements en viennent. |
| `budget_month` (0163) | Un mois du budget : `prepared_at` (le 29 d'avant, 0 h de Paris), `opened_at` (le 1er), `plan_snapshot` (le budget accepté sur lequel il a été figé). Jamais avant `tracking_from`. |
| `budget_month_line` | Une ligne par charge à deux du mois, figée à la préparation ; seuls `reserve_cents`, `topup_cents` (manque d'échéance) et `seen_operation_id` bougent. |
| `budget_transfer` | Un virement par place et par mois : part, manque d'échéance, ajustement, avances, report, montant. Figé par déclencheur ; le montant ne change que sous `popote.budget_virement`, la réception sous `popote.budget_reception`, l'annonce sous `popote.budget_annonce` (`private.budget_autorise`). |
| `budget_transfer_deduction` | Ce que le reste du mois retire ou ajoute au prochain virement pas encore préparé ; la préparation le consomme. |
| `budget_cushion` (0165) | Le coussin : un registre au centime (`rounding`, `leftover`, `overpayment`, positifs ; `drawn`, négatif), jamais réécrit, de somme jamais négative ; `budget_month.closed_at` dit le mois clos (le dernier jour à minuit, heure de Paris) : l'écart d'arrondi (celui des parts et ce qu'une hausse « Verser plus » verse au-delà du manque au centime, 0907) et le virement versé en trop y entrent alors. |
| `budget_proposal` (0166) | Une proposition de changement du budget posé : `plan` (un revenu, une charge à deux, la règle), `review`, `leftover`, `leftover_rule` (le point et le reste : C9, C16). `changes` dit ce qui change, `state` : `open`, `accepted`, `refused`, `withdrawn`. `answer_seen_at` (0704) : quand l'auteur a lu le refus, écrit une fois par `public.budget_prend_acte_du_refus`. Une seule `open` de genre `plan` ou `review`, une seule de genre `leftover` ou `leftover_rule`. |
| `budget_label_rule` (0170) | Une règle retenue du classement : un motif (le libellé normalisé : minuscules, sans accent, sans date ni référence, 3 à 60 caractères) et sa cible (`post`, `fixed` avec `charge_id` ; `transfer` avec `seat_id` ; `advance_refund`, `not_shared`, `other`). `source` : `history`, `correction`, `model`. Un motif par foyer, 500 règles au plus ; une règle ne se réécrit pas (on la retient à nouveau ou on la retire) et disparaît avec sa charge. `private.budget_retient_une_regle` la pose (les corrections de C6 l'appelleront), `public.budget_oublie_une_regle` la retire. Le classeur lui-même est du Python pur : `domain/budget/classement.py`. **Règles perso** (0216) : `owner_person_id` nul pour une règle du foyer, sinon celle du compte perso de cette personne (cibles `post`, `fixed` d'une charge de sa place, `unplanned`, `other` ; 500 par titulaire ; un motif par foyer et par titulaire) ; une règle du foyer ne range jamais un perso, une règle perso ni le joint ni le perso de l'autre ; seul le titulaire la retire (`compte_d_un_autre`), débrancher son dernier perso ou partir l'efface. |
| `budget_personal_charge_suggestion` (0218) | « Je l'ajoute à tes charges ? » : une suggestion par opération perso « Pas prévu » (elle part avec l'opération), à son titulaire seul (RLS : lui seul la lit, aucune écriture directe). Elle ne garde que le thème et le code d'une pastille reconnus dans le libellé (les deux nuls sinon), jamais le libellé ; `state` `open`, `validated` (avec `charge_id`) ou `dismissed`. |
| `budget_bank_connection` (0172) | Un consentement donné à une banque : `account_use` `joint` (un vivant par foyer) ou `personal` (sans plafond), `granted_by` (nul si le donneur est parti), `state` (`choosing_account`, `reading`, `connected`, `unreachable`, `revoked`, `expired`), fin du consentement, pause de fond de 6 h. Le foyer la lit ; un déclencheur fige l'identité, le foyer, la banque et l'usage, interdit de sauter `version` et de quitter un état terminal. |
| `budget_bank_account` (0172) | Les comptes d'une connexion : quatre derniers caractères, type, empreinte d'identité (HMAC), `uid_enc` (chiffré, seulement pour un compte `chosen`). Un seul compte choisi pour un joint, plusieurs pour un perso (`owner_person_id`). Les comptes seulement proposés ne se voient que par celui qui choisit ; `identity_hmac`, `uid_enc` et `uid_key_id` ne se lisent d'aucun membre (droit `select` par colonnes). |
| `budget_bank_secret`, `budget_bank_authorization`, `budget_bank_closure` (0172) | La session chiffrée de la banque, la demande d'accord en cours (le secret du retour n'y est qu'une empreinte) et la file des sessions à fermer chez la banque. **Aucun droit pour aucun rôle** : RLS activée et forcée, aucune politique ; les fonctions `security definer` seules y touchent. |
| `budget_bank_read`, `budget_operation`, `budget_balance` (0176) | Une lecture chez la banque (genre, issue, requêtes et chargements : le quota se compte ici, curseur chiffré), une opération lue (date, montant signé, libellé de 140 caractères, clé de dédoublonnage opaque, état de rangement, périmètre `household` ou `personal` avec son titulaire, jamais modifiés) et le solde du compte joint seul. Le foyer lit les opérations rangées (jamais `history`) ; ni la clé ni le curseur ne se lisent ; aucune écriture directe. Débrancher efface ce qui a été lu (D29, D44). `new_count` d'une lecture (0442) ne compte que les opérations montrées (`to_tell`), jamais l'historique. |
| `budget_operation`, l'étiquette (0210) | Douze colonnes de rangement sur une opération du joint : `label_kind` (un poste, une charge fixe, le virement d'une place, le remboursement d'une avance, `not_shared`, `other`, `leftover_take`), sa cible (`charge_id`, `transfer_seat_id`), la règle qui l'a rangée, `estimated`, `household_question`, `counted_month` (le mois de la date, ou le premier mois ouvert quand le point de ce mois est validé, D25), la validation et `version`. Le sens compte (D31) : un poste, une charge fixe, un remboursement ne rangent qu'un débit, un virement qu'un crédit ; des contraintes le gardent. Toute fonction qui lit `budget_operation` s'inscrit au registre `private.budget_lecteurs_d_operations` avec son périmètre (foyer ou perso, D40). `label_chosen` (0904) dit une étiquette posée à la main (`budget_etiquette_une_operation`, `budget_corrige_une_operation_perso`) ; une charge reconnue par Popote ou rangée par une règle la laisse fausse, et l'écran ne la présente plus comme « charge du mois » à confirmer. |
| `budget_transfer_claim` (0211) | « C'est le tien ? » : la réponse de chaque place sur un crédit du joint à départager (`seat_id` nul : « pas le mien »), son auteur et sa date ; une par opération et par place. `budget_operation.transfer_id` dit le virement qu'un crédit compte. |
| `budget_advance`, `budget_advance_line` (0212) | Une dépense en liquide ou une avance faite de sa poche pour le foyer : la place qui a payé, la date, le mois compté, `deduct` (retirée du prochain virement de cette place qui n'est ni annoncé ni reçu) ou `reimburse`, `recurring`, `pending_confirmation` tant que l'autre n'a pas confirmé une avance dite pour lui, `double_payment` (0213) ; jusqu'à dix lignes (un poste ou une charge fixe à deux, un libellé de 80 caractères, un montant). L'identifiant est celui du bloc dit par Popote : un rejeu ne note rien de plus. |
| `budget_review` (0214) | Le point d'un mois bouclé, un par mois : ouvert par le calendrier le 1er (dès la lecture du matin réussie, à midi sans elle, à 0 h sans banque), la décision du manque (`cover_from_cushion` ou `pay_more`, avec le manque au moment de décider et la proposition `review` d'une hausse), puis la validation et la date des chiffres ; une hausse validée fige son manque au centime (`shortfall_cents`, 0907). Les montants ne se figent jamais : le point se relit toujours. |
| `budget_setting`, `budget_month_total` (0220) | Les réglages du foyer (`leftover_rule` : `ask` par défaut, `take`, `cushion`, `deduct` ; écrits par C16) et le dépensé validé du joint des mois purgés, par mois, genre (`post`, `fixed`, `other`) et charge (unique `nulls not distinct` ; des nombres, aucun libellé, jamais un perso ; `charge_id` sans clé étrangère : une charge disparue se lit nulle, en « autres dépenses »). Lecture du foyer, aucune écriture directe. |
| `budget_leftover` (0221) | Le reste du mois (D45) : né à la validation d'un point qui laisse un reste ; `months` (les mois accumulés), `amount_cents`, `status` (`to_decide`, `proposed`, `decided`, `applied`), `choice` (`take`, `cushion`, `deduct`), `proposal_id`, `version`. Une seule question ouverte (`to_decide` ou `proposed`) par foyer : un autre point validé s'y ajoute et retire la proposition ouverte ; un reste dont personne ne reçoit 1 € est `applied` au coussin tout de suite (ligne `leftover`, `ref` = le reste). Montant et mois ne bougent que sur une question rendue à décider ; un reste appliqué est figé (`reste_fige`). `budget_transfer_deduction.leftover_id` y renvoie. |
| `budget_leftover_share` (0222) | « Le reprendre » accepté : la part de chaque place (`share_cents`, à l'euro inférieur, sur la règle du dernier mois accumulé), mise de côté sur le joint ; seules `taken_cents`, `taken_on` et `taken_operation_id` bougent (`part_figee`) : 0223 (C16c) lie la part au débit étiqueté `leftover_take` qui la reprend (unique ; `taken_cents` vaut 0 ou la part entière), et ce qui n'est pas repris au point suivant va au coussin (ligne `leftover`, `ref` = la part). `budget_leftover.by_rule` (0222) : le reste décidé seul par la règle du foyer (`budget_setting.leftover_rule`), sans proposition. |

**Une seule RLS** : tout membre du foyer lit tout ; `authenticated` n'a que `select` et aucune politique n'écrit. Toute écriture
passe par une fonction `security definer` (0158, 0159) qui lit `auth.uid()` et `current_household()` dans son corps, prend
`verrou_du_foyer` d'abord et rend un statut (`ok`, `plan_perime`, `revenu_de_l_autre`, `charge_existe`…) au lieu de lever.
Les gardes (déclencheurs de 0157) restent le filet : états du plan, version, accords, revenu, identité d'une charge. Les accords
ne s'écrivent que sous `popote.budget_accord`, posé le temps d'une écriture par les fonctions d'accord puis remis à vide.
Le référentiel des thèmes et des pastilles est dans `src/popote_api/domain/budget/catalogue.py`.

**Le rangement** (0210, voie Cœur C6) : la lecture classe les opérations du joint dans sa transaction, en SQL (`private.budget_classe_les_operations`), dans l'ordre : une règle retenue, une charge fixe au centime et par un mot de son libellé, un virement attendu, le dictionnaire public de commerçants (estimé), sinon « À toi de dire ». Le dictionnaire ne lit jamais un virement (un mot `vir`, `virt` ou `virement`, 0605) : son motif est écrit par une personne, et un virement émis ne se range que par une règle ou une charge fixe, sinon par la personne. `domain/budget/classement.py` reste la référence lisible, et `tests/integration/test_budget_classement_sql.py` prouve que les deux disent la même chose. Un libellé est une donnée comparée mot à mot, jamais interprétée ni écrite dans un message ou un journal. L'historique d'avant le suivi ne se range jamais : il donne des règles à la validation du budget, puis s'efface. `public.budget_etiquette_une_operation` corrige une étiquette (et retient la règle), `public.budget_valide_les_operations` valide.

**Les virements reçus** (0211, voie Cœur C7b) : une seule porte, le déclencheur `budget_operation_virement` sur l'étiquette : tout changement retire le crédit du virement qu'il comptait et l'ajoute à celui qu'il vise (le plus ancien qui attend exactement ce montant, D46, sinon le plus ancien qui attend, sinon le dernier), sous le réglage `reception`. Deux places possibles : le prénom dans le libellé, puis l'annonce (si le libellé ne nomme personne, A-6) départagent ; sinon la question `whose_transfer`, que chacun tranche pour soi (`public.budget_attribue_un_virement`). Un compte débranché laisse le virement reçu : l'argent est arrivé.

**Les avances et « Payée deux fois ? »** (0212, 0213, voie Cœur C8) : une avance confirmée « à déduire » se retire du prochain virement de la place qui l'a payée ; avant le jour de préparation, la préparation la compte (`private.budget_applique_les_avances`) ; un virement déjà préparé est recalculé (`private.budget_recalcule_un_virement`, seule écriture d'un montant par une avance). Annuler, ou « Me rembourser plutôt », rend l'argent au même virement s'il peut encore changer, sinon au prochain (`budget_transfer_deduction.advance_id`). Pas deux fois (D28) : une charge fixe déjà passée ou déjà avancée ce mois n'est pas notée. Passée ensuite sur le joint, elle redevient « À toi de dire » reliée à la ligne d'avance (`conflict_advance_line_id`) ; `public.budget_tranche_un_double_paiement` : `paid_twice` (l'avance reste) ou `mistaken` (l'avance est annulée, le virement recalculé). Une opération perso « pour le foyer » garde l'avance qu'elle a notée (`household_advance_id`, 0903 ; l'avance ne garde aucune clé vers elle, D43) : rangée autrement par sa titulaire, elle l'annule dans la même transaction, sauf si le point du mois de l'avance est validé (`mois_valide`). L'autre sens (1210) : l'avance annulée (« Annuler », `mistaken`) rend l'opération à ranger, sans étiquette ni question, dans la même transaction.

**Le point du mois** (0214, 0215, voie Cœur C9) : `public.budget_lit_le_point` rend, pour le mois bouclé, le dépensé validé du joint sur le prévu par poste, les charges fixes (une charge non mensuelle compte pour sa mensualité, A-4), les autres dépenses, le reste ou le manque, le coussin et ce qui reste à ranger. `public.budget_decide_le_manque` : « Prendre sur le coussin » (seul, s'il couvre) ou « Verser plus » (une proposition `review` que l'autre accepte ; acceptée, la préparation l'ajoute au premier virement pas encore préparé ; la décision lue dit ce mois-là, `effective_month`, 0906). `public.budget_valide_le_point`, par l'un des deux : la décision se fige, jamais les montants ; une décision prise sur d'autres chiffres se redemande (`decision_perimee`) ; le coussin se tire à ce moment-là, une fois, du manque au centime (dépensé moins prévu, 0905) et non du manque affiché à l'euro supérieur ; ce qu'une hausse verse au-delà de ce manque au centime entre au coussin à la clôture du mois où elle est versée (0907). Aucun défaut ne s'applique au 5 : un point non validé reste dû (`defaulted` toujours faux).

**Le virement du perso vers le joint** (0219, voie Cœur C15c, D47) : un seul écrivain de la coche « Annoncé », `private.budget_marque_annonce` (`announced_source` : `declared`, `personal_auto`, `personal_validation`). Après chaque lecture, `private.budget_rapproche_un_virement_perso` relie un débit du perso du titulaire, daté entre le jour de préparation et le 5, au virement de sa place qui attend exactement ce montant : sûr (un crédit du joint du même montant dans les trois jours, ou le libellé), il coche ; sinon le débit attend le crédit (`waiting_credit`) trois jours au plus, puis la question « C'est ton virement vers le joint ? » (`public.budget_repond_au_lien`). « Pas encore fait » ferme la coche automatique de ce virement pour toujours.

**Les réglages et le départ** (0225, voie Cœur C10) : `public.budget_reglages()` rend l'écran « Réglages » du budget, le même pour les deux membres (B-C4) au `is_me` près : le plan, le mois d'effet d'un changement, la banque du joint et qui l'a branchée, les comptes perso (ceux de l'autre ne disent que leur existence), la règle du reste, le partage, « Mémoire : 1 an » comme un code (D50), les charges, les revenus et les parts, le nombre de règles retenues. `private.budget_apres_un_depart`, dans la transaction de `sort_du_foyer` et sous le verrou du foyer, fait tout le départ côté budget : la place reste mais se détache ; ses propositions ouvertes se ferment, ses virements à venir sans rien de reçu, ses avances non figées, ses charges « à moi » et ses règles partent ; le plan posé passe en pause.

**Le calendrier** (0163) : `private.budget_tourne_le_calendrier()`, planifié par `pg_cron` chaque heure, idempotent : à partir de 0 h de Paris le jour de préparation (le 29, ou le dernier jour du mois s'il n'a pas de 29) il prépare le mois suivant de chaque budget posé, et il ouvre le mois courant s'il ne l'est pas (`private.budget_ouvre_le_mois`, qui prépare aussi un mois que le calendrier a manqué). Une heure manquée est reprise à la suivante ; un foyer en échec est compté et dit, les autres passent. Un mois ne se prépare que si le budget est posé, accepté par toute place qui a une personne, et commencé (`transfers_from`) ; l'accord de l'autre, après le jour de préparation, prépare le premier mois tout de suite. Avant, tout montant du mois suivant est une prévision (`public.budget_virements_prevus`).

**Les gestes sur un virement** (0178, voie Cœur C7a) : `public.budget_annonce_le_virement(p_transfer, p_version)` (« C'est fait » : `announced_at`, seulement la personne de la place, refusée si sa part n'est pas acceptée, si le virement est reçu ou si la version est périmée ; rejouée : `outcome: already_done`), `public.budget_retire_l_annonce(p_transfer, p_version)` (« Pas encore fait » : tant que rien n'est reçu) et `public.budget_rappelle_le_virement(p_transfer)` (« Lui rappeler » : le virement de l'autre, un par jour de Paris, écrit `nudged_on`). `announced_at` ne s'écrit que sous le réglage `annonce` ; un rappel ne change pas la `version` du virement (`budget_transfer_rappel`, qui défait le compte de `budget_transfer_garde`). Chaque réponse rend le virement tel que B1 le lit (`private.budget_virement_lu`). Le rappel n'envoie pas encore de notification : C11d l'ajoute dans la même fonction. La reconnaissance d'un crédit du compte joint (C7b) attend la table des opérations.

**La reprise de l'ancien budget** (0224, voie Cœur C13, décision D13) : `public.budget_reprend_l_ancien()` pose dans le brouillon du foyer de l'appelant ce que l'ancien budget savait : le dernier revenu daté de chaque membre (sur une place qui n'en a pas), la règle de partage (`prorata` → `income`, `moitie` → `half`, si le brouillon n'en a pas) et les charges non archivées et pas finies (deux participants ou plus : à deux ; un seul : à sa place ; `au_fil` : un poste ; la catégorie devient un thème par `private.budget_theme_de_l_ancien`). Rejouée, elle ne double rien (une charge déjà là, même portée, même place, même nom comparable, est comptée `already_there`) ; un budget posé est refusé (`plan_non_modifiable`). Les anciennes tables ne sont que lues. L'ancien modèle n'a pas d'échéance : `budget_charge_echeance` permet désormais une charge non mensuelle sans `due_month`, mais seulement au brouillon (déclencheur `budget_charge_echeance_du_brouillon`), le plan n'en sort pas tant qu'il en reste une (`budget_plan_echeances`), et `private.budget_ce_qui_manque` rend `echeance_manquante` : la personne la donne par la correction de la charge. Le script de bascule : `ops/reprend_l_ancien_budget.py` (`docs/exploitation.md` § 11).

**L'état du Budget** (0169, voie Cœur C5) : `public.budget_etat()` rend en un appel tout ce que l'écran Budget lit (B1) : le plan, ma part à confirmer, la proposition à accepter, la bulle, « pour finir le mois », les virements du mois et du suivant, le calendrier du 29, les postes, les charges fixes, la tuile. Elle ouvre le mois courant s'il ne l'est pas (la première lecture du mois écrit, les suivantes non) et prépare le mois suivant si le calendrier a manqué le jour de préparation. Le calcul est fait une fois par `private.budget_etat_calcule` (stable), qui ne trie rien : la bulle (`private.budget_la_bulle`) et la tuile (`private.budget_la_tuile`, dix états) sont des fonctions pures sur des faits. `private.etat_monde_budget(p_person, p_household, p_now, p_day, p_meal)` (I6) rend la tuile seule, en lecture seule : un mois pas encore ouvert se lit dans la prévision, jamais dans une ligne de mois. Six crochets neutres, que les tâches qui possèdent les tables remplacent par `create or replace` à signature et forme égales : `budget_etat_banque` (K3, K5), `budget_etat_operations` (C6), `budget_etat_avances` (C8), `budget_etat_du_point` (C9), `budget_etat_du_reste` (C16), `budget_etat_du_perso` (C15a). **0443** remplit enfin les deux crochets de la banque : `budget_etat_banque` lit le joint du foyer (celui qui lit d'abord, sinon le choix en cours, sinon l'accès échu), dit `expiring` à 7 jours de Paris ou moins, `stopped` échu ou coupé par le départ de son donneur (`none` s'il a été débranché), la fraîcheur de la dernière lecture réussie (24 h), le solde du compte choisi et si la dernière lecture finie était partielle ; ses consentements sont le joint puis les comptes perso de la personne, jamais ceux de l'autre ; `budget_etat_du_perso` dit les comptes perso branchés (les miens : ce qui m'y attend, la fraîcheur du moins récent ; ceux de l'autre : leur seule existence). L'acceptation d'office d'un changement du plan compare aussi, sur douze mois, le manque d'échéance de l'autre place (`private.budget_change_l_autre`). **0704** : la bulle `proposal_refused` (avec `proposal_id`), juste après `plan_change_to_answer`, dit à l'auteur le refus de sa proposition de budget (`private.budget_refus_a_lire` : la dernière répondue ou retirée du foyer, celle que `last_answered` redit aux conditions de 0609, aucune ouverte) jusqu'à ce qu'il l'ait lu. **0707** : un virement reçu en partie se dit au rang 4 (`transfer_due`) pour ce qui manque, en retard après le 5 comme un virement pas fait, ou au rang 5 quand la personne a annoncé le reste (`private.budget_virement_a_dire`, que la bulle et la tuile appliquent à chaque virement) ; « C'est fait » annonce ce reste, « Pas encore fait » le retire ; seul un virement reçu en entier les refuse (`virement_recu`). **0879** : un joint révoqué, débranché par son donneur ou coupé par son départ, se lit `none` (0443 disait `stopped` pour le départ, une bulle sans bouton qui cachait la part à confirmer une fois le budget reposé) ; dans les options de partage, l'effort de « Selon les revenus » est le même pour chacun, les charges à deux sur la somme des revenus, et non celui de chaque part arrondie (42 % et 43 % pour un même effort).

**« Mon compte »** (0217, voie Cœur C15b) : `public.budget_mon_compte(p_owner_seat, p_month)` (`stable`, `security definer`, `authenticated` seul) rend le perso d'une place du foyer de l'appelant pour un mois (le courant sinon) : par thème le prévu (les charges `seat` de la place ramenées au mois, celles dites par l'autre comprises), le dépensé (les validées rangées sur une charge, avoirs déduits), le reste et le dépassement ; les charges fixes de la place qui tombent ce mois sans opération vue ; « Pas prévu » ; les comptes perso choisis et encore branchés du titulaire, avec leur lecture (`fresh` sous 24 h). Les opérations ne se lisent que par `private.budget_ops_perso_de` (0216), par leur date : rien n'est figé ni gardé. Une place d'un autre foyer rend `place_inconnue`.

**La garde d'un an** (0220, voie Banque K8, D50) : un foyer garde 12 mois d'opérations (`BUDGET_GARDE_MOIS`), joint et perso. `public.budget_purge_les_operations(p_now, p_lot)` (`service_role` seul ; `pg_cron` `budget-purge`, 03 h 41 UTC) verrouille d'abord les foyers touchés, puis, dans la même instruction, ajoute le validé du joint à `budget_month_total` et supprime les opérations d'avant la garde et l'historique brut de plus de 24 heures ; la même passe efface les lectures de plus de 30 jours (sauf la dernière réussie d'une connexion vivante), les sessions en fermeture échues, les candidates abandonnées depuis 24 heures (session en fermeture) et les demandes d'accord un jour après leur échéance. Un lot par genre et par appel ; elle rend des nombres (`more` : un lot était plein) et n'en journalise pas d'autres. `private.budget_depenses_du_mois` lit ensemble les opérations validées et les totaux : le point d'un mois validé ne bouge pas. `public.budget_efface_le_foyer_d_essai(p_household)` (`service_role` seul, K9) efface opérations, soldes, comptes et demandes d'un foyer, jamais tant qu'un accès est ouvert (`acces_ouvert`) ou qu'une session coupée n'est pas fermée chez la banque (`fermeture_en_cours`).
**Les deux questions du perso** (0218, voie Cœur C15b) : `public.budget_propose_une_charge_perso(p_id, p_operation)` ouvre la suggestion d'un débit « Pas prévu » de son perso (rejouée, ou déjà suggérée pour l'opération : celle qui existe, `created` faux) ; `public.budget_valide_une_suggestion(p_id, p_name, p_amount_cents, p_period, p_theme, p_due_month)` pose une charge `seat` de sa place (nature `post` ; le code de la pastille seulement si le thème reste le sien ; une charge du même nom est reprise par `budget_pose_une_charge`, dont les refus passent tels quels), retient la règle perso du libellé et range l'opération dessus, sauf validée d'un mois passé ; `public.budget_ecarte_une_suggestion(p_id)` la clôt. `public.budget_repond_pour_le_foyer(p_operation, p_answer)` : `yes` n'écrit rien et rend `advance_draft` (la charge à deux que le classeur du foyer reconnaît, le montant, le jour, la place) ; `no` range l'opération pour soi (une charge de sa place que son classeur reconnaît, sinon « Pas prévu »). `budget_note_une_avance` gagne `p_depuis_operation` : l'avance notée depuis un débit perso le range dans la même transaction (`already_for_household` au second essai), son montant ne dépasse pas celui du débit (`montant_au_dela`). Toutes prennent le verrou du foyer puis la ligne, et seul le titulaire de l'opération répond (`compte_d_un_autre`).

**Popote dans le Budget** (0226, voie Cœur C12) : les outils de Popote n'appellent que des fonctions `security definer` à `authenticated` seul, sans identifiant de personne ni de foyer en paramètre (`auth.uid()` et `current_household()` bornent tout). Sept lectures `stable` qui n'écrivent rien : `budget_lit_etat()` (B1 sans ouvrir le mois), `budget_lit_postes(mois)`, `budget_lit_operations(mois, poste, limite)`, `budget_lit_virements()`, `budget_lit_avances()`, `budget_lit_charges()`, `budget_lit_perso(place, mois, limite)` (50 lignes au plus ; le libellé passe par `private.budget_libelle_pour_popote`). Trois surcharges à `p_bloc` (`budget_etiquette_une_operation`, `budget_corrige_une_operation_perso`, `budget_propose_un_reste`) retiennent le bloc dans `last_block_id` (`budget_operation`, `budget_leftover`) : un bloc validé deux fois n'agit qu'une fois.

**Le classement par un modèle** (0444, voie Cœur C6b) : `budget_operation.model_asked_at` marque un motif déjà demandé (il ne repart jamais). `public.budget_a_classer_par_le_modele(limite)` rend, par foyer dont le joint est branché, la personne qui l'a branché, les prénoms du foyer, la liste fermée des postes et charges fixes communs et un libellé par motif « À toi de dire » sans règle ni question (débits du joint seulement). `public.budget_range_les_reponses_du_modele(foyer, réponses, now)` prend le verrou du foyer, marque les motifs, pose une règle `source = 'model'` par charge retenue encore commune et sans règle du motif, puis range ; une opération rangée par une règle `model` est `estimated`. Les deux sont `security definer`, à `service_role` seul (`security/classement_modele.py`). `budget_operation.model_charge_id` (0564, K9) garde la charge qu'une règle `model` a proposée ; une étiquette posée ensuite ne la touche pas. Aucun rôle de l'appli ne la lit : `ops/ia_banque_mesure.py` la compare à `charge_id` des opérations validées, en nombres seulement.

## Les notifications push (migrations 0179 et suivantes)

**Les abonnements** (0179, plan push N1a) : `push_subscription` range un appareil par session : l'adresse du service de push, ses deux clés (`p256dh`, `auth`) et l'empreinte de l'adresse (`endpoint_sha256`, unique). Ce sont des secrets de la personne : aucun droit de table pour aucun rôle, RLS forcée, seules les fonctions les lisent. `unique (session_id)` : une session n'a qu'un abonnement, l'écran sait donc ce qu'est « cet appareil ». Le déclencheur `login_session_ferme` les retire dès qu'une session reçoit `revoked_at` (tous les chemins de fermeture le posent) ; la suppression du compte ou de la session les emporte en cascade. `public.enregistre_mon_abonnement_push(p_endpoint, p_p256dh, p_auth, p_session)` rend `cree`, `conflit` (l'adresse est celle d'une autre personne avec d'autres clés : rien n'est supprimé), `limite` (cinq abonnements par personne) ou `session_inconnue` ; la même adresse du même appareil se remet à jour (même identifiant), l'adresse d'une autre personne avec le même triplet change de main. Les verrous (adresse, puis personnes dans l'ordre des UUID) évitent doublons et interblocages. `public.mes_abonnements_push(p_limit, p_after_created, p_after_id)` liste les miens en pages à curseur ; `public.retire_mon_abonnement_push(p_id)` rend vrai pour le mien seulement. Les trois fonctions sont à `authenticated` seul. Deux règles pour la suite : l'adresse est validée contre la liste des services de push avant d'arriver ici (N2a) et l'envoi (N4b) ne suit aucune redirection ni adresse privée ; une session échue n'a pas de `revoked_at`, donc l'envoi (N3b) ne retient que les abonnements de sessions non révoquées et non échues.

**Les réglages** (0180, plan push N1b) : `push_setting (person_id, world, enabled)`, un interrupteur par monde (Budget, Frigo, Semaine, Foyer) et par personne ; la base ne connaît que la forme du nom (`^[a-z][a-z0-9_]{2,40}$`), ce qu'un monde contient est dans le registre du code. Aucun droit de table, RLS forcée ; `public.mes_reglages_push()` et `public.regle_mon_push(p_world, p_enabled)` (insère ou met à jour) sont à `authenticated` seul. `private.efface_les_donnees_push(p_person)` est le crochet d'effacement, fermé à tout rôle d'API : `private.efface_le_compte` doit l'appeler quand il existe (`to_regprocedure`), la suppression du compte Auth emportant de toute façon la ligne en cascade. La migration qui crée `push_essai` redéfinit le crochet pour l'y ajouter.

**La file d'envoi** (0190, plan push N3a) : `push_outbox` : une ligne par abonné et par notification, écrite par `private.met_en_file_push` DANS la transaction de l'effet (une annulation n'en laisse aucune), sans aucun contenu (`kind`, `dedupe_key`, `state`, des instants, `attempts` : le texte est rédigé par le code à l'envoi). La clé étrangère composite `(subscription_id, person_id)` interdit d'appliquer les réglages d'une personne à l'adresse d'une autre ; supprimer l'abonnement emporte ses lignes. Une ligne par abonné actif (session non échue) ; durée de vie 60 s à 24 h ; la même `(abonné, type, clé)` ne s'écrit qu'une fois. `private.cle_du_jour()` est la clé d'un jour **de Paris** (« une notification par jour au plus ») et `private.push_deja_du_jour` dit si c'est déjà fait. `push_essai` garde les essais (5 par heure glissante, `met_en_file_mon_essai_push`, `introuvable`, `quota` + `retry_after_s`) hors de la file : se désabonner puis se réabonner ne remet pas le compteur à zéro. `met_en_file_une_notification` est la porte de `popote_api` seul ; `private.met_en_file_push` n'est ouverte à aucun rôle d'API. `private.efface_les_donnees_push` efface aussi les essais. La prise, le classement et la purge : voir ci-dessous.

**La prise et la purge** (0191, plan push N3b) : `prend_les_pushs(limite)` (`popote_api` seul ; avec `prend_la_demonstration_budget`, **seules fonctions qui rendent une adresse**) abandonne les lignes dont l'échéance est passée, écarte (`dropped`) celles dont la session de l'abonné n'est plus active, puis prend les échues sans attendre celles qu'un autre travailleur tient (`skip locked`) : `sending`, un essai de plus, deux minutes pour répondre ; une prise expirée est reprise, sauf à la douzième prise (abandonnée : une ligne qui fait tomber le travailleur ne tourne pas jusqu'à son échéance). Elle rend l'adresse, les clés, les réglages de la personne par monde (`{monde: bool}`) et `ttl_restant_s` (au moins 1) : l'en-tête `TTL` d'une reprise est le temps restant. `classe_le_push(id, essai, état, statut, retry_after_s)` (`essai` est le numéro d'essai rendu par la prise : une prise qu'une autre a reprise depuis rend `perimee` et ne touche rien ; même règle pour `rend_le_push(id, essai)` et `differe_le_push(id, essai, instant)`) : `sent`, `retry` (60, 300, 1800, 7200 s selon l'essai, au moins ce que le service demande, 86 400 s au plus ; `abandoned` si l'échéance ne le permet plus), `abandoned`, `dropped` ; une ligne déjà classée ne bouge plus. `rend_le_push` rend l'essai d'une ligne prise mais non commencée, `differe_le_push` la repousse (heures calmes : l'échéance suit le même décalage, 7 jours d'ici au plus et jamais plus de 7 jours après la création ; une ligne échue n'est pas reportée), `efface_l_abonnement_push` retire un abonnement que le service a refusé. `push_en_retard()` : `due`, `overdue` (plus de 5 minutes), `abandoned_24h`, `dropped_24h`. La colonne `ended_at` dit quand une ligne est devenue terminale (contrainte : posée si et seulement si l'état est terminal). `private.purge_push_outbox()` (nuit, 03 h 41 UTC, `pg_cron` si présent) : `sent` 3 jours, `abandoned` et `dropped` 30 jours, essais 1 jour, abonnements dont la session est échue.

**La démonstration du Budget** (0525, Budget cœur C14, le faux déclencheur de l'essai) : `prend_la_demonstration_budget(personne, démonstration)` (`popote_api` seul) écrit, pour chaque abonnement en service de la personne (session ni fermée ni échue) et chaque type `budget_*` du registre, une ligne déjà prise (`sending`, premier essai, deux minutes, échéance dans une heure, `dedupe_key` `demonstration:<uuid>`), et la rend comme `prend_les_pushs` (adresse, clés, `ttl_restant_s`). Rejouée avec la même démonstration, elle ne rend rien. Une ligne que la route n'a pas classée est reprise par la passe, qui relit sa condition (fausse) et l'écarte.

**L'écran Notifications** (0296, Foyer et réglages G11) : deux lectures `security definer` cadrées sur `auth.uid()`, à `authenticated` seul. `public.mon_etat_d_appareil(p_session)` rend `activated` (les abonnements de la personne dont la session est active : une session échue garde le sien jusqu'à la purge sans plus rien recevoir) et `subscription_id`, celui de la session donnée (nul sinon). `public.mes_derniers_envois(p_subscription)` rend, pour un abonnement de la personne, les lignes `sent` des trois derniers jours (`[{sent_at, kind}]`, le plus récent d'abord, 50 au plus) et `null` pour un abonnement inconnu ou d'une autre personne. Ni adresse, ni clé, ni texte. Retour arrière : en tête de la migration.

**La condition, les paramètres et l'arrivée** (0297, Foyer et réglages G12) : `private.push_registre_sql (kind, condition_fn, parametres_fn)` inscrit, par type, le **nom** de deux fonctions de `private` de signature `(uuid, text)` (la personne et la clé de dédoublonnage de la ligne) : la condition rend un booléen, les paramètres un `jsonb`. Le déclencheur d'inscription refuse un nom sans schéma, hors de `private`, d'une autre signature ou d'un autre type rendu, et range la forme canonique (`regproc`). `push_condition_vraie(id)` (`popote_api` seul) exécute la condition inscrite, juste avant l'envoi : vrai pour un type sans condition, faux pour une ligne disparue ou une condition qui rend `null`. `push_parametres(id)` (`popote_api` seul) exécute la fonction des paramètres et n'en garde que `prenom` (premier mot, 40 signes, `rappel_prenom`), `plat` (80 signes) et `jours` (entier de 1 à 7), sans contrôles ni caractères invisibles ; rien n'est écrit, `push_outbox` n'a toujours aucune colonne de contenu. Aucune fonction ne reçoit un nom : seulement l'identifiant d'une ligne. Le déclencheur `user_profile_arrivee` (AFTER INSERT) met en file `household_member_joined` (clé `arrivee:<personne>`, 24 h) pour les **autres** membres du foyer ; une mise en file qui échoue écrit un avertissement (le code d'erreur seul) et laisse l'entrée dans le foyer réussir.

**La relance des journées** (0298, Foyer et réglages G12b) : `private.jours_vides(personne, aujourd_hui)` rend les jours, parmi les 7 qui précèdent aujourd'hui (aujourd'hui exclu), où la personne n'a **rien dit** dans son foyer actuel : ni repas `mange` ou `saute`, ni extra hors du plan (`planifie` faux), ni « je ne sais plus » (`catchup_skipped`), ni « je ne note pas ce jour » (`day_not_noted`) ; une prévision (repas `prevu`, « pas là », extra planifié) ne compte pas, et aucun jour n'est avant l'arrivée au foyer, la création du profil lue à Paris (pas `entre_le`, le premier mois du Budget, qui vaut le 1er du mois suivant pour un invité : 0896). `private.planifie_la_relance_des_journees()` (`pg_cron`, 08 h et 09 h UTC : une seule des deux tombe à 10 h de Paris, `private.envoi_de_la_relance`) met en file `day_reminder` pour chaque personne abonnée qui a un jour vide : envoi à 10 h, échéance à 22 h de Paris, clé `jour:<date de Paris>` (une par jour et par appareil). Inscrit au registre de 0297 : la condition (`private.push_condition_relance_des_journees`) tombe dès qu'il ne reste plus de jour vide le jour de la clé ; les paramètres (`private.push_parametres_relance_des_journees`) disent le prénom, le nombre de jours vides et la forme du texte (`hier`, `un_autre_jour`, `plusieurs`). La borne des paramètres accepte désormais `forme`, à ces trois valeurs seulement.

**Les rappels du frigo et de la semaine** (0461, Semaine et Frigo W20) : trois planifications `pg_cron`, chacune aux deux heures UTC qui peuvent être la bonne heure de Paris (`private.heure_pile_a_paris(instant, heure)` rend l'heure pile, ou rien hors de l'heure demandée), mettent en file pour chaque personne abonnée dont l'état le demande à cet instant, avec la clé `jour:<date de Paris>` (une par jour et par appareil) : `fridge_take_out` (`private.planifie_le_rappel_a_sortir()`, 17 h et 18 h UTC ; la veille à 19 h, jusqu'à 22 h, à chaque membre d'un foyer dont `private.parts_a_sortir` n'est pas vide), `fridge_last_day` (`private.planifie_le_rappel_du_dernier_jour()`, 7 h et 8 h UTC ; à 9 h, jusqu'à 21 h, à chaque membre d'un foyer dont `private.parts_a_manger_aujourdhui` n'est pas vide), `week_empty` (`private.planifie_le_rappel_de_la_semaine_vide()`, le dimanche à 16 h et 17 h UTC ; à 18 h, jusqu'à 22 h, à la personne qui n'a rien de prévu les trois jours suivants d'après `private.repas_effectifs`, « Resto », « pas là » et repas noté comptant comme prévus, quand le foyer garde une part bonne et libre). Les états sont `private.a_des_parts_a_sortir(foyer, instant)`, `private.a_une_part_a_son_dernier_jour(foyer, instant)` et `private.a_une_semaine_vide(personne, instant)`. Inscrits au registre de 0297 : les conditions (`private.push_condition_rappel_a_sortir`, `…_rappel_du_dernier_jour`, `…_rappel_de_la_semaine_vide`) relisent l'état à l'heure de `public.maintenant()` ; les paramètres disent le prénom et, pour le frigo, le nom court du plat (le repas le plus proche, ou la plus ancienne part du dernier jour).

**Les notifications des virements du Budget** (0440, Budget cœur C11b, c, d, h) : quatre types inscrits au registre de 0297, sous le seul interrupteur `budget`. `private.budget_notifie(type, personne, clé, durée)` est le garde commun : il ne met en file que pour une personne qui a une place d'un budget posé, avec un envoi immédiat (`now()`). L'état d'un virement est celui de l'écran (`private.budget_virements_lus`, par `private.budget_etats_des_virements`) : ni place sans personne, ni part à confirmer, ni virement de 0 €. `budget_transfer_due` (le jour de préparation à 9 h de Paris, `private.budget_rappel_virement_a_preparer`, clé = le mois suivant `AAAA-MM`, virement `to_pay`) ; `budget_transfer_late` (le 6 à 9 h, `private.budget_rappel_virement_en_retard`, clé = le mois, virement `late`) ; `budget_transfer_nudge` (mis en file par `budget_rappelle_le_virement` dans sa transaction, pour l'autre, clé `jour:<date de Paris>` ; la condition tombe dès que le virement rappelé ce jour-là est reçu ou annoncé) ; `budget_partner_transferred` (de 9 h à 21 h, `private.budget_rappel_l_autre_a_vire`, pour qui n'a pas viré quand l'autre a viré, sur le mois que montrent les virements, clé `<personne>:<AAAA-MM>`). Les textes ne disent que le prénom de l'autre membre (`private.push_parametres_budget_l_autre`, lu dans `user_profile`), jamais un montant.

**Les autres notifications du Budget** (0441, Budget cœur C11a, e, f, g, i) : cinq types de plus au registre, par le même garde. `budget_share_to_confirm` (déclencheur `budget_plan_part_a_confirmer` quand le plan passe à `posed`, pour chaque autre place occupée sans « D'accord », clé `<place>:<version>` ; la condition tombe dès la part acceptée) ; `budget_to_sort` (le crochet `private.budget_apres_classement`, après une lecture du soir réussie ou sa reprise jusqu'à 3 h : le joint prévient chaque membre, un perso son titulaire, s'il a des opérations à ranger selon les comptes de l'écran, `private.budget_a_ranger_de` ; clé `<personne>:<jour du soir>`, le jour commençant à 21 h de Paris ; l'heure calme l'abandonne) ; `budget_bank_access` (à 9 h de Paris, `private.budget_rappel_acces_banque`, sept jours avant la fin d'un accord vivant et le jour même, pour qui l'a donné, clé `<accord>:7j` ou `:0j` ; sans interrupteur, rangée sous `budget` ; la condition tombe dès l'accord renouvelé) ; `budget_month_review` (le 1er, `private.budget_rappel_point_du_mois`, dès que `private.budget_point_du` rend le mois d'avant et tant qu'il n'est pas validé, pour chaque membre, clé `<foyer>:<AAAA-MM>`) ; `budget_proposal` (déclencheur `budget_proposal_a_l_autre` à l'ouverture d'une proposition, pour l'autre place occupée, clé `<place>:<proposition>` ; la condition tombe dès la proposition close). Les déclencheurs et le crochet ne lèvent jamais : un échec de mise en file laisse un avertissement et ne défait pas l'écriture.

## Le quota de l'assistant (migration 0310, plan 0.5 IA I4a)

`ia_quota (portee, household_id, person_id, debut, consomme_microusd, reserve_microusd)` : une ligne d'agrégat par portée (`global_mois`, `foyer_mois`, `foyer_jour`, `personne_jour`) et par fenêtre (jour et mois de 6 h, Paris), unique `nulls not distinct`. `ia_reservation` : un pire cas réservé avant un appel payant, réglé (`reglee`) ou imputé en entier au bout de 5 minutes (`expiree`), avec la version du taux ; pas de clé étrangère vers le foyer (une réservation d'un foyer supprimé doit encore rendre la réserve globale), `person_id` mis à `null` au départ. `ia_taux_change (version, usd_par_eur, valable_depuis)` : ajout seulement. Aucun droit de table, RLS forcée ; la politique `instance_setting_read` cache désormais `ia_solde_prepaye_microusd` aux membres ; `private.ia_reserve` et `private.ia_regle` sont à `popote_api` seul, qui a `usage` sur `private` pour elles ; `private.ia_reserve_expirees` n'est qu'à pg_cron. Réglages : `assistant_actif`, `ia_paliers_coupes`, `ia_plafond_jour_microusd`, `ia_plafond_foyer_max_eur`, `ia_solde_prepaye_microusd`, `ia_seuil_jaune_pct`. Le détail : [ia.md](ia.md#le-quota-de-dépense).

## La trace des appels de l'assistant (migration 0311, plan 0.5 IA I4d)

`ia_appel` : une ligne par appel du routeur, des identifiants et des nombres seulement (liste de colonnes fermée, textes au motif d'un identifiant) ; `palier` est généré depuis `maillon_servi` ; `person_id` mis à `null` au départ (`private.efface_ia_appel`) et à la suppression du compte ; purgée après 90 jours (`private.ia_appel_purge`, pg_cron). Aucun droit de table, RLS forcée ; `private.ia_trace_appel` à `popote_api` seul. Vues `ia_cout_par_noeud` et `ia_repli_total` (`security_invoker`, aucun droit). Le détail : [ia.md](ia.md#la-trace-des-appels).

## Les compteurs de maillon de l'assistant (migration 0312, plan 0.5 IA I4c)

`ia_config_miroir` (une ligne : version et empreinte de la configuration publiée), `ia_chaine_maillon` (tâche,
rang, maillon, niveau, variante, pire cas en µ$) et `ia_maillon_limite` (maillon ou palier, unité, fenêtre,
plafond) : le miroir de `llm-config.yaml`, remplacé d'un coup par `private.ia_publie_les_chaines`.
`ia_maillon_etat` (`ok`, `repos`, `epuise`, `retire`, jusqu'à quand, motif), `ia_maillon_conso` (réservé et
consommé par maillon ou palier, unité, fenêtre et début, avec la source du dernier recalage) et
`ia_maillon_reservation` (le pire cas réservé, imputé en entier après 3 minutes par `private.ia_maillon_expire`,
pg_cron). Aucune colonne de personne ni de foyer. Aucun droit de table, RLS forcée ; `ia_publie_les_chaines`,
`ia_maillon_reserve`, `ia_maillon_regle`, `ia_maillon_recale` et `ia_maillon_marque` à `popote_api` seul. Le
détail : [ia.md](ia.md#les-compteurs-de-maillon).

## Le routeur de l'assistant (migration 0313, plan 0.5 IA I17b)

Aucune table. `private.ia_route_etat(maillons, lignes)` lit en une fois l'état et la marge de chaque maillon,
la fin de son jour, l'heure de la base, les paliers et maillons coupés (`ia_paliers_coupes`, refusé s'il est
illisible) et celles des lignes datées demandées qui sont posées à une date passée.
`private.ia_maillon_retablit(maillon)` remet à `ok` un maillon dont le repos ou l'épuisement est échu ;
`private.ia_solde_nul()` met le solde prépayé à zéro sur un `402`. Les trois à `popote_api` seul. Le détail :
[ia.md](ia.md#le-routeur).

## Le cache de résultats de l'assistant (migration 0314, plan 0.5 IA I17c)

`ia_cache_resultat (household_id, cle, person_id, tache, maillon, mode, resultat, empreinte, cree_le,
valide_le, expire_le)` : une lecture déterministe rendue par le modèle, par foyer et par clé SHA-256 (jamais
l'entrée : ni page, ni image, ni texte) ; 10 minutes, 30 jours une fois validée (au nom de qui valide, et
seulement si `empreinte` est celle de la lecture vue). Clés étrangères
vers le foyer et la personne en cascade ; `private.efface_ia_cache(personne)` pour le départ ;
`private.ia_cache_purge()` chaque heure (pg_cron). Aucun droit de table, RLS forcée ; `private.ia_cache_lit`,
`ia_cache_garde` et `ia_cache_valide` à `popote_api` seul, qui vérifient l'appartenance au foyer. Le détail :
[ia.md](ia.md#le-cache-de-résultats).

## Le réglage de modèle de l'assistant (migration 0315, plan 0.5 IA I17d)

`ia_reglage_modele (household_id, preset, premiers, modifie_par, modifie_le)` : le préréglage du foyer
(`econome`, `equilibre`, `qualite`) et, tâche par tâche, le premier maillon choisi (`premiers`, un objet
`{tâche: maillon}`, 64 tâches au plus). `ia_reglage_journal (household_id, person_id, avant, apres, cree_le)` :
une ligne par changement. Clés étrangères vers le foyer en cascade, vers la personne à null. Aucun droit de
table, RLS forcée. `public.ia_reglage_du_foyer()`, `ia_choisis_le_prereglage(preset)` et
`ia_choisis_le_premier(tâche, maillon)` à `authenticated`, mais sous la connexion de l'API seulement ;
`private.ia_reglage_lit(foyer, personne)` à `popote_api` (le routeur). Le détail :
[ia.md](ia.md#le-réglage-de-modèle-par-tâche).

## Les alertes de l'assistant (migration 0316, plan 0.5 IA I17g)

`ia_alerte (id, type, maillon, tache, depuis, resolue_le)` : une alerte, ouverte tant que `resolue_le` est
null ; une seule ouverte par type et par objet (`ia_alerte_ouverte`). Ni personne ni foyer. Aucun droit de
table, RLS forcée. `private.ia_alerte_leve` et `private.ia_surveille` à `popote_api` (le routeur) ;
`private.ia_recharge` et `private.ia_remet_le_maillon` au seul compte administrateur. Index
`ia_appel_tache` sur `ia_appel (tache, cree_le desc)` pour les 20 derniers appels d'une tâche. Le détail :
[ia.md](ia.md#les-alertes).

## L'état de l'assistant (migration 0317, plan 0.5 IA I2a)

Le checkpointer de LangGraph : `checkpoint_migrations`, `checkpoints`, `checkpoint_blobs`, `checkpoint_writes`,
la forme exacte d'`AsyncPostgresSaver` (versions 0 à 9 inscrites, `setup()` jamais appelé ;
`tests/integration/ia/test_ddl_checkpointer.py` détecte une dérive). Ni personne ni foyer : `thread_id` vaut
`<fil>.<génération>`. RLS forcée, droits et politique à `popote_api` seul (`checkpoint_migrations` en lecture).

`ia_fil (id, person_id, household_id, etat, jeton, bail_jusqu_a, generation, dernier_point_complet,
dernier_point_generation, cree_le, derniere_activite, expire_a)` : un fil de conversation (`libre`, `en_cours`,
`attente_validation`, `conclusion_due`), tenu par un bail de 90 secondes et un jeton ; il expire 30 jours après
sa dernière activité. `ia_tour (fil_id, id, person_id, empreinte, etat, issue, reponse, texte, repris, cree_le,
fini_le)` : un tour, clé d'idempotence `turn_id` ; un seul en cours par fil. `ia_bloc (id, fil_id, person_id,
version, genre, etat, charge, valide_possible, a_recomposer, resultat, jour_bloc, expire_a, cree_le,
modifie_le)` : une proposition à valider ; une seule en attente par fil, échue à minuit de Paris. Clés
étrangères vers le profil et le foyer en cascade, tours et blocs suivent leur fil. RLS forcée ; `select` par
colonnes à `authenticated` sur ses lignes (ni `jeton` ni `bail_jusqu_a`), aucune écriture directe. Les
fonctions de `private` `ia_cree_le_fil`, `ia_ouvre_tour`, `ia_renouvelle_le_bail`, `ia_cree_le_bloc`,
`ia_modifie_le_bloc`, `ia_prend_la_conclusion`, `ia_ferme_le_tour` et `ia_expire_les_blocs` à `popote_api`
seul. Le détail : [ia.md](ia.md#létat-en-base).

## L'effacement de l'assistant (migration 0318, plan 0.5 IA I2b)

`ia_effacement (fil_id, efface_le)` : le journal des fils effacés au départ d'une personne, gardé 35 jours pour
les effacer de nouveau après une restauration (`private.ia_reefface()`). RLS forcée, aucun droit. Le
déclencheur `user_profile_efface_l_ia` (`before delete`) appelle `private.efface_l_ia_de`, le répartiteur de
l'effacement de l'assistant. `private.ia_purge()` (cron `ia-purge`, 03:41 UTC) purge les fils échus, les points
de contrôle orphelins, les blocs à 7 jours, le message des tours à 2 jours et le journal. Toutes ces fonctions,
à personne. Le détail : [ia.md](ia.md#leffacement-et-la-purge).

## Le jugement des maillons de l'assistant (migration 0322, plan 0.5 IA I4b)

`ia_chaine_maillon` gagne `selectionnable`, `reduit`, `pire_cas_unites`, `lignes_requises` et `lignes_sante`
(nullables : la publication d'avant reste acceptée, sans jugement), publiés par `private.ia_publie_les_chaines`.
Le détail : [ia.md](ia.md#les-compteurs-de-maillon).

## La limite de l'assistant (migration 0323, plan 0.5 IA I4b)

Aucune table. `private.ia_etat_de_popote(foyer, instant)` juge la chaîne de `repondre_directe` (mode, cause,
retour, restes du jour et du mois) ; `private.disponibilite_de_popote` (X1) et `public.ia_limite()` (P9) la lisent
et ne lèvent jamais. Seule `ia_limite()` s'ouvre, à `authenticated`. Le détail :
[ia.md](ia.md#la-limite-de-lassistant).

## La mémoire longue de l'assistant (migration 0324, plan 0.5 IA I11a)

`ia_fait (id, household_id, person_id, portee, categorie, food_id, valeur, version, revoir_le, cree_le,
modifie_le)` : un fait validé par la personne. `portee` vaut `moi` (`person_id` posé) ou `foyer` (`person_id`
nul : le fait reste quand l'un des deux part). `categorie` : `aime`, `n_aime_pas`, `evite_par_gout` (objet
`food_id`, un aliment du catalogue), `habitude_de_repas`, `materiel`, `rythme` (objet `valeur`, d'une liste
fermée) ; contrainte `ia_fait_objet`, aucun texte libre, aucun prénom. Unique par foyer, personne, catégorie et
objet ; 60 faits au plus par personne et 60 pour le foyer (déclencheur `ia_fait_plafond`). RLS forcée ; `select`
par colonnes à `authenticated` sur ses faits et ceux de son foyer, aucune écriture directe.
`private.ia_enregistre_le_fait` (depuis la charge d'un bloc `fait`), à personne ; `private.ia_corrige_un_fait` et
`private.ia_supprime_un_fait`, à `popote_api` seul ; `private.ia_purge_les_faits()` (cron `ia-faits-revue`, 03:47
UTC), à personne. `ia_lit_contexte()` gagne `facts` et `facts_total`. Le détail :
[ia.md](ia.md#la-mémoire-longue).

## L'assistant dans l'export de la personne (migration 0325, plan 0.5 IA I11b)

Quatre fonctions de plus pour `GET /me/export`, aux règles de 0253 (`security definer`, cadrées par
`private.qui_exporte()`, `execute` à `authenticated` seul, sous la connexion de l'API seule, une page de 1 à 501
lignes) : `mon_export_assistant_fils`, `mon_export_assistant_faits`, `mon_export_assistant_usage` (clé `(cree_le,
id)`) et `mon_export_assistant_index()`. Elles prennent la personne avant toute lecture (`plpgsql`) : une table
vide refuse elle aussi un contexte sans personne. Un fil sort avec ses tours et ses blocs, et à côté de l'élément son
dernier point complet et sa génération, d'où l'API lit les messages et le résumé ; un fait « moi » avec le nom de son
aliment ; un appel sans identifiant. Fonctions neuves : compatible avec l'appli en ligne. Retour arrière : en tête de
la migration. Le détail : [ia.md](ia.md#lexport).

## « Ce n'est pas ça » (migration 0561, plan des évaluations de l'IA I14c)

`ia_retour` (un retour par tour : cause, accord, nœud et maillon retrouvés dans le chemin du tour, sans texte ni
clé vers le tour, qu'il survit) et `ia_retour_phrase` (la phrase et la réponse masquées, avec l'accord seulement ;
clés vers le retour et vers le tour, elle part avec l'un ou l'autre) : RLS forcée, aucun droit.
`private.ia_note_un_retour` à `popote_api` seul ; `private.ia_purge_les_retours()` (cron `ia-retours-purge`,
04:27 UTC : la phrase à 30 jours, le retour à 90) à personne ; `efface_l_ia_de` efface aussi ses retours.
`mon_export_assistant_retours` (clé `(cree_le, id)`) et la colonne `assistant_retours` de
`mon_export_assistant_index()`, aux règles de 0325. Tables et fonctions neuves, une colonne de plus à l'index :
compatible avec l'appli en ligne. Retour arrière : en tête de la migration. Le détail :
[ia.md](ia.md), « Ce n'est pas ça ».

## Les phrases gardées sortent vers le jeu privé (migration 0562, plan des évaluations de l'IA I14c)

`ia_phrase_sortie` : le registre, sans texte, des phrases que `ops/ia_exporte_les_retours.py` a sorties vers le
dossier du jeu privé (le fil, le tour, la personne, mise à null avec son profil, `sortie_le`, `a_retirer_le`) ;
sans clé vers le tour ni le retour, auxquels elle survit. RLS forcée, aucun droit. `private.ia_sort_les_phrases`
(inscrit et efface, rend les phrases au script) et `private.ia_retire_les_phrases()` (oublie ce qui doit quitter
le dossier, rend ce qui y reste) : à personne, sous le verrou consultatif `popote.ia_jeu_prive`.
`private.ia_retire_mon_accord` (`DELETE /assistant/retours/phrases`) à `popote_api` seul ; `ia_note_un_retour` et
`efface_l_ia_de` inscrivent la ligne à retirer. `mon_export_assistant_phrases` (clé `(sortie_le, tour_id)`) et la
colonne `assistant_phrases` de `mon_export_assistant_index()`, aux règles de 0325. Compatible avec l'appli en
ligne ; retour arrière en tête de la migration. Le détail : [ia.md](ia.md), « Ce n'est pas ça ».

## Les alertes du rapport de la semaine (migration 0563, plan des évaluations de l'IA I14c)

`ia_alerte` gagne `noeud` (un nom de nœud, l'objet de `retours_eleves` et de lui seul) et trois types que seul
le rapport de la semaine ouvre : `cout_projete_hors_plafond`, `fort_au_dela_de_sa_part` (sans objet) et
`retours_eleves`. La contrainte de l'objet (`ia_alerte_objet_check`, qui remplace `ia_alerte_check1`) et l'index
unique partiel `ia_alerte_ouverte` comptent le nœud ; `private.ia_alerte_leve` est récrite sur la nouvelle clé
(même signature, mêmes droits). `private.ia_alertes_de_la_semaine(p_cout, p_fort, p_noeuds)` résout celles des
trois types que la semaine ne justifie plus, ouvre les autres et rend `(ouverte, objet)` pour celles qui viennent
de s'ouvrir : à personne, le compte administrateur l'exécute (`ops/ia_rapport_hebdo.py`). Compatible avec
l'appli en ligne ; retour arrière en tête de la migration. Le détail : [ia.md](ia.md), « Le rapport de la
semaine ».

## La dérive d'un modèle et le propriétaire prévenu (migration 0583, plan 0.5 IA I17g)

`ia_alerte` gagne le type `modele_derive` (objet : le maillon, comme `maillon_retire`) ; ses deux contraintes
(`ia_alerte_type_check`, `ia_alerte_objet_check`) sont récrites. Index `ia_appel_maillon_demande` sur
`ia_appel (maillon_demande, cree_le desc)` pour les 100 derniers appels d'un maillon demandé.
`private.ia_surveille(tâche, maillon)` à `popote_api` : la surveillance de 0316, plus
`private.ia_derive_evalue(maillon)` (à personne) ; `ia_surveille(tâche)` reste jusqu'à la contraction. Le
déclencheur `ia_alerte_previent_le_proprietaire` (`after insert`, sur les types d'erreur ou critiques) met en file
`ai_balance_low` ou `ai_link_alert` pour `private.proprietaire`, clé `ia-alerte:<id>`. Compatible avec l'appli en
ligne ; retour arrière en tête de la migration. Le détail : [ia.md](ia.md#les-alertes).

## La validation d'un bloc de l'assistant (migration 0326, plan 0.5 IA I13b1)

`public.ia_valide_le_bloc(fil, bloc, version, action, jour, repas)` (`security definer`, `execute` à
`authenticated` seul) : la personne valide ou abandonne le bloc en attente de son fil, à la version qu'elle a vue.
Verrous de 0317 (foyer et personne `for key share`, fil, puis bloc `for update`), puis ceux de l'écriture. Un
`recapitulatif` s'écrit par `note_un_repas` sous l'identifiant du bloc, ses lignes traduites par
`private.ia_lignes_du_recapitulatif` (à personne) ; un `fait` par `private.ia_enregistre_le_fait`. Le bloc passe
`valide` avec `resultat` après l'écriture ; un repas qui a changé le fait passer à la version suivante avec
`a_recomposer`. Le fil libre ou en attente passe `conclusion_due`. Fonctions neuves : compatible avec l'appli en
ligne. Retour arrière : en tête de la migration. Le détail : [ia.md](ia.md#létat-en-base).

## Régler en parlant (migration 0542, plan Foyer et réglages G22)

Le genre de bloc `reglage` (`ia_bloc_genre_check`) : sa charge porte l'une des quatre actions de 0541, et `de`,
`a`, `effet` tels que la base les a rendus. `public.ia_recapitule_un_reglage(demande)` (`security definer`,
`execute` à `authenticated` seul) rend, pour `auth.uid()`, l'action complète avec `de`, `a` et `effet` : une
valeur que la personne n'a pas dite (un objectif, un repas) et le jour d'effet sont repris du réglage du moment ;
nul pour un objectif dont une valeur manque ou serait reprise hors des bornes ; `22023` pour une demande mal
formée. `ia_valide_le_bloc` applique un bloc `reglage` par `private.applique_un_reglage` avec l'identifiant du
bloc et son `de`, après le verrou du foyer puis de la personne ; `reglage_change` et `couleur_prise` le font
passer `a_recomposer` avec ce motif, sans rien écrire. Compatible avec l'appli en ligne (un genre neuf, une
fonction neuve, la validation des autres genres inchangée). Retour arrière : en tête de la migration.

## Noter le repas de l'autre membre (migration 0708, spec Semaine « Rattraper pour Léa »)

`ia_valide_le_bloc` note un `recapitulatif` par `note_un_repas_pour` pour le membre que sa charge nomme
(`person_id`, la personne qui parle quand il est absent ou nul) ; `note_un_repas_pour` vérifie qu'il est du
foyer, et un membre parti (`introuvable`) rend le bloc `a_recomposer` (`moment_change`) sans rien écrire. Le
`resultat` porte ce membre (`person_id`). Compatible avec l'appli en ligne (même signature, une charge sans
`person_id` se valide comme avant). Retour arrière : en tête de la migration.

## Le reste de la journée se note (migration 0709, plan Semaine et Frigo A-8)

Le bloc « reste de la journée » du détail d'un jour (0456) s'écrit : l'API reçoit `meal: "rest"`, rangé en
`collation`. `private.ecrit_un_repas` n'y admet que des aliments et des lignes libres (un plat, une part ou un
devenir : `cible_impossible`) ; chaque saisie est un ajout (`addition`) dans une case `mange` à 16 h (l'heure de la
collation de l'ancienne appli, `private.moment_du_repas`), ou maintenant si 16 h n'est pas passée. Une case laissée
`saute` ou `prevu` sans plat par l'ancienne appli devient `mange` ; `prevu` avec un plat, `repas_change`. La saisie
garde l'état d'avant (`prev_state`, `slot_created`) : `annule_une_saisie` rend la case, une fois vide, à cet état
(supprimée si la saisie l'avait posée). Les deux rendent `meal: "rest"`. `ia_valide_le_bloc` note un récapitulatif
dont la cible est `rest`. Compatible avec l'appli en ligne (mêmes signatures, le midi et le soir inchangés). Retour
arrière : en tête de la migration.

## Les vraies valeurs d'une ligne estimée (migration 0790, spec Semaine et Frigo § 6)

« estimé » → « Je les donne » sur le détail d'un jour : `public.donne_les_valeurs(ligne, version, kcal, protéines, …)`
(`security definer`, `authenticated` seul) remplace les kcal et les protéines d'une ligne libre notée par une saisie,
de soi ou de l'autre membre, jusqu'à 7 jours en arrière, aux bornes d'une ligne libre (0236) ; `meal_entry_line.estimated`
passe à faux et la version de la ligne monte ; sa quantité et son libellé restent. Un aliment connu garde les valeurs de
sa copie (`valeurs_connues`) ; une part ou une ligne de l'ancienne appli, `ligne_non_modifiable`. Les refus, la réponse
et les verrous sont ceux de `public.change_une_ligne` (0457), sans le stock. Retour arrière : en tête de la migration.

## Le mot tel qu'il est écrit (migration 0791, spec Foyer et réglages § 7)

« Ce que j'ai retenu » montrait « creme » là où le foyer avait écrit « Crème » : `household_term_food.word` garde le mot
tel que `public.cuisiner_choisit_un_aliment` l'a reçu la dernière fois, blancs (dont l'insécable) resserrés ; sa forme
comparable doit être `term` (contrainte), la clé ne change pas. `private.retenu_lit_ingredient_word` le rend
(`coalesce(word, term)` : un mot appris avant n'a pas d'écriture) et l'annulation d'un oubli le remet. Compatible avec
l'appli en ligne (une colonne nulle, les mêmes signatures, une clé de plus dans l'élément lu). Retour arrière : en tête
de la migration.

## Avancer en parlant (migration 0604, spec Budget § 9)

Les genres de bloc `depense` et `avance` (`ia_bloc_genre_check`) : leur charge porte ce que la personne voit et,
sous `demande`, la place, le jour et les lignes résolues que `public.budget_note_une_avance` (0212) écrira.
`public.ia_recapitule_une_avance(demande)` (`execute` à `authenticated` seul) résout pour `auth.uid()` le payeur
(`me` ou `other`, jamais une place) et chaque libellé en une seule charge à deux du foyer de la nature du genre,
puis note l'avance pour essai et l'annule : le refus, l'état et le virement d'après sont ceux que la validation
rendrait. `private.ia_virement_de_la_place` (à personne) lit ce virement. `ia_valide_le_bloc` note ces deux genres
avec l'identifiant du bloc, en retrait (`valider`) ou en remboursement (`rembourser`, `action_hors_liste` sur un
autre genre) ; un refus du Budget rend `avance_refusee` avec son motif et sa ligne, sans rien écrire. Compatible
avec l'appli en ligne (deux genres neufs, des fonctions neuves, la validation des autres genres inchangée).
Retour arrière : en tête de la migration.

## Le plafond de la voix de Popote (migration 0351, socle 0.6 J2)

`ia_voix_du_jour (household_id, debut_jour, dites)` : les réponses dites par la voix de Popote, par foyer et
par jour de l'assistant (6 h à 6 h, Paris), 8 au plus ; supprimée avec le foyer. Aucun droit de table, RLS
forcée. `private.ia_dit_une_reponse(foyer)` (`security definer`, à `popote_api` seul) compte une réponse si
le foyer n'a pas atteint 8 et rend vrai, sinon faux ; elle efface les jours passés. Hors de l'export : un
nombre, sans contenu. Table et fonction neuves : compatible avec l'appli en ligne. Retour arrière : en tête de
la migration. Le détail : [ia.md](ia.md#la-voix-de-popote).

## La saisie d'un repas (migration 0230, parcours « Aujourd'hui » A3)

| Objet | Ce qu'il porte |
|---|---|
| `meal_entry` | Une saisie : ce qu'un « Mangé » (`kind = 'meal'`) ou un « Ajouter » (`addition`) de la personne a écrit, l'unité de l'annulation. `id` créé par le client (le rejeu relit), `person_id` (cascade avec le profil), `day`, `meal` (`dejeuner`, `diner`), `version`, de quoi tout rendre (`portion_id`, `slot_created`, `prev_portion_id`, `prev_state`), `habit_id`, `finalisee`, `contenu` (SHA-256 du jour, du repas et des lignes), `cancelled_at`. Index unique partiel `meal_entry_un_repas_vivant` : **un repas noté vivant par personne, jour et repas** (la clé naturelle) ; les ajouts n'en ont pas. |
| `meal_entry` | Une saisie : ce qu'un « Mangé » (`kind = 'meal'`) ou un « Ajouter » (`addition`) de la personne a écrit, l'unité de l'annulation. `id` créé par le client (le rejeu relit ; l'`entry_id` des routes), `person_id` (cascade avec le profil), `day`, `meal` (`dejeuner`, `diner`), `version`, de quoi tout rendre (`portion_id`, `slot_created`, `prev_portion_id`, `prev_state`), `habit_id`, `finalisee`, `contenu` (SHA-256 du jour, du repas et des lignes), `cancelled_at`, `tombstone` (une pierre tombale : jamais rendue, 0237), `restored_planned` (posé par l'annulation : la case porte de nouveau un plat prévu, 0238), `lost_meals` (posé par l'annulation : les repas que ses parts mangées en plus ne reprennent pas, 0953), `portion_meals` (les repas prévus que sa part a quittés, `[{portion_id, person_id, day, meal, notice_id}]`, que l'annulation lui rend s'ils sont encore libres, 0989), `prev_portion_location` (où était la part prévue quand la saisie l'a quittée, lu par un déclencheur : l'annulation ne la rend qu'à cet endroit, 0863). Index unique partiel `meal_entry_un_repas_vivant` : **un repas noté vivant par personne, jour et repas** (la clé naturelle) ; les ajouts n'en ont pas. |
| `meal_entry_line` | Les extras qu'une saisie a écrits (`extra_id`, cascade avec l'extra), `estimated`, `item_index` (la place de la ligne dans l'envoi, 0 à 19, unique par saisie : 0236). Depuis 0456 (A-7) : `amount`, `unit` et `unit_g` (la quantité dite et les grammes d'une unité, tous trois ou aucun), `portion_id` (la part d'une ligne `chosen_portion`, sans clé étrangère) et `version` (1 à l'écriture). Aucune colonne n'est ajoutée à `meal_extra`, dont la RLS est au foyer. |
| `meal_slot_mange_par_personne` | Index partiel `(user_profile_id, day) where state = 'mange'` : la journée et la série d'une personne. |

**RLS par personne** (données de santé au sens large) : la personne lit ses saisies et leurs lignes, l'autre membre du foyer
rien. `authenticated` n'a que `select` ; aucun rôle n'écrit : les fonctions `security definer` des écritures (A7, A8) seules.
Les gardes tiennent quel que soit le rôle (`42501`) : l'identité d'une saisie est figée ; la fonction d'écriture la finalise tant
que `finalisee` est faux, puis tout est figé (une part qui disparaît met seulement sa colonne à nul) ; l'annulation ne se pose
qu'une fois, sur une saisie finalisée, avec `version + 1`. Une ligne ne porte qu'un extra de la case de sa saisie (`23514`).
`export_my_data()` rend les saisies de la personne avec leurs lignes (`meal_entries`). Retour arrière : en tête de la migration.
**0243** greffe la même section sur la copie de départ (`private.export_de_la_personne`, section `meal_entry`) : les saisies
partent avec le profil.

**0286** (plan Semaine et Frigo, W13, A-1, A-2, A-8) : `noted_by` (qui a noté : la personne ou un membre de son foyer ; nul quand
ce profil part, figé sinon), `kind` gagne `nothing` (« rien mangé », un repas noté comme `meal`, annulable ; l'index
`meal_entry_un_repas_vivant` les compte tous deux), `meal` gagne `collation` (rien n'y écrit encore). La RLS reste par personne :
qui note pour l'autre ne lit pas ses saisies.

## Noter et annuler pour un membre du foyer (migration 0286, plan Semaine et Frigo W13, A-1, A-2)

`private.ecrit_un_repas(p_for, p_by, …)` est le corps de `note_un_repas` pour la personne visée `p_for`, membre du foyer de
`p_by` (sinon `introuvable`) : son verrou de repas, ses parts, sa case, son « déjà noté » ; l'habitude reprise est celle de
`p_by` ; un rejeu exige la même personne et le même auteur. `security invoker`, fermée à tout rôle. A-1 : une part à jeter ne se
mange pas (`part_non_eligible`) : `planned_dish` la refuse sauf sur le repas passé où elle était prévue, `stock_dish` ne la
choisit jamais et refuse quand le plat n'a plus qu'elles. `public.note_un_repas` en devient l'enveloppe (`p_for = p_by = moi`) ;
`public.note_un_repas_pour(p_person, …)` note pour un membre (`security definer`, `authenticated` seul) ; le morceau
d'« Aujourd'hui » rendu est celui de qui note. `public.annule_une_saisie` annule aussi la saisie d'un membre du foyer ; une
saisie d'un autre foyer reste `saisie_introuvable`. Le repas mangé se défait par `private.rend_le_repas_mange` (fermée à tout
rôle), le cœur de `annule_mange` (0129), qui garde sa garde « ma case ».

## Rattraper un repas (migration 0287, plan Semaine et Frigo W13, MS7b)

`public.repas_a_rattraper_de(p_person, p_day, p_meal)` rend les cartes de rattrapage d'un membre du foyer (soi par défaut ; une autre
personne : `introuvable`) : les repas de `private.repas_a_rattraper` (0273), du plus ancien au plus récent, chacun avec ce
qui était prévu (`kind` : `planned_portion`, `planned_other`, `away`, `empty`), le plat et la part d'origine (`to_discard`,
`still_there`). Avec `p_day` et `p_meal` (0887, donnés ensemble), la carte de ce seul repas s'il est encore à noter, même
passé par « je ne sais plus » (les bornes des cartes : 7 jours, l'arrivée, le jour marqué), ou aucune : le détail du jour
le note encore. `public.rattrape_un_repas(p_op, p_person, p_day, p_meal, p_slot_version, p_answer)` répond à une carte, pour
soi ou un membre du foyer, à la version lue de la case : `eaten_planned` écrit par `private.ecrit_un_repas` (0286) la part
d'origine si elle est encore là, même à jeter (B2), sinon une part libre et bonne du même plat posée sur la case, sinon
`plus_de_part` ; `nothing` écrit une saisie `nothing` et saute la case, la part bonne du frigo attendant son devenir
(`part_fate_pending`, D20) ; `skip` pose `catchup_skipped`. L'opération (`week_operation`, sorte `catch_up`) est la trace du
rejeu. Verrous : le repas de la personne, les parts triées, la case (l'ordre de 0272). `private.jour_complet` (fermée) dit si
les deux repas du jour sont notés. Les deux fonctions publiques sont `security definer`, `authenticated` **seul** ; statut
rendu, les refus `semaine_changee`, `repas_note` et `plus_de_part` portent la semaine relue. Retour arrière : en tête de la
migration.

## Le devenir d'une part prévue qu'on ne mange pas (migration 0288, plan Semaine et Frigo W13c1, D20)

Un repas noté « autre chose » ou « rien » qui portait une part bonne du frigo (ou sortie) ne décide jamais seul de son sort :
`private.decide_du_devenir` (fermée à tout rôle) suit la réponse donnée. `fridge` la laisse libre, sa date inchangée, et rend
l'offre du premier repas vide de la personne avant cette date ; `freezer` suit les règles de « Congeler » (0284 : refusé avec sa
raison, `taken_out` pour une part déjà sortie) ; `trash` la jette. Sans réponse, la part attend dans `part_fate_pending`,
réservée sans limite de jour ; une part congelée n'a pas de question, une part à jeter est déliée. `private.ecrit_un_repas`,
`public.note_un_repas_pour` et `public.rattrape_un_repas` (« Rien » seulement) gagnent `p_part_fate` ; un congélateur refusé
n'écrit rien (`devenir_non_eligible`, ou `part_non_eligible` au rattrapage, avec les parts relues). Les anciennes signatures
en deviennent les enveloppes, sans devenir. `public.annule_une_saisie` efface aussi l'attente de la part rendue à sa case.
`public.repond_a_une_part(p_op, p_portion, p_version, p_fate)` répond plus tard (`security definer`, `authenticated` seul) :
rejeu par `week_operation` (sorte `part_fate`) ; verrous : le repas qui attendait, puis la part ; l'attente relue sous verrou
(sinon `parts_changees`) ; une part d'un autre foyer ou inconnue : `introuvable`. Retour arrière : en tête de la migration.

## Le jour qu'on ne note pas, les parts prises (migration 0289, plan Semaine et Frigo W13c2, W13c3, D21, D22)

`public.marque_un_jour(p_day, p_marked)` (`security definer`, `authenticated` seul) écrit ou efface la ligne
`day_not_noted` de la personne connectée, et d'elle seule, d'aujourd'hui à 7 jours en arrière (sinon `cible_impossible`) :
le jour sort des cartes de rattrapage, de la bulle 4 et des relances, sans devenir complet (`private.jour_complet` l'ignore).
Rejouer ne change rien (`already_done`). `private.jours_a_renseigner(p_person, p_now)` (fermée à tout rôle) rend les jours
des 7 derniers, aujourd'hui exclu, où un repas reste à noter (`needs_noting` : pas avant l'arrivée au foyer, 0896) : la
condition de la relance « Jour à renseigner » du plan Foyer. `private.prend_la_part_des_autres` (fermée), appelée par
`private.ecrit_un_repas` sur la part qu'il mange, la retire des autres repas prévus qui la portaient encore, passés compris ;
un repas perdu d'un autre membre reçoit une `portion_taken_notice` (bulle `part_taken`), sans notification. La part est déjà
verrouillée quand les cases la lâchent : l'ordre de 0272. `public.lit_les_parts_prises(p_ids)` (`authenticated` seul, 1 à
50 avis sans doublon) les marque lus ; un avis qui n'est pas à la personne : `introuvable`, et rien n'est lu. Retour
arrière : en tête de la migration.

## Manger une part en plus d'un repas (migration 0450, plan Semaine et Frigo W14b, D23)

| Table | Rôle |
|---|---|
| `meal_entry_portion` | Les parts qu'une saisie a mangées en plus : `entry_id` (cascade avec la saisie), `portion_id` (cascade avec la part), `before` (lieu, état et dates d'avant, de quoi la rendre), `version_after` (la version de la part juste après la saisie : l'annulation ne rend qu'une part restée telle), `meals` (les repas prévus que la part a quittés, `[{person_id, day, meal, notice_id}]`, que l'annulation lui rend s'ils sont encore libres, 0953). Clé (`entry_id`, `portion_id`). RLS forcée, aucun droit : seules les fonctions l'écrivent et la lisent. |

Une ligne `chosen_portion` (`{portion_id, portion_version, expired_ok}`, `private.ligne_de_repas`) mange une part du foyer
en plus de ce que le repas prévoit : `private.ecrit_un_repas` la verrouille avec les autres, dans l'ordre des
identifiants, puis refuse une part disparue (`part_plus_disponible`), d'une autre version (`parts_changees`) ou qui ne se
mange pas (`part_non_eligible` avec `parts` : déjà mangée, jetée, ou à jeter sans `expired_ok` sur un repas passé). Sur un
repas prévu, la case reste prévue (`kind = 'addition'`) ; sinon la saisie note le repas. Une part du congélateur sort au
frigo, la part devient `mangee`, sa question de devenir tombe, et `private.prend_la_part_des_autres` la retire des repas
qui la portaient : il rend ces repas perdus (`lost_meals`), et `private.offres_de_remplacement` (fermée) propose, pour
chacun encore à venir, une part libre du même plat d'abord, du frigo d'abord, avant sa date ; depuis 0466, chaque offre
porte le plat de la part offerte (`dish_id`, `short_name` par `private.nom_court`). `public.annule_une_saisie`
rend chaque part à son état d'avant (« sortie » si elle venait du congélateur), ou refuse `part_plus_disponible` si elle a
changé depuis ; les repas perdus ne reviennent pas. Retour arrière : en tête de la migration.

## En manger une depuis la fiche d'un plat (migration 0451, plan Semaine et Frigo W15c)

`public.mange_des_parts` (`security definer`, `authenticated`) mange des parts choisies d'un plat, chacune à sa version
lue, au repas montré à l'écran de qui appelle : une enveloppe de `private.ecrit_un_repas`, qui gagne le drapeau
`p_replaces_planned` (faux par défaut, ses autres appelants inchangés). Avec lui, les parts remplacent le plat prévu
(spec § 9) : la case devient `mange` sans part, les parts sont des extras du repas, et la part prévue prend `part_fate`
ou attend sa réponse (D20) ; choisie elle-même, elle est mangée. Sur un repas déjà noté, la saisie s'y ajoute
(`addition`). L'enveloppe refuse un plat sans part du foyer (`introuvable`) et une part hors du plat ou du foyer
(`parts_changees`), avant tout verrou ; elle traduit `part_plus_disponible` en `parts_changees` et
`devenir_non_eligible` en `part_non_eligible`, et joint la fiche relue (`dish`, `public.plat_detail`) à toute réponse
hors `donnees_invalides`, `cible_impossible` et `identifiant_deja_utilise`. `public.annule_une_saisie` rend les parts et
le plat prévu. Retour arrière : en tête de la migration.

## Ranger des produits (migration 0452, plan Semaine et Frigo W16a)

`stock_item` gagne `version` (montée par `stock_item_zz_version` à chaque changement de ce que le client lit),
`thawed_on` (le jour où le produit a quitté le congélateur, qui interdit de le recongeler) et `aliment_id` (l'aliment
du foyer au même nom comparable, posé par `stock_item_aliment` d'où que la ligne vienne et suivi par
`aliment_lie_les_produits` quand un aliment est appris ou renommé). Aucune des trois ne s'écrit par un client.

`public.range_des_produits(p_batch, p_items)` (`security definer`, `authenticated`) écrit un lot de 1 à 50 articles,
tout ou rien : des plats tout prêts (`dish` : des parts `achete` cuisinées aujourd'hui, bonnes jusqu'à la date donnée,
sinon quatre jours au frigo ou 90 au congélateur), des produits (`product`), et des changements de stock
(`stock_change` : `set`, `add`, `remove` ou `finish`) sur un produit à la version lue. `private.article_de_rangement`
normalise chaque article, clés exactes. Un produit absent, d'un autre foyer ou d'une autre version refuse tout le lot
(`produit_change`, avec les trois lieux relus) ; un produit fini ou ramené à rien est supprimé et proposé aux courses
(`shopping_offers`). Une date d'emballage est inclusive : `expires_at` est le lendemain à 0 h, Paris. Le lot se rejoue
par son identifiant (`week_operation` de genre `stock_batch`, comparé à l'empreinte des articles normalisés) ; un
identifiant de plat ou de produit déjà pris, dans quelque foyer que ce soit, le refuse (`identifiant_deja_utilise`).
`public.frigo_etat` rend la version de chaque produit ; ses trois lieux (`private.lieux_du_frigo`) sont aussi la réponse
du lot. Retour arrière : en tête de la migration.

## La feuille d'un produit (migration 0453, plan Semaine et Frigo W16b)

`public.produit_detail(p_product)` rend la feuille d'un produit du foyer (`private.fiche_du_produit` : lieu, quantité,
unité, date, `to_check` quand elle est passée, `freezable` tant qu'il n'a jamais été décongelé), nulle sinon.
`public.change_un_produit(p_product, p_version, p_changes)` change, sous verrou et à la version lue, le nom (depuis
0467, lu comme au rangement ; le lien à « Nos produits » le suit), la quantité, l'unité, le lieu ou la date
(`private.changement_de_produit` lit les clés données, une au moins) : au congélateur,
bon 90 jours ; hors du congélateur, `thawed_on` du jour et à manger le lendemain au plus tard ; un produit décongelé ne
retourne pas au congélateur (`recongelation_interdite`) ; une date donnée prime. Une version périmée rend la feuille à
jour (`version_perimee`).

« Fini » (`public.fini_un_produit(p_finish, p_product)`) supprime le produit et en garde la ligne entière dans
`product_finish` (aucun droit aux rôles applicatifs, RLS forcée) ; le même identifiant rejoue la réponse, pris pour un
autre produit ou par une autre personne il est refusé (`identifiant_deja_utilise`). `public.annule_un_fini` remet la
ligne dans les 30 s (`private.fenetre_annuler_un_geste`), avec son identifiant et une version de plus : le déclencheur
de version garde celle qu'on donne quand `popote.produit` vaut `rendu`, le temps de cette seule insertion. Une course ou
un aliment de référence supprimé entre-temps ne revient pas avec lui. `private.purge_des_fins` efface les « Fini » de
plus de 24 h (tâche `pg_cron` `fins-purge`) ; l'export de la personne les rend sous `product_finishes`. Retour
arrière : en tête de la migration.

## Le stock suit la saisie (migration 0454, plan Semaine et Frigo W16c)

Chaque ligne `food` que `private.ecrit_un_repas` écrit prend sa quantité aux produits du foyer liés au même aliment,
dans les trois lieux, la date la plus proche d'abord (`private.suit_le_stock`) : dans l'unité du produit, la même (un
mot, sans casse, accent ni pluriel), entre g et kg ou ml, cl et l (`private.convertit`), ou par le poids de la ligne vers
un produit compté en masse. Un produit sans quantité ne compte pas ; à zéro, la ligne du produit part ; jamais sous zéro,
et la saisie n'est jamais refusée. La réponse porte `pantry` (`none`, `followed`, ou `untouched` quand une ligne n'a pas
pu suivre) ; le rejeu rend `pantry: null`. Chaque prise est gardée dans `meal_line_stock` (le produit d'avant entier,
la quantité prise dans son unité ; aucun droit aux rôles applicatifs, RLS forcée) ; `public.annule_une_saisie` la rend
(`private.rend_le_stock`) : un produit encore là reçoit ce qui a été pris s'il se compte dans une unité convertible, un
produit vidé par une prise revient avec son identifiant et une version de plus, un produit dit « Fini » ne revient pas.
Les produits sont verrouillés ensemble, dans l'ordre de leurs identifiants, après le repas, ses parts, sa case et sa
saisie. `private.purge_des_prises_de_stock` efface les prises de plus de 8 jours (tâche `pg_cron`
`prises-de-stock-purge`) ; l'export de la personne rend les siennes sous `meal_line_stocks`. Retour arrière : en tête
de la migration.

## Le détail d'un jour (migration 0456, plan Semaine et Frigo W10)

`public.jour_detail(p_person, p_day)` (`security definer`, `authenticated` **seul**) rend ce que l'écran d'un jour
montre, pour soi ou pour l'autre membre du foyer courant (`private.peut_voir_les_valeurs_de`), nul sinon : les blocs
`lunch` et `dinner` (le repas, dans la forme d'une case de `semaine_etat`, et ses lignes) et `rest` (les lignes du
petit-déjeuner puis de la collation) ; chaque ligne est ce que `private.journee_calculee` compte (la part mangée du
repas, puis les extras dans l'ordre où ils ont été notés), avec `kind` (`portion`, `food`, `free`), `provenance`,
`quantity` (la quantité de la saisie, sinon les grammes de l'extra), ses valeurs, `entry_id` et `line_version` quand
elle vient d'une saisie (celle de l'autre membre se lit ici, jamais par la RLS), et `editable` (d'une saisie, jour
d'aujourd'hui − 7 ou après). Un repas noté « rien » porte `nothing_entry` (`id`, `version`) quand cette saisie est sa
dernière et que le jour se change encore (0880) : `annule_une_saisie` la retire. S'y ajoutent les jauges contre
l'objectif valable ce jour-là (aucune pour un jour à venir), `complete` et `marked` comme le bilan, `editable`, `future` et `server_now`. A-7 : `private.ecrit_un_repas` écrit la
quantité, la part et la version de chaque ligne ; les lignes déjà écrites ont reçu leur part (d'après
`meal_entry_portion`) ou les grammes de leur extra ; l'export de la personne porte ces champs. Retour arrière : en tête
de la migration.

## La journée, la série et le moment d'un repas (migration 0231, parcours « Aujourd'hui » A4)

Trois lectures dans `private`, que seul leur propriétaire exécute (la composition de l'écran, A5) :

| Fonction | Ce qu'elle rend |
|---|---|
| `journee_de(p_person, p_day)` | La règle R10 de l'ancienne appli à l'identique : sur les cases de la personne, la barquette si la case est `mange`, plus les extras notés (`planifie` faux) ou ceux d'une case `mange`. `energy` et `protein` arrondis une seule fois (demi vers le haut), les sommes exactes, et l'objectif courant de la personne (`goals_set` faux et objectifs nuls sans objectif). Une journée vide vaut 0. |
| `serie_de(p_person, p_day)` | `days` : les jours d'affilée où la personne a au moins une case notée, jusqu'à aujourd'hui, ou jusqu'à hier si aujourd'hui n'en a pas encore ; lecture bornée à 366 jours. `counts_today` : aujourd'hui en fait partie. Une case notée est `mange`, ou `saute` (« rien ») depuis 0455 (A-9) ; une case prévue ne compte jamais. |
| `moment_du_repas(p_day, p_meal)` | L'heure du repas à Paris (déjeuner 12 h, dîner 19 h), heure d'été comprise ; nul pour un autre repas. |

`journee_de` et `serie_de` ne rendent **aucune ligne** pour une autre personne que `auth.uid()` ni sans personne connectée, et
ne lisent que le foyer courant (comme la RLS de l'ancienne appli). Le filtre est écrit dans la fonction : la composition les
appelle en propriétaire, qui passe outre la RLS. Retour arrière : en tête de la migration.

## L'état des mondes : la semaine, le frigo et la chose à faire (migration 0232, parcours « Aujourd'hui » A5a)

Des lectures dans `private`, que seul leur propriétaire exécute (la composition de l'écran, 0233). Les mondes partagent la
signature `(p_person, p_household, p_now, p_day, p_meal)` et rendent un `jsonb` de codes et de nombres : un monde change de
règles en remplaçant sa fonction (`create or replace`, même signature), jamais l'écran. Le Budget a déjà la sienne (0169).

| Fonction | Ce qu'elle rend |
|---|---|
| `repas_de_l_api(p_meal)`, `repas_de_la_base(p_meal)` | La seule conversion SQL des repas : `dejeuner` ↔ `lunch`, `diner` ↔ `dinner` ; nul pour le petit-déjeuner, la collation ou un code inconnu. |
| `nom_court(p_label)` | Le nom court d'un plat : sans le « protéinée » final ni les espaces en trop, préposition gardée (« Pizza vietnamienne protéinée » → « Pizza vietnamienne », « Tarte aux pommes » reste ; 0897). Les mails de rappel en ont une copie (`_shared/rappels/texte.ts`). |
| `seuils_du_frigo()` | Retirée en 0460. Les seuils **provisoires** (C5) : sortir 24 h avant le repas, jeter une part décongelée dès son échéance. Aucune autre fonction ne les écrit. |
| `parts_du_frigo(p_household, p_now, p_day)` | Retirée en 0460. Les parts au frigo et au congélateur du foyer : le plat (la recette, ou le libellé sans recette), à jeter ou non, le premier repas prévu qui demande de la sortir. |
| `etat_monde_semaine(…)` | `upcoming` et les deux prochains repas prévus du foyer avec barquette, strictement après celui du moment (`day`, `meal` de l'API, `short_name`) ; à deux plats pour un repas, celui que le plus de personnes mangent, puis celui de la personne qui lit (1292), puis le libellé ; sinon `nothing_planned`. |
| `etat_monde_frigo(…)` | `state` (`empty`, `to_discard`, `to_take_out`, `ok`, dans cet ordre), `portions` (encore à manger, part sortie comprise, part à jeter exclue), `dishes`, `to_take_out`, `to_discard`, `single_dish` (`short_name`, `portions`) quand il n'y a qu'un plat et qu'aucune part à jeter n'est d'un autre plat (0886). |
| `chose_a_faire(…)` | La chose que la bulle propose, ou nul : `discard_thawed` (le plat dont des parts décongelées sont échues, `thawed_on` = le jour de Paris de la dernière décongélation écrite, sinon de la pose) avant toute autre chose, puis `take_out` (un plat à sortir pour le prochain repas, `for` = jour et repas). Ordre : priorité, échéance, identifiant de part ; 50 parts au plus. |

Seuls le déjeuner et le dîner comptent. « À sortir » ne vise qu'un repas d'aujourd'hui ou plus tard : une case restée
`prevu` un jour passé ne demande plus rien. Une part du frigo périmée sans avoir été décongelée n'est pas signalée (limite
provisoire, que le parcours du frigo reprendra). Le foyer passé en paramètre borne chaque lecture. Retour arrière : en tête
de la migration. 0459 remplace les quatre fournisseurs ; 0460 retire `seuils_du_frigo` et `parts_du_frigo`, restés sans
lecteur (sections 0459 et 0460, plus bas).

## L'écran « Aujourd'hui » en une lecture (migration 0233, parcours « Aujourd'hui » A5b)

`public.aujourdhui_etat(p_day, p_meal)` rend tout l'écran en un `jsonb` de codes et de nombres, par une seule requête :
`person` (`first_name`, `color_slot` = la couleur choisie, de 1 à 6, depuis 0303), `streak`, `meal_row`, `journey`, `chore`, `worlds`
(`week`, `fridge`, `budget` de 0169, `kitchen`) et `popote`. `security definer` (`private` est fermé aux clients, comme
`budget_etat`), `search_path = public, pg_temp`, exécutable par `authenticated` **seul** ; elle se borne à `auth.uid()` et à
son foyer, et rend nul sans l'un ou l'autre. Le jour et le repas (`dejeuner` ou `diner`, sinon `22023`) viennent de la route ;
l'instant est `public.maintenant()`, jamais un paramètre (B19).

| Fonction (`private`) | Ce qu'elle rend |
|---|---|
| `etats_de_session_en_cours()` | Les états de cycle **provisoires** qui font une session en cours (de `selection` à `dressage`). |
| `case_du_repas(p_person, p_household, p_day, p_meal)` | Retirée en 0460, sans lecteur depuis 0459. Toujours une ligne : `planned` (case `prevu` avec barquette), `eaten` (`mange` avec barquette), `other_noted` (`mange` sans barquette), sinon `nothing_planned` (aucune case, une case `prevu` sans barquette, une case `saute`) ; la case et sa barquette. |
| `etat_monde_cuisine(…)` | `in_progress` si un cycle du foyer est en cours ; sinon `suggest` (`highlight` vrai) quand ma case est `nothing_planned` et la semaine aussi ; sinon `new_session`. `suggested_day` : le prochain jour, aujourd'hui compris, du jour de semaine (Paris) de la dernière session, dimanche par défaut. |
| `disponibilite_de_popote(p_household, p_now)` | L'interface avec le plan IA, signature figée par un test : `(available, back_at)`. Depuis 0323, le verdict de `ia_etat_de_popote` pour le foyer de la personne connectée (`back_at` seulement au repos) ; un autre foyer ou une panne : indisponible. |
| `popote_disponible(p_household, p_now)` | La seule porte vers la précédente : sa première ligne ; `(true, null)` si elle n'en rend aucune ou lève (avertissement avec le seul code d'erreur). |

`meal_row` se lit sur la case de la personne, jamais sur celle de l'autre : `dish` (`name`, `short_name`, `image_id` =
la recette si elle a une photo, `portion_id`) vient de la barquette, ou pour `other_noted` du premier aliment noté ;
depuis 0752, une case `mange` dont la saisie vivante a posé une autre part que celle qu'elle portait (un plat du stock
noté à la place du plat prévu, ou sans rien de prévu) est `other_noted`, avec le plat de sa part ;
`last_entry` est la dernière saisie finalisée et non annulée de ce repas (`estimated` : une de ses lignes l'est, ou la part qu'elle a mangée, 0950 ; `portions` : ses lignes qui portent une part du frigo, mangée en plus, 0957).
`other_ate_planned` (`first_name`) est le seul fait de l'autre membre : quand mon plat est prévu, il a mangé à ce repas la
même recette, ou sans recette le même libellé. Retour arrière : en tête de la migration.

## La semaine en une lecture (migration 0274, Semaine et Frigo W7b)

`public.semaine_etat()` rend tout l'écran « Semaine » en un `jsonb` de codes, de nombres et de noms de plats, par une seule
requête, avec les mêmes gardes que `aujourdhui_etat` : `security definer`, `authenticated` **seul**, bornée à `auth.uid()`
et à son foyer, nulle sans l'un ou l'autre, l'instant de `public.maintenant()` (rendu dans `server_now`).

- `people` : les membres, `color_slot` = rang d'arrivée dans le foyer (l'ordre des cases et des cartes).
- `days` : 14 jours, de 7 jours avant aujourd'hui à 6 jours après ; `marked` : **mon** jour marqué « je ne note pas ce
  jour ». Chaque repas (`lunch`, `dinner`) dit s'il est passé (`private.fin_du_repas`), ses cases (une par membre, d'après
  `private.repas_effectifs` : `state`, `version`, `needs_noting`, `plan`, `set_by`, `skipped`) et ses cartes : les membres
  qui mangent le même plat avec la même étiquette font une carte (`from_other` : ceux dont la part a été dressée pour un
  autre). Étiquette : `eaten`, sinon pour une part congelée `to_take_out` (la veille) ou `still_frozen` (aujourd'hui),
  sinon `eat_today` (dernier jour, repas d'aujourd'hui pas passé), sinon `taken_out` (sortie). Un repas mangé « autre
  chose » prend le nom de son premier extra : le prévu d'abord, puis le plus ancien, puis, dans une même saisie, le
  premier dit (`meal_entry_line.item_index`, 1192 ; `jour_detail` de même).
- `fresh` : les parts vivantes, pas à jeter, créées depuis `placement_state.answered_at` (toutes sans réponse), réservées
  ou non ; `cursor` est l'instant de la plus récente, brut (la route le rend opaque).
- `bubble` : la première qui s'applique de `part_taken` (mes avis non lus dont le repas est encore vide, avec une part
  libre à proposer, du même plat d'abord, puis du frigo, puis la plus pressée, qui tienne jusqu'au premier repas perdu),
  `fresh_portions`, `unplaced_portions` (le plat du frigo, libre et bon, le plus pressé dont le dernier jour tombe avant
  aujourd'hui + 6), `uncaught_meals` (`private.repas_a_rattraper`), `empty_meal_ahead` (mon premier repas à remplir vide,
  d'ici demain soir) et `all_set` (mon prochain repas prévu ; `covered_until`, le dernier repas couvert avant le premier
  vide). `valid_until` (le prochain changement d'horaire) est calculé par la route. Retour arrière : en tête de la migration.

## Les repas qu'une personne remplit (migration 0277, Semaine et Frigo W11a)

`public.regle_mes_repas_a_remplir(p_lunch, p_dinner)` écrit le réglage de la personne connectée, et d'elle seule
(`meal_fill_setting`, une ligne par personne) : `security definer`, `authenticated` **seul**, `auth.uid()` explicite,
paramètres non nuls. Rend `{status: ok, lunch, dinner}`, ou `{status: aucun_foyer}` sans foyer. Ni midi ni soir est un
choix ; sans ligne, `private.repas_vides` compte les soirs. Le profil est lu en partage de clé, aucun autre verrou ; le
réglage suit la personne dans un nouveau foyer. Nommée autrement que `regle_les_repas_a_remplir` du plan « Foyer et
réglages », qui range ce réglage au foyer (écart à trancher). Retour arrière : en tête de la migration.

## Les faits du placement (migration 0278, Semaine et Frigo W11b)

`private.donnees_de_placement(p_household, p_now, p_dish)` rend en un `jsonb` ce que `domain.placement.place` reçoit,
sans rien écrire ; fermée à tout rôle. `meals` : les repas « rien de prévu » pas encore passés de chaque membre
(`private.repas_effectifs`), d'aujourd'hui à aujourd'hui + 6, selon son réglage (sans réglage, les soirs), avec la
version de leur case (0 sans case). `portions` : les parts vivantes, bonnes après aujourd'hui, réservées par aucun repas
(`private.parts_reservees`), d'un seul plat si `p_dish` est donné ; leur `version`, leur plat (le nom de sa plus ancienne
part libre et son nom court), leur `state` (`taken_out`, `fridge`, `freezer`), `due_on`, `for_person_id`, `age_on` (le jour de
congélation au congélateur, sinon de cuisson) et `freezable` (`private.congelabilite_du_plat` au frigo, sinon `no`).
`people` : les membres, leur rang d'arrivée et `has_setting`. `cursor` : l'instant de la plus récente part neuve (comme
`fresh` de `semaine_etat`), nul quand un seul plat est placé. `public.placement_etat(p_dish)` en est la porte, avec les
gardes de `semaine_etat` (`authenticated` **seul**, bornée à `auth.uid()` et à son foyer, nulle sans l'un ou l'autre,
l'instant de `public.maintenant()`) ; elle ajoute `me`. Retour arrière : en tête de la migration.

## Poser un placement, répondre à la bulle (migration 0279, Semaine et Frigo W11c)

`public.pose_un_placement(p_op, p_assignments, p_fresh_cursor)` pose chaque part de la proposition sur sa case, ou rien
(B1). Statut rendu : `ok` (`outcome` `done` ou `already_done`, `week` = `semaine_etat()`), `aucun_foyer`,
`donnees_invalides`, `identifiant_deja_utilise`, `semaine_changee` (avec `week` et `facts` = `placement_etat(null)`, relus
sur l'état propre). L'opération (`week_operation`, sorte `placement`, contenu = SHA-256 du `jsonb` envoyé) s'écrit
d'abord : même personne, même sorte et même contenu rejouent `already_done` ; tout autre cas rend
`identifiant_deja_utilise`. Verrous : les repas visés (`private.verrouille_le_repas`), puis les parts, puis les cases,
chaque fois triés. Un repas qui n'est plus « rien de prévu » à la version lue, passé, hors d'aujourd'hui + 6 ou d'un
convive hors du foyer, ou une part changée, morte, réservée, trop vieille pour ce jour ou congelée sur un repas du jour
refuse l'envoi entier, l'opération comprise. La case est créée (`on conflict do nothing` : une case née entre-temps rend
`semaine_changee`, jamais `23505`) ou remplie à sa version, `set_by` = la personne connectée.
`public.repond_au_placement(p_op, p_choice, p_fresh_cursor)` (`adjust`, `manual`) n'écrit que l'opération (sorte
`placement_answer`) et la réponse aux parts neuves. Celle-ci (`private.repond_aux_parts_neuves`) avance
`placement_state.answered_at` jusqu'au curseur, borné par la plus récente part du foyer et par l'heure de la base, sans
jamais reculer. Les deux fonctions publiques : `security definer`, `authenticated` **seul** ; les trois privées, fermées.
Retour arrière : en tête de la migration.

## Les plats qu'on peut poser sur un repas (migration 0280, Semaine et Frigo W12a)

`private.plats_pour_un_repas(p_household, p_person, p_day, p_meal, p_now)` rend la liste « Un autre plat » de la feuille
d'un repas (spec § 5.2), sans rien écrire ; fermée à tout rôle. Un plat par entrée s'il a une part libre (absente de
`private.parts_reservees`), vivante et encore bonne ce jour-là (`due_on` après le jour du repas) ; `portions` les
compte. La part choisie (`portion_id`) l'est comme au placement : une part congelée sur un repas d'aujourd'hui en
dernier recours, puis sortie, au frigo, au congélateur (le frigo d'abord, même la part de l'autre : 0908), puis celle de
la personne, de personne, de l'autre, puis la plus pressée (au congélateur, la plus anciennement congelée), puis
l'identifiant. Pour elle : `dish` (nom court de son libellé, photo de sa recette), `place`, `urgency`
(`private.urgence_de_la_part`), `due_on`, `take_out_on` (la veille du repas pour une part congelée, nul sinon) et
`still_frozen` (une part congelée sur un repas d'aujourd'hui). Ordre : le frigo d'abord, puis la part la plus pressée,
puis le nom. `public.plats_pour_un_repas(p_day, p_meal, p_person)` en est la porte (`security definer`, `authenticated`
**seul**, bornée à `auth.uid()` et à son foyer, à l'heure de `public.maintenant()`, `p_meal` en code de l'API,
`p_person` nul pour soi) ; statut rendu : `ok` (`choices`), `aucun_foyer`, `introuvable` (une personne d'un autre foyer
ou inconnue), `cible_impossible` (un repas passé, au-delà d'aujourd'hui + 6, ni midi ni soir). Retour arrière : en tête
de la migration.

## Changer un repas (migration 0281, Semaine et Frigo W12b)

`public.change_un_repas(p_op, p_day, p_meal, p_persons)` écrit la feuille d'un repas (spec § 5.2) pour chaque convive
envoyé, ou rien (`security definer`, `authenticated` **seul**, borné à `auth.uid()` et à son foyer, à l'heure de
`public.maintenant()`, `p_meal` en code de l'API). `p_persons` : `[{person_id, slot_version, plan}]`, `plan` parmi
`portion` (`dish_id`, `portion_id` facultatif), `other` (`label`), `away`, `empty` ; `private.convives_du_repas(jsonb)`
(fermée) les lit. L'opération (`week_operation`, sorte `meal_change`) est la trace du rejeu, comme au placement (0279).
Les verrous suivent l'ordre de 0272 : repas des convives, parts, cases, chaque fois triés. Une version qui n'est plus
celle de la case refuse tout (`semaine_changee`) ; un repas noté, `repas_note`. Chaque convive d'un plat reçoit une part
distincte, du foyer, libre (`private.parts_reservees`, hors cases visées), vivante, bonne le jour du repas : la sienne
d'abord, puis comme à `plats_pour_un_repas` (0280, 0908), la part destinée à un convive pas encore servi en dernier
(0864, 0908) ; sinon `plus_de_part`, ou `trop_tard` (`due_on`) s'il n'y a que des parts qui ne seront plus bonnes ce
jour-là. La case reste `prevu`, créée ou réécrite à sa version, jamais supprimée ; ses extras planifiés sont remplacés
par le libellé d'« Autre chose ». Statut rendu, jamais une exception ; les refus `semaine_changee`, `repas_note` et
`plus_de_part` portent la semaine relue. Retour arrière : en tête de la migration.

## Déplacer un repas (migration 0282, Semaine et Frigo W12c)

`public.deplace_un_repas(p_op, p_from, p_to)` glisse une carte d'un repas sur un autre (spec § 5.2 « Déplacer ») pour
chacun de ses convives, ou rien (`security definer`, `authenticated` **seul**, borné à `auth.uid()` et à son foyer, à
l'heure de `public.maintenant()`). `p_from`, `p_to` : `{day, meal, persons: [{person_id, slot_version}]}`, `meal` en code
de l'API, les mêmes personnes des deux côtés ; `private.convives_du_deplacement(jsonb, jsonb)` (fermée) les apparie.
L'opération (`week_operation`, sorte `meal_move`) est la trace du rejeu. Les verrous suivent l'ordre de 0272 : repas des
convives (départ et arrivée ensemble), parts, cases, chaque fois triés. Une version qui n'est plus celle de la case refuse
tout (`semaine_changee`) ; un des deux repas noté ou « pas là », `repas_note` ; rien de prévu au départ,
`cible_impossible` ; une part qui ne sera plus bonne le jour où elle arrive, `trop_tard`. Ce qui est prévu (la part, ou
les extras planifiés « Autre chose ») s'échange entre les deux cases, qui restent `prevu`, créées ou réécrites à leur
version ; ce qui a été mangé « en plus » reste à son repas. Une part congelée qui change de jour pour un repas d'après
aujourd'hui rend `take_out_needed`. Statut rendu, jamais une exception ; les refus `semaine_changee` et `repas_note`
portent la semaine relue. Retour arrière : en tête de la migration.

## Jeter des parts choisies, annuler un geste (migration 0283, Semaine et Frigo W15a)

Un geste de la fiche d'un plat (D10 : « Jeter », puis « Sortir » et « Congeler » en W15b) est une ligne `portion_gesture`
(identifiant créé par le client, foyer, personne, `kind` `discard`, `take_out` ou `freeze`, empreinte SHA-256 de l'envoi,
`created_at` à l'heure de la base, `undone_at`) et une ligne `portion_gesture_item` par part changée : `before` (lieu, état,
`frozen_at`, `taken_out_on`, `due_on`, `expires_at`), `version_after` (la version que le geste a laissée) et `restored`
(nul tant que le geste n'est pas annulé ; la réponse rejouée en vient). `portion_id` n'a pas de clé étrangère : « Il y en a
moins » supprime la part. Les deux tables sont fermées (RLS forcée, sans politique, aucun droit) ; `export_my_data` rend
les gestes de la personne (clé `portion_gestures`, sans l'empreinte) ; `private.purge_des_gestes(p_now)` les efface 24 h
après (job `gestes-purge`, à la 17ᵉ minute de chaque heure).

`public.jette_des_parts(p_gesture, p_dish, p_parts)` (`security definer`, `authenticated` **seul**, cœur
`private.jette_les_parts`, fermé) jette 1 à 50 parts choisies d'un plat, chacune avec la version lue, tout ou rien. Le geste
rejoué (même personne, même sorte, même contenu) rend `already_done` sans rien relire ; un autre contenu,
`identifiant_deja_utilise`. Un plat sans part du foyer : `introuvable`. Verrous dans l'ordre de 0272 : repas des cases qui
portent les parts, parts, cases, chaque fois triés ; sous eux, une part hors du plat, d'une autre version ou plus vivante
refuse tout (`parts_changees`, critère 27). Les cases `prevu` qui portaient les parts les lâchent (`released_meals` :
`day`, `meal` de l'API, `person_id`), une question « Et ta part ? » s'éteint ; une case `mange` garde sa part. Rendu :
`gesture_id`, `undo_until` (le geste + 30 s, `private.fenetre_annuler_un_geste()`), `released_meals` et le plat relu
(`public.plat_detail`).

`public.annule_un_geste(p_gesture)` (cœur `private.annule_un_geste_core`) rend à chaque part encore à `version_after` son
état d'avant (« à jeter » comprise) ; les autres sont dans `not_restored`. Depuis 0952, une part rendue reprend aussi les
repas prévus que le geste a lâchés (`portion_gesture_item.meals`, rangés à part de `before`, que l'export donne tel quel)
s'ils sont encore libres : pas de case, ou une case prévue sans part, sans « je ne mange pas là » et sans autre chose de
prévu (la case partie renaît) ; les autres sont les `lost_meals` de la réponse, gardés sur le geste.
Au-delà de 30 s : `annulation_trop_tard` ; un geste d'un autre foyer ou inconnu : `reglement_introuvable` ; déjà annulé :
la même réponse, même plus tard. Verrou : le geste, puis ses repas notés (`private.verrouille_le_repas`, triés), les
parts par la mise à jour, qui relit leur version, et enfin les cases. « Je les sors » note ses parts après avoir lâché
les cases, qui touchent leur version (0952). Une
annulation pose le drapeau transactionnel `popote.geste = annule`, sous lequel `private.tg_portion_z_avant_le` remet
la part qui revient au frigo (une congélation annulée) `au_frais`, sans jour de sortie, au lieu de la décongeler, et
garde la date d'avant telle quelle, même égale à celle que le geste avait posée ; `tg_portion_peremption` (0047)
recalcule toutefois `expires_at` quand la part change de lieu, que seule l'ancienne appli lit. Retour arrière : en tête de la migration.

## Sortir et congeler des parts choisies (migration 0284, Semaine et Frigo W15b)

`public.sort_des_parts(p_gesture, p_dish, p_parts)` et `public.congele_des_parts(p_gesture, p_dish, p_parts,
p_release_planned)` (`security definer`, `authenticated` **seul**, cœurs `private.sort_les_parts` et
`private.congele_les_parts`, fermés) suivent « Jeter » : geste et rejeu (`take_out`, `freeze` ; l'empreinte de
« Congeler » contient `release_planned`), verrous, avant noté, annulation par `public.annule_un_geste`. Sous les verrous,
une part hors du plat ou d'une autre version refuse tout (`parts_changees`, `private.parts_ont_change`) ; puis une part que
le geste ne peut pas prendre refuse tout aussi : `part_non_eligible` et `parts` (`portion_id`, `reason`, triées).

« Sortir » (`private.refus_de_sortir`) prend une part bonne du congélateur qui aurait encore ses deux jours une fois sortie
(sinon `eaten`, `discarded`, `to_discard`, `not_frozen`, `take_out_too_late`) : frigo, `decongelee`, sortie aujourd'hui,
à manger le lendemain au plus tard ; elle garde son repas jusqu'à demain, et depuis 0752 un repas prévu à sa nouvelle
date ou après la lâche (`released_meals`, `private.lache_les_cases(foyer, parts, à partir du)`). `offers` (`private.offres_de_repas`) : chaque part sortie qu'aucun
repas ne réserve, dans l'ordre des identifiants, reçoit un repas encore vide de demain de la personne (`day`, `meal`,
`person_id`, `slot_version`), tant qu'il y en a. « Congeler » prend ce que `private.refus_de_congeler` (0275) permet,
jamais une part déjà sortie (`taken_out`) : congélateur, 90 jours ; la question « Et ta part ? » s'éteint ;
`p_release_planned` vrai lâche ses cases `prevu` (`released_meals`), faux lui garde son repas. Une sortie annulée revient au
congélateur avec sa date ; une congélation annulée revient au frigo, au frais. Retour arrière : en tête de la migration.

## Noter un repas : le « Mangé » du plat prévu (migration 0234, parcours « Aujourd'hui » A7a1)

`public.note_un_repas(p_entry, p_day, p_meal, p_today_day, p_today_meal, p_habit, p_items)` écrit une saisie (0230) et rend
un `jsonb` à statut (seul un `p_today_*` illisible lève `moment_invalide`, `22023` : c'est la route qui se trompe) : `ok` (`replay`, `outcome` `done` ou `already_done`, `entry` ou nul, `lines` avec
pour chaque ligne `index`, `result` `noted` ou `already_noted` et les valeurs de la part, `today`), sinon `aucun_foyer`,
`donnees_invalides`, `cible_impossible`, ou, avec `today`, `identifiant_deja_utilise`, `aucun_plat_prevu`, `repas_change`,
`part_plus_disponible`. `security definer`, `search_path = public, pg_temp`, exécutable par `authenticated` **seul**.
`p_day`/`p_meal` sont la cible (`dejeuner` ou `diner`, ni future ni de plus de 7 jours, au jour de Paris de
`public.maintenant()`) ; `p_today_*` le moment de l'écran, dont `today` reprend les clés que la saisie change (`meal_row`,
`journey`, `streak`, `chore`, `worlds.fridge`, `worlds.week`). Aucun instant n'entre (B19). Cette tranche ne prend qu'une
ligne `planned_dish` ; une habitude est refusée jusqu'à A10.

Verrous, dans l'ordre de `mange_une_part` : la personne et le repas (`pg_advisory_xact_lock(hashtext('repas'), …)`), les parts
triées par identifiant, ma case. La saisie provisoire est insérée avant tout effet : même personne et même contenu (empreinte
du jour, du repas, de l'habitude et des lignes), c'est un rejeu, sans nouvel effet ; sinon `identifiant_deja_utilise`, un seul
statut quel que soit le propriétaire de l'identifiant. Un repas déjà noté (ma case `mange` ou une saisie de repas vivante) rend
`already_noted` et la saisie devient une pierre tombale (finie avec `tombstone`, puis annulée, `version = 2`). Sinon
ma case prévue doit porter la part de la ligne, encore à manger : elle passe à `mange` (à l'heure habituelle du repas,
plafonnée à maintenant), le déclencheur consomme la part ; la case d'un autre membre n'est jamais touchée. Un refus
annule la sous-transaction, puis `today` est relu sur l'état propre. Retour arrière : en tête de la migration.

## Noter un repas : un plat du stock (migration 0235, parcours « Aujourd'hui » A7a2)

`public.note_un_repas` prend aussi une ligne `stock_dish` (`dish` : `recipe_id` ou nul, `label`, `location`, `state`, le
plat comme l'écran regroupe les parts) ; une seule ligne de plat par saisie. Le serveur choisit la part, parmi celles du
plat verrouillées : de mon foyer, encore à manger, qu'aucune autre case prévue ne réclame (ni d'un autre membre, ni la
mienne d'un autre repas), destinée à moi ou à personne sauf si ma case la porte déjà ; ordre : celle de ma case, la mienne,
celle de personne, la plus pressée, l'identifiant. Aucune : `part_plus_disponible`. Ma case, créée au besoin
(`slot_created`), passe à `mange` avec cette part ; la saisie garde ce qu'elle portait (`prev_portion_id`, `prev_state`).
Sur un repas déjà noté : `repas_deja_note` (rien n'est écrasé ni consommé). `private.lignes_rendues` prend la part mangée en
paramètre. Retour arrière : en tête de la migration.

## Noter un repas : des aliments et des lignes libres (migration 0236, parcours « Aujourd'hui » A7b)

`public.note_un_repas` prend aussi des lignes `food` (`food_id` d'un aliment de « Nos produits » du foyer, `quantity`
`{amount, unit}` : `unit = 'g'` et 0,1 à 5 000 au dixième, ou l'unité de l'aliment et 1 à 20 pièces) et `free` (`label` 1 à 80
caractères sans caractère de contrôle, `kcal` entier 0 à 5 000, `protein_g` 0 à 500 au dixième, `grams` nul ou 0,1 à 5 000 au
dixième, `estimated`) ; au plus une ligne de plat, et plus forcément une. Chaque ligne devient un extra de ma case
(`planifie = false`) et une ligne de saisie (`item_index`, `estimated`). Les valeurs d'un aliment sont calculées par
`private.extra_d_un_aliment` (R15, jamais reçues : kcal à l'unité, le reste au dixième, demi vers le haut ; libellé
« Yaourt nature × 2 pots » ou « Granola, 30 g », coupé dans le nom pour tenir en 80 caractères ; au plus 5 000 g) ; un aliment
inconnu ou d'un autre foyer, une autre unité : `donnees_invalides`. Les aliments sont pris en partage de clé après ma case.
Un repas pas encore noté que seuls des aliments décrivent est posé par eux (case `mange` sans part, saisie `meal`) ; sur un
repas déjà noté, la saisie est un ajout (`addition`), le plat prévu y dit `already_noted` et `outcome` vaut `partly_done`.
`private.lignes_rendues` rend aussi les valeurs des extras de la saisie (nulles s'ils ont disparu). Retour arrière : en tête
de la migration.

## Annuler une saisie précise (migration 0238, parcours « Aujourd'hui » A8)

`public.annule_une_saisie(p_entry, p_version, p_today_day, p_today_meal)` défait ce qu'une saisie a écrit et rend
`{status: 'ok', replay, entry {…, cancelled: true}, restored_planned, lost_meals, today}`. Un ajout : ses extras, sur ma
case seulement.
Un repas : ses extras, puis la case d'avant lui. La part consommée est rendue par `annule_mange` ; la case reprend
`prev_portion_id` si la part est encore `au_frais` ou `decongelee`, toujours où la saisie l'a quittée
(`prev_portion_location`, 0863 : congelée depuis par son devenir, elle reste libre au congélateur) et qu'aucune autre case
prévue ne la réclame, sinon elle revient sans plat (`restored_planned: false`, aussi quand elle n'en portait pas) ; un
repas sauté redevient sauté ; une case créée par la saisie s'en va si rien d'autre ne l'occupe. Si un autre chemin a
déjà défait le repas ou mis un autre plat sur la case, la saisie s'annule sans toucher à la case.
`cancelled_at = public.maintenant()`, `version + 1`,
`restored_planned` gardé (la garde le fige) : la même annulation rejouée (`p_version` = la version annulée) rend la même
réponse avec `replay: true`. Refus : `aucun_foyer`, `saisie_introuvable` (inconnue, d'une autre personne ou d'un autre
foyer, ou une pierre tombale), `cible_impossible` (plus de 7 jours), ou, avec `today`, `saisie_perimee`,
`saisie_non_derniere` (une saisie vivante plus récente sur le repas, dans l'ordre de `last_entry`), `part_plus_disponible`
(la part consommée n'est plus « mangée » par ma seule case). Verrous : la personne et le repas (la clé de
`note_un_repas`), les parts consommée et d'avant triées, ma case, la saisie, puis les extras. `security definer`,
exécutable par `authenticated` seul. Retour arrière : en tête de la migration.

Depuis 0953, une part mangée en plus reprend à l'annulation (ou au retrait de sa seule ligne, `public.retire_une_ligne`)
les repas prévus qu'elle avait quittés, notés à la saisie dans `meal_entry_portion.meals`, s'ils sont encore libres (pas
de case, ou une case prévue sans part, sans « je ne mange pas là » ni autre chose de prévu) et qu'elle y est encore bonne
(`due_on > day`) : la case partie renaît, l'avis « on a pris ta part » du repas s'efface. Les autres sont dans
`lost_meals` (`{day, meal, person_id}`, midi et soir), gardés sur la saisie pour le rejeu. Les repas notés sont verrouillés
avec celui de la saisie, triés par personne, jour et repas.

Depuis 0989, un plat du stock (`stock_dish`) prend en dernier recours une part qu'une autre case prévue porte (D14) :
une part libre passe d'abord, même dressée pour l'autre ou en attente de son devenir. Depuis 0990, parmi les parts prévues,
celle du repas le plus lointain se prend d'abord, et à repas égal celle du repas de qui mange, comme « En manger »
(`selection_de_parts('eat')`, cas 58 de la spec Semaine). Le repas qui la portait la perd et
l'autre membre en est averti (D21). Les repas quittés par la part de la saisie sont gardés dans
`meal_entry.portion_meals` ; l'annulation (et `public.retire_une_ligne`) les verrouille et les lui rend comme ceux des
parts mangées en plus.

Depuis 0991, `public.retire_une_ligne` dit de la part revenue (`restored_portion`) si elle est sortie (`taken_out` :
`decongelee`, ce qu'est toujours une part venue du congélateur) et sa date (`due_on`) : l'écran ne dit plus qu'elle
revient où elle était.

## Régler une chose à faire, annuler un « Jeté » (migration 0239, parcours « Aujourd'hui » A9)

Remplacé par 0459, puis retiré par 0460 (plus bas) : ces deux fonctions, leurs tables et le déclencheur
`portion_quitte_jetee` n'existent plus. Ce qui suit décrit l'état d'avant 0460.

| Table | Rôle |
|---|---|
| `chore_resolution` | Un « Jeté » qui a jeté au moins une part : `household_id` (cascade), `created_at`, `undo_until` (30 s plus tard, à `public.maintenant()`), `cancelled_at` et `restored` (posés ensemble par l'annulation, le nombre de parts rendues). |
| `chore_resolution_portion` | Les parts qu'un « Jeté » peut encore rendre : `portion_id` (clé, cascade), `resolution_id` (cascade). Le déclencheur `portion_quitte_jetee` (`private.oublie_le_jete`) efface le lien dès qu'une part quitte `jetee`, par quelque chemin que ce soit (l'ancienne appli comprise). |

Les deux tables sont fermées (RLS forcée, aucune politique, aucun droit) : seules les deux fonctions les lisent et les
écrivent. `public.regle_une_chose(p_kind, p_portions, p_today_day, p_today_meal)` règle la chose proposée par
`private.chose_a_faire` sur 1 à 50 parts sans doublon et rend `{status: 'ok', resolved, skipped, outcome, resolution_id,
undo_until, today}` : `discard_thawed` jette les parts décongelées et échues (les cases `prevu` du foyer les lâchent
d'abord), `take_out` sort les parts `au_frais` du congélateur (décongelées, 24 h posées par `tg_portion_peremption`). Une
part déjà réglée, pas encore à régler, d'un autre foyer ou inconnue compte dans `skipped`, sans oracle d'existence ;
`outcome` vaut `done`, `partly_done` ou `already_done`. `public.annule_un_jete(p_resolution, p_today_day, p_today_meal)`
rend décongelées, échéance inchangée, les parts encore liées et rend `{status: 'ok', replay, restored, outcome, today}` ;
refus `reglement_introuvable` (inconnu ou d'un autre foyer) et, avec `today`, `annulation_trop_tard`. Les cases libérées
ne reprennent pas la part. `tg_portion_journal` note désormais `remise` quand une part jetée revient (comme une part
mangée) : le jour de décongélation affiché reste le bon. Verrous : les parts par identifiant, puis les cases par
identifiant (l'ordre de `choisir_un_repas`) ; l'annulation prend les parts, puis le « Jeté ». `security definer`,
exécutables par `authenticated` seul. Retour arrière : en tête de la migration.

## « Aujourd'hui » lit les règles de la Semaine et du Frigo (migration 0459, Semaine et Frigo W17, A-4 à A-6)

Les règles provisoires de 0232, 0233 et 0239 cèdent la place à la seule définition de chaque règle ; les signatures des
fournisseurs ne changent pas.

| Fonction | Ce qu'elle rend désormais |
|---|---|
| `private.etat_monde_frigo(…)` | `private.etat_du_frigo` (0275) : une part du frigo ou du congélateur périmée est à jeter ; `to_take_out` compte toutes les parts dues. |
| `private.chose_a_faire(…)` | `private.chose_a_faire_du_foyer` (0275) : `ask_eaten`, `discard` (`origin`, `due_on`, `taken_out_on`), `take_out` (dès 17 h la veille du repas), `ask_fate` ; chacune porte `dish_id`. |
| `private.etat_monde_semaine(…)` | Les deux prochains repas prévus du foyer, lus dans `private.repas_effectifs`, jusqu'à sa dernière case et au plus quatre semaines : `kind` (`portion`, `other`, `away`) et `short_name`. À un repas, ce que le plus de membres font (une recette fait un plat, sinon le libellé) ; à égalité, un plat, puis « Resto », puis « pas là », puis le repas de la personne qui lit (1292). |
| `private.etat_monde_cuisine(…)`, `meal_row` | Lus dans `private.repas_effectifs` : « Resto » et « pas là » comptent comme prévus. `meal_row.state` gagne `away` et `other_planned`, et `meal_row.label` (le libellé de « Resto »). |

`public.regle_une_chose(p_kind, p_portions, p_confirmed_not_eaten, p_today_day, p_today_meal)` règle la chose par les
gestes du frigo (0283, 0284), sous leurs verrous (repas, parts, cases) : `discard` jette une part à jeter, sauf une part
encore liée à son repas passé tant que `p_confirmed_not_eaten` est faux ; `take_out` sort une part que
`private.refus_de_sortir` laisse sortir. Une part qui n'est plus à régler, d'un autre foyer ou inconnue compte dans
`skipped` ; des parts de deux plats rendent `plusieurs_plats`, sans rien écrire. Le geste écrit (`portion_gesture`) est
le règlement : `resolution_id` et `undo_until` dès qu'une part est réglée. `public.annule_un_reglement(p_resolution,
p_today_day, p_today_meal)` l'annule par `private.annule_un_geste_core` (30 s à l'heure de la base ; une part n'est rendue
que si rien ne l'a changée depuis) et rend `{status: 'ok', restored, outcome, today}`, `reglement_introuvable` ou, avec
`today`, `annulation_trop_tard`. Tout geste du foyer s'annule par là, comme par `public.annule_un_geste`. Verrous : ceux
des gestes ; l'annulation prend le geste, puis le cœur. `security definer`, exécutables par `authenticated` seul.
L'ancienne `regle_une_chose` à quatre paramètres et `annule_un_jete` sont restées jusqu'à 0460. Retour arrière : en
tête de la migration.

## « Aujourd'hui » retire l'ancien règlement des choses (migration 0460, Semaine et Frigo W17)

Le « contract » de 0459, déployé après l'API qui n'appelle plus que `regle_une_chose` à cinq paramètres et
`annule_un_reglement`. 0460 retire `public.regle_une_chose(text, uuid[], date, text)`, `public.annule_un_jete`, les tables
`chore_resolution` et `chore_resolution_portion`, le déclencheur `portion_quitte_jetee` et `private.oublie_le_jete`
(0239), ainsi que `private.seuils_du_frigo`, `private.parts_du_frigo` (0232) et `private.case_du_repas` (0233), que plus
rien n'appelle. Une fonction de l'ancien chemin restée exécutable jetterait sans la règle « un plat » ni la confirmation
d'une part liée à un repas passé. Irréversible : les « Jeté » réglés ne servaient qu'à l'annulation de 30 s ; la part
jetée puis rendue reste dans `portion_event`. Corriger en avant.

## Apprendre un aliment (migration 0240, parcours « Aujourd'hui » A10a)

Aucune table neuve : `public.apprend_un_aliment(p_id, p_name, p_basis, p_kcal, p_protein_g, p_carb_g, p_fat_g, p_fiber_g,
p_portion_g, p_unit, p_source)` écrit dans `aliment` (0124). `per_portion` ramène chaque valeur à 100 g
(`round(valeur * 100 / portion, 1)`) ; sans `p_portion_g`, l'aliment se compte au gramme (`unite = 'g'`, `unite_g = 1`),
avec, à l'unité `p_unit` (`portion` par défaut, jamais `g`) qui pèse `p_portion_g`. `kcal` et protéines obligatoires, les
autres valeurs à 0 si absentes ; `source` `main` ou `etiquette`. `insert … on conflict do nothing` : le même `id` rend
l'aliment s'il est du foyer au même contenu, sinon `identifiant_deja_utilise` (le même statut pour un `id` d'un autre foyer) ;
un nom déjà pris (`aliment_label_unique`) rend l'existant au même contenu, sinon `aliment_existe` avec lui. Le contenu : nom
comparable, valeurs pour 100 g, unité et poids (pas la source). Rend `{status, created, food}` ; refus `aucun_foyer`,
`donnees_invalides`. `security definer` (voir l'`id` d'un autre foyer), exécutable par `authenticated` seul. Retour
arrière : en tête de la migration.

## Les habitudes de la personne (migration 0241, parcours « Aujourd'hui » A10b)

| Objet | Ce qu'il porte |
|---|---|
| `habit` | Une habitude : `id` créé par le client, `household_id`, `person_id` (cascade avec le profil), `name` (1 à 80 caractères, sans espace autour ni caractère de contrôle), `times_used`, `last_used_at`, `created_at`, `version` (0304 : la précondition d'une correction, montée par `habit_version` quand le nom change ou que `corrige_une_habitude` l'écrit, jamais par un usage). Index unique `habit_nom_unique` : **un nom par personne** (`nom_comparable`). |
| `habit_item` | De 1 à 6 lignes (`position` de 0 à 5, dans la clé), chacune un instantané de l'aliment à l'enregistrement : `food_id` (`set null` quand l'aliment est retiré), `name`, `mode` (`gram` si l'unité est « g », casse et espaces ignorés, `unit` sinon), `unit_label`, `unit_g`, et `usual_quantity` dans le domaine du dosage : multiple de 5 de 5 à 200 g, ou 1 à 20 pièces d'au plus 5 000 g en tout (`23514` sinon, quel que soit le rôle). |

**RLS par personne**, comme la saisie : la personne lit ses habitudes et leurs lignes, l'autre membre du foyer rien ;
`authenticated` n'a que `select`. `public.enregistre_une_habitude(p_id, p_name, p_food_ids, p_quantities)` écrit seule :
aliments de mon foyer, gardés `for key share` jusqu'à leur copie ; total habituel d'au plus 10 000 kcal (arrondi par
ligne). Rend `{status: 'ok', created, habit_id}` ; le même `id` à moi au même contenu (nom comparable, lignes dans l'ordre)
la rend, sinon `identifiant_deja_utilise` (le même statut pour l'`id` d'un autre) ; un nom déjà pris la rend au même
contenu, sinon `habitude_existe` avec son `habit_id`. Refus : `aliment_inconnu` et `quantite_hors_domaine` avec l'`index`
de la première ligne fautive, `energie_hors_domaine`, `donnees_invalides`, `aucun_foyer`. `note_un_repas` accepte une
habitude à moi seulement, la garde dans `meal_entry.habit_id` (sans clé étrangère : la garde la fige) et, pour un repas
noté, compte un usage (`times_used + 1`, `last_used_at`). `export_my_data()` rend les habitudes de la personne avec leurs
lignes (`habits`). Retour arrière : en tête de la migration. **0244** greffe la même section sur la copie de départ
(`private.export_de_la_personne`, section `habit`) : les habitudes partent avec le profil.

**0304** (Foyer et réglages G10b) : `public.corrige_une_habitude(p_id, p_version, p_name, p_food_ids, p_quantities)` et
`public.supprime_une_habitude(p_id, p_version)`, `security definer`, exécutables par `authenticated` seul. Toutes deux prennent
la personne (`private.verrouille_la_personne`), puis l'habitude `for update`, et rendent `habitude_introuvable` (inconnue ou
d'une autre personne), `version_perimee` avec `version`, `aucun_foyer`, `donnees_invalides`. Corriger : un nom ou des lignes
nuls ne changent pas ; des lignes envoyées remplacent toutes celles d'avant, jugées comme à l'enregistrement
(`private.juge_les_lignes_d_une_habitude`, que `enregistre_une_habitude` appelle désormais aussi : mêmes refus, avec
l'`index`) et recopiées de l'aliment tel qu'il est ; ce qui ne change rien garde la version ; un nom pris par une autre de
mes habitudes rend `habitude_existe` avec son `habit_id`. Rend `{status: 'ok', version}`. Supprimer : les lignes partent
avec elle ; `meal_entry.habit_id` garde l'identifiant, qui ne désigne plus rien. Retour arrière : en tête de la migration.

`public.dosage_d_une_habitude(p_habit, p_day)` (0242, A10d) rend ce que le dosage lit, sans rien écrire : `aucun_foyer` ;
`habitude_introuvable` (inconnue ou d'une autre personne) ; `popote_au_repos` avec `back_at` (`private.popote_disponible`) ;
`habitude_obsolete` quand une ligne n'a plus son aliment dans mon foyer, qu'il a changé d'unité ou de poids depuis
l'instantané, ou que des valeurs corrigées portent l'habitude au-delà de 10 000 kcal (la borne de l'enregistrement, qui
garde le calcul court) ; sinon `{status: 'ok', items, day}` : les lignes dans l'ordre avec `kcal_100g` et
`protein_100g` de l'aliment maintenant, et la journée de `private.journee_de` (`p_day` nul : `22023`). `security definer`
(`private` est fermé aux clients), exécutable par `authenticated` seul. Retour arrière : en tête de la migration.

## Ce que l'assistant lit : la journée, la semaine, le contexte (migration 0320, socle 0.5 IA I5a)

Trois lectures `security invoker`, `search_path = public, pg_temp`, exécutables par `authenticated` **seul**, que les outils de
l'assistant appellent sous la session de la personne. Aucune ne prend de personne : c'est `auth.uid()`, dans son foyer
courant. Elles rendent un `jsonb` sans prénom, nom de foyer, identifiant ni montant ; un libellé sort tel quel, tronqué à
80 caractères, et c'est au code de le délimiter.

| Fonction | Ce qu'elle rend |
|---|---|
| `ia_lit_ma_journee(p_day, p_qui)` | La journée de `p_qui` : `moi` (par défaut) ou `l_autre`, l'autre membre du foyer courant (`private.ia_personne_lue`, 0471 ; `ia_pas_d_autre_membre` s'il n'y en a pas, `ia_qui_invalide` pour toute autre valeur). `day` (aujourd'hui si nul), `not_noted` (nul pour l'autre : son jour « pas noté » reste à lui), `energy` et `protein` selon R10 (comme `journee_de`), `goals` (`set`, `energy`, `protein`), `meals` dans l'ordre du jour : `meal` (`breakfast`, `lunch`, `dinner`, `snack`), `state` (`planned`, `eaten`, `skipped`, `away`), `dish` (`name`, `energy`, `protein`) ou nul, les 10 premiers `extras` (`name`, `energy`, `protein`, `planned`) et `extras_total`. |
| `ia_lit_la_semaine(p_from, p_qui)` | `p_qui` comme `ia_lit_ma_journee`. `from` (aujourd'hui si nul) et sept `days` : `mine` (les repas de la personne lue : `meal`, `state`, `dish`) et `household` (les plats prévus du foyer avec barquette, groupés comme la tuile Semaine : `meal`, `dish`, `people` ; 5 par repas au plus). |
| `ia_lit_contexte()` | `today` (la journée d'aujourd'hui) et les 5 premiers plats du frigo qui se mangent encore aujourd'hui ou demain, `expiring` (`dish`, `portions`, `taken_out`, `days_left` : 1 aujourd'hui, 2 demain), plus `expiring_total` ; les 10 faits les plus récents que la personne voit, `facts` (`category`, `food` : le nom de l'aliment du catalogue, 80 caractères au plus, `value`, `scope` : `mine` ou `household`), plus `facts_total` (0324) ; les 20 habitudes de la personne les plus reprises, `habits` (`name`, `items` dans l'ordre : `food`, `quantity`, `unit`, `g` pour une ligne au gramme), plus `habits_total` (0582). |

Un jour à plus de 366 jours d'aujourd'hui lève `ia_jour_hors_de_portee` (`22023`). De l'autre membre, seuls ses plats prévus
passent, par `household` : jamais ses repas notés, ses extras, ses objectifs ni son jour « pas noté ». Le filtre
`user_profile_id = auth.uid()` est écrit dans chaque requête, la RLS de ces tables étant au foyer. Les totaux et les
objectifs de la journée viennent depuis 0582 des projections de l'écran « Aujourd'hui » (ci-dessous). Retour arrière : en
tête de la migration.

## Ce que l'assistant lit : le frigo, les courses, les recettes, les aliments (migration 0321, socle 0.5 IA I5b)

Quatre lectures de plus, aux mêmes règles que 0320 (`security invoker`, `authenticated` **seul**, aucun paramètre de
personne ni de foyer, libellés tronqués à 80 caractères et rendus tels quels). Ces données sont au foyer : la RLS les borne
et chaque requête filtre en plus le foyer courant. Aucun prix ne sort.

| Fonction | Ce qu'elle rend |
|---|---|
| `ia_lit_le_frigo(p_place)` | `place` (`fridge`, `freezer`, `cupboard`, ou nul pour tous ; un autre lieu lève `ia_lieu_inconnu`, `22023`), les 20 premiers `dishes` (parts à manger groupées par plat, lieu, jour et état : `dish`, `place`, `portions`, `taken_out`, `days_left` : 1 aujourd'hui, 0 ou moins à jeter) et les 30 premiers `products` (`name`, `quantity`, `unit`, `place`, `days_left` ou nul), les plus pressés d'abord, avec `dishes_total` et `products_total`. |
| `ia_lit_les_courses()` | les 50 premiers `items` à prendre de la liste en cours (cycle vivant et articles hors cycle : `name`, `quantity`, `unit`, `aisle`), `items_total`, et `checked` (le nombre d'articles cochés). |
| `ia_lit_recettes(p_query)` | les 10 recettes visibles les plus proches (0723 : sans les recettes du catalogue sans parts) (`id`, `title`, `servings`, `total_time`, `plannable`) et `total`. |
| `ia_lit_aliment(p_query)` | les 5 premiers aliments du foyer (`ours` : `id`, `name`, `energy_100g`, `protein_100g`, `unit`, `unit_grams`) et les 10 premiers de la table de référence (`reference` : `id`, `name`, `state` `raw` ou `cooked`, `energy_100g`, `protein_100g`), avec `ours_total` et `reference_total`. Les articles de la recherche tombent ; la référence vient par ce que le nom désigne (0782) : la tête du nom (jusqu'à la virgule) égale aux mots dits, au pluriel près, puis le nom qui commence par eux, le plus général (« tout type », « aliment moyen »), le plus court, et enfin le plus proche. |

Une recherche (1 à 80 caractères, au moins une lettre ou un chiffre, sinon `ia_recherche_invalide`, `22023`) se compare
sans accents ni majuscules (`nom_comparable`) : texte intégral `french` (pluriels, mots dans le désordre) ou trigrammes
(`pg_trgm`, dans `extensions` : une faute de frappe, mot le plus proche à 0,6 au moins). Index : `recipe_title_search`,
`recipe_title_trigram` et `food_name_trigram` (le texte intégral de `food` est `food_name_comparable_search`, 0263). Une
recette et un aliment rendent leur identifiant, que le code remplace par un alias de tour. Le budget a sa lecture, qui
projette celles du plan Budget (`budget_lit_*`, C12) : ci-dessous. Retour arrière : en tête de la migration.

## Ce que l'assistant lit du budget (migration 0581, socle 0.5 IA I5b)

`public.ia_lit_le_budget()`, `security invoker`, `authenticated` **seul**, sans paramètre : une projection des lectures du
Budget pour Popote (0226), qui gardent leurs gardes. Tout le budget du foyer se lit, charges « à moi » des deux membres
comprises (décision B-C4) ; aucune opération, celles d'un perso ne se lisant que par `budget_lit_perso` (D40). Ni
identifiant, ni revenu, ni prénom : une charge dit `household`, `me` ou `other`. Montants en centimes, listes de 50 lignes
au plus. Retour arrière : en tête de la migration.

| Champ | Ce qu'il porte |
|---|---|
| `status` | `ok`, ou `aucun_foyer` sans session ni foyer (seul champ alors). |
| `month`, `days_left`, `setup` | Le mois courant, les jours qui restent, l'état du plan (`not_posed`, `drafting`, `posed`, `paused`). |
| `to_finish` | Nul tant que le plan n'est pas posé : `mode`, `state`, `amount_cents`, `per_day_cents`. |
| `my_share` | Nulle hors d'un plan posé ou en pause : `state` (`to_confirm`, `accepted`), `amount_cents`. |
| `posts`, `posts_total` | `label`, `planned_cents`, `spent_cents`, `over_by_cents`. |
| `charges`, `charges_total` | `label`, `owner`, `amount_cents`, `period`, `due_month`, `nature`. |

## Ce que l'assistant lit, sur les projections de la personne (migration 0582, socle 0.5 IA I5c)

Une seule vérité pour la journée : `private.ia_journee_lue(p_day, p_qui)` rend `energy`, `protein`, `goals_set`,
`energy_goal` et `protein_goal`, ceux de `private.journee_de` pour `moi` et de `private.journee_du_membre` pour `l_autre`
(la personne par `ia_personne_lue`, le jour par `ia_jour_lisible`, avec leurs refus). `security definer`, `search_path` vide,
`authenticated` **seul** : les deux projections ne sont ouvertes à aucun rôle. `ia_lit_ma_journee` (et donc la journée de
`ia_lit_contexte`) en prend ses totaux et ses objectifs : un jour se juge contre l'objectif qui y valait
(`objectif_en_vigueur`, 0302), plus contre le dernier écrit. Ses repas se lisent encore de `meal_slot` et `meal_extra`, faute
d'une projection des repas d'un jour. `ia_lit_contexte()` gagne `habits` et `habits_total`, les habitudes de la personne
seule (filtre `auth.uid()` en plus de la RLS de `habit`). Mêmes signatures, ajouts seulement. Retour arrière : en tête de
la migration.

## Popote dans la Semaine et le Frigo (migration 0462, plan Semaine et Frigo W19)

Les fonctions que les outils de Popote appellent pour la Semaine et le Frigo. Aucune ne prend de personne ni de foyer
(`auth.uid()`, son foyer courant ; sans foyer, `{status: aucun_foyer}`). Elles rendent les codes et les nombres des écrans,
identifiants compris (un bloc les renvoie ; le code pose ses alias avant le modèle) ; un nom de plat ou de produit sort tel
quel, comme une donnée.

| Fonction | Droits | Ce qu'elle fait |
|---|---|---|
| `ia_lit_semaine()` | `authenticated` seul, `security definer` | `{status, week}` : `semaine_etat()` projetée par `private.semaine_pour_popote`. `people` : `person_id`, `is_me`, `color_slot` (aucun prénom) ; mes cases en entier ; de l'autre, ses cases `planned` seulement, sans `needs_noting` ni `skipped` ; pas de `cards` ; la bulle sans `taker_first_name`. |
| `ia_lit_frigo(p_place)` | `authenticated` seul, `security definer` | `{status, place, dishes?, products}` : un lieu (`fridge`, `freezer`, `pantry`) de `private.lieux_du_frigo`, comme `frigo_etat` ; un autre lieu, `parametre_invalide`. |
| `ia_lit_jour(p_day)` | `authenticated` seul, `security definer` | `{status, day}` : `jour_detail(auth.uid(), jour)`, aujourd'hui si nul ; au-delà d'un an, `ia_jour_hors_de_portee` (`22023`, comme 0320). |
| `private.ia_ecrit_un_repas(p_bloc, p_day, p_meal, p_persons)` | aucun rôle | `change_un_repas` avec `p_op` = le bloc ; ses statuts tels quels, la semaine relue (`week`) projetée comme `ia_lit_semaine`. |
| `private.ia_ecrit_un_rangement(p_bloc, p_items)` | aucun rôle | `range_des_produits` avec `p_batch` = le bloc. |

Un bloc validé deux fois n'agit qu'une fois : l'identifiant du bloc est celui de l'opération (`week_operation`). Les deux
écritures n'ont pas de route : la validation d'un bloc (plan IA, I13) les appelle. Retour arrière : en tête de la migration.

## « Ranger » en une phrase (migrations 0464 et 0465, plan Semaine et Frigo W18b)

`POST /stock-recaps`, comme `POST /stock-photo-recaps` (« Ranger » en photo, S11), tient la base deux fois, brièvement,
autour de la lecture du modèle ; ni l'une ni l'autre fonction n'écrit. Les deux sont `security definer`, à `authenticated` seul, et bornées à `auth.uid()` et son foyer.

| Fonction | Ce qu'elle fait |
|---|---|
| `popote_disponible_pour_moi()` | Avant le modèle : `aucun_foyer` ; `popote_au_repos` et `back_at` (`private.popote_disponible`, comme `dosage_d_une_habitude`) ; sinon `ok`, `household_id` et `member_names` (0465 : les `display_name` du foyer, soi compris, dans l'ordre des noms ; le graphe les masque avant le modèle). |
| `rapproche_un_rangement(p_names)` | Après : 30 noms au plus (au-delà, ou nul, `22023`), rapprochés par `nom_comparable`. `products` : l'aliment du foyer au même nom, les valeurs d'une unité (`kcal` entières, `protein` au dixième) ; `stock` : pour chaque nom et lieu (`fridge`, `freezer`, `pantry`), le premier produit dans l'ordre de l'écran (`private.lieux_du_frigo`), avec `product_id`, `version`, `quantity` et `unit`. Chaque nom revient tel qu'il est venu. |

Retour arrière : en tête de chaque migration.

## Les signalements de bug (migration 0299, Foyer et réglages G14a)

Un signalement est **à son auteur seul** : la RLS de lecture est celle de la personne (`person_id = auth.uid()`), pas celle
du foyer ; l'autre membre n'en lit rien, même après un départ. Ce n'est pas `aide_signalement` (0118), lisible par le foyer
et sans état. `authenticated` lit sous RLS et n'écrit rien : tout passe par les fonctions ci-dessous. Les deux tables sont
inscrites à `private.efface_registre` (l'effacement du compte les emporte, même si `auth.users` reste) ; `export_my_data`
(`bug_reports`, `bug_report_messages`) et la copie du départ les rendent à leur auteur.

| Table | Ce qu'elle porte |
|---|---|
| `bug_report` | `person_id` (→ `auth.users`, cascade), `text` (5 à 1 000 caractères **après nettoyage**, `null` une fois effacé), `screen` (`^[a-z0-9_/-]{1,60}$`), `app_version` (`^[0-9A-Za-z._+-]{1,30}$`), `error_refs` (au plus trois références de 32 caractères hexadécimaux), `device_os` et `device_browser` (copiés de la session, jamais du corps), `state` (`received`, `seen`, `fixed`, `closed`), `version`, `state_at`, `fixed_seen_at`, `created_at` (horloge de Popote). |
| `bug_report_message` | Les mots d'un échange : `author` (`person` ou `owner`), `body` (1 à 1 000 caractères), `created_at`. La clé étrangère `(report_id, person_id)` interdit un mot rangé sous une autre personne que celle du signalement. |

| Fonction | Ce qu'elle fait |
|---|---|
| `private.nettoie_le_texte(text)` | Retire séquences ANSI (CSI, OSC, autres échappements), caractères de contrôle sauf la fin de ligne (`\r\n` et `\r` deviennent `\n`), C1, marques de sens d'écriture et espaces de largeur nulle ; garde ZWJ et ZWNJ (écritures et émojis) ; NFC, puis rogne. Le HTML et les phrases d'injection restent tels quels. |
| `public.cree_un_signalement(p_id, p_text, p_screen, p_app_version, p_error_refs, p_session)` | Sous le verrou de la personne, puis la session vivante : rejeu (`already_done`, ou `identifiant_deja_utilise` si le contenu nettoyé diffère ou si l'identifiant est à un autre), dix par jour de Paris (`quota_signalements`, `o_retry_at` = minuit de Paris), cinq ouverts au plus (`trop_de_signalements_ouverts`), sinon `done`. Rend `(o_status, o_retry_at)`. |
| `public.mes_signalements(p_limit, p_after_created, p_after_id)` | La liste du plus récent au plus ancien, par pages (1 à 101 lignes) : début du texte (80 caractères), état, dates, point vert (`fixed` pas encore vu). |
| `public.un_signalement(p_id)` | L'envoi et ses mots dans l'ordre (`o_messages`, `[]` sans mot) ; rien pour un identifiant inconnu ou d'un autre. |

Retour arrière : en tête de la migration.

### La garde, les mots, le point vert et la purge (migration 0300, G14b)

| Objet | Ce qu'il fait |
|---|---|
| `bug_report_garde` (`private.tg_signalement_garde`) | Avant toute mise à jour : l'envoi est gelé (identifiant, personne, écran, version, références, appareil, date), le texte ne peut que passer à `null`, l'état suit `received → seen → fixed \| closed` ou `received → fixed \| closed` (`fixed` et `closed` définitifs, sinon `check_violation`) ; chaque passage incrémente `version` et date `state_at` (horloge de Popote), qui ne bougent jamais seuls ; `fixed_seen_at` se pose une fois, sur un signalement réparé. Un gel violé lève `insufficient_privilege`. |
| `bug_report_message_garde` (`private.tg_mot_garde`) | Un mot ne change pas, sauf `body` qui passe à `null` (la purge) ; `body` est nullable depuis 0300. |
| `public.ajoute_un_mot(p_report_id, p_id, p_body)` | Sous la ligne du signalement `for no key update` : rejeu (`already_done`, même après la clôture ; `identifiant_deja_utilise` sinon), `signalement_introuvable` (inconnu ou d'un autre, le même), `signalement_clos`, vingt mots **de la personne** au plus (`trop_de_mots`), sinon `done`. Corps nettoyé comme le texte, 1 à 1 000 caractères. |
| `public.marque_les_signalements_vus()` | Pose `fixed_seen_at` sur les signalements réparés de la personne pas encore vus ; rend leur nombre. |
| `private.purge_signalements()` | 90 jours après `fixed` ou `closed` (`state_at`), `text` et les `body` passent à `null` ; l'état et les dates restent. Job `pg_cron` `signalements-purge`, 03 h 23 UTC (tolérant). |

### L'image d'un signalement (migration 0305, G16)

Une image au plus par signalement, réencodée par l'API (jamais les octets reçus). Aucun droit sur la table, RLS forcée sans
politique : tout passe par les deux fonctions ci-dessous. Retour arrière : en tête de la migration.

| Objet | Ce qu'il fait |
|---|---|
| `bug_report_image` | `report_id` (clé primaire, → `bug_report`, cascade), `content_type` (`image/jpeg` ou `image/png`), `received_sha256` (32 octets, l'empreinte des octets reçus, pour l'idempotence), `data` (1 octet à 2 Mio). |
| `public.joint_une_image(p_report_id, p_content_type, p_received_sha256, p_data)` | Sous la ligne du signalement `for no key update` : `signalement_introuvable` (inconnu ou d'un autre, le même), puis une image déjà là (`already_done` si l'empreinte est la même, `image_deja_jointe` sinon), puis `signalement_clos` (Réparé ou Fermé), sinon `done`. `authenticated` seul. |
| `public.l_image_d_un_signalement(p_report_id)` | `(o_content_type, o_data)` pour un signalement de la personne ; rien sinon. `authenticated` seul. |
| `bug_report_efface_l_image` (`private.tg_signalement_efface_l_image`) | Après le passage d'un signalement à `fixed` ou `closed`, efface son image dans la même transaction. |

### L'outil du propriétaire (migration 0306, G17a)

Le propriétaire lit et traite les signalements de tous depuis `ops/signalements.py`, connecté en `popote_internal` : aucune route.
Retour arrière : en tête de la migration.

| Objet | Ce qu'il fait |
|---|---|
| `private.proprietaire` | Une ligne au plus (`singleton`) : `person_id` (→ `auth.users`, cascade ; inscrit au registre de l'effacement), `designated_at`. Aucun droit, RLS forcée. |
| `security_event.target_id` | Ce que l'événement vise (le signalement lu), sans clé étrangère. `private.ecrit_evenement` gagne `p_target` (dernier paramètre, nul par défaut). Nouveau type : `signalement_lu_par_proprietaire`. |
| `private.verifie_le_proprietaire(p_owner)` | `insufficient_privilege` si `p_owner` n'est pas le compte désigné (ou si aucun ne l'est). Interne. |
| `private.owner_liste(p_owner, p_all)` | Les signalements ouverts de tous (tous avec `p_all`), du plus récent au plus ancien : identifiant, état, version, écran, version de l'appli, dates, image oui ou non, mots de la personne et du propriétaire comptés. Ni texte ni mots. `popote_internal` seul. |
| `private.owner_lit(p_owner, p_id)` | L'envoi, ses mots (`o_messages`, jsonb dans l'ordre) et son image, sans la personne ; écrit `signalement_lu_par_proprietaire` quand il est trouvé. `popote_internal` seul. |
| `private.owner_passe(p_owner, p_id, p_to, p_version)` | `(o_status, o_version)` : `signalement_introuvable`, `already_done` (déjà dans l'état), `transition_refusee` (version périmée ou Réparé, Fermé définitifs), `done` ; Réparé ou Fermé met en file `report_fixed` ou `report_answered` pour l'auteur. `popote_internal` seul. |
| `private.owner_repond(p_owner, p_id, p_msg_id, p_text)` | Un mot `owner`, comme `ajoute_un_mot` : `done`, `already_done`, `identifiant_deja_utilise`, `signalement_introuvable`, `signalement_clos`, `trop_de_mots` (vingt du propriétaire). `popote_internal` seul. |

## Les objectifs datés en jours de Paris (migration 0301, Foyer et réglages G2)

Un objectif changé vaut le **lendemain** (jour de Paris) ; le tout premier vaut dès aujourd'hui ; un second changement le
même jour remplace le premier ; un jour d'avant le premier objectif n'est jugé contre rien. Chaque ligne de
`nutrition_target` écrite par l'API commence à minuit de Paris.

| Objet | Rôle |
|---|---|
| `private.objectif_de(p_person, p_day)` | Le **seul** lecteur de l'objectif d'un jour : la ligne la plus récente qui a pris effet au plus tard ce jour-là. Ne rend rien pour une autre personne que `auth.uid()` ni hors de son foyer courant. `journee_de` (0231) le prend désormais : chaque jour est jugé contre l'objectif de ce jour, plus contre le dernier. |
| `private.bornes_des_objectifs()`, `private.jour_d_effet(p_instant, p_first_time)` | Les bornes et le pas (énergie 1200–4000 par 50, protéines 40–250 par 5) et le jour d'effet, les mêmes que `popote_api.domain.goals` ; `tests/integration/test_objectifs_alignement.py` les aligne. |
| `public.goal_change` | Une ligne par appui accepté (`id` = identifiant de l'appui, `effective_on`, les deux valeurs, `replaced_by` quand un appui du même jour l'a remplacé). Aucun droit, RLS forcée : seule `regle_mes_objectifs` l'écrit ; `export_my_data` et la copie du départ la rendent (`goal_changes`). Effacée avec le compte (registre de 0290). |
| `public.regle_mes_objectifs(p_id, p_energy, p_protein, p_effective_on)` | Écrit un changement ; rend `(outcome, effective_from)` : `ok`, `already_done` (rejeu du même appui, même remplacé), `identifiant_deja_utilise` (même identifiant, autre corps ou autre personne), `hors_bornes`, `date_d_effet_changee` (minuit est passé depuis l'aperçu : rien n'est écrit, la bonne date revient), `aucun_foyer`. Remplace toute ligne future, y compris celles de l'ancienne appli ; fibres, glucides et lipides suivent la ligne d'avant. |
| `public.mes_objectifs()` | L'objectif courant (`current_*`, `current_from`), celui en attente (`pending_*`, `pending_from`), `first_time`, `effective_from_next` (la date d'effet d'un changement fait maintenant) et `version` (change avec l'une ou l'autre ligne). Aucune ligne sans foyer. |
| `public.nutrition_target_courante` | La vue de l'ancienne appli ne rend plus une ligne qui n'a pas encore pris effet (`valid_from <= maintenant()`). |

Les deux fonctions publiques sont `security definer`, exécutables par `authenticated` seul, et se bornent à `auth.uid()` et
à son foyer ; l'instant est `public.maintenant()`, jamais un paramètre. Voir `docs/securite.md` § 4.49. Retour arrière : en
tête de la migration.

**L'autre membre (0302, critère 41)** : `public.objectifs_de_l_autre(p_member)` rend l'objectif courant et celui en attente
de l'autre membre du foyer, avec leurs dates d'effet, et ses deux jauges du jour (`day`, `today_energy`,
`today_protein`) ; une ligne, même vide, pour l'autre membre, aucune ligne sinon. Ses lecteurs (`private.objectif_de_membre`,
`private.journee_du_membre`) exigent `private.est_l_autre_membre` ; ceux de la personne gardent leur interdit de lire
l'autre. Les deux familles partagent trois calculs sans garde, fermés à tous : `private.objectif_en_vigueur`,
`private.objectif_en_attente` et `private.journee_calculee` (la journée de 0231, jugée contre l'objectif du jour).
Retour arrière : en tête de la migration.

**Le bilan (0455, plan « Semaine et Frigo » W9)** : `public.bilan_jours(p_person, p_period)` rend, pour moi ou pour
l'autre membre, les jours de `last_7_days` ou `last_28_days` jusqu'à hier (Paris), du plus ancien au plus récent : `day`,
`complete` (le déjeuner et le dîner `mange` ou `saute`, et le jour pas marqué), `marked`, `energy_kcal`, `protein_g` et
`goal` (l'objectif valable ce jour-là, nul sans objectif) par `private.journee_calculee` ; puis `streak`, `discarded` (les
parts du foyer passées à `jetee` dans la période : « Il y en a moins » et « Je l'ai mangée » suppriment la part et ne
comptent pas) et `server_now`. Nul sans foyer ou pour une personne hors du foyer ; une autre période lève `22023`. La
série se calcule dans `private.serie_calculee(p_person, p_household, p_day)`, sans garde, que `serie_de` appelle désormais
avec sa garde. Retour arrière : en tête de la migration.

## Le nom du foyer et la couleur de chacun (migration 0303, Foyer et réglages G5)

| Objet | Rôle |
|---|---|
| `public.nom_de_foyer` | Le domaine du nom choisi : 1 à 40 caractères, sans espace autour, sans caractère de contrôle, bidi ou de largeur nulle, sans lien (`http:`, `www.`, `://`). Un écart lève `23514`. |
| `household.custom_name` | Le nom choisi (`nom_de_foyer`), nul tant qu'il n'y en a pas : l'écran dit alors les prénoms. Le balisage est gardé tel quel : l'échapper revient à l'écran. |
| `household.name_version` | Change avec `custom_name`, et lui seul, par le déclencheur `household_version` (`before update`, `private.tg_household_version`, `security invoker`) : ce qu'un client y écrit est ignoré. |
| `household.name` | Celui de l'ancienne appli : il suit `custom_name` quand il y en a un, et devient « Mon foyer » quand on l'efface (0932 : le nom effacé est oublié). Quand l'ancienne appli écrit `name` seul, sa valeur sans espaces autour devient `custom_name` si elle en a la forme ; sinon `custom_name` devient nul. Un nom donné à la création par l'ancienne appli, que 0303 n'avait pas reporté, devient le nom choisi (0932). |
| `user_profile.color_slot` | La couleur, de 1 à 6, unique dans le foyer (`user_profile_couleur_unique`). Remplie à la migration par ancienneté. Le `before insert` de 0182 et le `before update` du changement de foyer posent le premier numéro libre (`private.premiere_couleur_libre`), quoi qu'on ait écrit, sous le verrou du foyer qu'ils tiennent déjà. La garde `user_profile_couleur_garde` (`security invoker`) refuse `42501` à `authenticated` et `anon`. |
| `public.renomme_le_foyer(p_name, p_version)` | Rend `(o_status, o_name, o_version)` : `ok`, `version_perimee` (avec le nom et la version en vigueur), `nom_invalide` ou `aucun_foyer` (rien d'écrit). `p_name` nul efface le nom. Verrou du foyer, puis la ligne du foyer. |
| `public.regle_la_couleur(p_member, p_color, p_expected_color)` | Rend `(o_status, o_colors)` : `ok`, `already_done` (même si la couleur lue a changé), `couleur_changee` (`p_expected_color`, facultative, n'est plus la couleur du membre : rien d'écrit), `couleur_prise` (la couleur de l'autre comprise : pas d'échange direct), avec la grille `[{member_id, color_slot}]` ; `couleur_invalide` (nul, hors de 1 à 6), `aucun_foyer`, `membre_introuvable` (un autre foyer), sans grille. Chacun change la sienne ou celle de l'autre. Verrou du foyer, puis les profils du foyer par `id`. |

`aujourdhui_etat` (P1) rend la couleur choisie (A-A1). Les deux fonctions publiques sont `security definer`, exécutables
par `authenticated` seul, et se bornent à `current_household()`. Voir `docs/securite.md` § 4.50. Retour arrière : en tête
de la migration.

## Appliquer un réglage validé (migration 0541, Foyer et réglages G21 ; I-A1, I-A2)

Un bloc de l'assistant propose un réglage ; il ne s'écrit qu'à sa validation, par les fonctions des écrans. Tout est
dans `private`, sans aucun droit : seule la validation du bloc (`security definer`, G22) les appelle.

| Objet | Rôle |
|---|---|
| `private.reglage_applique` | `(op uuid pk, person_id → auth.users on delete cascade, action jsonb, applied_at)` : l'action appliquée, par identifiant de bloc. RLS forcée, aucun droit, inscrite au registre de l'effacement. |
| `private.reglage_bien_forme(p_action)` | La liste fermée : `set_goals {energy_kcal, protein_g, effective_from}`, `set_notification_subject {subject ∈ fridge, week, budget, household ; enabled}`, `set_meals_to_fill {lunch, dinner}`, `set_color {color_slot}`, avec leurs clés exactes et leurs types. Aucune n'a de champ de personne. |
| `private.recapitule_un_reglage(p_person, p_action)` | `{de, a, effet}` en codes et en nombres : `de` la valeur d'aujourd'hui (les objectifs en attente d'abord, nuls avant le premier ; un monde sans choix allumé ; sans réglage, les soirs), `a` celle demandée ; `effet` : `{effective_from, first_time}` pour un objectif, `{taken}` pour une couleur, nul sinon. |
| `private.applique_un_reglage(p_op, p_action, p_de)` | Pour `auth.uid()`. Rend `{status}` : `ok` ; `already_done` (la même action rejouée) ; `identifiant_deja_utilise` (une autre action, ou une autre personne) ; `action_hors_liste` ; `aucun_foyer` (tout sauf les notifications) ; `reglage_change` (`de` n'est plus vrai, ou minuit a déplacé le jour d'effet) ; `hors_bornes` ; `couleur_prise`. Rien d'écrit sauf sur `ok`. Verrous : le foyer pour une couleur, puis la personne, puis les lignes. |

Retour arrière : en tête de la migration. Voir `docs/securite.md` § 4.72.

## L'état des réglages en une lecture (migration 0307, Foyer et réglages G23a ; R1)

Une fonction assemble l'écran des réglages ; chaque carte vient d'un fournisseur `private.carte_*`, remplaçable seul, qui
cadre lui-même `auth.uid()` et `public.current_household()` (aucun ne reçoit l'identifiant d'une personne ou d'un foyer).

| Fonction | Ce qu'elle fait |
|---|---|
| `public.etat_des_reglages(p_session)` | `security definer`, `authenticated` seul ; `28000` sans personne, `22023` sans session. Rend `{person: {first_name, color_slot}, household: {members: [{first_name, color_slot, is_me}], custom_name, seats_free} \| null, cards: {goals, notifications, kitchen, household, popote, help}, dots: {to_set, green}}` à l'heure de `public.maintenant()`. Membres dans l'ordre de `GET /household` (le responsable, puis l'ancienneté). Sans foyer : `household` nul et seules `notifications` et `help` non nulles. `dots.to_set` : `goals` puis `kitchen` quand elles sont `to_set` ; `dots.green` : `help` tant qu'un bug réparé n'est pas vu. |
| `private.carte_objectifs(p_now)` | Les dernières valeurs enregistrées (celles en attente d'abord, sinon celles en vigueur), arrondies ; `pending.effective_from` est le jour de Paris de l'attente. |
| `private.carte_notifications(p_session)` | Les abonnements des sessions actives de la personne, à l'horloge réelle (le critère de `mon_etat_d_appareil`) : `this_device` si la session donnée en a un, `other_device` sinon s'il en reste, `off` ; `devices_activated` les compte. |
| `private.carte_cuisine()` | `set` dès que `household_kitchen` a sa ligne : les codes des appareils dans l'ordre du code, le complément par son nom. |
| `private.carte_foyer()` | `alone` tant que le foyer a moins de `places_du_foyer()` membres. |
| `private.carte_popote(p_now)` | Depuis 0543 (G23), le compte de `private.ia_etat_de_popote` pour le foyer : `remaining_pct`, le plus bas des restes du jour et du mois ; `state` `full` quand Popote ne répond plus (`rest`), sinon `warn` sous `ia_seuil_jaune_pct` (à la borne, pas encore ; sans seuil, jamais), sinon `ok` (en `reduced`, un maillon plus léger répond : pas `full`) ; `blocking` : `day`, `month`, `global` ou `off` en `rest`, nul sinon (solde, maillon retiré ou en panne). Nulle sans foyer, et quand le compte ne se lit pas (un avertissement avec le seul code d'erreur ; l'écran des réglages ne tombe pas). |
| `private.carte_aide()` | `open_reports` (reçus ou vus) et `fixed_unseen` (réparés, `fixed_seen_at` nul) de la personne, avec ou sans foyer. |

Retour arrière : en tête de la migration.
