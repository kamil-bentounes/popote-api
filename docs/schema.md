# Schéma

64 tables, trois classes d'isolation. Toute policy RLS découle de la classe.

| Classe | Règle | Tables |
|---|---|---|
| **A — référentiel** | Lecture : tout authentifié. Écriture : rôle de service. | `food`, `food_yield_factor`, `unit_weight`, `unit_conversion`, `density`, `default_temperature`, `default_duration`, `typical_quantity`, `appliance_catalog`, `ingestion_job`, `instance_setting`, `non_action_pattern`, `suggested_item`, `cycle_transition` |
| **B — catalogue partagé** | Lecture : tous. `UPDATE` tracé, refusé si `confidence >= 0.8`, et **seulement sur ce que personne ne possède** (`owner_household_id is null`) ou sur ce qui est à soi — 0036/0038. Ni `INSERT` ni `DELETE`. | `recipe`, `recipe_ingredient`, `recipe_step`, `recipe_step_dependency`, `recipe_step_ingredient`, `recipe_nutrition` |

`portion` porte `source` (`session` · `manuel` · `achete`, migration 0046) : une
barquette peut naître sans session de cuisine — un plat tout prêt acheté dehors
est un REPAS, il se mange depuis la semaine et pèse dans les calories du jour.
Sa provenance est gelée par `tg_portion_source`, sans quoi le bilan mélangerait
ce qu'on a cuisiné et ce qu'on a acheté. `stock_item` porte désormais
`frozen_at` comme `portion`.

La péremption (D29) reste de quatre jours au frigo et trois mois au
congélateur, mais elle ne s'applique plus que faute de mieux : une date donnée à
l'insertion — celle imprimée sur un emballage — est respectée (0047). Elle était
écrasée en silence.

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
bloquante), ou ses gestes seuls (passive). `recipe.image_url` (0092, `https://`, 2 048
caractères au plus) : la photo du site, en lien, écrite par le rôle de service seul
(`tg_recipe_photo`). La source qui la pilote (`source_url`, `source_name`) est figée de
même sur les recettes du catalogue (`tg_recipe_source`) : le crawler de photos se fie à
`source_url`, la changer ferait écrire par le service la photo de la page de son choix.
Une recette de foyer garde sa source modifiable par son foyer.

Les colonnes du monde Cuisiner (0260), toutes nulles ou à défaut : l'appli en ligne
écrit sans les connaître. `recipe_ingredient.state` (`recognized` · `to_confirm` ·
`how_much` · `seasoning` · `no_quantity` · `not_recognized`) et `container_g` (le poids
d'un contenant écrit par la recette, `> 0`) ; `recipe_step.scale_rule` (`linear` ·
`sqrt` · `fixed`), `chained`, `needs_check`, `time_origin` (`written` · `estimated` ·
`said` · `learned`), `food_id` et `cut` (ce que l'étape découpe : nuls, pas de fusion) ;
`recipe.servings_origin` (`written` · `assumed`). Sur les recettes déjà là elles restent
nulles, et `domain/recipes` les dérive à la lecture (`grams_reference` et `confidence`,
`load_type`, `duration_source`) : `tg_class_b_guard` refuserait un rattrapage des lignes
sûres. `recipe.version` sert l'`ETag` de la fiche et l'`If-Match` qui la corrige ; seuls
les déclencheurs l'écrivent (voir ci-dessous). `recipe.title` tient en 200 caractères
(0332, `recipe_title_length`) : la liste trie sur lui et son curseur le porte.

Ce que le foyer garde de ses recettes (0261), quatre tables de classe C que le foyer
lit et qu'aucun rôle de l'appli n'écrit (`select` seul à `authenticated`, sans
politique d'écriture) : seules des fonctions `security definer` y écrivent.
`recipe_preference` (`like` · `never`, versionnée : sans ligne, la version attendue est
0) ; `household_recipe_override` (la copie du foyer qui remplace une recette du
catalogue pour ce foyer ; une copie ne remplace qu'une recette) ;
`household_container_weight` (le poids d'un contenant, `pot` · `box` · `can` · `bag` ·
`pack` · `bottle` · `jar`, par aliment, de 0 exclu à 5 kg) ; `cook_quota` (le compteur du
mois par sorte de lecture, `read` · `invent` · `ticket`). Les quatre sont dans l'export.

La session de cuisine (0330), de la même forme : le foyer lit, des fonctions écriront.
`cook_session` (du menu au rangement : `menu` · `shopping` · `ready` · `cooking` ·
`paused` · `to_store` · `stored`, ou `stopped` · `cancelled` ; l'identifiant vient du
client ; `version` sert l'`ETag`, `inputs_epoch` avance à chaque entrée du plan qui
change ; une seule session `cooking`, `paused` ou `to_store` par foyer, index
`cook_session_une_active`) ; `cook_session_recipe` (les recettes retenues, 1 à 20 parts,
`recipe_id` sans clé étrangère et le titre copié : l'ancienne appli supprime ses
recettes librement ; `dropped_at` pour une recette retirée, `operation_id` le geste qui
l'a retenue, 0335 ; `cooked`, nul pendant la cuisine, puis vrai pour une recette cuite et
faux pour une recette laissée tomber, 0390, ou dite pas cuite à « Terminer quand même »,
0391) ; `cook_session_cook` (quatre au plus : un membre du foyer, un nom
sans compte, ou un départ) ; `cook_session_appliance` (les places d'un appareil, 1 à 8,
`appliance_code` validé par la fonction qui l'écrit) ; `cook_session_transition` (la
machine à états, lue par sa garde seule). Les quatre premières sont dans l'export.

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
égales), le poids pesé (1 g à 50 kg) et l'instantané (`snapshot`) : le titre, les parts,
les parts écrites et les lignes avec leurs nutriments et leur rendement de cuisson à ce
moment, d'où le poids et les valeurs se dérivent à la lecture sans bouger quand la recette
change. Le foyer lit ; `cuisiner_dresse` et `cuisiner_pese` (0411) écrivent, sous le verrou de la
session, et avancent `cook_session.dressing_version` quand elles changent quelque chose.
`cook_storage` (0412) : le rangement d'une session, une fois (sa clé, les barquettes créées,
qui a rangé) ; `cook_pantry_debit` (0412) : ce que la session a retiré du placard, par aliment, en
grammes (`mass`) ou en pièces (`count`). Le foyer lit ; `cuisiner_range_la_session` écrit.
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
| `cree_invitation(p_hash bytea)` | `SECURITY DEFINER`, `search_path = ''`, exécutable par `authenticated` **seul** (0142). Le foyer est celui de `auth.uid()` ; verrou consultatif du foyer (attendu), **10 liens par 24 h glissantes, révoqués compris** ; rend `(etat, id, created_at, expires_at, attente)` avec `etat` = `creee`, `quota` (`attente` en secondes) ou `aucun_foyer`. Écrit `invitation_creee` dans la transaction. Aucun `p_now` : elle appelle `private.cree_invitation(p_person, p_hash, p_now)` (B19), que ni `authenticated` ni `service_role` n'exécutent. |
| `mes_invitations(p_limit, p_after_created, p_after_id)` | `SECURITY DEFINER`, `search_path = ''`, exécutable par `authenticated` **seul** (0143). Les liens en attente (ni expirés, ni utilisés, ni révoqués) du foyer de `auth.uid()`, du plus récent au plus ancien, curseur `(created_at, id)` ; rend `(id, created_at, expires_at)` : ni jeton, ni empreinte, ni nom. Sans `p_now`. |
| `revoque_invitation(p_id uuid)` | `SECURITY DEFINER`, `search_path = ''`, exécutable par `authenticated` **seul** (0143). Rend `revoquee` (événement `invitation_revoquee`), `deja` (révoqué ou échu), `utilisee` ou `inconnue` (autre foyer compris) ; ne touche jamais un lien d'un autre foyer. Sans `p_now`. |
| `private.purge_invite_link(p_now, p_lot)` | Efface les liens dont la fin de vie (la première de l'échéance, de la révocation, de l'acceptation) date de plus de 30 jours ; par lots ; `pg_cron` `invite-link-purge` à 03 h 29 UTC, gardé comme 0126. |
| `prend_les_creneaux_de_connexion(p_couple, p_account, p_ip, …)`, `libere_le_couple(p_couple, p_account)` | 0151 et 0152 (`login_throttle.last_success_at` : couple connu 30 jours, que le compte entier bloqué n'arrête pas), `SECURITY DEFINER`, `search_path = ''`, `popote_api` et `service_role` seuls. Limites de connexion : l'IP, le compte entier lu, le couple (compte, IP) puis le compte entier compté (20 refus en 24 h, 60 min fixes). Scopes `couple` et `compte_entier` ajoutés au CHECK de `login_throttle`. Détail : `docs/securite.md` § 4.3. |
| `etat_invitation(p_hash)`, `consomme_invitation(p_hash)`, `rend_invitation(p_id)`, `termine_invitation(p_id, p_person)`, `compte_pour_email(p_email)`, `reserve_reprise(p_key)`, `libere_reprise(p_key)`, `prend_un_creneau_invitation(p_scope, p_key, p_limit, p_window_s)` | 0144, `SECURITY DEFINER`, `search_path = ''`. Acceptation d'un lien (T13) : `etat_invitation` et `prend_un_creneau_invitation` pour `popote_api` et `service_role`, les autres pour `service_role` seul. `consomme_invitation` : un seul `update` atomique. Table `reprise_en_cours` (réservation de 60 s par clé HMAC d'adresse), RLS forcée, sans droit. Scopes `invitation_ip` et `invitation_link` ajoutés au CHECK de `login_throttle`. Détail : `docs/securite.md` § 4.10. |
| `journalise(p_kind, p_person, p_session, p_invitation, p_account_key, p_ip_hash, p_request_id)` | `SECURITY DEFINER`, `search_path = ''`, exécutable par `popote_api` et `service_role` (le rôle courant, pas `popote_internal`), jamais par `authenticated` (0136). Écrit une ligne de `security_event` (liste fermée de types ; clés HMAC de 32 octets, jamais d'e-mail ni d'IP). La table : RLS forcée, sans politique, aucun droit. Aide interne `private.ecrit_evenement` et purge `private.purge_journal_securite(p_now, p_lot)` dans le schéma `private`, fermé à tout rôle applicatif ; purge quotidienne par `pg_cron` (échecs de connexion 90 jours, le reste 1 an). Voir `docs/securite.md` § 4.2. |
| `verifie_mot_de_passe(p_email, p_password)` / `verifie_mot_de_passe_de(p_person, p_password)` | `SECURITY DEFINER`, `search_path = ''`, exécutables par `popote_api` **seul** (0137) ; **0150 retire ce droit à la variante par adresse** (aucun appelant), seule `verifie_mot_de_passe_de` reste exécutable. Comparent le mot de passe au hachage `$2a$` de `auth.users` par `crypt()` : la personne (ou vrai), jamais la raison du refus ; un seul `crypt()` dans toutes les branches (hachage factice sinon) ; `$2b$`, `$2y$`, banni, supprimé, SSO, anonyme, plus de 72 octets : refus. Cœur interne `private.mot_de_passe_correspond`. Voir `docs/securite.md` § 4. |
| `tg_class_b_guard` | `BEFORE UPDATE` sur les 4 tables de classe B. Pose la traçabilité, refuse les lignes sûres. Générique via `to_jsonb(old) ? 'confidence'`. |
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
| `tg_shopping_check` / `tg_shopping_check_apres` | Cocher = rang + ordre des rayons appris + entrée à l'inventaire + habitude retenue. **En base**, parce que deux téléphones cochent la même liste. Pas d’entrée à l’inventaire pour le non-alimentaire : rayons Entretien et Hygiène (0117) ; « Autre », rayon par défaut des libellés inconnus, se range. Pas de fusion avec une ligne de stock existante : décocher défait exactement ce que cocher a fait, par `shopping_item_id`. |
| `tg_session_task_duree` / `_mesure` | La durée réelle est mesurée entre « je prends » et « c'est fait », jamais demandée. Alimente `duration_observation`. |
| `tg_meal_slot_consomme` | Une case passée à « mangé » consomme sa barquette. |
| `tables_de_foyer()` | Introspection, rôle de service. Ne liste que des `BASE TABLE` — sinon la vue `price_knowledge` réclamerait un export en plus de la table qu'elle lit. Sert au test qui empêche `export_my_data` de prendre du retard sur le schéma. |
| `tg_recipe_agrege` | `AFTER INSERT/UPDATE/DELETE` sur `recipe_step` : recalcule temps actif (chaque étape compte au moins ses gestes, 0092), appareils et nombre d'étapes. **Un trigger ne rattrape pas le passé** — `scripts/recalcule.mjs` existe pour cela. |
| `tg_recipe_photo` | `BEFORE INSERT OR UPDATE OF image_url` sur `recipe` : hors rôle de service, poser ou changer la photo est refusé (`check_violation`). Une adresse posée par un compte ferait charger à tous une image de son choix, et lui dirait qui regarde et quand. Pas `security definer` : `is_service_role()` suffit, et la porte ne disparaît pas en silence le jour où elle le deviendrait. |
| `tg_recipe_source` | `BEFORE UPDATE OF source_url, source_name` sur `recipe` : hors rôle de service, changer la source d'une recette du catalogue (`owner_household_id is null`) est refusé (`check_violation`) ; le titre, les ingrédients et les étapes restent corrigeables. `scripts/relis-photos.mjs` (rôle de service) se fie à `source_url` : sans cette garde, un foyer la redirigerait et ferait poser sa photo dans le catalogue, au mépris de `tg_recipe_photo`. Les recettes de foyer gardent leur source modifiable. Même porte : `is_service_role()`. |
| `private.tg_recette_nouvelle_version` / `_version_par_ses_lignes` / `_version_par_ses_arcs` | 0260. `recipe.version` : `BEFORE INSERT OR UPDATE` sur `recipe`, 1 à la création, un de plus à chaque modification, quoi que le client envoie ; `AFTER INSERT/UPDATE/DELETE` sur `recipe_ingredient` et `recipe_step_dependency` (`security definer`, comme `tg_recipe_agrege`, qui fait déjà avancer la version quand une étape change). La recette se verrouille après la ligne, comme dans `tg_recipe_agrege` : deux écritures concurrentes de la même recette, dont l'une touche plusieurs lignes en plusieurs instructions, peuvent s'interbloquer (`40P01`) ; une fonction qui écrit une recette et ses lignes verrouille la recette d'abord. Exécutables par aucun rôle de l'application. |
| `cuisiner_prefere_une_recette(recipe, kind, version)` | 0261, `security definer`, `authenticated`. Pose « On aime » ou « Plus jamais » sur une recette du catalogue ou du foyer, ou la retire (`kind` nul) ; `set_by` est l'appelant. Rend `ok`, `version_perimee` (avec la sorte et la version courantes), `recette_introuvable` (une recette d'un autre foyer, même publique, répond comme une inconnue), `parametre_invalide` ou `aucun_foyer`. Redemander ce qui est déjà posé est un rejeu, avant la version. Sous le verrou du foyer. |
| `cuisiner_recettes(query, filters, after, limit)` | 0331, `security invoker`, `authenticated`. La liste des recettes du foyer : le catalogue (sauf celles que le foyer a remplacées) et ses recettes, jamais celles d'un autre foyer ; « Plus jamais » en sort, sauf avec `mine`. Recherche par mots dans le titre ou les ingrédients (pertinence, titre, identifiant) ; sans recherche, les aimées, les jamais essayées, puis le reste, par temps actif, titre, identifiant. Filtres `quick`, `protein`, `freezable`, `with_fridge` (au plus deux ingrédients comptés manquants, `missing_count`), `never_cooked`, `liked`, `mine`. Pages de 1 à 10 au curseur `sort_key`, `has_more` ; un paramètre hors liste lève `invalid_parameter_value`. |
| `cuisiner_supprime_une_recette(recipe, version)` | 0333, `security definer`, `authenticated`. Supprime une recette du foyer que rien n'a cuisinée : aucune `cook_session_recipe`, `portion` ni `cycle_recipe` ne la nomme, quel qu'en soit le foyer. Ses lignes, ses préférences et le remplacement qu'elle portait partent avec elle : la recette du catalogue remplacée revient. Rend `ok`, `version_perimee` (avec la version courante), `deja_cuisinee`, `recette_du_catalogue`, `recette_introuvable` (une recette d'un autre foyer, même publique, répond comme une inconnue), `parametre_invalide` ou `aucun_foyer`. Sous le verrou du foyer, puis de la recette. |
| `cuisiner_cree_une_session(id, target, day, reuse)` | 0334, `security definer`, `authenticated`. Ouvre une session au menu (cible 1 à 40, jour à venir ou nul), toujours possible ; un menu en cours du foyer rend `session_au_menu_existe` et le plus récent, sauf `reuse = false`. L'identifiant du client déjà pris par le foyer rend `replay`, par un autre `identifiant_pris`. Sous le verrou du foyer : deux créations simultanées n'ouvrent qu'un menu. Rend aussi `parametre_invalide` ou `aucun_foyer`. Les succès rendent `{status, id, version, state}`. |
| `cuisiner_regle_la_session(id, version, target, day)` | 0334, `security definer`, `authenticated`. Change la cible et le jour d'une session `menu`, `shopping` ou `ready`, à la version lue ; un jour passé déjà posé se garde, un nouveau est refusé. Oublie le plan (`plan_version`, `current_plan_id`) et avance `inputs_epoch`. Rend `ok`, `version_perimee` (avec la version courante), `session_etat_incompatible` (avec l'état), `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session. |
| `cuisiner_annule_la_session(id)` | 0334, `security definer`, `authenticated`. Annule une session `menu`, `shopping` ou `ready` (`ended_at`) après `private.cuisiner_libere_les_besoins` ; déjà annulée, `replay`. Rend aussi `session_etat_incompatible`, `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session. |
| `private.cuisiner_statut_de_session(status, session)` | 0334. `{status, id, version, state}` d'une session, la réponse des écritures de session. |
| `private.cuisiner_derniere_activite(last)` | 0334. L'instant d'activité à écrire : `maintenant()` si le dernier date d'au moins cinq minutes, sinon le même. |
| `private.cuisiner_libere_les_besoins(session)` | 0334. Retire de la liste les besoins d'une session annulée ; un corps vide tant que les courses ne l'écrivent pas. |
| `cuisiner_retient_une_recette(op, session, recipe, servings)` | 0335, `security definer`, `authenticated` ; la fonction d'un bloc « recette » de Popote. Ajoute une recette du foyer ou du catalogue au menu d'une session `menu`, `shopping` ou `ready` (1 à 20 parts, 8 recettes au plus, une recette non planifiable acceptée) ; une recette retirée revient à la fin. Rend `ok`, `replay` (le même `op`, même après un retrait), `recette_deja_retenue` (avec ses parts), `recette_sans_parts` (`yield_servings` nul), `recette_ecartee` (« Plus jamais »), `trop_de_recettes` (avec `max`), `recette_introuvable` (aussi d'un autre foyer), `session_etat_incompatible`, `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis la recette en `for key share` (sa suppression attend). |
| `cuisiner_regle_les_parts(session, version, recipe, servings)` | 0335, `security definer`, `authenticated`. Change les parts (1 à 20) d'une recette retenue, avant la cuisine, à la version lue de la session. Rend `ok`, `version_perimee`, `recette_introuvable` (absente ou retirée), `session_etat_incompatible`, `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. |
| `cuisiner_retire_une_recette(session, version, recipe)` | 0335, `security definer`, `authenticated`. Retire une recette du menu (`dropped_at`) avant la cuisine, à la version lue de la session ; mêmes statuts que `cuisiner_regle_les_parts`. Depuis 0400, aussi en cuisine (`cooking`, pas en pause), sous le verrou de la session puis de toutes ses étapes : `recette_commencee` si une étape de la recette est `done`, en main (`private.cuisiner_cartes_en_cours`) ou au minuteur `running` ; sinon `private.cuisiner_laisse_tomber`, les minuteurs libérés démarrent, `inputs_epoch + 1`, puis `private.cuisiner_finit_la_cuisson`, ou `private.cuisiner_clot_la_cuisine` (`stopped`) si plus aucune recette ne reste, et un recalcul en file (`retiree`). |
| `private.cuisiner_menu_change(session)` | 0335. Après un changement du menu : oublie le plan, avance `inputs_epoch`, note l'activité, recalcule l'état. |
| `private.cuisiner_recalcule_l_etat(session)` | 0335, sous le verrou de la session. Une session `shopping` ou `ready`, ou au menu validé, devient `ready` si ses besoins sont couverts, sinon `shopping`. |
| `private.cuisiner_besoins_couverts(session)` | 0335. Vrai s'il ne manque aucun article ; tant que les courses ne l'écrivent pas, vrai seulement pour une session sans recette. |
| `cuisiner_pose_l_equipage(session, version, cooks, appliances)` | 0340, `security definer`, `authenticated`. Remplace les cuisiniers et les appareils d'une session `menu`, `shopping` ou `ready`, à la version lue : un à quatre cuisiniers, chacun `{person_id}` (un membre du foyer, une fois) ou `{name}` (1 à 40 caractères, espaces du bord retirés), dans l'ordre de l'écran (`rank`) ; des appareils du catalogue, chacun une fois, `{code, places (1 à 8), available}`. Oublie le plan et avance `inputs_epoch` ; l'état ne change pas. Le même équipage est un rejeu, avant la version et l'état. Rend `ok`, `version_perimee` (avec la version courante), `session_etat_incompatible` (avec l'état), `cuisinier_hors_du_foyer`, `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou du foyer, puis de la session. |
| `private.cuisiner_equipage_lu(cooks, appliances)` | 0340. L'équipage demandé sous sa forme normale (`{cooks: [{person_id, name}], appliances: {code: {places, available}}}`), ou nul s'il est mal formé. |
| `private.cuisiner_equipage_de(session)` | 0340. L'équipage posé d'une session sous la même forme normale, pour reconnaître un rejeu. |
| `cuisiner_lance_la_session(session, plan_version, inputs_version)` | 0342, `security definer`, `authenticated`. « C'est parti ! » : une session `ready` passe en cuisine à `maintenant()` (`started_at`), sur son plan courant, si `plan_version` le nomme et que `inputs_version` (la version que l'appelant a recalculée depuis les entrées courantes) est la même ; le plan est copié dans `cook_step_state`, le texte d'une étape de recette lu dans sa première étape d'origine, ses lignes d'ingrédients dans toutes (0403). Une session déjà lancée rend `replay` et son état, avant tout autre contrôle. Rend aussi `session_etat_incompatible` (avec l'état), `autre_session_en_cuisine` (avec l'`id` de la session du foyer en cuisine, en pause ou à ranger), `plan_perime` (aussi quand une étape d'origine a disparu : rien n'est copié), `aucun_plan`, `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Les succès rendent `{status, id, version, state, started_at}` ; les minuteurs des étapes « sans toi » qui n'attendent rien démarrent au départ (0343). Sous le verrou du foyer, puis de la session. |
| `private.cuisiner_demarre_les_minuteurs(session, at, by)` | 0343, sous la ligne de la session que tient l'appelant. Chaque étape `alone` à faire, sans minuteur en cours, dont toutes les dépendances sont faites reçoit son minuteur `step` (créé par `by`) : il commence à `at`, ou plus tard si une dépendance a été faite après (un geste hors ligne rejoué en retard), et finit `duration_min` plus tard. Un minuteur en cours ne finit pas son étape : ce qui la suit attend « Sorti ». |
| `private.cuisiner_etapes_finies(session, now)` | 0346, lecture. Les étapes finies et l'heure de leur fin : une étape `done` à son `done_at` ; une étape `alone` à faire que personne ne sort (sans appareil, ou ajoutée par le plan comme le préchauffage) à la fin de son minuteur en cours, si elle est passée. |
| `private.cuisiner_cartes_en_cours(session, now)` | 0346, lecture. La carte en cours de chaque cuisinier (`cook_index`), dérivée et jamais stockée : sa première étape `todo`, par `rank`, dont toutes les dépendances sont finies ; `given_at`, la plus tardive de `started_at`, de la fin de ses dépendances et du dernier `done_at` du cuisinier. |
| `private.cuisiner_carte(step)` | 0346, lecture. Une étape en carte : ses champs copiés et `passable` (aucune étape `todo` ne la nomme dans `depends_on`) ; depuis 0403, `ingredients`, les lignes copiées avec leur aliment lu à l'heure de la lecture, que l'API met aux parts de la session. |
| `private.cuisiner_cuisine(session, cook, reader, now)` | 0346, lecture. L'écran du cuisinier de rang `cook` (nul : aucune carte) : `current` (avec `given_at`), `waiting_for` (sans carte en cours : les dépendances pas finies de sa prochaine étape, `ready_in_min` jusqu'à la fin de leur minuteur, nul sans minuteur), `ahead` (six étapes `todo` au plus, avec `not_before`), `progress`, `finish_at` (`started_at` + `finish_min` du plan courant + les pauses), `others` (les cuisiniers présents ; `display_name` seulement pour un cuisinier sans compte ajouté par `reader`), `others_todo` (0349 : les étapes `todo` des autres cuisiniers présents dont les dépendances sont finies, sauf leur carte en cours, dans l'ordre du plan : `cook_id`, `step_id`, `label_code`, `text`) et `timers` (en cours, `ringing` dès `ends_at`). |
| `cuisiner_cuisine(session, cook_id)` | 0346, `security definer`, `authenticated`. La cuisine à `maintenant()`, rendue avec `server_now` : le cuisinier de l'appelant, ou `cook_id` s'il est le sien ou un cuisinier sans compte qu'il a ajouté (sinon `geste_d_un_autre_compte`, aussi pour un cuisinier inconnu ; 0347 lit ce rang par `private.cuisiner_rang_du_cuisinier`). Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. Aucun verrou. |
| `private.cuisiner_rang_du_cuisinier(session, cook_id, person)` | 0347, lecture. Le rang du cuisinier que `person` fait agir : le sien (`cook_id` nul), ou `cook_id` s'il est le sien ou un cuisinier sans compte qu'elle a ajouté ; nul sinon. |
| `private.cuisiner_fait(session, cook, step, by, at, offline)` | 0347, sous les verrous de l'appelant. « Fait » : si `step` est la carte en cours du cuisinier de rang `cook` à `at`, l'étape passe `done` (`done_at = at`, `done_by = by`) et, depuis 0398, se mesure (`private.cuisiner_mesure` depuis le `given_at` de la carte ; `offline`, faux par défaut, vrai pour le geste hors ligne), les minuteurs qu'elle libère démarrent (`cuisiner_demarre_les_minuteurs`), la session avance `inputs_epoch` (un recalcul lu avant ne se pose plus), `last_gesture_at` et `last_activity_at` ; rend `{status: ok, step_id, done_at}`. Sinon rien n'est écrit : `etape_deja_prise` pour une étape d'un autre cuisinier, `plan_perime` pour toute autre (inconnue, sans cuisinier, à lui mais pas en cours, déjà faite). |
| `cuisiner_fait(session, key, cook_id, step)` | 0347, `security definer`, `authenticated`. Le « Fait » en ligne, à `maintenant()`, sur le cuisinier de l'appelant ou `cook_id` (`private.cuisiner_rang_du_cuisinier`). Une `key` déjà vue dans `cook_gesture`, avant tout autre contrôle : rend son résultat gardé à la même personne, `geste_d_un_autre_compte` à une autre, `identifiant_pris` pour un autre geste. Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, `geste_d_un_autre_compte` pour un cuisinier qui n'est pas le sien, et les refus de `private.cuisiner_fait` ; un succès écrit son geste (`kind = done`, `offline = false`, `result`), un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_annule_le_fait(session, step, at)` | 0348, sous les verrous de l'appelant. Annule le « Fait » de `step` si l'étape est `done` et qu'aucune étape qui en dépend, même de loin (`depends_on`, de proche en proche), n'est `done`, `skipped` ni la carte en cours d'un cuisinier à `at` (donnée, même pas commencée, critère 31) : l'étape redevient `todo` (`done_at` et `done_by` nuls), les minuteurs en cours de ces étapes passent `cancelled`, la session avance `inputs_epoch` et `last_activity_at` ; rend `{status: ok, step_id, cancelled_at}`. Sinon rien n'est écrit : `annulation_impossible`. |
| `cuisiner_annule_un_fait(session, key)` | 0348, `security definer`, `authenticated`. L'annulation en ligne, à `maintenant()`, du « Fait » gardé sous `key` (`cook_gesture`, `kind = done`) : `geste_introuvable` sans lui, `geste_d_un_autre_compte` s'il est d'une autre personne ; déjà annulé (`cook_gesture.cancelled_at`, 0348), il rend le même accusé sans rien écrire, avant le contrôle de l'état. Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, et `private.cuisiner_annule_le_fait` ; un succès écrit `cancelled_at`. `annulation_impossible` porte `cook_id`, le cuisinier de l'étape s'il est celui de l'appelant ou un cuisinier sans compte qu'il a ajouté, nul sinon. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_bilan(session)` | 0390, lecture. Le bilan d'une session cuite (`to_store` ou `stored` depuis 0391 ; une session arrêtée n'en a pas), nul avant : `real_min` (de `started_at` à `ended_at`, moins les pauses coupées à cet intervalle, arrondi à la minute), `planned_min` (`finish_min` du plan courant), `delta_min` (`real_min - planned_min`), `proposals` (`private.cuisiner_propositions_de_duree`, depuis 0404). |
| `private.cuisiner_finit_la_cuisson(session, at)` | 0390, sous les verrous de l'appelant (la session, puis ses étapes). Rien, et rend nul, hors de `cooking`, sans étape gardée, ou si une étape non `dropped` n'est pas finie à `at` (`private.cuisiner_etapes_finies` : une étape `skipped` ou un plat pas sorti ne l'est pas). Sinon, depuis 0391, `private.cuisiner_clot_la_cuisine(session, at, ended_at, '{}')` avec `ended_at` à la dernière fin d'étape : la session passe `to_store` et rend `private.cuisiner_bilan`. Les minuteurs à la demande continuent. 0390 la fait appeler par `private.cuisiner_fait`, qui ajoute alors `finished` à son résultat (gardé avec le geste), et `public.cuisiner_cuisine` rend `finished` (nul avant la fin). |
| `private.cuisiner_finit_les_cuissons(now)` | 0390, `pg_cron` chaque minute (`cuisiner-fin-des-cuissons`, à `maintenant()`). Pour chaque session `cooking` dont un minuteur d'étape a fini, prise `for update skip locked` puis ses étapes par `step_id` : `private.cuisiner_finit_la_cuisson` ; rend le nombre de sessions finies. Une session tenue par un geste est reprise la minute suivante. |
| `private.cuisiner_reste_a_finir(session, now)` | 0391, lecture. « Terminer quand même » : `{steps, recipe_ids}`, les étapes non `dropped` qui ne sont pas finies à `now` (`skipped` comprises ; `{step_id, label_code, text, recipe_ids}`, par `rank`) et les recettes non retirées qu'elles touchent (par `position`). Nul hors de `cooking`, quand tout est fini, quand un cuisinier a une carte en cours (`private.cuisiner_cartes_en_cours`) ou quand une de ces étapes a un minuteur `running` (qui tourne ou sonne : un plat pas sorti). `public.cuisiner_cuisine` le rend (`forced_finish`). |
| `private.cuisiner_clot_la_cuisine(session, now, ended_at, cooked)` | 0391, sous les verrous de l'appelant (la session, puis ses étapes). Les étapes « sans toi » finies par leur minuteur à `now` passent `done` à sa fin (`done_by` nul) et ces minuteurs `done` ; `cooked` sur les recettes (faux si retirée, sinon la réponse de `cooked`, un objet `{recipe_id: boolean}`, vrai sans réponse) ; la session passe `to_store` si une recette est cuite, `stopped` sinon, avec `ended_at` ; `private.cuisiner_prepare_le_dressage` pour `to_store` ; rend `private.cuisiner_bilan` (nul pour `stopped`). Les autres étapes gardent leur état, les minuteurs à la demande continuent. |
| `cuisiner_termine_quand_meme(session, cooked)` | 0391, `security definer`, `authenticated`. « Terminer quand même », à `maintenant()`, par tout membre du foyer : `parametre_invalide` si `cooked` n'est pas un objet de booléens ; `session_etat_incompatible` (avec `state`) hors de `cooking` ; `terminer_impossible` si `private.cuisiner_reste_a_finir` est nul ; `recettes_a_revoir` si les clés de `cooked` ne sont pas exactement ses `recipe_ids` ; sinon `private.cuisiner_clot_la_cuisine(session, now, now, cooked)` et `{status: ok, state, finished}`. Un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id` : de deux envois simultanés, le second trouve la session finie. Le placard n'est pas débité. |
| `private.cuisiner_geste_de_minuteur(session, kind, timer, by, at)` | 0392, sous les verrous de l'appelant. « Sorti » (`out`) ou « + 5 min » (`plus5`) sur le minuteur `timer` de la session, sous son verrou : `minuteur_introuvable` pour un autre ; `{status: ok, outcome: already_done}` sans rien écrire pour un minuteur déjà arrêté ou, en `plus5`, une étape que `cuisiner_etapes_finies` dit finie à `at` (un repos à son minuteur) ; `session_etat_incompatible` (avec `state`) pour le minuteur d'une étape hors de `cooking` et `paused` (un minuteur `custom` se touche dans tout état). `plus5` : `generation + 1`, `ends_at = greatest(ends_at, at) + 5 min`, rend `ends_at` ; sur le minuteur d'une étape, `private.cuisiner_rallonge` (0404). `out` : le minuteur passe `done` ; pour une étape, elle passe `done` (`done_by = by`), avec son geste de sortie (`exit_take_out`, `exit_turn_off`) si ses autres dépendances sont finies, puis `cuisiner_demarre_les_minuteurs` et `cuisiner_finit_la_cuisson` (`finished`) ; `done_at` est la fin d'un repos déjà fini à son minuteur, `at` sinon. Avance `inputs_epoch` pour le minuteur d'une étape, `last_gesture_at` et `last_activity_at`. |
| `cuisiner_geste_de_minuteur(session, key, kind, timer)` | 0392, `security definer`, `authenticated`. Le geste sur un minuteur en ligne, à `maintenant()`, par tout membre du foyer. Une `key` déjà vue dans `cook_gesture` : son résultat gardé à la même personne, `geste_d_un_autre_compte` à une autre, `identifiant_pris` pour un autre `kind` ou un autre minuteur. Puis `private.cuisiner_geste_de_minuteur` ; un succès (`already_done` compris) écrit son geste (`kind`, `target_id` = le minuteur, `result`), un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`, puis du minuteur. |
| `cuisiner_lance_un_minuteur(session, timer, minutes, label_code)` | 0392, `security definer`, `authenticated`. Un minuteur à la demande (`kind = custom`, sans étape), à `maintenant()`, de 1 à 600 minutes, `label_code` nul ou `^[a-z][a-z_]{0,39}$` (sinon `parametre_invalide`). Un `timer` déjà pris rend le même minuteur s'il est de la personne, dans la session, avec les mêmes minutes et le même libellé, `identifiant_pris` sinon. Puis `session_etat_incompatible` (avec `state`) hors de `cooking` et `paused`, `trop_de_minuteurs` à 10 minuteurs à la demande en cours ; rend `{status: ok, timer: {id, minutes, label_code, started_at, ends_at}}`. Rend aussi `session_introuvable` ou `aucun_foyer`. Sous le verrou de la session. |
| `private.cuisiner_geste_rejoue(session, key, person, kind, target)` | 0393. Le geste gardé sous `key` dans `cook_gesture` : nul si la clé est neuve, `geste_d_un_autre_compte` si elle est à une autre personne, `identifiant_pris` pour un autre `kind` ou une autre cible (`is distinct from` : la cible d'une pause est nulle), le résultat gardé sinon. |
| `private.cuisiner_passe(session, cook, step, at)` | 0393, sous les verrous de l'appelant. « Passer » l'étape `step` du cuisinier de rang `cook` : elle doit être `todo` et à lui, sinon `etape_deja_prise` (l'étape d'un autre cuisinier) ou `plan_perime` (inconnue, sans cuisinier, faite ou déjà passée). Si une étape `todo` la nomme dans `depends_on` : `{status: etape_non_passable, needed_by: [{step_id, label_code, text, recipe_ids}]}` par rang, sans rien écrire. Sinon elle passe `skipped` (`done_at` nul), `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at` ; rend `{status: ok, step_id}`. Ne finit jamais la cuisine : une étape passée bloque la fin normale. |
| `private.cuisiner_met_en_pause(session, at)` | 0393, sous les verrous de l'appelant. Une session `paused` rend `{status: ok, outcome: already_done, paused_at}` (le début de la pause ouverte), sans rien écrire ; hors de `cooking`, `session_etat_incompatible` (avec `state`). Sinon : `state = paused`, `last_gesture_at` et `last_activity_at` (`inputs_epoch` ne bouge pas), une pause ouverte à `at` dans `cook_pause` (une pause vide [at, at] laissée par une reprise au même instant se rouvre) ; rend `{status: ok, outcome: applied, paused_at: at}`. |
| `cuisiner_passe(session, key, cook, step)` | 0393, `security definer`, `authenticated`. « Passer » en ligne, à `maintenant()`, pour le cuisinier de la personne ou un cuisinier sans compte qu'elle a ajouté (`cook`). Une `key` déjà vue : `private.cuisiner_geste_rejoue`. Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, `geste_d_un_autre_compte` pour un cuisinier qui n'est pas le sien, puis `private.cuisiner_passe` ; un succès écrit son geste (`kind = skip`, `target_id` = l'étape), un refus n'écrit rien. Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `cuisiner_met_en_pause(session, key)` | 0393, `security definer`, `authenticated`. « Pause » en ligne, à `maintenant()`, par tout membre du foyer. Une `key` déjà vue : `private.cuisiner_geste_rejoue`. Puis `private.cuisiner_met_en_pause` ; un succès (`already_done` compris) écrit son geste (`kind = pause`, `target_id` nul). Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session. |
| `cuisiner_reprend(session)` | 0393, `security definer`, `authenticated`. « Reprendre », à `maintenant()`, par tout membre du foyer, sans clé (la route est idempotente par `Idempotency-Key`). Une session `cooking` rend `{status: ok, state: cooking, finished: null}` sans rien écrire ; hors de `paused`, `session_etat_incompatible` (avec `state`). Sinon : la pause ouverte se ferme (`to_at = greatest(from_at, maintenant())`), `state = cooking`, `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at`, puis `cuisiner_finit_la_cuisson` ; rend `{status: ok, state, finished}`, `to_store` et le bilan si la dernière étape a fini pendant la pause. Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `cuisiner_geste_hors_ligne(person, session, key, kind, target, cook, at)` | 0394, `security definer`, `popote_api` seul (aucun rôle de personne ne donne une heure). Un geste de la file hors ligne (`done`, `skip`, `out`, `plus5`, `pause`) à l'heure `at` que l'API a recalculée du jeton de synchro ; `person` est celle de la session de l'API. `parametre_invalide` pour un geste mal formé (`target` nul seulement pour `pause`, un minuteur pour `out` et `plus5`, `cook` seulement pour `done` et `skip`) ; `aucun_foyer` ; `session_introuvable` hors du foyer de `person`. Une `key` déjà vue : `private.cuisiner_geste_rejoue`, avant toute borne. `session_etat_incompatible` pour `done` et `skip` hors de `cooking` ; `geste_d_un_autre_compte` pour un cuisinier qui n'est pas le sien. Puis les bornes, à `maintenant()` : `at` pas plus de 2 s dans le futur, pas plus vieille que 12 h, pas avant `started_at` ; `done` et `skip`, pas avant la dernière étape faite du cuisinier ; `done`, pas avant le `given_at` de la carte ; `out` et `plus5`, pas avant le départ du minuteur ; `pause`, pas avant la fin de la dernière pause : sinon `geste_hors_bornes`, sans rien écrire. Puis `private.cuisiner_fait`, `cuisiner_passe`, `cuisiner_met_en_pause` ou `cuisiner_geste_de_minuteur` à `at` ; un succès écrit son geste (`offline = true`, `at`) et `last_gesture_at` ne recule pas. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_mesure(session, step, given_at, at, offline)` | 0398, sous les verrous de l'appelant. La mesure d'une étape faite, si elle vient d'une seule étape de recette (ni fusionnée ni ajoutée par le plan) dont la règle, écrite ou par sa nature (`hands` : `linear`, `watch` : `sqrt`), n'est pas fixe, et si la recette a ses parts écrites : `at − given_at` moins le recouvrement des pauses, au facteur parts de la session sur parts écrites, dans `cook_duration_sample` ; puis `private.cuisiner_apprend`. |
| `private.cuisiner_duree_apprise(household, recipe_step)` | 0398, lecture. Les mesures du foyer pour l'étape, hors ligne écartées, chacune ramenée aux parts écrites par son propre facteur (`private.cuisiner_multiplicateur`, les bornes de `domain/recipes/durations`) ; celles sous le quart ou au-delà du quadruple de la durée écrite sont écartées. À partir de trois retenues : leur médiane en `numeric`, arrondie à la minute, demi vers le haut, au moins une (`minutes`), et leur nombre (`learned_from`) ; aucune ligne sinon. |
| `private.cuisiner_apprend(household, recipe_step)` | 0398, sous les verrous de l'appelant. Pose dans `household_step_duration` la durée de `private.cuisiner_duree_apprise` (`learned`), ou retire la durée apprise s'il n'y en a plus ; une durée `said` ne change jamais. |
| Trigger `cook_step_state_oublie_la_mesure` | 0398, `AFTER UPDATE OF state` sur `cook_step_state`. Une étape `done` qui ne l'est plus (« Annuler », « Raté » refaire) perd sa mesure, et `private.cuisiner_apprend` recalcule la durée apprise. |
| `cuisiner_change_de_presence(session, cook, present)` | 0396, `security definer`, `authenticated`. « Je m'en vais » (`present = false`) ou l'arrivée (`true`) d'un cuisinier de la session, à `maintenant()`, par tout membre du foyer, sans clé (la route est idempotente par `Idempotency-Key`). Un cuisinier d'une autre session : `cuisinier_introuvable` ; hors de `cooking` et `paused` : `session_etat_incompatible` (avec `state`) ; un cuisinier déjà dans l'état demandé (présent : `present and departed_at is null`) rend `{status: ok, outcome: already_done, cook_id, present, state}` sans rien écrire. L'arrivée d'un compte qui n'est plus du foyer, ou supprimé, rend `cuisinier_hors_du_foyer`. Sinon : `present`, `departed_at` (`maintenant()` au départ, nul à l'arrivée), `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at` ; le dernier départ d'une session `cooking` la met en pause (`private.cuisiner_met_en_pause`). Ni étape ni minuteur ne changent. Rend aussi `session_introuvable`, `parametre_invalide` ou `aucun_foyer`. Sous le verrou du foyer, puis de la session, puis du cuisinier. |
| `cuisiner_signale_une_panne(session, appliance)` | 0396, `security definer`, `authenticated`. « Le four est pris » : `available = false` sur l'appareil de la session, `inputs_epoch + 1`, `last_gesture_at` et `last_activity_at`, par tout membre du foyer. `appareil_introuvable` pour un appareil que la session n'a pas ; hors de `cooking` et `paused`, `session_etat_incompatible` (avec `state`) ; un appareil déjà indisponible rend `outcome: already_done` sans rien écrire. Rend `{status: ok, outcome, appliance}`, ou `session_introuvable`, `parametre_invalide`, `aucun_foyer`. Sous le verrou de la session, puis de l'appareil. |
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
| `cuisiner_entrees_du_menu(session)` | 0401, `security definer`, `authenticated`, lecture. Les entrées du classement d'un menu (`domain/menu_proposal.py`) : la cible, l'époque, les membres, les cuisiniers et les appareils disponibles de la dernière session passée par « prête » (`appliances` nul sans elle ou sans appareil : aucun filtre, A18), les objectifs moyens du foyer, ses allergies (nulles tant qu'elles ne sont pas connues), les recettes visibles, planifiables, avec des parts et sans « Plus jamais » (aliments, ingrédient principal, placard, dernière cuisine) et leurs aliments. Avant la cuisine seulement (`session_etat_incompatible`). |
| `private.cuisiner_cibles_du_menu(household)` | 0401, lecture. Les moyennes des derniers objectifs du jour des membres (`kcal`, `protein_g`), jamais par personne. |
| `cuisiner_propose_un_menu(session, epoch, menu)` | 0401, `security definer`, `authenticated`. Garde une heure le menu `[{recipe_id, servings}]` (1 à 8 recettes distinctes, 1 à 20 parts) sous l'empreinte qu'elle calcule et l'époque lue ; la session ne change pas. Depuis 0402, sous le verrou de la session, puis des travaux : met en file le calcul de son temps (`cook_job` `preview`, `menu_hash`, l'époque), ou reprend celui du même menu à la même époque en file, en cours ou fini ; remplace un autre `preview` en file de la session ; efface ceux finis depuis plus d'une heure. Rend `{status, hash, preview: {id, state, minutes, to_start}}`, `preview` nul pour une époque dépassée. |
| `cuisiner_menu_a_planifier(household, menu)` | 0402, `security invoker`, `authenticated`, lecture. Le menu `[{recipe_id, servings}]`, dans l'ordre donné, sous la forme que lit le calcul : chaque recette avec ses parts écrites et ses étapes (nature, minutes, règle, appareil, dépendances, `household_minutes` du foyer). Une recette d'un autre foyer se lit nulle, même sous `security definer`. `cuisiner_entrees_de_la_session` s'en sert. |
| `private.cuisiner_entrees_d_un_apercu(session, menu_hash)` | 0402, lecture, pour `cuisiner_lit_les_entrees`. Les entrées d'un `preview` : le menu proposé, les cuisiniers présents et les appareils disponibles de la session si elle a son équipage ; sinon tous les cuisiniers et les appareils disponibles de la dernière session passée par « prête » ; sinon un cuisinier par membre et tout le catalogue à sa capacité. Nul quand la proposition est partie. |
| `cuisiner_valide_un_menu(op, session, menu_hash)` | 0401, `security definer`, `authenticated`. « Ça me va » : sous le verrou de la session, puis des recettes en `for key share`, relit la proposition (même époque, pas expirée) et revérifie chaque recette ; retire les recettes hors du menu, retient les autres avec leurs parts et `op`, pose `menu_validated_at`, efface les propositions et suit `cuisiner_menu_change`. `menu_perime` sinon ; `replay` pour un `op` déjà retenu. |
| `private.cuisiner_ecart_au_plan(session, step, at)` | 0400. `at` moins la fin de l'étape dans le plan courant (son ancre `origin_at`, plus `start + duration` minutes, plus les pauses depuis l'ancre jusqu'à `at`) ; nul pour une étape que le plan n'a pas ou un plan sans ancre. |
| Triggers du recalcul (`private.tg_cuisiner_met_en_file_un_recalcul`) | 0400, `security definer` (ils partent au commit, sous le rôle de l'appelant), `deferrable initially deferred` : ils voient l'état de la session au commit ; leur condition se lit à l'écriture. Mettent un recalcul en file : une étape passée `done` à plus de 5 minutes de son plan (`ecart`) ; un geste `skip` (`passee`), `redo` ou `drop` (`ratee`) ; un cuisinier qui part (`depart`) ou revient (`arrivee`) ; un appareil indisponible (`panne`) ; une pause fermée (`reprise`) ; un minuteur d'étape repoussé à plus de 5 minutes de son plan (`rallonge`). Un recalcul posé pour une époque passée remet le sien en file (`perimee`). |
| `cuisiner_signale_un_rate(session, key, step, choice)` | 0397, `security definer`, `authenticated`. « Raté » en ligne, à `maintenant()`, par tout membre du foyer : `choice` vaut `redo` ou `drop`, sinon `parametre_invalide`. Une `key` déjà vue : `private.cuisiner_geste_rejoue` (`kind` = `choice`, cible = l'étape). Puis `session_etat_incompatible` (avec `state`) hors de `cooking`, et `private.cuisiner_rate` ; un succès écrit son geste (`cook_gesture.kind` admet `redo` et `drop` depuis 0397), un refus n'écrit rien. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id`. |
| `private.cuisiner_rappelle(session, kind, key, send_at, ttl_s, except)` | 0395. Met le push `kind` en file (`private.met_en_file_push`, clé `key`) pour chaque cuisinier présent, avec compte, sans `departed_at` et toujours membre du foyer de la session, sauf `except`. Une ligne déjà échue (`send_at + ttl_s` passé : un geste rejoué tard) n'est pas écrite. |
| `private.cuisiner_retire_de_la_file(kinds, keys)` | 0395. Passe à `dropped` les lignes `queued` de ces types et clés (index `push_outbox_en_file_par_cle`) ; une ligne déjà prise ou partie n'est pas rattrapée. |
| Triggers `cook_timer_rappels` et `cook_session_rappels` | 0395 (S9c). Un minuteur qui passe `running` (création, ou génération suivante par « + 5 min ») met en file `cook_timer_rang` à `ends_at` et `cook_timer_forgotten` 10 min après (clés `timer:<id>:<génération>` et `…:forgot`, 1 h de vie) ; un minuteur qui quitte `running` ou change de génération retire ceux de l'ancienne. `ready → cooking` : `cook_started` aux autres cuisiniers (clé `start:<session>`, 15 min, pas à `auth.uid()`). `→ to_store` : `cook_to_store` une heure après `ended_at` (ou l'instant du changement), clé `store:<session>`, retiré quand la session quitte `to_store`. |
| `private.cuisiner_prepare_le_dressage(session)` | 0410 (le corps que 0390 attendait), sous le verrou de la session que prend la fin de la cuisine. Une ligne de `cook_dressing_recipe` par recette retenue : `cooked` copié (faux s'il est nul), autant de barquettes que de parts, et l'instantané des entrées du calcul (titre, parts, parts écrites, lignes avec nutriments et rendement de cuisson). Une ligne déjà posée ne change pas. |
| `cuisiner_cibles_du_dressage(session, person)` | 0410, `security definer`, `popote_api` seul (A22). Les objectifs du jour (`kcal`, `protein_g`, de `nutrition_target_courante`) des membres du foyer de la session, si `person` en est ; rien sinon. Le calcul du dressage les lit ; aucune réponse ne les porte. |
| `cuisiner_dresse(session, version, recipes)` | 0411, `security definer`, `authenticated`. Pose, pour chaque `{recipe_id, containers, split}`, le nombre de barquettes (1 à 40) et leur partage (des membres du foyer, dont la somme fait `containers` ; nul : parts égales). Sous le verrou du foyer puis de la session ; `version_perimee` (avec `version`) si `version` n'est pas `dressing_version`, puis `session_etat_incompatible` (avec `state`) hors de `to_store`, `parametre_invalide`, `partage_hors_du_foyer`, `recette_non_dressee` pour une recette pas cuite : tout se valide avant d'écrire. Avance `dressing_version` si quelque chose change ; rend `{status: ok, version}`. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. |
| `cuisiner_pese(session, recipe, grams)` | 0411, `security definer`, `authenticated`. Pose le poids pesé (1 g à 50 kg) d'une recette cuite, sous le verrou de la session ; mêmes refus que `cuisiner_dresse`, sans la version ni le partage. Avance `dressing_version` si le poids change ; rend `{status: ok, version}`. La confirmation hors de la moitié au double de l'estimation est faite par l'API, qui seule calcule l'estimation. |
| `cuisiner_range_la_session(person, session, key, version, cooked_on, lots, debits)` | 0412, `security definer`, `popote_api` seul, au nom de `person` (`portion_event` dit qui a rangé). « Tout ranger » : sous le verrou du foyer, de la personne puis de la session. Une session déjà rangée rend `replay` avec ses barquettes, quelle que soit la clé ; puis `dressage_change` (avec `version`) si `version` n'est pas `dressing_version` ou qu'une barquette nomme une recette pas cuite ou un non-membre, `session_etat_incompatible` (avec `state`) hors de `to_store`, `cuit_le_invalide` hors des quatre derniers jours à Paris, `barquette_invraisemblable` hors des bornes de 0120 (5 kg, 6 000 kcal, 1 kg par nutriment), une barquette mal formée lève. Sinon crée les barquettes (`source = 'session'`, titre de l'instantané, `prepared_at` le jour de cuisson à minuit à Paris, `frozen_at` de même au congélateur), retire le placard (`private.cuisiner_debite_le_placard`), passe la session `stored` et écrit `cook_storage` ; rend `{status: ok, portion_ids}`. Rend aussi `session_introuvable` (aussi pour un autre foyer) ou `aucun_foyer`. |
| `private.cuisiner_debite_le_placard(household, session, debits)` | 0412, sous les verrous de l'appelant (les lignes de l'aliment, par identifiant). Par aliment, `consume` retire au plus ce que le placard tient, `set_to` laisse ce que la personne dit qu'il reste (T5) ; ne comptent que les lignes à quantité de la mesure (`mass` : g et ml ; `count` : sans unité ou `u`). Les plus anciennes d'abord, une ligne vidée est supprimée ; journal dans `cook_pantry_debit`. Le rangement l'appelle, l'arrêt d'une session aussi (T2). |
| `cuisiner_prend_une_etape(session, step, cook_id, helped_cook_id)` | 0349, `security definer`, `authenticated`. « Aider » : donne `step` au cuisinier de l'appelant ou `cook_id` (`private.cuisiner_rang_du_cuisinier`), à `maintenant()`. `session_etat_incompatible` (avec `state`) hors de `cooking`, `geste_d_un_autre_compte` pour un cuisinier qui n'est pas le sien, `plan_perime` pour un `helped_cook_id` hors de la session. Puis, sur l'étape : `plan_perime` si elle est inconnue, `dropped` ou sans cuisinier ; `{status: ok, step_id}` sans rien écrire si elle est déjà à ce cuisinier ; `etape_deja_prise` si elle n'est plus à `helped_cook_id`, n'est plus `todo` ou est sa carte en cours ; `plan_perime` si ses dépendances ne sont pas finies. Sinon `cook_index` passe au cuisinier, la session avance `inputs_epoch` et `last_activity_at` ; rend `{status: ok, step_id}`. Rend aussi `session_introuvable` (aussi pour un autre foyer), `parametre_invalide` ou `aucun_foyer`. Sous le verrou de la session, puis de toutes ses étapes par `step_id` : de deux prises simultanées, une seule passe (critère 17). |
| `private.cuisiner_garde_la_session` | 0330, `BEFORE INSERT OR UPDATE` sur `cook_session`. Une session naît au menu, en version 1 ; chaque modification avance `version` de un, quoi qu'elle écrive ; `household_id` et `created_on` ne changent pas ; un changement d'état absent de `cook_session_transition` est refusé (`check_violation`). Exécutable par aucun rôle de l'application. |
| `private.cuisiner_garde_une_recette_retenue` | 0330, `BEFORE INSERT OR UPDATE OF session_id` sur `cook_session_recipe`. Une recette n'entre que dans une session `menu`, `shopping` ou `ready`, et n'en change pas ; une session qu'elle ne lit pas refuse (`check_violation`) ; la ligne de session prise en partage fait attendre un départ en cuisine en cours. Exécutable par aucun rôle de l'application. |
| `private.cuisiner_garde_un_cuisinier` | 0330, `BEFORE INSERT OR UPDATE OF person_id, session_id` sur `cook_session_cook`. Un cuisinier ne change pas de session, et une session qu'elle ne lit pas refuse. Sous le verrou du foyer (celui d'un départ) : quatre cuisiniers au plus par session, partis compris, et un cuisinier avec compte est membre du foyer de la session (`check_violation`). Quand la clé étrangère efface la personne, il pose `present = false` et `departed_at`, sans verrou : l'effacement d'un compte n'est jamais refusé. Exécutable par aucun rôle de l'application. |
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
nul compte comme avant la 0092. La même règle est écrite côté client dans
`src/lib/recettes/temps.ts` (`minutesDeMains`), et `tests/recettes.test.ts` vérifie que les
deux disent la même chose : si l'une change, l'autre doit suivre.

Après un recalcul, cette requête doit rendre **0** :

```sql
select count(*) from recipe r
where exists (select 1 from recipe_step s where s.recipe_id = r.id)
  and active_time_min is distinct from (
    select coalesce(sum(case when load_type in ('actif','bloquant')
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
| `density` | 6 | Construite à la main, rattachée à un code CIQUAL |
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

### `password_reset` : les liens de réinitialisation du mot de passe (0146, étape 0.4 T15a)

`id`, `person_id` (`auth.users`, cascade, indexée), `token_hash` (**SHA-256 du jeton, 32 octets, unique** : le jeton n'est
jamais écrit), `created_at`, `expires_at` (défaut +30 minutes, `CHECK` : jamais plus de 30 minutes), `used_at`,
`revoked_at`. Un index unique partiel garantit **un seul lien actif par personne**. Aucun droit, RLS activée et forcée,
sans politique : `public.cree_reinitialisation(p_email, p_hash)` (`popote_api` et `service_role`) révoque les liens actifs et
en écrit un neuf pour un compte ni banni ni supprimé, avec profil et foyer ; sinon rend null. `private.purge_password_reset`
efface la fin de vie + 7 jours (`pg_cron` `password-reset-purge`, 03 h 37 UTC, gardé comme 0142). L'usage du lien est T15b.
Table neuve, aucun appelant dans l'appli en ligne. Retour arrière : en tête de la migration.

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

### La connexion par clé d'accès (0154, étape 0.4bis S9a)

`login_session.opened_with_credential` (uuid, nulle, **sans clé étrangère** : supprimer une clé ferme ses sessions, S10 ; index partiel). `webauthn_challenge` : `person_id` et
`session_id` deviennent nullables, `purpose` accepte `authentication`, un `CHECK` lie but, personne et session (un défi de connexion n'a ni l'une ni l'autre) ; index partiel des
défis de connexion sur `expires_at`. `login_throttle.scope` gagne `cle_ip` et `cle_defi_ip` ; `security_event.kind` gagne `connexion_par_cle` et `cle_suspecte`. Cinq fonctions
publiques pour `popote_api` seul (`cree_un_defi_anonyme`, `consomme_un_defi_anonyme`, `prend_un_creneau_de_cle`, `cle_pour_connexion`, `ouvre_une_session_par_cle`), quatre variantes à
`p_now` et `private.purge_defis_anonymes` dans `private` (pg_cron `webauthn-defis-anonymes-purge`, chaque heure). Objets neufs, trois `CHECK` élargis, une colonne nulle : compatible avec
l'appli en ligne. Retour arrière : en tête de la migration. Voir `docs/securite.md` § 4.17.

## Le Budget neuf (migrations 0156 à 0159, 0162, 0163, 0165, 0166, 0169, 0170, 0178)

Tables et fonctions neuves, préfixe `budget_`, sans lien avec l'ancien budget (qui reste jusqu'à la bascule).

| Objet | Ce qu'il porte |
|---|---|
| `public.budget_*` pures (0156) | Les règles de calcul de la spec, en centimes : `budget_repartit`, `budget_mensualise`, `budget_garde_du_mois`, `budget_reserve`, `budget_manque_d_echeance`, `budget_finir_le_mois`, `budget_virement`, `budget_point`, `budget_parts_du_reste`… `immutable`, sans table ni horloge ; domaines `budget_centimes` (10^10 au plus) et `budget_periode`. Un oracle Python indépendant les éprouve (`tests/unit/oracle_budget.py`). |
| `budget_plan` | Un plan par foyer : `drafting`, `posed`, `paused` (transitions gardées), `version` (+1 à chaque changement utile), `author_id` (celui qui a posé), dates figées. |
| `budget_seat` | Deux places par foyer ; `person_id` nul tant que l'autre n'a pas rejoint le foyer ; revenu, accords (`income_confirmed_at`, `share_accepted_at`). |
| `budget_charge` | Une charge « à deux » (`shared`) ou à une place (`seat`), `natural_key` (identité ; celle d'une charge sans pastille suit son renommage), `version`, `last_block_id`. |
| `budget_plan_baseline` (0162) | Un instantané par foyer du dernier plan accepté : places et revenus, charges à deux, règle de partage. Écrit à la validation puis à chaque « D'accord » ; les virements en viennent. |
| `budget_month` (0163) | Un mois du budget : `prepared_at` (le 29 d'avant, 0 h de Paris), `opened_at` (le 1er), `plan_snapshot` (le budget accepté sur lequel il a été figé). Jamais avant `tracking_from`. |
| `budget_month_line` | Une ligne par charge à deux du mois, figée à la préparation ; seuls `reserve_cents`, `topup_cents` (manque d'échéance) et `seen_operation_id` bougent. |
| `budget_transfer` | Un virement par place et par mois : part, manque d'échéance, ajustement, avances, report, montant. Figé par déclencheur ; le montant ne change que sous `popote.budget_virement`, la réception sous `popote.budget_reception`, l'annonce sous `popote.budget_annonce` (`private.budget_autorise`). |
| `budget_transfer_deduction` | Ce que le reste du mois retire ou ajoute au prochain virement pas encore préparé ; la préparation le consomme. |
| `budget_cushion` (0165) | Le coussin : un registre au centime (`rounding`, `leftover`, `overpayment`, positifs ; `drawn`, négatif), jamais réécrit, de somme jamais négative ; `budget_month.closed_at` dit le mois clos (le dernier jour à minuit, heure de Paris) : l'écart d'arrondi et le virement versé en trop y entrent alors. |
| `budget_proposal` (0166) | Une proposition de changement du budget posé : `plan` (un revenu, une charge à deux, la règle), `review`, `leftover`, `leftover_rule` (le point et le reste : C9, C16). `changes` dit ce qui change, `state` : `open`, `accepted`, `refused`, `withdrawn`. Une seule `open` de genre `plan` ou `review`, une seule de genre `leftover` ou `leftover_rule`. |
| `budget_label_rule` (0170) | Une règle retenue du classement : un motif (le libellé normalisé : minuscules, sans accent, sans date ni référence, 3 à 60 caractères) et sa cible (`post`, `fixed` avec `charge_id` ; `transfer` avec `seat_id` ; `advance_refund`, `not_shared`, `other`). `source` : `history`, `correction`, `model`. Un motif par foyer, 500 règles au plus ; une règle ne se réécrit pas (on la retient à nouveau ou on la retire) et disparaît avec sa charge. `private.budget_retient_une_regle` la pose (les corrections de C6 l'appelleront), `public.budget_oublie_une_regle` la retire. Le classeur lui-même est du Python pur : `domain/budget/classement.py`. |
| `budget_bank_connection` (0172) | Un consentement donné à une banque : `account_use` `joint` (un vivant par foyer) ou `personal` (sans plafond), `granted_by` (nul si le donneur est parti), `state` (`choosing_account`, `reading`, `connected`, `unreachable`, `revoked`, `expired`), fin du consentement, pause de fond de 6 h. Le foyer la lit ; un déclencheur fige l'identité, le foyer, la banque et l'usage, interdit de sauter `version` et de quitter un état terminal. |
| `budget_bank_account` (0172) | Les comptes d'une connexion : quatre derniers caractères, type, empreinte d'identité (HMAC), `uid_enc` (chiffré, seulement pour un compte `chosen`). Un seul compte choisi pour un joint, plusieurs pour un perso (`owner_person_id`). Les comptes seulement proposés ne se voient que par celui qui choisit ; `identity_hmac`, `uid_enc` et `uid_key_id` ne se lisent d'aucun membre (droit `select` par colonnes). |
| `budget_bank_secret`, `budget_bank_authorization`, `budget_bank_closure` (0172) | La session chiffrée de la banque, la demande d'accord en cours (le secret du retour n'y est qu'une empreinte) et la file des sessions à fermer chez la banque. **Aucun droit pour aucun rôle** : RLS activée et forcée, aucune politique ; les fonctions `security definer` seules y touchent. |
| `budget_bank_read`, `budget_operation`, `budget_balance` (0176) | Une lecture chez la banque (genre, issue, requêtes et chargements : le quota se compte ici, curseur chiffré), une opération lue (date, montant signé, libellé de 140 caractères, clé de dédoublonnage opaque, état de rangement, périmètre `household` ou `personal` avec son titulaire, jamais modifiés) et le solde du compte joint seul. Le foyer lit les opérations rangées (jamais `history`) ; ni la clé ni le curseur ne se lisent ; aucune écriture directe. Débrancher efface ce qui a été lu (D29, D44). |

**Une seule RLS** : tout membre du foyer lit tout ; `authenticated` n'a que `select` et aucune politique n'écrit. Toute écriture
passe par une fonction `security definer` (0158, 0159) qui lit `auth.uid()` et `current_household()` dans son corps, prend
`verrou_du_foyer` d'abord et rend un statut (`ok`, `plan_perime`, `revenu_de_l_autre`, `charge_existe`…) au lieu de lever.
Les gardes (déclencheurs de 0157) restent le filet : états du plan, version, accords, revenu, identité d'une charge. Les accords
ne s'écrivent que sous `popote.budget_accord`, posé le temps d'une écriture par les fonctions d'accord puis remis à vide.
Le référentiel des thèmes et des pastilles est dans `src/popote_api/domain/budget/catalogue.py`.

**Le calendrier** (0163) : `private.budget_tourne_le_calendrier()`, planifié par `pg_cron` chaque heure, idempotent : à partir de 0 h de Paris le jour de préparation (le 29, ou le dernier jour du mois s'il n'a pas de 29) il prépare le mois suivant de chaque budget posé, et il ouvre le mois courant s'il ne l'est pas (`private.budget_ouvre_le_mois`, qui prépare aussi un mois que le calendrier a manqué). Une heure manquée est reprise à la suivante ; un foyer en échec est compté et dit, les autres passent. Un mois ne se prépare que si le budget est posé, accepté par toute place qui a une personne, et commencé (`transfers_from`) ; l'accord de l'autre, après le jour de préparation, prépare le premier mois tout de suite. Avant, tout montant du mois suivant est une prévision (`public.budget_virements_prevus`).

**Les gestes sur un virement** (0178, voie Cœur C7a) : `public.budget_annonce_le_virement(p_transfer, p_version)` (« C'est fait » : `announced_at`, seulement la personne de la place, refusée si sa part n'est pas acceptée, si le virement est reçu ou si la version est périmée ; rejouée : `outcome: already_done`), `public.budget_retire_l_annonce(p_transfer, p_version)` (« Pas encore fait » : tant que rien n'est reçu) et `public.budget_rappelle_le_virement(p_transfer)` (« Lui rappeler » : le virement de l'autre, un par jour de Paris, écrit `nudged_on`). `announced_at` ne s'écrit que sous le réglage `annonce` ; un rappel ne change pas la `version` du virement (`budget_transfer_rappel`, qui défait le compte de `budget_transfer_garde`). Chaque réponse rend le virement tel que B1 le lit (`private.budget_virement_lu`). Le rappel n'envoie pas encore de notification : C11d l'ajoute dans la même fonction. La reconnaissance d'un crédit du compte joint (C7b) attend la table des opérations.

**L'état du Budget** (0169, voie Cœur C5) : `public.budget_etat()` rend en un appel tout ce que l'écran Budget lit (B1) : le plan, ma part à confirmer, la proposition à accepter, la bulle, « pour finir le mois », les virements du mois et du suivant, le calendrier du 29, les postes, les charges fixes, la tuile. Elle ouvre le mois courant s'il ne l'est pas (la première lecture du mois écrit, les suivantes non) et prépare le mois suivant si le calendrier a manqué le jour de préparation. Le calcul est fait une fois par `private.budget_etat_calcule` (stable), qui ne trie rien : la bulle (`private.budget_la_bulle`) et la tuile (`private.budget_la_tuile`, dix états) sont des fonctions pures sur des faits. `private.etat_monde_budget(p_person, p_household, p_now, p_day, p_meal)` (I6) rend la tuile seule, en lecture seule : un mois pas encore ouvert se lit dans la prévision, jamais dans une ligne de mois. Six crochets neutres, que les tâches qui possèdent les tables remplacent par `create or replace` à signature et forme égales : `budget_etat_banque` (K3, K5), `budget_etat_operations` (C6), `budget_etat_avances` (C8), `budget_etat_du_point` (C9), `budget_etat_du_reste` (C16), `budget_etat_du_perso` (C15a). L'acceptation d'office d'un changement du plan compare aussi, sur douze mois, le manque d'échéance de l'autre place (`private.budget_change_l_autre`).

## Les notifications push (migrations 0179 et suivantes)

**Les abonnements** (0179, plan push N1a) : `push_subscription` range un appareil par session : l'adresse du service de push, ses deux clés (`p256dh`, `auth`) et l'empreinte de l'adresse (`endpoint_sha256`, unique). Ce sont des secrets de la personne : aucun droit de table pour aucun rôle, RLS forcée, seules les fonctions les lisent. `unique (session_id)` : une session n'a qu'un abonnement, l'écran sait donc ce qu'est « cet appareil ». Le déclencheur `login_session_ferme` les retire dès qu'une session reçoit `revoked_at` (tous les chemins de fermeture le posent) ; la suppression du compte ou de la session les emporte en cascade. `public.enregistre_mon_abonnement_push(p_endpoint, p_p256dh, p_auth, p_session)` rend `cree`, `conflit` (l'adresse est celle d'une autre personne avec d'autres clés : rien n'est supprimé), `limite` (cinq abonnements par personne) ou `session_inconnue` ; la même adresse du même appareil se remet à jour (même identifiant), l'adresse d'une autre personne avec le même triplet change de main. Les verrous (adresse, puis personnes dans l'ordre des UUID) évitent doublons et interblocages. `public.mes_abonnements_push(p_limit, p_after_created, p_after_id)` liste les miens en pages à curseur ; `public.retire_mon_abonnement_push(p_id)` rend vrai pour le mien seulement. Les trois fonctions sont à `authenticated` seul. Deux règles pour la suite : l'adresse est validée contre la liste des services de push avant d'arriver ici (N2a) et l'envoi (N4b) ne suit aucune redirection ni adresse privée ; une session échue n'a pas de `revoked_at`, donc l'envoi (N3b) ne retient que les abonnements de sessions non révoquées et non échues.

**Les réglages** (0180, plan push N1b) : `push_setting (person_id, world, enabled)`, un interrupteur par monde (Budget, Frigo, Semaine, Foyer) et par personne ; la base ne connaît que la forme du nom (`^[a-z][a-z0-9_]{2,40}$`), ce qu'un monde contient est dans le registre du code. Aucun droit de table, RLS forcée ; `public.mes_reglages_push()` et `public.regle_mon_push(p_world, p_enabled)` (insère ou met à jour) sont à `authenticated` seul. `private.efface_les_donnees_push(p_person)` est le crochet d'effacement, fermé à tout rôle d'API : `private.efface_le_compte` doit l'appeler quand il existe (`to_regprocedure`), la suppression du compte Auth emportant de toute façon la ligne en cascade. La migration qui crée `push_essai` redéfinit le crochet pour l'y ajouter.

**La file d'envoi** (0190, plan push N3a) : `push_outbox` : une ligne par abonné et par notification, écrite par `private.met_en_file_push` DANS la transaction de l'effet (une annulation n'en laisse aucune), sans aucun contenu (`kind`, `dedupe_key`, `state`, des instants, `attempts` : le texte est rédigé par le code à l'envoi). La clé étrangère composite `(subscription_id, person_id)` interdit d'appliquer les réglages d'une personne à l'adresse d'une autre ; supprimer l'abonnement emporte ses lignes. Une ligne par abonné actif (session non échue) ; durée de vie 60 s à 24 h ; la même `(abonné, type, clé)` ne s'écrit qu'une fois. `private.cle_du_jour()` est la clé d'un jour **de Paris** (« une notification par jour au plus ») et `private.push_deja_du_jour` dit si c'est déjà fait. `push_essai` garde les essais (5 par heure glissante, `met_en_file_mon_essai_push`, `introuvable`, `quota` + `retry_after_s`) hors de la file : se désabonner puis se réabonner ne remet pas le compteur à zéro. `met_en_file_une_notification` est la porte de `popote_api` seul ; `private.met_en_file_push` n'est ouverte à aucun rôle d'API. `private.efface_les_donnees_push` efface aussi les essais. La prise, le classement et la purge : voir ci-dessous.

**La prise et la purge** (0191, plan push N3b) : `prend_les_pushs(limite)` (`popote_api` seul, **seule fonction qui rend une adresse**) abandonne les lignes dont l'échéance est passée, écarte (`dropped`) celles dont la session de l'abonné n'est plus active, puis prend les échues sans attendre celles qu'un autre travailleur tient (`skip locked`) : `sending`, un essai de plus, deux minutes pour répondre ; une prise expirée est reprise, sauf à la douzième prise (abandonnée : une ligne qui fait tomber le travailleur ne tourne pas jusqu'à son échéance). Elle rend l'adresse, les clés, les réglages de la personne par monde (`{monde: bool}`) et `ttl_restant_s` (au moins 1) : l'en-tête `TTL` d'une reprise est le temps restant. `classe_le_push(id, essai, état, statut, retry_after_s)` (`essai` est le numéro d'essai rendu par la prise : une prise qu'une autre a reprise depuis rend `perimee` et ne touche rien ; même règle pour `rend_le_push(id, essai)` et `differe_le_push(id, essai, instant)`) : `sent`, `retry` (60, 300, 1800, 7200 s selon l'essai, au moins ce que le service demande, 86 400 s au plus ; `abandoned` si l'échéance ne le permet plus), `abandoned`, `dropped` ; une ligne déjà classée ne bouge plus. `rend_le_push` rend l'essai d'une ligne prise mais non commencée, `differe_le_push` la repousse (heures calmes : l'échéance suit le même décalage, 7 jours d'ici au plus et jamais plus de 7 jours après la création ; une ligne échue n'est pas reportée), `efface_l_abonnement_push` retire un abonnement que le service a refusé. `push_en_retard()` : `due`, `overdue` (plus de 5 minutes), `abandoned_24h`, `dropped_24h`. La colonne `ended_at` dit quand une ligne est devenue terminale (contrainte : posée si et seulement si l'état est terminal). `private.purge_push_outbox()` (nuit, 03 h 41 UTC, `pg_cron` si présent) : `sent` 3 jours, `abandoned` et `dropped` 30 jours, essais 1 jour, abonnements dont la session est échue.
