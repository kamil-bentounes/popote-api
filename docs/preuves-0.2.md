# Preuves de l'étape 0.2

Chaque section dit ce qui est prouvé, comment le rejouer (sans aucun secret) et ce qui reste à surveiller.

## Les six preuves

Définies au § 10 de la [spec du socle](https://github.com/kamil-bentounes/popote-web/blob/main/docs/superpowers/specs/2026-11-12-socle-design.md). Un résultat n'est consigné ici que lorsque la preuve est faite.

| # | Preuve | État | Où |
|---|---|---|---|
| 1 | Clés historiques : travailler avec la seule clé secrète, réactiver ; suppression de la clé publiable par défaut ; coupure de la connexion par mot de passe de GoTrue sans perdre son administration | en partie le 12/11/2026 : la clé secrète seule suffit (clés historiques encore actives) ; le reste attend un jeton de gestion avec « API Keys » et « Auth » en écriture ; Auth sans mot de passe prouvé le 13/11/2026 | [Preuve 1](#preuve-1--la-clé-secrète-seule-en-partie) |
| 2 | Réveil : une requête de l'API sur `/api/readyz` garde-t-elle le projet éveillé (demande plus de 7 jours d'inactivité mesurée) | en cours depuis le 12/11/2026 (`reveil-essai.yml`, 06:47 UTC) ; verdict le 20/11 au plus tôt | — |
| 3 | Rôles `popote_api` et `popote_internal` par Supavisor, avec `set local role` | faite le 12/11/2026 | [Preuve 3 : Supavisor](#preuve-3--supavisor) |
| 4 | Relais Cloudflare : cookie `__Host-`, `no-store`, en-tête secret, adresse IP lue | faite le 12/11/2026 | [Preuve 4](#preuve-4--le-relais) |
| 5 | Démarrage à froid du conteneur, mesuré | en cours (nuit du 12 au 13/11) | — |
| 6 | Sauvegarde puis restauration complète dans un projet vide | faite le 12/11/2026 sur l'essai | [Preuve 6](#preuve-6--sauvegarde-et-restauration) |

## Preuve 1 : la clé secrète seule (en partie)

Date : 12/11/2026, sur l'essai. Clés présentes : historiques (`anon`, `service_role`), publiable, secrète.

Avec la seule clé secrète (`sb_secret_…`), passée dans l'en-tête `apikey`, seule ou doublée d'un
`Authorization: Bearer` avec la même clé, tout répond `200` :
- Storage : liste des seaux, création d'un seau privé, dépôt d'un objet, relecture identique à l'octet près,
  effacement de l'objet puis du seau ;
- administration d'Auth : création d'un compte (e-mail confirmé, adresse en `example.com`), changement de son
  mot de passe, suppression du compte.

Reste à prouver, avec un jeton de gestion qui écrit les clés et les réglages d'Auth : la même chose **clés
historiques désactivées**, puis leur réactivation ; la suppression possible ou non de la clé publiable par
défaut ; la coupure de `/auth/v1/token?grant_type=password` sans perdre `createUser` et `updateUserById`.

### Suite : Auth hébergé sans mot de passe (0.4bis S1)

Date : 13/11/2026, sur l'essai (`popote-essai`), par `ops/preuve_auth_sans_mot_de_passe.py` (mode d'emploi dans
[`exploitation.md`](exploitation.md)). Deux exécutions de suite, mêmes résultats, sortie 0, aucun compte de test
restant. Le plan n'écrit donc pas S13 sur une hypothèse.

- `createUser` avec `email_confirm` et `app_metadata.cree_par`, **sans** `password` : réussi. Un hachage est écrit
  (bcrypt `2a`, coût 10, lu dans `auth.users` par la base de l'essai), l'e-mail est confirmé, aucun mail n'est parti
  (`confirmation_sent_at` vide).
- Connexion publique (`/auth/v1/token?grant_type=password`) avec un mot de passe vide, puis deviné : `400
  invalid_credentials` (le script exige ce code : un `401` ou un `429` n'est pas un refus du compte).
- `updateUserById` avec un mot de passe aléatoire de 64 caractères (minuscules, majuscules, chiffres, symboles) :
  accepté, le hachage change (la **reprise** de S13 fonctionne). Contrôle positif (vérifié par le script) : avec ce mot
  de passe, la connexion publique répond `200` avec une session, donc le refus précédent tenait bien au mot de passe
  (la connexion par mot de passe est encore ouverte sur l'essai : sa coupure est 0.7).
- Une deuxième création de la même adresse, puis de sa variante en majuscules : `422 email_exists` les deux fois (le script n'accepte pas d'autre code) ; un seul
  compte porte l'adresse.
- Le script supprime son compte dans un `finally` et balaie d'abord ceux d'une exécution interrompue ; il s'arrête au
  premier écart (sortie 1) et n'agit que sur les comptes qui portent à la fois l'adresse `preuve-auth-<hex>@example.com`
  et la marque `cree_par = preuve-auth-s1`.

Reste : la politique de mot de passe de l'essai peut différer de celle de la prod (un seul mot de passe de 64
caractères à quatre classes a été essayé) : la **répétition de la bascule** rejoue la même preuve sur la prod, par une
variante relue du script, et écrit ici ce qu'elle relève. Le script actuel refuse tout autre projet que l'essai.

## Preuve 3 : Supavisor

Date : 12/11/2026. Migration : `supabase/migrations/0130_roles_api.sql`. Tests : `tests/integration/test_roles.py`.

### Ce qui est prouvé

Les deux rôles de connexion de l'API (spec § 5.1) se comportent de la même façon en direct sur Postgres et
à travers le pooler Supavisor du projet d'essai, en mode transaction, port 6543, TLS exigé :

- `popote_api` emprunte `authenticated` par `set local role` le temps d'une transaction, puis redevient
  `popote_api` ; il ne peut pas emprunter `service_role` ;
- `popote_internal` emprunte `service_role` le temps d'une transaction, puis redevient `popote_internal` ;
  il ne peut pas emprunter `authenticated` ;
- sans emprunt, `popote_api` n'a aucun droit sur les tables (`public.household` : `InsufficientPrivilege`) ;
- l'identifiant de connexion est bien `<rôle>.<ref du projet>` ; la connexion cliente est chiffrée
  (`sslmode=require`, `ssl_in_use` vrai) ;
- les rôles sont créés `login noinherit nosuperuser nocreatedb nocreaterole noreplication`, les droits
  d'emprunt par `grant … with inherit false, set true` (Postgres 17.6 en local comme sur l'essai).

L'essai accepte `grant service_role to popote_internal` pour `postgres` : la spec § 5.1 n'a pas à changer.

### Commandes

```bash
# 1. Migration (projet d'essai lié ; en CLI 3.x, db push vise la base locale sans --remote)
SUPABASE_ACCESS_TOKEN="$SUPABASE_ESSAI_TOKEN" npx supabase link --project-ref "$ESSAI_REF"
SUPABASE_ACCESS_TOKEN="$SUPABASE_ESSAI_TOKEN" SUPABASE_DB_PASSWORD="$ESSAI_DB_PASSWORD" \
  npx supabase db push --remote --dry-run     # ne doit lister que 0130
SUPABASE_ACCESS_TOKEN="$SUPABASE_ESSAI_TOKEN" SUPABASE_DB_PASSWORD="$ESSAI_DB_PASSWORD" \
  npx supabase db push --remote --yes

# 2. Mots de passe (32 caractères alphanumériques tirés au hasard, écrits dans secrets.env)
#    posés par POST /v1/projects/$ESSAI_REF/database/query : alter role popote_api|popote_internal password …

# 3. Hôte du pooler : GET /v1/projects/$ESSAI_REF/config/database/pooler
#    -> aws-1-eu-west-1.pooler.supabase.com:6543, pool_mode = transaction

# 4. Les tests, rejoués contre le pooler
export POPOTE_TEST_DSN_API="postgresql://popote_api.$ESSAI_REF:$ESSAI_PW_API@$HOTE_POOLER:6543/postgres?sslmode=require"
export POPOTE_TEST_DSN_INTERNAL="postgresql://popote_internal.$ESSAI_REF:$ESSAI_PW_INTERNAL@$HOTE_POOLER:6543/postgres?sslmode=require"
uv run pytest tests/integration/test_roles.py -m integration -v -rxX
```

Sans ces deux variables, le même fichier vise la base locale (`127.0.0.1:54322`) et pose lui-même le mot de
passe `essai-local` sur les deux rôles. Avec une seule des deux, le test échoue.

### Résultats

| Test | Locale (Postgres 17.6) | Pooler, mode transaction |
|---|---|---|
| `popote_api` emprunte `authenticated` le temps de la transaction | réussi | réussi |
| `popote_api` ne peut pas emprunter `service_role` | réussi | réussi |
| `popote_internal` emprunte `service_role` le temps de la transaction | réussi | réussi |
| `popote_internal` ne peut pas emprunter `authenticated` | réussi | réussi |
| aucun droit sur les tables sans emprunt | réussi | réussi |
| aucun `execute` sur les fonctions `security definer` sans emprunt | échec attendu (xfail strict) | échec attendu (xfail strict) |

Locale, pooler : 5 réussis et 1 échec attendu chacun.

La ligne « locale » a été jouée sur une copie jetable de l'image `supabase/postgres:17.6.1.166` (migrations
0001 à 0130 rejouées, `storage` et `auth.users` réduits au strict nécessaire), et non sur la pile locale
partagée : celle-ci n'a pas pu recevoir 0130 (voir « À surveiller »).

### `execute` hérité de PUBLIC (à fermer à l'étape 0.7)

21 des 93 fonctions `security definer` de `public` portent `=X/postgres` : le droit `execute` est donné à
`PUBLIC`, donc `popote_api` l'a sans rien emprunter. Ce sont toutes des fonctions de déclencheur (`tg_*`,
retour `trigger`), qu'on ne peut pas appeler directement : l'exposition réelle est nulle aujourd'hui, mais
le droit existe. Les 72 autres sont fermées à `PUBLIC`. Le test est en `xfail(strict=True)` : il passera
(et fera échouer la suite, à retirer alors) le jour où la migration de fermeture retire ce droit.
Même constat sur la base locale et sur la copie jetable.

### À surveiller

- **`SET ROLE` de session : il fuit entre clients du pooler.** Constaté sur l'essai : un client qui lance
  `set role authenticated` (hors transaction) laisse le serveur sous ce rôle, et quinze connexions neuves
  ouvertes ensuite sont toutes devenues `authenticated`. Seul `set local role` (dans une transaction)
  est sûr ; après `set local`, les connexions suivantes voient bien `popote_api`. Règle pour l'API :
  jamais de `set role` de session, jamais de `set` sans `local`, toujours `set_config(…, true)`. Un
  contrôle statique (recherche de `set role` sans `local` dans `src/`) ou un test de non-fuite sur les
  requêtes de l'API serait utile. Le serveur de l'essai a été remis à zéro par `reset role`.
- **Instructions préparées.** Le test les désactive (`prepare_threshold=None`) : le mode transaction
  n'assure pas le même serveur d'un appel à l'autre. Une exécution répétée avec le seuil par défaut de
  psycopg est passée sans erreur sur l'essai (Supavisor les gère), mais l'API doit garder le réglage
  explicite plutôt que de s'y fier.
- **Pile locale partagée en retard.** Elle n'a enregistré que 0001 à 0121 alors que 0122 à 0129 existent
  dans `supabase_admin` (fonctions appartenant à `supabase_admin`) : `npx supabase migration up` échoue à
  0122 (`must be owner of function mange_une_part`). La migration 0130 n'y est donc pas appliquée ; à
  réparer par Kamil (`migration repair` ou remise à zéro) avant que la CI ou un autre poste ne s'y fie.
- **Mots de passe.** `ESSAI_PW_API` et `ESSAI_PW_INTERNAL` sont dans `secrets.env` (droits 600) ; ceux de la
  prod seront tirés à part, dans le gestionnaire de secrets, au déploiement.
- **Région.** L'hôte du pooler de l'essai est en `eu-west-1`, et non `eu-west-3` comme dans le plan.

### Rejeu du 13/11/2026 sur le pooler, après 0.3

Pooler de l'essai (`aws-1-eu-west-1.pooler.supabase.com:6543`, mode transaction, `sslmode=require`), rôles
`popote_api.<ref>` et `popote_internal.<ref>`, adresses construites dans le processus, aucune valeur écrite.

- `session_user` affirmé : `select session_user, current_user` rend `popote_api / popote_api` puis
  `popote_internal / popote_internal` ; les tests de `test_contextes.py` l'affirment aussi (`connexion`).
- `test_roles.py` et `test_porte_du_service.py` : 12 réussis, 31 sautés, 1 échec attendu (`xfail` strict sur
  l'`execute` hérité de `PUBLIC`), 0 échoué. Les 31 sautés demandent la base locale (semis, `authenticator`,
  `postgres`) : ils ne tournent pas sur le pooler.
- `test_contextes.py` sans adresse d'administration : 12 réussis, 2 sautés, 6 échoués. Quatre échecs viennent du
  semis (la fabrique sème par `POPOTE_TEST_DSN_ADMIN`, absente : les données vont dans la base locale, pas sur
  l'essai). Deux sont propres à Supavisor : `PoolTimeout` en 0,3 s (la première connexion distante dépasse ce
  délai) et les options de démarrage `-c statement_timeout=0` ignorées par le pooler (le piège du test n'est
  pas posé). Ce sont des hypothèses de test, pas des défauts du code ; non corrigés ici.
- Le reste de `tests/integration` rejoué sans adresse d'administration : sans objet (76 échecs de semis).

## Preuve 4 : le relais

Date : 12/11/2026 (navigateur Chromium, puis rejouée par `curl` le même soir). À travers
`https://essai.notre-popote.fr/api/_preuves/cookie` (routes de preuve montées sur l'essai seulement) :

- `POST` avec de faux `X-Popote-IP` et `X-Popote-Relais` : `200`, `Cache-Control: no-store`, `Set-Cookie:
  __Host-popote_preuve=…; HttpOnly; Path=/; SameSite=lax; Secure`, `X-Request-Id` présent ;
- `GET` avec le cookie : l'API le reçoit (`cookie_recu: true`) ; l'adresse vue est une adresse valide et n'est
  pas celle du faux `X-Popote-IP` : le relais écrase les deux en-têtes ;
- dans le navigateur, le cookie n'est pas lisible par JavaScript (`document.cookie` ne le contient pas) ;
- appel direct de l'adresse du conteneur, sans l'en-tête du relais : `404`.

Rejouer (ces routes de preuve ont été retirées en 0.3, avec `GET /api/v1/me` : pour rejouer, repartir du commit
de la preuve) : `curl -si -X POST https://essai.notre-popote.fr/api/_preuves/cookie -H 'X-Popote-IP: 192.0.2.1'`,
puis `curl -s https://essai.notre-popote.fr/api/_preuves/cookie -b '__Host-popote_preuve=x'`.

## Preuve 6 : sauvegarde et restauration

Date : 12/11/2026, sur l'essai. Lancement manuel de `sauvegarde.yml` avec `cible=essai` (run 43272774624,
vert) : une archive chiffrée de 2,2 Mo déposée dans `popote-sauvegardes-essai/essai/`. Puis
`restauration.yml` (run 43273148984, vert) : l'archive déchiffrée avec la clé de l'essai, rejouée sur une pile
Supabase neuve dans le runner, fichiers des seaux redéposés, **chaque** compte de table égal à celui du
manifeste. La sauvegarde de la prod part chaque nuit à 02:30 UTC ; sa restauration se fait à la main, chaque
trimestre, avec la clé de Kamil (`docs/exploitation.md`).

## Les rendements de cuisson (Cuisiner C6)

Date : 13/12/2026. Le poids cuit estimé du dressage multiplie chaque ingrédient cru par son rendement de
cuisson, le poids cuit rapporté au poids cru (`food_yield_factor`, graine `cooking_yield` de
`seed/conversions.json`). Ce sont des valeurs de départ, à relire ; la balance du foyer les corrige plat par
plat (« Peser le plat »). Un aliment sans rendement garde son poids cru.

| Aliment (codes CIQUAL) | Rendement | Source |
|---|---|---|
| Riz cru, cuit à l'eau (9100, 9101, 9102, 9108, 9109, 9119, 9121) | 2,5 | Bognár, *Tables on weight yield of food and retention factors of food constituents*, BFE-R--02-03, 2002 |
| Pâtes crues, cuites à l'eau (9810, 9815, 9821, 9863, 9870, 9874) | 2,2 | Bognár 2002 |
| Lentilles sèches, cuites à l'eau (20504, 20535, 20585, 20586) | 2,3 | Bognár 2002 |
| Poulet cru, cuit (16 codes de 36002 à 36040) | 0,75 | USDA, *Table of Cooking Yields for Meat and Poultry*, release 2, 2014 |
| Bœuf haché cru, cuit (6250, 6252, 6254, 6256, 6260) | 0,72 | USDA 2014 |
| Légumes crus (sous-groupe « légumes », état « cru », 182 aliments) | 0,9 | Bognár 2002 (ordre de grandeur des légumes cuits à l'eau ou sautés) |

Le poulet et le bœuf haché prennent les valeurs moyennes de leur famille, toutes cuissons confondues ; la
salade cuite est rare, mais un légume cru d'une recette passe presque toujours par une casserole. Rejouer :
`npm run seed`, puis `select count(*) from public.food_yield_factor` (220 lignes).

## Preuve 0.4ter F3a : la copie des données d'une personne

Date : 11/12/2026, sur une pile Supabase locale. `private.export_de_la_personne` sur un foyer semé sur trois ans
(30 charges, leurs lignes et parts de 36 mois, quatre saisies par ligne, trois repas par jour pour deux
personnes : plus de 8 000 lignes copiées) : **0,21 à 0,26 s** sur trois passages, pour un seuil de 5 s (le
départ entier, F3b, doit tenir en 15 s sous le délai de 20 s de sa transaction). Le test échoue au-delà :
`tests/integration/test_export_de_la_personne.py::test_trois_ans_de_donnees_se_copient_en_moins_de_cinq_secondes`.
Rejouer : `uv run pytest tests/integration/test_export_de_la_personne.py -k trois_ans --durations=1`.

## Preuve 0.4ter F3b : le départ du foyer

Date : 11/12/2026, sur une pile Supabase locale. `public.quitte_le_foyer()` sur le même foyer de trois ans (plus de
8 000 lignes copiées, verrous, révocation des liens, sortie du foyer, mail et journal) : **0,63 à 1,04 s** sur
trois passages, pour un seuil de 15 s sous le délai de 20 s de sa transaction. Le test échoue au-delà :
`tests/integration/test_quitter_le_foyer_sql.py::TestQuitterLeFoyer::test_le_depart_d_un_foyer_de_trois_ans_prend_moins_de_quinze_secondes`.
Rejouer : `uv run pytest tests/integration/test_quitter_le_foyer_sql.py -k quinze --durations=1` (la durée affichée
compte aussi la graine).

## L'écran « Aujourd'hui » en 100 ms (plan « Aujourd'hui », A6d)

Ce qu'il faut prouver : sur l'essai, `public.aujourdhui_etat` (la lecture de `GET /api/v1/me/today`) répond en
100 ms au plus au p95, côté base, pour un foyer de deux personnes qui a un an d'historique.

Volume de `ops/mesure_today.py` :
- 738 cases, dont 730 dîners mangés ;
- 1 460 extras ;
- 402 barquettes ;
- 365 saisies.

La mesure fait 300 appels sous `authenticated`, chacun dans `explain (analyze, buffers)`, dans une
transaction annulée : rien ne reste sur la base.

- **Essai : pas encore mesuré.** Il faut la chaîne de connexion de l'essai :
  `MESURE_TODAY_DSN=… uv run python ops/mesure_today.py`. Sortie non nulle si le p95 dépasse 100 ms.
- Base locale (11/12/2026, PostgreSQL 17.6) : p50 12,8 ms, p95 16,3 ms, p99 19,3 ms. Le plan de l'appel le
  plus lent montre 1 825 pages lues dans le cache. `tests/integration/test_today_perf.py` (marqueurs
  `integration` et `perf`) rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.

À surveiller : le plan ne montre que l'appel (sa durée et ses pages), car une fonction `security definer` ne se
déplie pas. Pour voir le détail de ses requêtes, il faut `auto_explain` avec `log_nested_statements`, que seul un
superutilisateur peut charger.

## L'écran « Semaine » en 100 ms (plan « Semaine et Frigo », W7d)

Ce qu'il faut prouver : sur l'essai, `public.semaine_etat` (la lecture de `GET /api/v1/me/week`) répond en
100 ms au plus au p95, côté base, pour un foyer de deux personnes qui a un an d'historique.

Volume de `ops/mesure_semaine.py` :
- 1 488 cases : 1 464 midis et dîners mangés jusqu'à aujourd'hui, 24 prévus sur les six jours suivants ;
- 1 464 extras ;
- 420 barquettes, dont 40 vivantes (24 prévues, dont 8 encore au congélateur, et 16 libres au congélateur) ;
- 365 saisies, 10 jours marqués, 10 avis de part prise déjà lus.

C'est le pire cas pour la bulle, à toute heure : ni part neuve, ni part à placer, ni repas à rattraper ou à
remplir. Elle passe ses cinq premières situations avant de dire `all_set`. La mesure fait 300 appels sous
`authenticated`, chacun dans `explain (analyze, buffers)`, dans une transaction annulée : rien ne reste sur la
base.

- **Essai : pas encore mesuré.** `public.semaine_etat` n'y sera qu'après la fusion de ses migrations (0270 à
  0274). Ensuite : `MESURE_SEMAINE_DSN=… uv run python ops/mesure_semaine.py`. Sortie non nulle si le p95
  dépasse 100 ms.
- Base locale (12/12/2026, PostgreSQL 17.11) : p50 17,7 ms, p95 22,8 ms, p99 24,5 ms. Le plan de l'appel le
  plus lent montre 7 485 pages lues dans le cache. `tests/integration/test_semaine_perf.py` (marqueurs
  `integration` et `perf`) rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.

La même limite que pour « Aujourd'hui » : le plan ne montre que l'appel.

## L'écran « Frigo » en 100 ms (plan « Semaine et Frigo », W8d)

Ce qu'il faut prouver : sur l'essai, `public.frigo_etat` (la lecture de `GET /api/v1/me/fridge`) répond en
100 ms au plus au p95, côté base, pour un foyer de deux personnes qui a un an d'historique.

Volume de `ops/mesure_frigo.py` :
- 1 480 cases : 1 464 midis et dîners mangés jusqu'à aujourd'hui, 16 prévus sur des barquettes vivantes ;
- 420 barquettes, dont 40 vivantes : 4 plats de 4 au frigo, 6 plats de 4 au congélateur (4 d'entre eux
  « à sortir » sur leur carte, pas avant J+2) ;
- 60 produits, 20 par lieu, dont 15 à vérifier (date passée).

C'est le pire cas pour la bulle, à toute heure : rien à jeter, rien à sortir demain, aucun devenir en attente,
rien à manger aujourd'hui. Elle passe toutes ses situations avant de dire `all_fresh`. La mesure fait 300 appels
sous `authenticated`, chacun dans `explain (analyze, buffers)`, dans une transaction annulée : rien ne reste sur
la base.

- **Essai : pas encore mesuré.** `public.frigo_etat` n'y sera qu'après la fusion de ses migrations (0270 à
  0276). Ensuite : `MESURE_FRIGO_DSN=… uv run python ops/mesure_frigo.py`. Sortie non nulle si le p95 dépasse
  100 ms.
- Base locale (12/12/2026, PostgreSQL 17.11) : p50 7,4 ms, p95 12,2 ms, p99 14,4 ms. Le plan de l'appel le plus
  lent montre 483 pages lues dans le cache. `tests/integration/test_frigo_perf.py` (marqueurs `integration` et
  `perf`) rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.

La même limite que pour « Aujourd'hui » : le plan ne montre que l'appel.

## La liste de courses et « Tout ranger » en 100 ms (Cuisiner C10)

Ce qu'il faut prouver : sur l'essai, `public.cuisiner_lit_la_liste` (la lecture de
`GET /api/v1/shopping-list`) et `public.cuisiner_range_la_session` (l'écriture de « Tout ranger »,
`POST /api/v1/cooking-sessions/{id}/storages`) répondent chacune en 100 ms au plus au p95, côté base,
pour un foyer de deux personnes qui a un an d'historique.

Volume de `ops/preuve_courses.py` :
- 40 recettes de 10 ingrédients, 52 sessions rangées (une par semaine, 3 recettes chacune) ;
- 3 sessions ouvertes : une en courses, une au menu, une à ranger (« C'est cuit ! » dit, 12 barquettes) ;
- 90 produits au placard, 60 prix vus il y a un à dix mois ;
- 95 lignes de liste : 60 cochées par les listes d'avant, 30 cochées par Léa, 5 articles ajoutés à la main.

La liste rend 65 lignes (rayons et « à la maison »), dont 15 couvertes par le placard, et une estimation.
Chaque mesure fait 300 appels dans `explain (analyze, buffers)`, chacun dans un point de sauvegarde annulé ;
le tout dans une transaction annulée : rien ne reste sur la base. Le rangement est appelé avec une clé neuve à
chaque fois, sous le rôle propriétaire (la fonction n'est ouverte qu'à `popote_api` ; c'est le même code).

- **Essai : pas encore mesuré.** Les fonctions n'y seront qu'après la fusion de leurs migrations (0370 à
  0385). Ensuite : `PREUVE_COURSES_DSN=… uv run python ops/preuve_courses.py`. Sortie non nulle si l'un des
  deux p95 dépasse 100 ms.
- Base locale (13/12/2026, PostgreSQL 17.6, machine chargée, charge moyenne 11 à 23) : liste p50 33 à 42 ms,
  p95 44 à 59 ms ; rangement p50 6 à 18 ms, p95 15 à 25 ms. `tests/integration/test_courses_perf.py`
  (marqueurs `integration` et `perf`) rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.
- Charge k6 sur l'essai (les routes, pas seulement la base) : pas encore faite.

À surveiller :
- La liste passe environ 14 ms dans `private.cuisiner_repartit` (le partage du menu et du placard). Les noms
  de qui a coché et de qui a ajouté passent par une jointure sur `user_profile` entière ; la restreindre au
  foyer gagne environ 5 ms en local (31 000 profils de test). Pas fait : sous la borne.
- JIT : indisponible en local. Le coût estimé du plan de la liste (environ 284 000) dépasse `jit_above_cost`
  (100 000) : si l'essai a le JIT, chaque appel peut payer sa compilation. À vérifier au premier passage sur
  l'essai ; le remède serait `set jit = off` sur la fonction.

## La voie Session de bout en bout (Cuisiner S14)

Ce qu'il faut prouver : la voie, de la session neuve à l'arrêt, par HTTP, dans le monde où le menu, les
courses (voie C) et la cuisine sont fusionnés ; puis, sur l'essai, ce qui ne se mesure pas sur un banc.

- **Banc (à chaque CI)** : `tests/integration/test_cooking_end_to_end.py`, deux scénarios.
  - Du menu au départ : une session neuve de 10 parts, « Propose-moi », « Autre menu », « Pas de soupe » (le
    modèle simulé), « Ça me va » ; la liste ne demande que ce qui manque au placard, avec son estimation ; la
    dernière ligne cochée rend la session prête ; le plan du menu validé, puis « C'est parti ! ».
  - De l'équipage à l'arrêt : le plan calculé par le vrai travailleur, deux téléphones, un cuisinier sans
    compte, le minuteur, les gestes hors ligne, un départ, la pause et l'arrêt avant la fin.
  - Chacun à part : le processus de calcul tué (`test_plan_worker`), l'ingrédient qui manque (S11c).
- **Essai : pas encore fait.**
  - Le pire cas du plan : `uv run python ops/measure_plan.py` sur le conteneur d'essai, le tableau et la
    règle des 30 s dans `docs/plan-de-cuisine.md` § « Le pire cas ».
  - Les migrations de la voie avant le code, et `tests/db` de l'appli d'avant après elles.
  - La latence du push du minuteur : de `ends_at` à la réception, 20 minuteurs, un vrai abonnement de test ;
    attendu au plus 70 s environ (`pg_cron` chaque minute, puis l'envoi).
  - k6 :
    - 25 « Fait » concurrents sur 12 étapes, dont exactement 12 acceptés ;
    - 50 utilisateurs sur `GET …/kitchen` : p95 sous 300 ms, réponses 304 en majorité ;
    - 10 plans de taille maximale en même temps : `GET /healthz` garde un p95 sous 300 ms pendant le calcul.
