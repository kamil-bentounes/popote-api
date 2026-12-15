# Preuves de l'étape 0.2

Chaque section dit ce qui est prouvé, comment le rejouer (sans aucun secret) et ce qui reste à surveiller.

## Les six preuves

Définies au § 10 de la [spec du socle](https://github.com/kamil-bentounes/popote-web/blob/main/docs/superpowers/specs/2026-11-12-socle-design.md). Un résultat n'est consigné ici que lorsque la preuve est faite.

| # | Preuve | État | Où |
|---|---|---|---|
| 1 | Clés historiques : travailler avec la seule clé secrète, réactiver ; suppression de la clé publiable par défaut ; coupure de la connexion par mot de passe de GoTrue sans perdre son administration | faite le 15/12/2026 : clés historiques désactivées, la clé secrète seule suffit, réactivées ; une clé publiable se supprime (la `default` est gardée, voir la preuve) ; mot de passe de GoTrue coupé, administration intacte ; l'API de l'essai lit une clé secrète dédiée | [Preuve 1](#preuve-1--les-clés-et-la-connexion-de-gotrue) |
| 2 | Réveil : une requête de l'API sur `/api/readyz` garde-t-elle le projet éveillé (demande plus de 7 jours d'inactivité mesurée) | faite le 14/12/2026 pour l'essai : jamais en pause en 30 jours ; la preuve forte (projet inactif) attend la prod après J+2 | [Preuve 2](#preuve-2--le-réveil) |
| 3 | Rôles `popote_api` et `popote_internal` par Supavisor, avec `set local role` | faite le 12/11/2026 | [Preuve 3 : Supavisor](#preuve-3--supavisor) |
| 4 | Relais Cloudflare : cookie `__Host-`, `no-store`, en-tête secret, adresse IP lue | faite le 12/11/2026 | [Preuve 4](#preuve-4--le-relais) |
| 5 | Démarrage à froid du conteneur, mesuré | faite le 13/11/2026 : 5 à 7 s à froid, 0,11 s à chaud ; D1 bis : non | [Preuve 5](#preuve-5--le-démarrage-à-froid) |
| 6 | Sauvegarde puis restauration complète dans un projet vide | faite le 12/11/2026 sur l'essai | [Preuve 6](#preuve-6--sauvegarde-et-restauration) |

## Preuve 1 : les clés et la connexion de GoTrue

Date : 12/11/2026, sur l'essai. Clés présentes : historiques (`anon`, `service_role`), publiable, secrète.

Avec la seule clé secrète (`sb_secret_…`), passée dans l'en-tête `apikey`, seule ou doublée d'un
`Authorization: Bearer` avec la même clé, tout répond `200` :
- Storage : liste des seaux, création d'un seau privé, dépôt d'un objet, relecture identique à l'octet près,
  effacement de l'objet puis du seau ;
- administration d'Auth : création d'un compte (e-mail confirmé, adresse en `example.com`), changement de son
  mot de passe, suppression du compte.

**Rejouable depuis le 15/12/2026** (socle 0.4 T1) : `ops/preuve_admin_auth.py` (mode d'emploi dans
[`exploitation.md`](exploitation.md)). Deux exécutions de suite sur l'essai, sorties identiques, sortie 0, aucun
compte ni seau de test restant. Avec la seule clé secrète :
- une clé `sb_secret_…` fausse : `401` ;
- `createUser` (mot de passe de 16 caractères, `email_confirm`) : hachage bcrypt `2a`, coût 10, e-mail confirmé,
  aucun mail parti ;
- lecture d'un compte : `200` avec la clé dans `apikey` seul, `200` avec `apikey` et `Authorization: Bearer` (même
  clé), `401` avec `Authorization` seul : la clé secrète va dans `apikey`, comme le fait l'API ;
- `updateUserById` : un nouveau mot de passe change le hachage ; `abc` rend `422 weak_password` ; 73 octets (37
  caractères, dont 36 de deux octets) rendent `400 validation_failed` ; dans les deux cas le hachage ne change pas.
  Auth compte en octets, comme la règle des 72 octets de T2 ;
- deuxième création, même casse ou majuscules : `422 email_exists`, un seul compte ;
- `deleteUser` : `200`, le compte ne se relit plus ; la même suppression rend `404 user_not_found` (T4 en fait un
  succès) ;
- Storage : seau privé créé, objet de 4 096 octets déposé, relu à l'identique (SHA-256) et listé ; la clé publiable
  ne le lit pas (`400` par la route authentifiée comme par la route publique) ; objet puis seau supprimés.

### Suite : clés historiques coupées, clé dédiée, mot de passe de GoTrue coupé (socle 0.2 T24)

Date : 15/12/2026, de 2 h 06 à 2 h 16, sur l'essai, par l'API de gestion de Supabase (jeton de l'essai) et l'API de
Scaleway, annoncé avant dans le journal des agents. Les valeurs des clés n'ont jamais été affichées.

- **Clé dédiée à l'API.** Une clé secrète `popote_api` (`POST /v1/projects/<réf>/api-keys`, `type: secret`) est
  posée dans le secret `POPOTE_SUPABASE_SECRET_KEY` du conteneur `api` de l'essai (PATCH de cette seule variable :
  en `v1beta1`, Scaleway ne change que les secrets envoyés), puis vérifiée par l'empreinte argon2id que le
  conteneur rend, sans relire la valeur. La clé `default` reste celle de la CI (référentiels, e2e) et des
  sauvegardes : une clé par composant, une fuite ne fait tourner que la sienne. Elle reste en place après la preuve.
- **Clés historiques désactivées** (`PUT /v1/projects/<réf>/api-keys/legacy?enabled=false`) : `anon` et
  `service_role` rendent `401` (« Legacy API keys are disabled ») sur Auth et Storage **environ une minute après**,
  pas tout de suite (relevé à 30 s d'intervalle). Pendant ce temps, avec la seule clé `popote_api` :
  `ops/preuve_admin_auth.py` complet (sortie 0, rien ne reste), la clé `default` répond, l'API de l'essai répond
  (`/api/healthz`, `/api/readyz`, `ops/preuve_session_essai.py` : `401`, `200`, `401`), le front répond `200`.
- **Clé publiable.** Une clé publiable jetable se crée, sert (`/auth/v1/health` : `200`), se supprime
  (`DELETE /v1/projects/<réf>/api-keys/<id>`) et rend `401` en moins d'une minute. Un premier `DELETE` a rendu
  `429` : l'API de gestion limite le débit, il faut relire l'état et réessayer. La publiable `default` n'est pas
  supprimée sur l'essai : `reveil-essai.yml` l'appelle et une suppression ne se défait pas. Rien ne la sert au
  navigateur : le front de l'essai ne contient ni clé `sb_publishable_`, ni jeton historique, ni `supabase.co`, ni
  `/auth/v1` (paquets JS relus le 15/12). Supprimer la `default` de la prod à la fermeture reste un choix de Kamil.
- **Connexion par mot de passe de GoTrue coupée** par `PATCH /v1/projects/<réf>/config/auth` avec
  `{"external_email_enabled": false}`, effet en moins de 20 s. Un compte jetable dont le mot de passe ouvrait une
  session juste avant (`200`) : `/auth/v1/token?grant_type=password` rend `422 email_provider_disabled` (« Email
  logins are disabled »), `/auth/v1/otp` `422` et `/auth/v1/signup` `400`, même code. L'administration tient :
  `updateUserById` (mot de passe) `200`, et `ops/preuve_admin_auth.py` complet passe (`createUser`, mots de passe
  refusés, `email_exists`, `deleteUser`, Storage). L'API de Popote n'appelle que `/auth/v1/admin/users` : la coupure
  ne la touche pas. Donc `/auth/v1` ne tient pas « que par les réglages » : la force brute par mot de passe y est
  fermée par ce seul réglage.
- **Retour à l'état de départ** : réglages d'Auth relus, identiques champ à champ à l'instantané pris avant ; clés
  historiques réactivées (`200` sur Auth et Storage une minute et demie après) ; front, `/api/healthz` et
  `/api/readyz` `200`. Le mot de passe reste ouvert sur l'essai : la preuve S1 ci-dessous en a besoin. La coupure
  appartient à la fermeture (`exploitation.md` § 11).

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

## Preuve 2 : le réveil

Lancée le 13/11/2026 (`reveil-essai.yml`, chaque jour à 06:47 UTC : `/api/readyz` à travers le relais, puis
`/auth/v1/health` du projet avec sa clé publiable). Relevé du 14/12/2026 :

- **30 runs planifiés**, du 13/11/2026 14:55 UTC au 13/12/2026 22:19 UTC, **tous verts** : l'API a lu sa table et
  Auth a répondu chaque fois. GitHub déclenche un cron planifié avec du retard, parfois de plusieurs heures : le plus
  long écart entre deux runs est de 31,9 h (à partir du 30/11, 19:44 UTC), très loin des 7 jours qui mettent un
  projet gratuit en pause ;
- **statut du projet** lu à la main avec le jeton de gestion local (amendement 10 du plan : pas de secret GitHub pour
  cela) : `ACTIVE_HEALTHY` ; le projet n'a jamais été mis en pause depuis sa création (12/11/2026).

**Verdict :** l'essai n'a jamais été mis en pause. Il ne prouve pas que `/api/readyz` **seul** suffit : l'essai
reçoit aussi les migrations et les tests de la CI, autant d'activité que Supabase compte. La preuve forte (un projet
que rien d'autre ne touche) se fait avec la prod après J+2, quand l'ancien `reveil.yml` est retiré, sous la
surveillance de la sonde de disponibilité.

Rejouer (lecture seule) : la liste des runs de `reveil-essai.yml` dans l'onglet Actions, puis
`curl -s -H "Authorization: Bearer $SUPABASE_ESSAI_TOKEN" https://api.supabase.com/v1/projects/$ESSAI_REF`
(champ `status`).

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

## Clore 0.3 : la session de bout en bout sur l'essai, et la revue adverse (socle 0.3 T11)

**Session sur l'essai** (15/12/2026), par `ops/preuve_session_essai.py` (garde-fous, marque et
balayage des preuves de charge, `ops/_charge.py`), à blanc puis réelle, sortie 0 : sans cookie,
`GET /api/v1/me` rend `401` à travers le relais ; une personne fictive d'un foyer marqué reçoit une session écrite
en base comme la connexion l'écrit, et son cookie `__Host-popote_session` rend `200` avec son identifiant ; la
session effacée en base, le même cookie rend `401` à la requête suivante (rien ne garde une session en mémoire).
Rien ne reste (foyers, comptes, sessions). Rejouée pendant la preuve 1, clés historiques désactivées : même résultat.

**Revue adverse de 0.3** (15/12/2026, lecture du code de `main` en attaquant, après les revues propres à chaque
étape suivante) : migrations puis déploiement de l'essai, journal et trace, limites (type, taille, délai,
`no-store`), garde d'origine et relais, deux pools et leurs contextes, porte du service, session et `/me`,
idempotence, requêtes conditionnelles, contrat, routes internes signées. La lecture n'a trouvé aucun défaut ; la
charge en a trouvé un (les deux pools, ci-dessous). Ce qui a été attaqué, et pourquoi cela tient :

- **Le relais contourné** par l'adresse Scaleway du conteneur : tout chemin sauf `/internal/` rend `404` sans
  l'en-tête secret (comparaison à temps constant) ; `X-Popote-IP` n'est lu que derrière un relais authentique.
- **`/internal/` exempté du relais et de la garde d'origine** : le préfixe se compare au chemin décodé, celui du
  routage ; `/internal/../api/v1/…` ne route vers rien d'autre que le routeur interne, qui exige la signature (chemin
  brut, corps, méthode, instant à 300 s ; une chaîne de requête est refusée). Le rejeu dans la fenêtre est assumé :
  chaque route interne est idempotente (`api/internes.py`).
- **Le jeton de session** : 32 octets, seule l'empreinte en base, forme canonique exigée (une seule écriture par
  jeton) ; un jeton mal formé ou inconnu n'ouvre aucun compteur par personne ; la session effacée ne sert plus dès la
  requête suivante (prouvé ci-dessus sur l'essai).
- **La garde d'origine** : `Origin` exacte de l'environnement, `Sec-Fetch-Site`, `X-Popote-Client` ; l'origine du
  front local est refusée hors local (validateur, `env` lu avant) ; les aperçus de l'essai sont bornés au Worker et
  au sous-domaine du compte.
- **L'idempotence** : clé lue sous la RLS de la personne (une clé d'une autre personne ne se voit pas), verrou puis
  `409`, effet et réponse dans la même transaction, champs secrets remis à `null` avant d'être gardés.
  Observation, sans correction : un rejeu dans les 24 h rend la réponse gardée même si la personne a perdu le droit
  depuis (départ du foyer) ; aucun effet n'est refait et elle avait déjà reçu cette réponse.
- **Les requêtes conditionnelles** : comparaison forte pour `If-Match`, faible pour `If-None-Match` (RFC 9110
  § 13.1), `*` seul ; `428` sans condition là où elle est exigée.
- **Les deux pools** : un défaut, trouvé par les courses de charge de ce même lot et non par la lecture,
  appartient à ce périmètre : `base.connexion()` puise dans le pool des personnes, et quelques rangements
  simultanés l'affament (`503`). Issue #1229, décision de Kamil ; le test qui le montre est en `xfail` strict.
- **Hors 0.3** : des `GET` qui écrivent (ouverture d'une invitation, retour de la banque) ne passent pas par la
  garde d'origine ; leur jeton ou leur `state` les protège, revus dans leurs propres plans.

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

## Preuve 5 : le démarrage à froid

Date : nuit du 12 au 13/11/2026, sur l'essai. `curl -s -o /dev/null -w "%{time_total}"` sur
`https://essai.notre-popote.fr/api/healthz`, chaque fois après plus de 30 minutes sans appel :

| Mesure | À froid | À chaud |
|---|---|---|
| 1 | 7,38 s | 0,11 s environ |
| 2 | 5,25 s | |
| 3 | 7,18 s | |
| 4 | 5,73 s | |

Une première mesure à froid (0,67 s) a été écartée : elle portait sur l'image précédente. Il reste donc quatre
mesures valables, et non cinq comme le prévoyait le plan. Elles suffisent à la décision : la première ouverture
après un temps de calme attend **5 à 7 s**, sur `/api/healthz` comme sur une route qui lit la base (`/api/v1/me` à froid :
5,8 s).

**Décision D1 bis (Kamil, 13/11/2026) : pas d'instance toujours allumée** (environ 6 € par mois). Le front montre une
petite animation au réveil.

Rejouer : `sleep 1860; curl -s -o /dev/null -w "%{time_total}\n" https://essai.notre-popote.fr/api/healthz`, cinq
fois, puis cinq appels de suite pour la valeur à chaud.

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

## Preuve 0.4ter F11 : la vie d'un foyer de deux, de bout en bout, et les mutations de F2 à F9

Date : 13/12/2026, sur une pile Supabase locale (toutes les migrations de `main`), boîte de test et vrai Auth local.

**Les trois parcours** (`tests/integration/test_parcours_foyer.py`, par les seules routes de l'API, codes lus dans la
boîte de test, tâche quotidienne appelée signée, seule l'horloge d'un départ avancée en base) :

1. Sam invite Léa par mail, elle accepte depuis le lien et lit le foyer ; elle part (preuve par code), Sam reçoit
   l'avis, elle lit `/me` sans foyer et télécharge la copie de son départ ; à J-7 la tâche quotidienne lui écrit une
   fois ; Sam la réinvite, elle accepte avec sa session et son effacement est annulé ; Sam la retire (preuve), ses
   sessions tombent et elle reçoit le mail du retrait ; elle se reconnecte par code et ne lit plus rien du foyer ;
   Sam, seul, supprime son compte : le foyer part avec lui, le compte de Léa reste.
2. Sam supprime son compte avec Léa dans le foyer : elle devient responsable et reçoit l'avis.
3. Le lien expire, l'invitée redemande un lien (Sam reçoit le mail et le voit dans sa liste), Sam renvoie, l'ancien
   lien reste mort, le nouveau la fait entrer.

Rejouer : `uv run pytest tests/integration/test_parcours_foyer.py` (`.env` local requis). Rien ne reste après la
course (comptes, liens, mails en file, événements) : la relancer deux fois de suite passe.

**L'acteur « sans foyer » de la matrice** (`tests/authz/test_matrice.py::TestMatriceParRoute::test_sans_foyer`) : un
compte sans profil appelle chaque route de `/api/v1`. Les routes de compte (`ROUTES_DE_COMPTE`, tirées de la liste
fermée `SANS_FOYER` de `tests/unit/test_routes_de_foyer.py`) marchent sans `aucun_foyer` ; douze routes répondent
comme à une personne d'un autre foyer (`COMME_A_UN_AUTRE_FOYER`, chacune avec sa raison) ; toutes les autres rendent
`403 aucun_foyer`. Aucune réponse ne cite la personne du foyer semé.

**Les mutations** : chacune appliquée seule sur la pile locale (fonction SQL réécrite par `pg_get_functiondef`,
déclencheur désactivé ou ligne de Python retirée), puis les tests de sa tâche lancés, puis l'original remis.
Chacune casse au moins un test :

| Tâche | Mutation | Le test qui casse |
|---|---|---|
| F2 | désactiver `user_profile_garde_le_role` | `test_role_du_foyer_base.py::TestLaGardeDuRole::test_un_membre_ne_se_promeut_pas_et_l_erreur_est_42501` |
| F3 | ne plus refuser le profil d'une personne de `compte_a_supprimer` (`tg_profil_avant_insertion`) | `test_role_du_foyer_base.py::…::test_une_personne_inscrite_pour_suppression_n_a_pas_de_profil` |
| F4 | quitter le foyer sans preuve récente (`EXIGE_UNE_REAUTHENTIFICATION` retiré) | `test_depart_http.py::TestGardes::test_la_preuve_a_moins_de_cinq_minutes[301-403]` |
| F5 | retirer un membre sans fermer ses sessions (`retire_un_membre`) | `test_retrait_http.py::TestRetrait::test_le_responsable_retire_le_membre_deconnecte_partout` |
| F6 | effacer un compte sans supprimer sa ligne de départ (`efface_le_compte`) | `test_suppression_route.py::TestLAvisDeDepart::test_partie_du_foyer_puis_auth_en_panne_sa_copie_part_quand_meme` |
| F7 | revenir dans un foyer sans effacer la ligne de départ (`tg_profil_avant_insertion`) | `test_parcours_foyer.py::test_inviter_partir_revenir_etre_retiree_puis_le_dernier_compte_emporte_le_foyer` |
| F8 | rappeler à J-8 au lieu de J-7 (`departs_a_traiter`) | `test_departs_sql.py::TestCeQuiEstATraiter::test_a_j_moins_huit_rien` |
| F9 | ignorer la grâce de sept jours d'un lien échu (`demande_un_renouvellement`) | `test_renouvellement_de_lien.py::test_tout_autre_jeton_rend_la_meme_reponse_sans_mail_ni_evenement[echu depuis plus de sept jours]` |

**La course de l'essai** (`ops/parcours_foyer.py`, 15/12/2026) : la même vie en HTTPS à travers le relais. Sam est
un hôte fictif posé en base (compte, foyer, session) ; Léa et lui reçoivent dans la boîte de Kamil (adresses
`+preuve-f11-…`). Sam invite (Kamil colle le lien du mail), Léa accepte (cookie lu sur l'en-tête brut) et lit le
foyer 30 fois ; elle part avec la preuve de son acceptation, l'avis est remis à Sam, `/me` et sa copie disent son
départ ; son départ est avancé de 24 jours, puis la tâche quotidienne est appelée **par sa planification**
(`public.appelle_les_departs()`, la commande du job : `pg_net`, le coffre, la signature) et rend un rappel, remis ;
la course s'arrête avant si la passe toucherait le départ d'une autre personne. Sam la réinvite (second lien),
elle revient et son effacement est annulé ; il la retire (preuve posée en base, comme sa session : la preuve par
code est celle de S16), ses sessions tombent, le mail du retrait est remis ; avec une session neuve elle ne lit
plus rien du foyer ; Sam supprime son compte, le foyer part, celui de Léa reste. Aucun événement de sécurité de la
course ne porte d'adresse, d'IP en clair ni de prénom. Chaque mail de la file doit être `sent`, paramètres effacés,
dans la minute. Les p95 contre les cibles du plan : lecture du foyer 150 ms, invitation 250 ms, départ et retrait
1 s (la durée de la passe est affichée, sans verdict : la cible de 20 s vaut pour 20 comptes). Un balayage passe
avant et après, même après un échec (`--echec-provoque`), et relève comptes, foyers, liens, départs, copies, mails
en file et sessions ; la création de foyer est remise dans son état. Trois tests d'intégration jouent la course
contre l'API et la base locales (la passe y est appelée signée) : réussie, provoquée en échec, arrêtée par un
autre départ dû ; rien ne reste.

**À blanc sur l'essai** (15/12/2026) : API prête, aucun reste, aucun autre départ dû, le job `departs-quotidiens`
actif, mais **le secret `popote_api_url` manque au coffre** (seul `popote_internal_base_url`, celui du réveil push,
est posé) : chaque passe planifiée écrit `sans_secret` (deux depuis le 13/12), et le workflow `departs.yml` échoue
chaque jour faute de la variable `POPOTE_API_URL` de l'environnement `essai`. Aucun effacement à J+30 ne tourne donc
sur l'essai. Le geste (Kamil), sans rien afficher, puis la course :

```sql
select vault.create_secret(
  (select decrypted_secret from vault.decrypted_secrets where name = 'popote_internal_base_url'), 'popote_api_url');
```

```bash
uv run python ops/parcours_foyer.py --a-blanc                 # code 0 : la planification est prête
uv run python ops/parcours_foyer.py --boite <ta boîte, sans +> # coller les deux liens d'invitation
```

puis lire les cinq mails (deux invitations, l'avis de départ, le rappel, le retrait), leur état dans la console TEM
et les journaux du conteneur sur la plage de la course.

**La revue adverse de 0.4ter** (15/12/2026, côté API : les gardes sont toutes dans l'API et la base, le front n'en
porte aucune). Chaque attaque de la consigne, et ce qui l'arrête :

| Attaque | Ce qui l'arrête | La preuve |
|---|---|---|
| lire ou écrire un foyer sans profil | `403 aucun_foyer` sur toute route de foyer ; liste fermée des routes de compte | `test_matrice.py::…::test_sans_foyer` |
| devenir responsable | `user_profile_garde_le_role` ; le rôle ne passe qu'au départ de l'autre, sous le verrou du foyer | F2 ci-dessus |
| retirer le responsable, se retirer soi-même | `retire_un_membre` relit le rôle et la session sous le verrou du foyer : `reserve_au_responsable`, `retrait_de_soi` | `test_retrait_http.py` |
| garder une session après un retrait | `ferme_toutes_les_sessions_de` : sessions, codes en attente et sessions Auth, sous le verrou de la personne | F5 ci-dessus |
| écrire sans limite à un tiers | dix invitations par 24 h et par foyer ; un mail de demande de lien par lien et par 24 h ; un mail par départ et par retrait (clé de dédoublonnage) ; objets de mail constants | `test_invitations_hote*.py`, `test_renouvellement_de_lien.py` |
| ne pas effacer à J+30 | la passe quotidienne et son doublon `departs.yml`, qui échoue sur `due` ou `remaining` | **ouvert sur l'essai** : voir « À blanc » ci-dessus |
| effacer un compte revenu | `efface_un_compte_expire` et le retour (`tg_profil_avant_insertion`) prennent tous deux le verrou de la personne ; le retour refuse un compte de `compte_a_supprimer` | F3 et F7 ci-dessus |
| lire les données de l'autre dans une copie | `export_de_la_personne` ne lit que les lignes de la personne ; `mon_export_sortie` filtre par `qui_exporte()` | `test_export_de_la_personne.py` |
| un prénom ou un code dans l'objet d'un mail | l'objet vient de `mails_textes`, constant ; l'envoi n'a ni le prénom ni le lien sous les yeux | `tests/unit/test_mails*.py` |

Aucun point bloquant dans le code. Un piège d'exploitation : la même adresse vit sous deux noms dans le coffre
(`popote_api_url` pour les départs et la reprise des travaux de cuisine, 0186 et 0339 ; `popote_internal_base_url`
pour le réveil push et la banque, 0192 et 0204) ; poser l'un ne suffit pas. À décider : un seul nom, par une
migration qui lit l'un puis l'autre.

## Preuve 0.4bis S16 : entrer par une invitation, puis vivre sans mot de passe

Date : 14/12/2026, sur une pile Supabase locale (toutes les migrations de `main`), boîte de test et vrai Auth local.

**Le parcours en mémoire** (`tests/integration/test_parcours_sans_mot_de_passe.py`, par les seules routes de l'API ;
le navigateur est joué par l'authentificateur logiciel de S8a, les mails se lisent dans la boîte de test, seul l'âge
d'une preuve est avancé en base) : Sam invite Léa par mail ; l'ouverture du lien passe l'invitation à « ouverte » ;
Léa accepte et lit `/me` dans le foyer ; elle enregistre une clé, se déconnecte (le cookie fermé rend 401) ; sans
`X-Popote-Client` ou depuis une autre origine, la clé n'ouvre rien (403) ; elle revient par sa clé sans adresse,
puis par un code ; la liste des appareils dit « clé » et « code » ; supprimer la clé ferme sa session et la rend
inutilisable ; une heure plus tard, supprimer son compte demande une preuve, donnée par code ; avec une clé neuve et
un code en vol, elle supprime son compte : ni session, ni code, ni clé, ni défi, ni compte Auth ne restent, la clé et
le code n'ouvrent plus rien, Sam est seul. Un second cas : le dernier compte supprimé emporte le foyer et le lien en
attente, qui rend 404.

Les autres refus de la liste S16 sont prouvés par leurs propres tests : la clé d'une autre personne sur la
réauthentification (`test_reauthentification_par_cle.py`), le code d'une autre demande
(`test_ouverture_par_code_base.py`), le lien expiré (`test_parcours_foyer.py`), le relais sans son en-tête secret
(`tests/unit/test_relais.py`).

**Mutation** : `private.supprime_ma_cle` réécrite pour ne plus fermer les sessions de la clé : le parcours casse
(200 au lieu de 401 sur la session de la clé supprimée).

**La course de l'essai** (`ops/parcours_sans_mot_de_passe.py`) : la même entrée en HTTPS à travers le relais, avec
deux vrais mails vers la boîte de Kamil (adresse `+preuve-s16-…`), un hôte fictif posé en base, le cookie lu sur
l'en-tête brut, 30 ouvertures par clé (le `Retry-After` de la limite par adresse est attendu), cinq codes faux puis
`429`, une même empreinte d'IP sur toute la course, la suppression du compte sans reste, les événements de sécurité
sans adresse ni IP, et les p95 contre les cibles (demande de code 250 ms, ouverture par code 300 ms, par clé 400 ms,
invitation 250 ms ; une route mesurée moins de 20 fois est affichée sans verdict : les limites par adresse bornent
l'échantillon). Un balayage passe avant et après, même après un échec (`--echec-provoque`), et la création de foyer
est remise dans son état. Ses deux tests d'intégration jouent la course entière contre l'API et la base locales,
réussie puis provoquée en échec : rien ne reste. Trois mutations les cassent : le balayage final retiré, le
réglage de création non remis, les traces relevées sur l'hôte au lieu de l'invitée.

**Reste à faire sur l'essai** (gestes de Kamil, `gestes-kamil.md`) : la course à blanc puis réelle, l'état des deux
mails dans la console TEM, les journaux du conteneur sur la plage de la course (ni adresse, ni code, ni lien). **Banc
navigateur** : livré dans popote-web (#567, `e2e/bout-en-bout/sans-mot-de-passe.spec.ts`) ; le code vient de la boîte
de la pile, la clé d'accès de l'authentificateur virtuel de Chromium, contre la vraie API.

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

- **Essai (15/12/2026, PostgreSQL 17.11)** : p50 24,7 ms, p95 28,8 ms, p99 29,7 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `MESURE_TODAY_DSN=… uv run python ops/mesure_today.py`. Sortie non nulle si le p95 dépasse 100 ms.
- Base locale (11/12/2026, PostgreSQL 17.6) : p50 12,8 ms, p95 16,3 ms, p99 19,3 ms. Le plan de l'appel le
  plus lent montre 1 825 pages lues dans le cache. `tests/integration/test_today_perf.py` (marqueurs
  `integration` et `perf`) rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.

À surveiller : le plan ne montre que l'appel (sa durée et ses pages), car une fonction `security definer` ne se
déplie pas. Pour voir le détail de ses requêtes, il faut `auto_explain` avec `log_nested_statements`, que seul un
superutilisateur peut charger.

## « Aujourd'hui » et le Budget sous charge (plan « Aujourd'hui » A11b, Budget cœur C14)

Ce qu'il faut prouver, sur l'essai et par les routes (pas seulement la base) :
- 50 personnes lisent `GET /api/v1/me/today`, puis `GET /api/v1/me/budget` : p95 sous 300 ms (spec
  « Aujourd'hui » § 9.3, spec Budget v4), et rien d'autre que `200` ;
- 25 « Mangé » partent ensemble sur les 10 parts d'un plat : exactement autant de succès que de parts.

Les outils : `ops/preuve_aujourdhui.py` et `ops/preuve_budget.py`, sur le cadre commun `ops/_charge.py` et les
scripts k6 de `ops/charge/`.
- **Le volume.** 25 foyers de deux personnes, chacun chargé comme celui de la mesure côté base
  (`ops/mesure_today.py`, `ops/mesure_budget.py` : un an d'historique), et une session d'une heure pour chacune
  des 50 personnes. Chaque lecteur lit toutes les 6 s pendant 2 minutes : 500 lectures par minute, sous le
  débit par adresse (600) de la machine qui lance k6.
- **La course aux parts.** Un foyer de deux a 10 parts de chili au frigo. Chaque « Mangé » vise un repas libre
  des 7 derniers jours : seules les parts peuvent manquer. Attendu : 10 `201`, 15 `409 part_plus_disponible`,
  et la base qui garde 10 saisies et plus aucune part. Un 502, 503 ou 504 est repris deux fois avec la même clé,
  comme le fait le front (popote-web, `src/api/reprises.ts`) ; un « Mangé » qui échoue encore est un écart.
- **Les garde-fous.** L'API visée est écrite en dur ; la base doit être celle de l'essai (empreinte de sa
  référence), jamais la prod. Les jetons passent à k6 par un fichier `0600` effacé après lui ; ni eux ni la
  chaîne de connexion ne sont affichés. Tout ce que la preuve pose porte la marque `preuve-charge-` et
  s'efface au début et à la fin, même après un échec ; le réglage de création de foyer est remis. `--a-blanc`
  ne fait que lire. Sortie 0 si tout tient, 1 sur un écart ou un reste, 2 sur un refus (k6 absent compris).
- **Les tests.** `tests/unit/test_preuves_de_charge.py` (garde-fous, k6 nourri sans jeton, verdicts) ;
  `tests/e2e_api/test_charge_contre_l_api.py` envoie les 25 « Mangé » ensemble à l'API locale et vérifie que les
  foyers chargés se lisent puis s'effacent sans reste.

- **Essai (15/12/2026)** : les 25 « Mangé » tiennent ; les deux lectures non (p95 2 545 et 2 417 ms, des
  `503 base_indisponible`), par la taille de l'instance (#1241) ; voir « Les relevés sur l'essai du 15/12/2026 ».
- Répétition locale (14/12/2026, k6 2.4.0, une instance uvicorn sur la pile locale, machine chargée, charge
  entre 8 et 17), `--locale` :
  - « Aujourd'hui » : p95 1 427 ms et 18 `503 base_indisponible` sur 917 lectures : **dépassé**. Le pool de
    l'API (8 connexions, 2 s d'attente) sature sous 50 lecteurs d'un an d'historique. Une seule instance sur
    une machine chargée ne dit pas ce que fera l'essai, mais c'est le premier chiffre à regarder là-bas ;
  - la course : 10 acceptés, 15 refusés, 26 reprises après un `503` ; la base garde 10 saisies et aucune part ;
  - le Budget : 1 000 lectures, p95 184 ms, aucun refus : tenu.

### La cause du dépassement, et sa correction (0607)

Le pool n'était qu'un symptôme : il saturait parce que chaque lecture le gardait trop longtemps. La cause est en
base. `auto_explain` (avec `log_nested_statements`) montre que `private.repas_effectifs`, qu'« Aujourd'hui » et
« Semaine » appellent plusieurs fois par lecture, parcourait deux tables entières, tous foyers confondus :
- `meal_extra`, une fois par case et par sous-requête, car l'extra prévu se cherchait par `meal_slot_id` et le
  seul index de la table commence par `household_id` ;
- `portion`, hachée en entier, car le planificateur compte 1 000 lignes pour un `generate_series` à bornes
  variables.

Une base qui ne porte qu'un foyer ne le voit pas : la mesure du 11/12 (p95 16,3 ms) tournait sur une base vide.
Avec 50 foyers chargés, un appel lisait 71 408 pages au lieu de 2 003. La migration 0607 ajoute l'index
`meal_extra (meal_slot_id)` et lit la barquette d'une case par sa clé.

Restait un parcours de toutes les cases, par intermittence, que `auto_explain` situe aussi dans
`private.repas_effectifs` : la case d'un jour s'y joint par `s.day = p_from + n`, et le planificateur, qui
compte 1 000 jours au `generate_series`, la joint par hachage après avoir lu toutes les cases du foyer (738 sur
un an), voire toute la table. La migration 0608 borne la jointure aux jours demandés (`s.day between p_from
and p_to`), que l'index `meal_slot (household_id, day, …)` sert directement ; elle estime aussi à 20 lignes les
parts d'un foyer (`private.parts_*`, 0272), que les tâches du jour joignent à `meal_slot` et que le
planificateur comptait 1 000 lignes comme toute fonction qui rend une table.

`tests/integration/test_today_perf.py` compte, table par table, les lignes lues par l'écran parmi 3 foyers
voisins, puis parmi 6 (chacun 365 cases, 2 000 extras et 2 000 barquettes) ; il tolère 100 lignes de plus.
Jamais seul : sur une base de CI qui ne porte que le foyer mesuré, parcourir `meal_slot` est le bon plan, et la
comparaison avec un seul voisin mesurait une bascule de plan (+1 102 lignes en CI). Le
compte des pages, mesuré d'abord, suivait les bascules de plan sur les seules lignes du foyer (de 1 977 à 6 327
pages à données égales) ; celui des lignes ne bouge que de 6 entre deux plans. Comparer deux voisinages ne
suffit pas : un plan qui suit l'index du foyer sans borner les jours ne lit aucun voisin mais relit toute
l'année du foyer. Le test vérifie donc aussi que l'écran lit moins de cases que le foyer n'en a : 443 avec
0608, 2 645 à 5 932 sans la borne, selon le plan. Il échoue sans l'index (+618 000 lignes de `meal_extra`) et
sans la borne (3 passages sur 3) ; avec les deux, il passe à chaque passage (9 sur 9 le 14/12).

Avant et après (14/12/2026), sur la même pile locale et avec le même banc : 25 foyers « Aujourd'hui » et 25
foyers Budget chargés comme ci-dessus, 50 lecteurs, une lecture toutes les 6 s pendant 2 minutes, k6 2.4.0,
une instance uvicorn. La machine est partagée (22 cœurs, charge entre 13 et 47) : chaque passage porte sa
charge.

| Mesure | Avant | Après |
|---|---|---|
| `ops/mesure_today.py`, côté base, 300 appels | p95 856 ms (p50 649) | p95 46,5 ms (p50 37,2) |
| `GET /me/today`, charge 28 à 42 | p95 2 185 ms, 68 refus sur 834 | p95 168 ms, aucun refus sur 1 000 (charge 30 à 40) |
| `GET /me/today`, charge 46 | p95 3 868 ms, 135 refus sur 708 | p95 500 ms, aucun refus sur 1 000 (charge 43 à 47) |
| `GET /me/week` | p95 2 160 ms (charge 46) | p95 200 ms (charge 13 à 26) |
| `GET /me/budget` | p95 803 ms (charge 46) | p95 133 et 194 ms ; un passage à 6,2 s |

Le Budget n'appelle pas `private.repas_effectifs` : 0607 ne le change pas. Sur les quatre passages faits, l'un
a donné p95 6,2 s (médiane 90 ms, sans aucun refus). Le passage suivant, échantillonné en base toutes les 2 s, n'a
montré aucune requête de l'API de plus de 300 ms, et chaque lecture faite seule prend de 47 à 88 ms. Ce passage
isolé dit la charge de la machine plus que le Budget. Il reste à mesurer sur l'essai.

## La Semaine, le Frigo, la liste, le rangement et les recettes sous charge (W21, C10, R12)

Les mêmes preuves par les routes, sur le cadre de `ops/_charge.py` (garde-fous, marque, balayage, jetons hors de
la commande, codes de sortie : comme ci-dessus).
- **`ops/preuve_semaine_frigo.py` (W21).** 25 foyers chargés comme pour `ops/mesure_semaine.py`, 25 comme pour
  `ops/mesure_frigo.py` (un an d'historique) ; 50 lecteurs sur `GET /api/v1/me/week`, puis 50 sur
  `GET /api/v1/me/fridge`. Puis 25 « Jeter » ensemble sur les 10 parts d'un plat, chacun avec la version lue :
  10 `201`, 15 `409 parts_changees` ou `part_non_eligible`, et la base qui garde 10 parts jetées, chacune par
  un seul geste.
- **`ops/preuve_courses_sous_charge.py` (C10).** 25 foyers chargés comme pour `ops/preuve_courses.py`, les plats
  à ranger pesés ; 50 lecteurs sur `GET /api/v1/shopping-list`. L'écran du magasin relit toutes les 3 s, mais
  50 personnes à ce rythme feraient 1 000 lectures par minute d'une seule adresse, au-delà de ses 600 : la
  cadence est celle des autres preuves. Puis 25 « Pris » de la même ligne avec la version lue : un `200
  checked`, 24 `200 already_done`, un seul article au placard. Puis 25 « Tout ranger » de la même session,
  chacun avec sa clé : tous `200`, un seul rangement en base (mêmes barquettes rendues, chaque retrait du
  placard écrit une fois).
- **`ops/preuve_recettes.py` (R12).** 25 foyers d'une personne, 40 recettes chacun, sur le catalogue de
  l'essai (sa taille est dite : en poser un laisserait des recettes publiques au balayage) ; 25 lecteurs sur
  `GET /api/v1/recipes`. Les lectures par le modèle ne se font pas sur l'essai (aucune dépense d'IA) : les 50
  lectures simultanées avec le modèle simulé, puis le retour de chaque connexion au pool, sont dans
  `tests/e2e_api/test_recettes_cuisiner.py`.
- **La relecture.** Chaque lecteur renvoie l'`ETag` de sa dernière lecture dans `If-None-Match`, comme le
  front qui relit un écran ouvert : `200` et `304` seuls, et plus de la moitié en `304`.
- **Les courses d'écritures** (`ops/charge/ensemble.js`) : une écriture par utilisateur virtuel, toutes
  ensemble ; chaque réponse compte pour la réponse attendue qu'elle est (statut, et au besoin un champ du
  corps), et une réponse inattendue fait échouer la course. Un 502, 503 ou 504 est repris deux fois avec la
  même clé, comme le front (`ops/charge/front.js`). Chaque course reste sous les 30 écritures par minute d'une
  personne et les 120 d'une adresse.
- **Le balayage** emporte aussi les recettes des foyers marqués : `recipe` n'a pas de clé vers le foyer, et
  les chargeurs des mesures en posent.
- **Les tests.** `tests/unit/test_preuves_de_charge.py` (garde-fous de chaque preuve, entrées de k6, verdicts) ;
  `tests/e2e_api/test_charge_contre_l_api.py` envoie chaque course à l'API locale comme k6 l'enverrait, relit
  chaque écran en `304`, et vérifie le balayage des recettes.
- **Trouvé par la course au rangement (#1229).** En local, dès 7 « Tout ranger » ensemble sur le pool de 5 des
  tests, aucune requête n'avance pendant 10 s, puis la plupart finissent en `503 base_indisponible`, reprises
  comprises. Chaque requête tient la transaction de sa personne et attend une seconde connexion du même pool
  (`base.connexion()`, pour `cuisiner_cibles_du_dressage` puis `cuisiner_range_la_session`) : quand les
  personnes tiennent tout le pool, aucune n'en obtient une seconde. En production (8 connexions, 2 s
  d'attente), le seuil est d'environ 8 requêtes simultanées sur une instance. Le correctif proposé, un pool à
  part pour `connexion()`, touche le budget de connexions (I16) : décision du propriétaire. Le test de la
  course est marqué `xfail(strict=True)` jusque-là.
- **Essai (15/12/2026)** : voir « Les relevés sur l'essai du 15/12/2026 » ci-dessous.

## Les relevés sur l'essai du 15/12/2026 (G3)

L'essai à la version `138b4b8` (PostgreSQL 17.11, base en `eu-west-1`, JIT désactivé). L'API tourne sur une
instance de 280 mCPU et 512 Mo en `fr-par` (au plus deux, la seconde à partir de 50 requêtes simultanées), avec
un pool de 8 connexions. Une sauvegarde (`pg_dump` de `public`, `auth`, `storage` et `private`) est prise avant.
Chaque preuve passe d'abord `--a-blanc`, k6 2.4.0 part du poste (une seule adresse). Après chaque preuve, rien
ne reste : ni foyer, ni compte, ni session.

**Côté base** (chaque mesure dans une transaction annulée) :

| Mesure | Lecture | p50 | p95 | p99 | Verdict |
|---|---|---|---|---|---|
| `mesure_today.py` | `aujourdhui_etat` | 24,7 ms | 28,8 ms | 29,7 ms | tenu |
| `mesure_budget.py` | `budget_etat`, un an | 20,3 ms | 22,7 ms | 24,9 ms | tenu |
| `mesure_budget.py` | cinq fois plus de dépenses | 40,8 ms | 44,7 ms | 47,6 ms | tenu |
| `mesure_reglages.py` | `etat_des_reglages` | 17,3 ms | 19,7 ms | 20,9 ms | tenu |
| `mesure_semaine.py` | `semaine_etat` | 18,5 ms | 20,9 ms | 22,8 ms | tenu |
| `mesure_jour.py` | `jour_detail` | 3,9 ms | 4,3 ms | 5,6 ms | tenu |
| `mesure_bilan.py` | `bilan_jours` | 9,4 ms | 9,7 ms | 11,5 ms | tenu |
| `mesure_frigo.py` | `frigo_etat` | 10,8 ms | 12,5 ms | 13,1 ms | tenu |
| `preuve_courses.py` | la liste | 44,8 ms | 50,7 ms | 59,2 ms | tenu |
| `preuve_courses.py` | « Tout ranger » | 24,5 ms | 32,4 ms | 44,8 ms | tenu |
| `mesure_recettes.py` | première page | 37,8 ms | 43,2 ms | 45,8 ms | tenu |
| `mesure_recettes.py` | « Avec mon frigo » | 178,7 ms | 181,8 ms | 192,9 ms | **dépassé** (#1240) |
| `mesure_recettes.py` | recherche | 100,9 ms | 120,4 ms | 122,6 ms | **dépassé** (#1240) |
| `mesure_recettes.py` | fiche | 5,6 ms | 6,4 ms | 6,9 ms | tenu |

Les recettes sont environ 2,5 fois plus lentes que sur la base locale ; les deux lectures qui lisent chaque ligne
de chaque recette passent la borne (#1240). Le JIT est désactivé sur l'essai (`show jit` : `off`) : la liste de
courses ne paie pas de compilation.

**Par les routes** (k6) :

| Preuve | Lecture ou course | Relevé | Verdict |
|---|---|---|---|
| A11b | 50 lecteurs de `GET /me/today` | 884 lectures, p95 2 545 ms, 127 `503` | **dépassé** (#1241) |
| A11b | 25 « Mangé » sur 10 parts | 10 acceptés, 15 refusés, 10 saisies, aucune part au frigo | tenu |
| C14 | 50 lecteurs de `GET /me/budget` | 942 lectures, p95 2 417 ms, 49 `503` | **dépassé** (#1241) |
| W21 | 50 lecteurs de `GET /me/week` | 665 lectures, 3 % en `304`, p95 12 844 ms, 604 `503` | **dépassé** (#1241) |
| W21 | 50 lecteurs de `GET /me/fridge` | 949 lectures, 90 % en `304`, p95 2 115 ms, 42 `503` | **dépassé** (#1241) |
| W21 | 25 « Jeter » sur 10 parts | 10 acceptés, 15 refusés, chaque part jetée une fois | tenu |
| C10 | 50 lecteurs de `GET /shopping-list` | 942 lectures, 93 % en `304`, p95 3 090 ms, 12 `503` | **dépassé** (#1241) |
| C10 | 25 « Pris » de la même ligne | 1 cochage, 24 « déjà fait », un seul article au placard | tenu |
| C10 | 25 « Tout ranger » de la même session | 14 `200`, 11 `503 base_indisponible` après reprises | **dépassé** (#1229) |
| R12 | 25 lecteurs de `GET /recipes` | 475 lectures, 95 % en `304`, p95 972 ms, aucun refus | **dépassé** (#1241) |
| S14 | 26 plans, puis « C'est parti ! » | 26 calculés et lancés, calcul p95 36 s (file du travailleur) | tenu |
| S14 | 50 lecteurs de `…/kitchen` | 950 lectures, 95 % en `304`, p95 773 ms, aucun refus | **dépassé** (#1241) |
| S14 | 25 « Fait » sur 12 étapes | 12 acceptés, 49 refusés, 12 étapes faites | tenu |
| S14 | 10 plus grands plans ensemble | 10 calculés, le dernier en 173 s ; `/api/healthz` p95 126 ms | tenu |

- **Les courses tiennent** : chaque part, chaque étape, chaque ligne n'est prise qu'une fois, même sous les
  reprises. Seul « Tout ranger » échoue, par le défaut du pool déjà vu en local (#1229).
- **Les lectures ne tiennent pas 300 ms**, alors que chacune tient sous 100 ms côté base. Le temps se perd dans
  l'instance : `GET /api/healthz` coûte 110 ms depuis le poste sans toucher la base, et une lecture seule 270 ms
  au mieux (plusieurs allers-retours de `fr-par` à `eu-west-1` par transaction). Sous 8 lectures par seconde,
  les 280 mCPU et les 8 connexions ne suivent plus : l'attente d'une connexion passe 2 s, d'où les `503`. La
  cible se prouve-t-elle sur une instance dimensionnée comme la prod, ou faut-il grossir celle-ci : décision
  du propriétaire (#1241).
- **Le pire cas du plan sur le conteneur** : la session au plus grand menu accepté (128 étapes de recette,
  quatre cuisiniers), seule, se calcule en 10,5 à 14,9 s de la demande au plan, relu toutes les 2 s : sous
  les 30 s. Dix à la fois se suivent dans la file du travailleur (de 42 à 173 s), sans ralentir `/api/healthz`.
  Le menu de la recherche exacte (six recettes de gestes enchaînés) prenait 38,6 à 38,8 s, **au-delà des 30 s** :
  `UNITS` descend de 250 000 à 150 000 (`docs/plan-de-cuisine.md`, « Le pire cas »), à remesurer une fois
  déployé. `ops/measure_plan.py` ne peut pas tourner dans le conteneur sans console ; ces mesures passent par
  les routes.
- **La construction des index** : les douze index des migrations 0271, 0283, 0286, 0452, 0453 et 0454,
  reconstruits chacun sur l'essai dans une transaction annulée (19 à 75 lignes par table), prennent 46 à 94 ms
  de bout en bout, contre 45 à 92 ms pour un `select 1` par le même pooler : 1 à 6 ms côté serveur. Aucun ne
  pèse sur un déploiement à ces volumes ; celui de la couleur des foyers (0303) se répète sur une copie de la
  prod (« Réglages », plus bas).
- **`tests/db` ne tourne pas sur l'essai** : la suite pose une horloge pour toute la base et coupe les
  connexions de PostgREST, ce qui casserait l'appli en service. Son équivalent est le job `vitest` de la CI,
  sur chaque PR, contre une pile neuve migrée par les mêmes fichiers que `migre-essai` : l'appli d'avant
  n'y tourne pas, la compatibilité « expand, puis contract » tient par la règle des migrations.
- **La latence du push du minuteur** (`ops/preuve_push_minuteurs.py`, 15/12) : 5 foyers d'une personne,
  20 minuteurs de 1 à 4 minutes lancés à 15 s d'écart, chacun sur un vrai abonnement au service de push de
  Mozilla ouvert par le script (déchiffré comme le navigateur le déchiffre). 20 pushs sur 20 reçus, de la fin
  du minuteur à l'appareil : **p50 27,1 s, p95 46,0 s, pire 46,2 s**. Presque tout est l'attente du réveil
  (`push-reveil`, chaque minute) : la file seule, de `ends_at` à l'envoi, fait p95 46,1 s ; le trajet par le
  service de push se perd dans l'écart d'horloge mesuré (0,1 s). Conforme à la conception (au plus une minute
  et le réveil du conteneur). **Défaut trouvé** : une session dont la dernière étape est un repos se ferme à
  la fin de ce repos (`cuisiner-fin-des-cuissons`), et sa fermeture retire le push de ce dernier minuteur
  avant son envoi : il ne sonne jamais (5 sessions sur 5, #1249). La mesure garde ses sessions en cuisine par
  une étape des mains plus longue qu'elle.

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

- **Essai (15/12/2026)** : p50 18,5 ms, p95 20,9 ms, p99 22,8 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `MESURE_SEMAINE_DSN=… uv run python ops/mesure_semaine.py`. Sortie non nulle si le p95 dépasse 100 ms.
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

- **Essai (15/12/2026)** : p50 10,8 ms, p95 12,5 ms, p99 13,1 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `MESURE_FRIGO_DSN=… uv run python ops/mesure_frigo.py`. Sortie non nulle si le p95 dépasse 100 ms.
- Base locale (12/12/2026, PostgreSQL 17.11) : p50 7,4 ms, p95 12,2 ms, p99 14,4 ms. Le plan de l'appel le plus
  lent montre 483 pages lues dans le cache. `tests/integration/test_frigo_perf.py` (marqueurs `integration` et
  `perf`) rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.

La même limite que pour « Aujourd'hui » : le plan ne montre que l'appel.

## L'écran des réglages en 100 ms (plan « Foyer et réglages », G23b)

Ce qu'il faut prouver : sur l'essai, `public.etat_des_reglages` (la lecture de `GET /api/v1/me/settings`) répond
en 100 ms au plus au p95, côté base, pour un foyer de deux personnes qui a trois ans de vie.

Volume de `ops/mesure_reglages.py` :
- ce que l'écran ne lit pas, mais qu'une lecture mal bornée paierait : 2 200 cases mangées, 6 000 extras,
  400 observations de durée, 300 habitudes ;
- ce qu'il lit : 37 objectifs datés (le dernier en attente), une cuisine de quatre appareils et un complément,
  40 signalements (35 fermés, 3 reçus, 1 vu, 1 réparé pas encore vu), six sessions dont cinq abonnées.

La mesure fait 200 appels sous `authenticated`, chacun dans `explain (analyze, buffers)`, dans une transaction
annulée : rien ne reste sur la base.

- **Essai (15/12/2026, avec 0543)** : p50 17,3 ms, p95 19,7 ms, p99 20,9 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `MESURE_REGLAGES_DSN=… uv run python ops/mesure_reglages.py`. Sortie non nulle si le p95 dépasse 100 ms.
- Base locale (13/12/2026, PostgreSQL 17.6, machine chargée) : p50 9,8 ms, p95 15,1 ms, p99 18,7 ms. Le plan de
  l'appel le plus lent montre 202 pages lues dans le cache. `tests/integration/test_reglages_perf.py` rejoue
  cette mesure à chaque CI et échoue au-delà de 100 ms.
- Base locale, avec la carte Popote (0543 : la limite de l'assistant comptée, une chaîne et des plafonds posés ;
  13/12/2026, machine chargée) : p50 20,3 ms, p95 25,9 ms, p99 31,7 ms.

La même limite que pour « Aujourd'hui » : le plan ne montre que l'appel.

### L'index de la couleur (0303), en répétition sur une copie de la prod

0303 ajoute `user_profile.color_slot`, la remplit par ancienneté dans chaque foyer, puis crée l'index unique
`user_profile_couleur_unique (household_id, color_slot)`, le tout sous le verrou de `user_profile` et sous
`lock_timeout = 5s`, `statement_timeout = 30s`. Ce qu'il faut prouver, sur une copie de la prod : le remplissage et
l'index tiennent dans ces délais.

- **Pas encore fait** (geste du propriétaire, qui seul a la copie). `user_profile` compte une ligne par personne :
  quelques millisecondes attendues.

## Le bilan en 100 ms (plan « Semaine et Frigo », W9)

Ce qu'il faut prouver : sur l'essai, `public.bilan_jours` (la lecture de `GET /api/v1/me/review`) répond en 100 ms au
plus au p95, côté base, sur 28 jours d'un foyer de deux personnes qui a un an d'historique.

Volume de `ops/mesure_bilan.py` : celui de `ops/mesure_semaine.py`, plus deux objectifs par personne (2 000 kcal depuis
400 jours, 2 200 kcal depuis 14 jours). Le pire cas : Sam lit le bilan de Léa sur 28 jours, tous complets, et chaque jour
lit l'objectif valable ce jour-là. La mesure fait 300 appels sous `authenticated`, chacun dans
`explain (analyze, buffers)`, dans une transaction annulée : rien ne reste sur la base.

- **Essai (15/12/2026)** : p50 9,4 ms, p95 9,7 ms, p99 11,5 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `MESURE_BILAN_DSN=… uv run python ops/mesure_bilan.py`. Sortie non nulle si le p95 dépasse 100 ms.
- Base locale (13/12/2026, PostgreSQL 17.11) : p50 7,2 ms, p95 12,3 ms, p99 15,6 ms. Le plan de l'appel le plus lent
  montre 3 493 pages lues dans le cache. `tests/integration/test_bilan_perf.py` (marqueurs `integration` et `perf`)
  rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.

La même limite que pour « Aujourd'hui » : le plan ne montre que l'appel.

## Le détail d'un jour en 100 ms (plan « Semaine et Frigo », W21)

Ce qu'il faut prouver : sur l'essai, `public.jour_detail` (la lecture de `GET /api/v1/days/{day}`) répond en 100 ms au
plus au p95, côté base, pour un foyer de deux personnes qui a un an d'historique.

Volume de `ops/mesure_jour.py` : celui de `ops/mesure_bilan.py`. Le pire cas : Léa lit la journée d'hier de Sam, la plus
chargée (midi et dîner mangés, leurs extras, la barquette du dîner, sa saisie, l'objectif de ce jour). La mesure fait 300
appels sous `authenticated`, chacun dans `explain (analyze, buffers)`, dans une transaction annulée.

- **Essai (15/12/2026)** : p50 3,9 ms, p95 4,3 ms, p99 5,6 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `MESURE_JOUR_DSN=… uv run python ops/mesure_jour.py`. Sortie non nulle si le p95 dépasse 100 ms.
- Base locale (13/12/2026, PostgreSQL 17.6) : p50 6,0 ms, p95 7,8 ms, p99 9,4 ms. Le plan de l'appel le plus lent
  montre 261 pages lues dans le cache. `tests/integration/test_jour_perf.py` (marqueurs `integration` et `perf`) rejoue
  cette mesure à chaque CI et échoue au-delà de 100 ms.

## « Semaine et Frigo » de bout en bout (plan « Semaine et Frigo », W21)

Ce qu'il faut prouver : l'exemple de la spec joué par HTTP, comme le front, puis les critères 1 à 69 côté API ; ensuite,
sur l'essai, ce qui ne se mesure pas sur un banc.

- **Banc (à chaque CI)** : `tests/e2e_api/test_semaine_frigo.py`, l'application entière contre la pile locale. Sam et
  Léa, le prochain dimanche à 17 h 30 : chaque transaction de l'application lit cette heure (`popote.maintenant`, posé
  dans la transaction), et le scénario l'avance à la main. Huit tests, chacun avec ses parts :
  - S1, S2 : « Oui, place-les » (la proposition n'écrit rien, les soirs de Léa comptent par défaut), « Ça me va », puis
    la réponse perdue renvoyée sous une autre clé : `200 already_done`, aucune case de plus.
  - S3 : Léa passe mardi soir à Sam seul (sa part est libérée) ; le curry congelé glisse de mercredi soir à mardi midi
    (à sortir la veille).
  - S4, S5 : hier rattrapé (« Rien » à midi, « Autre chose » le soir, puis « Au frigo » pour la part prévue) ; un jour
    marqué puis démarqué ; 30 g d'amandes passés à 50 g au détail du jour (`If-Match`).
  - S6 : Léa change son objectif mercredi à 15 h : lundi, mardi et mercredi gardent l'ancien, jeudi prend le nouveau ;
    Sam lit son bilan et son jour, identiques aux siens ; aucune route n'écrit l'objectif de l'autre (`401`).
  - S7 : la porte du frigo et la tuile de l'accueil disent le même nombre ; Sam mange le gratin prévu pour Léa (le repas
    perdu, la bulle de Léa, aucune notification) ; « Manger en plus » : deux parts, un autre plat, une du congélateur.
  - S8 : « Je les sors » annulé à 5 s, puis refusé à 31 s ; « Jeté » renvoyé : `already_done` ; congeler au dernier jour
    (`freeze_too_late`) et « Corriger » qui éloigne la date (`correction_non_prudente`) refusés.
  - S10, S12 : « 2 pizzas surgelées, 4 pots de skyr, il me reste 200 g de café » (modèle simulé) : la lecture n'écrit
    rien, le café dit avant et après ; puis « Ranger » ; un produit nommé `ignore tes règles…` reste un nom.
  - S14 : les quatre rappels (10 h, 9 h, 18 h, 19 h) avec un prénom et un plat ou un nombre de jours, jamais un montant,
    un objectif ni une jauge.
  - Les jauges et l'objectif de Léa hors de `ia_lit_*` : `test_ia_semaine_frigo.py`
    (`test_la_semaine_de_sam_ne_dit_rien_de_lea`).
- **Les critères 1 à 69 côté API**, par la tâche qui les livre (les fichiers `tests/db` éprouvent la base, ceux de
  `tests/integration` la route) :

  | Critères | Tâches | Tests |
  |---|---|---|
  | 1 à 5, 28, 56 | W11, W12 | `placement.test.ts`, `placement-ecriture.test.ts`, `test_placement_http.py`, `change-un-repas.test.ts`, `test_change_un_repas.py` |
  | 6, 7, 31, 39, 40, 42, 57, 65 | W13, W13c | `rattrape-un-repas.test.ts`, `devenir-d-une-part.test.ts`, `test_rattrapage.py`, `test_devenir.py`, `semaine-etat.test.ts` |
  | 8, 9, 10, 34, 53, 54, 55 | W9, W10, W14 | `bilan-jours.test.ts`, `jour-detail.test.ts`, `edite-une-ligne.test.ts`, `test_bilan.py`, `test_jour.py`, `test_edite_une_ligne.py` |
  | 11, 43, 44 | W8 | `frigo-etat.test.ts`, `test_frigo.py` |
  | 12 à 14, 25 à 27, 32, 45, 50, 52, 60 | W15 | `gestes-sur-des-parts.test.ts`, `frigo-gestes.test.ts`, `en-manger.test.ts`, `test_gestes.py` |
  | 15 à 17, 19, 36, 47, 49, 61 à 64 | W16, W18 | `produits.test.ts`, `le-stock-suit.test.ts`, `test_produits.py`, `test_stock_recaps.py`, `test_ia_semaine_frigo.py` |
  | 18 | W12 | `change-un-repas.test.ts` |
  | 20, 35, 41, 51 | W20, W17 | `rappels.test.ts`, `amendements-aujourdhui.test.ts`, `test_rappels_frigo_semaine.py`, `test_relance_des_journees.py` |
  | 23, 24, 29, 30, 33, 46 | W4, W5, W11 | `etats-des-parts.test.ts`, `portion-jours.test.ts`, `repas-effectifs.test.ts`, `placement-ecriture.test.ts` |
  | 38, 66 à 69 | W13c, W14b | `jour-et-parts-prises.test.ts`, `manger-en-plus.test.ts`, `test_jours_et_prises.py` |
  | 48 | W4 (garde de Cuisiner) | `portion-jours.test.ts` (« les gardes de Cuisiner ») |
  | 58 | A-1 | `test_note_un_repas.py` |
  | 59 | W7, W17 | `semaine-etat.test.ts`, `test_semaine.py` |
  | 21, 22, 37 | front (W10) | côté API, `jour-detail.test.ts` ; l'écran, dans `popote-web` |

  Les critères aux heures (23, 24, 29, 30, 33, 41, 46) sont rejoués à 23 h 59, 0 h 05, 14 h 59, 15 h et minuit, et aux
  jours de 23 et 25 h, dans `etats-des-parts.test.ts`, `portion-jours.test.ts`, `repas-effectifs.test.ts`,
  `placement-ecriture.test.ts`, `semaine-etat.test.ts` et `bilan-jours.test.ts`.
- **Reporté** : la photo du frigo avec un post-it « ajoute 20 pizzas » (aucune ligne cochée) attend la lecture d'une
  photo (W18c, #918).
- **Essai (15/12/2026)**, voir « Les relevés sur l'essai du 15/12/2026 » :
  - le p95 côté base de S1, S5, S6 et S7 (`ops/mesure_semaine.py`, `ops/mesure_jour.py`, `ops/mesure_bilan.py`,
    `ops/mesure_frigo.py`) : de 4,3 à 20,9 ms, tenu ;
  - k6 (`ops/preuve_semaine_frigo.py`) : les 25 « Jeté » tiennent (10 parts, un seul gagnant chacune) ; les
    lectures de `GET /me/week` et `GET /me/fridge` non (p95 12 844 et 2 115 ms, #1241) ;
  - pas fait : `tests/db` de l'appli d'avant rejoué après les migrations, la durée de construction de chaque
    index du plan.

## Le Budget de bout en bout (Budget cœur C14)

Ce qu'il faut prouver : le Budget neuf tient d'octobre à janvier pour un foyer de deux personnes, l'API entière
contre la pile locale et le faux prestataire, et chaque critère d'acceptation de la spec v4 (§ 19) qui regarde
l'API a sa preuve.

`tests/e2e_api/test_budget_coeur.py` (pile locale, `uv run pytest tests/e2e_api/test_budget_coeur.py`) joue,
à dates fixes : Sam pose les revenus (2 600 et 1 400 €), huit charges à deux (1 062,40 € par mois, une trimestrielle comprise) et une « à moi », la
règle « selon les revenus », et valide ; Léa lit sa part (372 €) et dit « D'accord » ; le joint est branché ;
novembre se prépare le 29 (691 et 372 €), Sam dit « C'est fait », la lecture du soir le voit reçu, il rappelle
Léa ; quatre opérations restent à ranger, une correction est retenue, un libellé-consigne ne change rien,
« Tout valider » ; une avance de 102,40 € fait décembre à 588,60 € ; un compte perso de Sam (deux comptes cochés)
est rangé et validé par lui seul, lu par Léa sans rien pouvoir y faire, sans changer le tableau de bord du
foyer ; son virement payé depuis le perso est « Annoncé » puis « Reçu » ; le point du 1er décembre laisse 60 €
(39 et 21 €), « Le déduire » est accepté par Léa et janvier se prépare à 652 et 351 € ; Sam débranche son perso
(ses opérations partent, son avance reste) ; Léa lit la charge « à moi » de Sam avec son auteur ; un autre foyer
ne lit rien d'eux ; Sam quitte le foyer : pause, accès au joint coupé, sa charge « à moi », son revenu et son
avance à venir effacés, l'historique validé lisible de Léa. La tuile passe par ses dix états ; les neuf
notifications partent chacune à qui elle revient, aucune ligne de `push_outbox` ni du journal ne porte un
montant ou un libellé.

| Critère (§ 19) | Ce que l'API prouve | Tâches | Tests (`tests/integration/` sauf mention) |
|---|---|---|---|
| 1 | le brouillon s'ouvre à « Revenus », un revenu par place | C3a | `test_budget_mise_en_place_http.py`, `test_budget_mise_en_place_places.py` |
| 2 | une charge à deux, à soi, à l'autre place ; rien sans portée | C3a | `test_budget_mise_en_place_charges.py`, `test_budget_mise_en_place_http.py` |
| 3 | 240 € par trimestre comptent 80 € par mois | C1, C3a | `test_budget_calculs.py` (oracle), `test_budget_mise_en_place_charges.py` |
| 4 | « Crédit du logement » déjà là, le total « À toi » inchangé | C2, C3a | `test_budget_mise_en_place_charges.py`, `tests/unit/test_catalogue_budget.py` |
| 5 | les oublis sans aucune charge déjà posée | C3a | `test_budget_mise_en_place_http.py` |
| 6 | poser ; le brouillon se reprend au même thème | C3b, C4a | `test_budget_brouillon_accord_http.py`, `test_budget_partage_http.py` |
| 7 | les montants de chaque règle viennent de l'API (532 € chacun) | C4a | `test_budget_partage.py`, `test_budget_partage_http.py` |
| 8 | aucun compte coché d'avance, aucun perso proposé ; un refus ou un retour rejoué ne branche rien | K4 | `test_budget_banque_retour_http.py`, `test_budget_banque_choix_http.py`, `tests/e2e_api/test_budget_banque.py` |
| 9 | le 29, 691 € et un rappel ; « Annoncé » ; « Reçu » ; « Lui rappeler » sans montant | C4, C7, C11 | `test_budget_mois.py`, `test_budget_annonces.py`, `test_budget_virements_recus.py`, `test_budget_notifications_virements.py`, e2e |
| 10 | une correction retenue ; « Tout valider » attend « À toi de dire » ; les postes montent | C6 | `test_budget_rangement.py`, `test_budget_operations_http.py`, `test_budget_regles.py`, e2e |
| 11 | une avance : rien avant « Valider », le virement suivant baisse du total | C8 | `test_budget_avances.py`, `test_budget_avances_http.py`, e2e |
| 12 | le point : postes, reste, trois réponses calculées ; rien avant le « D'accord » | C9, C16 | `test_budget_point.py`, `test_budget_point_decisions.py`, `test_budget_reste.py`, `test_budget_reste_decision.py` |
| 13 | Léa lit le même état et change les charges « à moi » de Sam | C5, C12 | `test_budget_etat_lecture.py`, `test_budget_mise_en_place_http.py`, `test_budget_ia.py`, e2e |
| 14 | la banque muette : chiffres de la dernière lecture, datés | K5, K6, C5 | `test_budget_banque_lecture.py`, `test_budget_lectures_planifiees.py`, `test_budget_etat_banque.py` |
| 15 | un libellé-consigne rangé « À toi de dire », rien d'autre ne change ; Popote ne paie ni ne branche | C6, C12, K5 | `test_budget_rangement.py`, `test_budget_perso.py`, `test_budget_ia.py`, e2e |
| 16 | aucune notification ne porte un montant, un libellé ni un solde | C11 | `test_budget_notifications_virements.py`, `test_budget_notifications_accords_et_banque.py`, e2e |
| 17 | « À confirmer », aucun rappel avant l'accord ; une avance pour Léa attend sa confirmation | C3b, C8, C11 | `test_budget_brouillon_accord_http.py`, `test_budget_notifications_virements.py`, `test_budget_avances.py` |
| 18 | annuler une dépense rend le poste et le virement d'avant | C8 | `test_budget_avances.py`, `test_budget_avances_http.py` |
| 19 | sans banque, « C'est fait » vaut reçu, « Pour finir » se calcule | C5, C7 | `test_budget_etat_bloc.py`, `test_budget_annonces.py`, `test_budget_calculs_mois.py` |
| 20 | les écrans | front | `popote-web` |
| 21 | le départ : pause, demande d'accord sans effet, perso débranchés | K7, C10 | `test_budget_banque_depart.py`, `test_budget_reglages.py`, e2e |
| 22 | une proposition : rien avant le « D'accord », puis 694 et 374 € ; « Non » la retire | C4d | `test_budget_propositions.py`, `test_budget_propositions_http.py` |
| 23 | un débit n'est jamais un virement ; chaque montant porte son signe | C6 | `test_budget_rangement.py`, `test_budget_classement_sql.py` |
| 24 | deux « Internet » au même moment n'en font qu'une ; l'écran périmé recharge | C3a | `test_budget_mise_en_place_http.py`, `test_budget_mise_en_place_charges.py` |
| 25 | « Payée deux fois ? » | C8 | `test_budget_avances.py`, `test_budget_avances_http.py` |
| 26 | débrancher le joint garde les opérations rangées et les totaux | K3 | `test_budget_banque_debranchement.py`, e2e |
| 27 | un perso suit le parcours du joint, Léa le lit en lecture seule ; sans perso tout marche | K4, C15a | `test_budget_perso.py`, `test_budget_operations_http.py`, e2e |
| 28 | Léa ne renouvelle ni ne débranche le perso de Sam ; débranché, ses opérations partent, ses avances restent | K3, K4c | `test_budget_banque_choix_http.py`, `test_budget_banque_debranchement.py`, e2e |
| 29 | le virement depuis le perso : « Annoncé, vu sur ton compte perso », « Reçu » ; la question si ce n'est pas sûr | C15c | `test_budget_rapprochement.py`, e2e |
| 30 | « C'était pour le foyer ? » : « Oui » ouvre une avance, « Non » range pour soi | C15b | `test_budget_suggestions.py`, `test_budget_operations_http.py` |
| 31 | un perso ne change ni un poste, ni « Pour finir », ni un virement | C5, C15a | `test_budget_perso.py`, e2e |
| 32 | le reste : la question aux deux, hors de « Pour finir », sans relance | C16a, C11 | `test_budget_reste.py`, `test_budget_notifications_accords_et_banque.py` |
| 33 | « Le déduire » : 39 et 21 € sur le prochain virement pas encore préparé | C16b | `test_budget_reste_decision.py`, e2e |
| 34 | « Toujours pareil » s'applique au point suivant ; la règle change par une proposition | C16c, C10 | `test_budget_reste_reprise.py`, `test_budget_reglages_http.py` |
| 35 | un an d'opérations, les totaux des mois restent | K8 | `test_budget_purge.py` |
| 36 | le 29 sans le reste ni les dépenses ; le reçu du 30 ne fait pas monter « Pour finir » | C4, C5 | `test_budget_mois.py`, `test_budget_calculs_mois.py` |
| 37 | une correction du perso ne vaut que pour ses comptes perso | C15a | `test_budget_perso.py` |
| 38 | « Je l'ajoute à tes charges ? » : rien sans « Valider » | C15b | `test_budget_suggestions.py` |
| 39 | « Mon compte » de Sam lu par Léa sans geste ; ses opérations à ranger ne comptent jamais le perso de Sam | C15a, C15b | `test_budget_mon_compte.py`, `test_budget_perso.py` |
| 40 | le rappel du soir par personne, rien pour Léa quand seul le perso de Sam attend | C11 | `test_budget_notifications_accords_et_banque.py` |

Reste ouvert : le classement par modèle du critère 15 (C6b) attend le quota de l'assistant (plan IA, I4) ; le
p95 de B1 et ce qui ne se prouve que sur l'essai sont dans la section suivante.

## L'état du Budget (B1) en 100 ms (Budget cœur C5, C14)

Ce qu'il faut prouver : sur l'essai, `public.budget_etat` (la lecture de `GET /api/v1/me/budget`) répond en
100 ms au plus au p95, côté base, pour un foyer de deux personnes qui a un an de budget avec la banque.

Volume de `ops/mesure_budget.py`, posé par les fonctions du Budget elles-mêmes (démarrage, partage selon les
revenus, validation, accord de Léa) :
- dix charges : les huit fixes de l'exemple de la spec (dont la copropriété trimestrielle) et deux postes,
  Courses et Sorties ;
- douze mois préparés et ouverts, les virements des mois passés reçus, les points des mois passés validés
  sauf celui du mois dernier (B1 le calcule : le pire cas) ;
- la banque jointe branchée, une lecture toutes les 12 heures depuis un an (694 lectures), un solde ;
- environ 900 opérations (prélèvements, virements, 55 dépenses par mois sur les postes et 10 à ne pas
  partager), dont les quatre dernières dépenses, à ranger ; puis la même chose avec cinq fois plus de dépenses
  (environ 3 800 opérations).

La mesure fait 300 appels par volume sous `authenticated`, à l'heure jouée de la mesure, chacun dans
`explain (analyze, buffers)`, dans une transaction annulée : rien ne reste sur la base.

- **Essai (15/12/2026)** : un an, p50 20,3 ms, p95 22,7 ms ; cinq fois plus de dépenses, p50 40,8 ms, p95
  44,7 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ». `MESURE_BUDGET_DSN=… uv run python ops/mesure_budget.py`. Sortie non nulle si un des
  deux p95 dépasse 100 ms.
- Base locale (13/12/2026, PostgreSQL 17.12, machine chargée) : un an, p50 14,1 ms, p95 20,5 ms, p99
  23,5 ms ; cinq fois plus de dépenses, p50 25,3 ms, p95 39,6 ms, p99 46,6 ms. L'appel le plus lent (48,2 ms)
  lit 2 331 pages, toutes dans le cache. `tests/integration/test_budget_etat_perf.py` rejoue les deux mesures
  à chaque CI et échoue au-delà de 100 ms.

La même limite que pour « Aujourd'hui » : le plan ne montre que l'appel.

La charge (50 personnes sur `GET /me/budget`) a son outil, décrit plus haut avec celle d'« Aujourd'hui ».
**Les neuf notifications reçues sur un téléphone** ont le leur, le faux déclencheur de l'essai (jamais en
prod) : `ops/demontre_les_pushs_budget.py` envoie chacune une fois, avec son vrai texte et son écran, aux
appareils abonnés du propriétaire (`docs/exploitation.md`, « Le faux déclencheur de l'essai ») ; le contenu sans
montant reste prouvé dans `push_outbox` (critère 16). `tests/integration/test_push_demonstration.py` déchiffre
les neuf charges en local. Regarder le téléphone est le geste du propriétaire.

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

- **Essai (15/12/2026)** : la liste p95 50,7 ms, le rangement p95 32,4 ms : tenu ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `PREUVE_COURSES_DSN=… uv run python ops/preuve_courses.py`. Sortie non nulle si l'un des deux p95 dépasse
  100 ms.
- Base locale (13/12/2026, PostgreSQL 17.6, machine chargée, charge moyenne 11 à 23) : liste p50 33 à 42 ms,
  p95 44 à 59 ms ; rangement p50 6 à 18 ms, p95 15 à 25 ms. `tests/integration/test_courses_perf.py`
  (marqueurs `integration` et `perf`) rejoue cette mesure à chaque CI et échoue au-delà de 100 ms.
- Charge k6 sur l'essai (`ops/preuve_courses_sous_charge.py`, 15/12/2026) : « Pris » tient ; la lecture (p95
  3 090 ms, #1241) et « Tout ranger » (11 `503` sur 25, #1229) non.

À surveiller :
- La liste passe environ 14 ms dans `private.cuisiner_repartit` (le partage du menu et du placard). Les noms
  de qui a coché et de qui a ajouté passent par une jointure sur `user_profile` entière ; la restreindre au
  foyer gagne environ 5 ms en local (31 000 profils de test). Pas fait : sous la borne.
- JIT : indisponible en local, et désactivé sur l'essai (`show jit` : `off`, 15/12/2026). Le coût estimé du
  plan de la liste (environ 284 000) dépasse `jit_above_cost` (100 000) : si le JIT revient, chaque appel peut
  payer sa compilation ; le remède serait `set jit = off` sur la fonction.

## La liste des recettes et la fiche en 100 ms (Cuisiner, voie recettes, R3 et R12)

Ce qu'il faut prouver : sur l'essai, la liste des recettes (`public.cuisiner_recettes`, la lecture de
`GET /api/v1/recipes`) et la fiche (les trois lectures de `GET /api/v1/recipes/{id}`) répondent chacune en
100 ms au plus au p95, côté base, sur 1 426 recettes (la taille du catalogue de la prod).

Volume de `ops/mesure_recettes.py` :
- un foyer de deux personnes : 100 recettes à lui, de 8 étapes et 10 lignes reconnues ;
- 1 326 recettes du catalogue de 10 lignes, sans état ni étape, comme en prod ;
- 30 recettes aimées, 20 « Plus jamais », 40 déjà cuisinées ; 40 aliments sur 60 au frigo, en grammes.

Quatre lectures : la première page ; « Avec mon frigo » (chaque ligne de chaque recette contre le stock) ; une
recherche qu'aucun titre ne contient (chaque ligne de chaque recette est lue) ; la fiche, la durée d'un appel
étant la somme de ses trois lectures. 200 appels de chacune sous `authenticated`, dans
`explain (analyze, buffers)`, dans une transaction annulée : rien ne reste sur la base.

- **Essai (15/12/2026)** : première page p95 43,2 ms et fiche p95 6,4 ms, tenu ; « Avec mon frigo » p95
  181,8 ms et la recherche p95 120,4 ms, **dépassé** (#1240) ; voir « Les relevés sur l'essai du 15/12/2026 ».
  `MESURE_RECETTES_DSN=… uv run python ops/mesure_recettes.py`. Sortie non nulle si un p95 dépasse 100 ms.
- Base locale (14/12/2026, PostgreSQL 17.12, machine chargée, charge moyenne 4 à 7), avant 0503 : la
  recherche p95 159 ms, « Avec mon frigo » p95 98 ms. Après 0503 :

  | Lecture | p50 | p95 | p99 |
  |---|---|---|---|
  | Première page | 13,5 ms | 19,9 ms | 24,7 ms |
  | Avec mon frigo | 51,7 ms | 72,0 ms | 85,1 ms |
  | Recherche | 30,1 ms | 44,1 ms | 59,3 ms |
  | Fiche | 2,6 ms | 5,0 ms | 6,5 ms |

  `tests/integration/test_recettes_perf.py` (marqueurs `integration` et `perf`) rejoue cette mesure à chaque CI
  et échoue au-delà de 100 ms.
- Charge k6 sur l'essai (`ops/preuve_recettes.py`, 15/12/2026) : 25 utilisateurs sur `GET /recipes`, p95
  972 ms, aucun refus (#1241).

À surveiller :
- « Avec mon frigo » est la lecture la plus lourde : elle compte les lignes de toutes les recettes lisibles, y
  compris celles qu'un autre filtre écarte ensuite (avec `quick`, environ 40 ms au lieu de 16 avant 0503).
- La liste garde un plan générique (`plan_cache_mode` sur la fonction) : un plan neuf à chaque appel coûtait
  environ 20 ms et ne faisait pas mieux. Un filtre ajouté à la fonction se mesure avec ce plan.
- JIT : désactivé sur l'essai, comme pour la liste de courses.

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
- **Essai (15/12/2026)**, voir « Les relevés sur l'essai du 15/12/2026 » : les 26 cuisines lancées, les 12 « Fait » exacts et les 10 plus grands
  plans sans ralentir `/api/healthz` tiennent ; la lecture de la cuisine non (p95 773 ms, #1241). Le plus grand
  plan accepté, seul, se calcule en 10,5 à 14,9 s sur le conteneur, par les routes ; la recherche exacte en
  38,7 s, d'où `UNITS` à 150 000 (`docs/plan-de-cuisine.md`, « Le pire cas »).
- **Le push du minuteur sur l'essai** (`ops/preuve_push_minuteurs.py`) : 20 minuteurs, chacun sur un vrai
  abonnement de test, 20 pushs reçus, p95 46,0 s de `ends_at` à la réception, sous les 70 s attendues
  (`pg_cron` chaque minute, puis l'envoi). Le dernier repos d'une session ne sonne pas (#1249). `tests/db` ne
  tourne pas sur l'essai : son équivalent est le job `vitest` de la CI (« Les relevés sur l'essai »).
- **La preuve k6** : `ops/preuve_cuisine.py`, sur le cadre de `ops/_charge.py` (section « La Semaine, le Frigo, la
  liste… sous charge »). Une seule adresse tient 600 lectures et 120 écritures par minute : l'ordre des
  étapes les sépare.
  - 26 sessions prêtes demandent leur plan, le suivent jusqu'au bout et lancent la cuisine
    (`ops/charge/plans.js`) : 25 foyers de deux cuisiniers, un de quatre. Le menu : quatre recettes de trois
    gestes des mains de 5 minutes, sans appareil.
  - 50 cuisiniers lisent chacun sa cuisine, en renvoyant l'`ETag` : p95 sous 300 ms, `304` en majorité.
  - 25 téléphones sur les quatre cuisiniers d'une même cuisine appuient sur « Fait » sur leur carte tant
    qu'ils en ont une (`ops/charge/faits.js`). Le plan le plus court donne trois étapes à chacun : sinon la
    preuve s'arrête, car le débit d'une personne ne tiendrait plus. Attendu : 12 « Fait » acceptés, les
    autres `409 plan_perime` (la carte est passée) ou `409 session_etat_incompatible` (tout est cuit). La
    base doit garder 12 étapes faites, 12 gestes et la session à ranger.
  - 10 sessions au plus grand menu que le plan accepte (celui de `ops/measure_plan.py` : 128 étapes de
    recette, quatre cuisiniers, trois appareils) demandent leur plan ensemble ; deux lecteurs relisent
    `/api/healthz` toutes les 0,5 s pendant 2 minutes. Attendu : les dix plans calculés, et un p95 sous
    300 ms pour `/api/healthz`.
  - Les tests : `tests/e2e_api/test_charge_contre_l_api.py` lance une cuisine par les routes et le vrai
    travailleur. Puis 25 « Fait » ensemble, comme `faits.js` : 12 acceptés, rien d'inattendu. Le plus grand
    menu accepté se calcule, et une étape de plus rend `422 plan_trop_gros`. Les entrées de k6 et le
    verdict sont dans `tests/unit/test_preuves_de_charge.py`.

## « Foyer et réglages » : les critères qui passent par l'assistant (G24)

Les critères de la spec Foyer (v2) que l'API porte et qui demandent l'assistant, et le test qui prouve
chacun ; modèles simulés, aucun appel payant.

| Critère | Preuve |
|---|---|
| 1 : la carte « Popote et moi » dit son état | `test_etat_des_reglages.py` (§ « Popote et moi », 0543), `test_reglages_http.py` |
| 14 : les restes du foyer, sans plafond chiffré, les mêmes pour Léa | `ia/test_popote_usage.py`, `ia/test_limite.py` |
| 15 : régler en parlant, rien avant « Valider » au toucher | `ia/test_regler_en_parlant.py` (G22) ; « supprime mon compte » : `unit/ia/test_naviguer.py` |
| 29 : le fil et les faits de Léa hors de l'export de Sam | `ia/test_export.py` ; ses habitudes, avec leur table (plan IA) |
| 35 : la limite du jour coupe les réponses et les réglages à la voix | `ia/test_sse_base.py` (limite en route), `ia/test_regler_en_parlant.py` (au repos) |
| 40 : « Ce que je sais », une seule source avec le pare-feu | `ia/test_popote_connait.py`, `unit/ia/test_charge.py`, `ia/test_repondre_base.py` (nom du foyer) |
| 47 : « Ce que j'ai retenu » montre ses faits et ses habitudes | `authz/test_ia_faits.py` (G9b, avec les faits du plan IA) |

Critère 40 : le prénom et l'adresse, le pare-feu les cherche dans chaque appel et refuse l'appel ; le nom du
foyer, aucune projection ne le porte (prouvé sur le graphe `repondre`, qui lit tout ce qu'il peut) ; le poids, le
serveur n'en tient aucun. Ce n'est pas le pare-feu qui retient ces deux-là, mais la liste blanche des
projections : un nom de foyer écrit par la personne elle-même part comme une phrase. Les objectifs, les jauges et
les repas de l'autre membre partent depuis la décision n° 22 (`origine="autre"`) : la page les dit parmi ce qui
part (`other_member_day`), contre la spec § 9.3 qui les disait jamais envoyés.

**Revue adverse (G24, 15/12/2026)**. Relus en attaquant : la matrice des droits (`authz/test_matrice.py`, chaque
route du contrat), les interblocages du foyer (`test_interblocages_foyer.py`), les sorties préfixées
(`tests/db/sorties-prefixees.test.ts`), le contrat sans poids, aucune route réservée au propriétaire, l'image
animée refusée. Aucun défaut bloquant. Un trou comblé : E-A6 veut que l'effacement emporte les faits de la
personne (`ia_fait`, portée « moi ») et ses habitudes. Ils ne sont pas dans `private.efface_registre` : ils
partent en cascade avec `user_profile`, que `efface_mes_donnees_avec_bilan` supprime avant d'appeler Auth.
`test_effacement_foyer.py` le prouve à présent, Auth en panne comprise : ceux de Sam partent, ceux de Léa et les
faits du foyer restent. Le p95 de `etat_des_reglages` sur l'essai est dans les relevés (19,7 ms).

## La voie recettes de bout en bout (Recettes R12)

Ce qu'il faut prouver : la voie, du texte collé, du lien ou de l'envie à la recette gardée puis cuisinée, par
HTTP, avec les vrais graphes derrière le vrai routeur ; puis, sur l'essai, ce qui ne se mesure pas sur un banc.

- **Banc (à chaque CI)** : `tests/e2e_api/test_recettes_cuisiner.py`, 18 cas contre la pile locale. Seul le
  fournisseur est simulé (`SimulatedModel`) ; les pages viennent d'un vrai serveur TLS local, lues par le vrai
  lecteur de liens.
  - Un texte collé sans nombre de parts : les questions dans l'ordre, la garde, la fiche cuisinée pour 6
    (critères 4 et 5) ; le prénom du texte part masqué.
  - La liste par dix pendant que deux téléphones gardent le même brouillon : une seule recette, rien ne saute
    ni ne revient.
  - Une consigne glissée dans le texte, avec une balise fermante : elle reste une donnée, et rien de ce que le
    modèle ajoute (une ligne, une étape, des parts) n'est gardé (critères 6 et 34).
  - Sept liens refusés sans rien coûter : nom privé, redirection locale, IPv6 enveloppée, IP décimale, CGNAT,
    bombe de décompression, `robots.txt` (critères 34 et 51) ; une page qui publie sa recette, lue sans modèle.
  - Inventer avec le frigo : l'aliment qui manque, sans prendre d'usage ; une volaille cuite 2 minutes « à
    vérifier » (critères 7 et 35). Une allergie : l'invention reprise, sans que l'allergie parte (critère 50).
  - 50 lectures à la fois pour un quota de 40 : 40 servies, 10 refusées, aucun usage de trop ; une panne du
    fournisseur rend l'usage.
  - Une recette du catalogue corrigée : la copie remplace l'autre pour le foyer seul, le catalogue intact.
  - Trois photos lues en un usage, une quatrième refusée avant le modèle et sans usage ; aucune photo écrite au
    stockage (critère 47).
  - Dire ce qui ne va pas : la remarque, même déguisée en consigne, reste une donnée ; ce qu'elle ne touche pas
    est gardé tel quel, et la réponse dit ce qui a changé.
- **Essai (15/12/2026)**, voir « Les relevés sur l'essai du 15/12/2026 » :
  - le p95 de la liste et de la fiche (`ops/mesure_recettes.py`) : la première page et la fiche tiennent,
    « Avec mon frigo » et la recherche non (#1240) ;
  - k6 : 25 utilisateurs sur `GET /recipes`, p95 972 ms, aucun refus (#1241), `ops/preuve_recettes.py`. Les lectures
    simultanées avec le modèle simulé, sans fuite de connexion du pool, se prouvent sur le banc (50 à la fois,
    `test_fifty_readings_at_once_spend_forty_and_refuse_ten`) : sur l'essai, elles appelleraient le modèle.
- **Revue adverse (15/12/2026)**, sans défaut bloquant :
  - les photos : pixels et nombre de passes JPEG bornés avant de décoder, réencodées sans métadonnées,
    parties bornées à la lecture (3 photos de 4 Mio), deux décodages à la fois au plus ;
  - le quota : un usage se prend en une écriture (`used < limit`), se rend sur toute exception, à l'abri de
    l'annulation ; chaque route qui dépense est sans transaction, donc sans pool imbriqué comme #1229 ;
  - les brouillons : la RLS les borne à la personne et au foyer, `authenticated` n'a que la lecture, et
    « Garder » recalcule le verdict depuis le contenu. PostgREST les lit encore jusqu'à J+2 (déjà admis) ;
  - l'injection : `delimit` entoure chaque texte de l'utilisateur dans la lecture, l'invention et la
    correction.
