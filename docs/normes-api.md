# Normes d'API

Les règles que suivent toutes les routes de `popote-api`, de l'étape 0.3 aux parcours suivants. Elles sont
extraites du § 3 de la [spec du socle](https://github.com/kamil-bentounes/popote-web/blob/main/docs/superpowers/specs/2026-11-12-socle-design.md), dont ce document garde la numérotation : un renvoi « § »
désigne la spec. La spec reste la référence en cas d'écart.

| Pour savoir | Aller à |
|---|---|
| Comment nommer une route, un champ | 3.1 |
| Quel code HTTP rendre | 3.2 |
| Comment rendre une erreur | 3.3 |
| Paginer, filtrer | 3.4 |
| Rendre une écriture sûre (idempotence, `ETag`) | 3.5 |
| Limites de débit, de taille, quotas | 3.6 |
| Opérations longues, temps réel | 3.7 |
| Dates, argent | 3.8 |
| Cache, versions, contrat OpenAPI | 3.9 |
| Ce qui est fermé par défaut | 3.10 |
| Journaux, traces, sondes | 3.11 |

Sécurité des sessions, des rôles et des données : [`securite.md`](securite.md). Exploitation : [`exploitation.md`](exploitation.md).
L'inventaire des appels actuels du front, qui donne la liste des routes de l'étape 0.5 : [`inventaire-surface.md`](inventaire-surface.md).

## 3.1 Ressources et adresses

- Toutes les routes sous `/api/v1`. Des noms au pluriel, en anglais, en minuscules avec tirets :
  `/api/v1/households/{household_id}/members`, `/api/v1/recipes`, `/api/v1/cycles/{cycle_id}`.
- Deux niveaux d'imbrication au plus. Au-delà, une ressource de premier niveau avec un filtre.
- Une action qui n'est pas un CRUD est une sous-ressource créée par `POST` :
  `POST /api/v1/cycles/{id}/transitions` avec `{"to": "courses"}`, `POST /api/v1/meals/{id}/eaten`.
- Identifiants : UUID, jamais d'entier séquentiel exposé.
- Champs JSON en `snake_case`, en anglais. Les textes destinés à l'écran (`title`, `detail` d'une erreur)
  sont en français.
- L'inventaire de la surface actuelle (173 appels `.from()`, 37 RPC, 8 fonctions, le temps réel, le stockage),
  table par table et écran par écran, est un livrable de l'étape 0.2 : il donne la liste des routes de 0.5.

## 3.2 Méthodes et codes (RFC 9110)

- `GET` sûr, `PUT` et `DELETE` idempotents, `POST` pour créer (`201` + `Location`) ou déclencher une action
  (`200`, ou `202` + `Location` si le travail continue), `PATCH` en JSON Merge Patch (RFC 7396).
- Codes : `200`, `201`, `202`, `204`, `304` ; `400` requête mal formée ; `401` pas de session ; `403` session
  valide mais geste interdit ; `404` absent **ou appartenant à un autre foyer** (on ne révèle pas qu'il existe) ;
  `409` conflit d'état (transition de cycle refusée, mois déjà clos) ; `412` version périmée (`If-Match`) ;
  `413` corps trop gros ; `415` type de contenu refusé ; `422` données invalides ; `428` `If-Match` manquant ;
  `429` trop de requêtes ; `500` erreur interne ; `502`, `503`, `504` pour un fournisseur en panne ou trop lent.
- **`HEAD` n'est pas servi.** Il est classé « sûr » (garde d'origine, limite de lecture), mais aucune route ne le
  déclare : le front relit avec `GET` et `If-None-Match`, et une opération `HEAD` par lecture doublerait le
  contrat (un `operationId` de plus par route) sans servir personne. Sous `/api/v1`, `HEAD` rend donc `401`
  comme toute méthode non servie (§ 3.10) ; ailleurs `405` avec `Allow`. Une route qui le servirait un jour
  l'écrit à part et rend le même `ETag` et le même `304` que son `GET`.

## 3.3 Erreurs (RFC 9457)

- Toute erreur répond en `application/problem+json` : `type` (URI stable,
  `https://notre-popote.fr/problemes/<code>`), `title` (court, français), `status`, `detail` (phrase lisible
  par la personne, sans détail technique), `instance` (identifiant de la requête), plus deux extensions : `code`
  (code machine stable, ex. `cycle_transition_refusee`) et `errors` (pour `422` : liste de `{pointer,
  message}` pour le corps, où `pointer` est un JSON Pointer RFC 6901, ou de `{parameter: {name, in}, message}`
  pour un paramètre).
- Jamais de trace, de requête SQL, de message de fournisseur ni de texte en anglais dans une réponse. L'erreur
  d'origine va au journal, reliée par `instance`.
- **Erreurs de la base** (`erreurs_base.py`, traduites une fois, à la frontière) : `23505` → `409 conflit` ;
  `23503`, `23514`, `22P02` → `422 donnees_invalides` sans pointeur ; `40001`, `40P01`, `55P03`, `25P03` → `503 reessayer`
  avec `Retry-After: 1` ; `57014` (`statement_timeout`, requête annulée) → `503 delai_depasse` ; pool épuisé,
  connexion coupée ou refusée → `503 base_indisponible` ; pas de pool `popote_internal` → `503
  service_indisponible`. `42501` (droit refusé) vaut `404 introuvable` seulement dans `refus_vaut_introuvable()`,
  autour d'une lecture ou d'une écriture ciblée d'un élément ; ailleurs c'est un droit manquant, donc
  `500 erreur_interne`. Dans tous les cas il est journalisé en avertissement avec l'objet (table ou fonction).
  Le journal reçoit `sqlstate`, contrainte et table, jamais le message de la base (son `DETAIL` recopie des
  valeurs). Les codes métier propres à une fonction SQL arrivent avec leur domaine (0.5).

## 3.4 Listes

- Pagination par curseur : `?limit=` (20 par défaut, 100 au plus) et `?cursor=` ; réponse
  `{"items": [...], "next_cursor": "…" | null}`. Jamais de troncature silencieuse.
- Filtres et tris explicites, sur des champs nommés dans le contrat.
- **Outillage** : `popote_api/pagination.py`. `parametres_de_page` (dépendance FastAPI) : `limit` de 1 à 100,
  20 par défaut ; au-delà ou en deçà, `422` (jamais de troncature silencieuse). `Page[T]` est le modèle de
  réponse, `{"items": [...], "next_cursor": str | null}` (les deux champs sont toujours présents). La route
  demande `limit + 1` lignes : la ligne en trop dit qu'il y a une suite (`construit_page`), sans `count`.
- **Pagination par clé, jamais par `offset`** : `clause_apres` écrit `(cle, id) > (%s, %s)` (`<` en ordre
  descendant) et `ordre` le `ORDER BY cle, id` ; l'identifiant départage les égalités, donc aucune ligne n'est
  sautée ni répétée quand la liste change entre deux pages. Un index `(cle, id)` sert la requête. La clé de tri
  et l'identifiant sont `not null` ; leurs noms sont écrits dans le code (`Tri`), jamais pris à la requête.
- **Le curseur est validé, pas signé.** Choix et raison : le périmètre d'une liste (foyer, personne) vient du
  `WHERE` de la route, pas du curseur, qui n'est qu'une position dans un ordre. Un curseur forgé ne peut donc
  que changer de page parmi des lignes que la personne lit déjà ; un test le montre sur Postgres (curseur
  pointant sur une ligne d'un autre foyer). Un HMAC n'ajouterait que l'intégrité de cette position, au prix
  d'un secret de plus à poser et à tourner dans chaque environnement (sans lui le conteneur ne démarre pas).
  Le décodage est complet : alphabet et taille bornés ; JSON d'un objet aux seules clés `v`, `t` (nom du tri),
  `k` (clé), `i` (UUID) ; version, nom du tri et type de la clé vérifiés (un curseur d'une autre liste est
  refusé) ; clé acceptée par Postgres (entier `bigint`, texte de 200 caractères au plus sans NUL, instant avec
  décalage, jour `YYYY-MM-DD`) ; enfin le curseur doit se ré-encoder **à l'identique**, ce qui écarte toute forme que nous
  n'aurions pas écrite. Tout échec rend `400 curseur_invalide`. Conséquence : le curseur est lisible par le
  client (base64url d'un JSON) ; n'y mettre que la clé de tri d'une ligne qu'il a déjà reçue, et borner à 200
  caractères (`max_length`) tout texte qui sert de clé de tri.

## 3.5 Écritures sûres

- **Idempotence** (brouillon IETF `draft-ietf-httpapi-idempotency-key-header-08`, vérifié le 12/11/2026) :
  en-tête obligatoire sur tout `POST` d'une personne connectée qui crée ou déclenche un effet (dépense, repas
  mangé, appel au modèle). Un second envoi de la même clé rend la même réponse sans refaire l'effet ; la même
  clé avec un autre contenu rend `422 cle_idempotence_reutilisee` ; un second envoi pendant que le premier tourne
  rend `409 requete_en_cours` ; l'en-tête manquant rend `400 cle_idempotence_manquante`, mal formé
  `400 cle_idempotence_invalide`.
  - **Forme de l'en-tête** : une chaîne de champ structuré (RFC 9651), donc entre guillemets :
    `Idempotency-Key: "depense-2026-11-12-0001"`. Contenu ASCII imprimable de 1 à 255 caractères,
    `"` et `\` échappés par `\`. Ni paramètre (`;a=1`), ni liste, ni deuxième ligne d'en-tête : `400`.
  - **Même envoi** = même méthode, même chemin, même chaîne de requête, même corps (SHA-256, `empreinte_de_la_requete`).
  - **Garde** : `idempotency_key` (migration 0135), clé primaire (personne, clé), RLS sur `auth.uid()` : la même
    clé chez l'autre personne est indépendante. La réponse (statut 2xx, en-têtes `Content-Type`, `Location` et
    `ETag` seulement, corps de 64 Kio au plus) est écrite **dans la transaction de l'effet**, celle de
    `Base.session` : une exception annule les deux, rien n'est gardé, un nouvel envoi refait l'effet. Une route
    idempotente échoue en levant `Probleme`, jamais en rendant une réponse d'erreur (sinon l'effet est annulé et
    la route rend `500` : faute de programmation).
  - **Un envoi à la fois par clé** : `pg_try_advisory_xact_lock(hashtext('idempotence'), hashtext(<personne>||<clé>))`,
    sans attente, tenu jusqu'à la validation de la transaction. Deux clés au même hachage de 32 bits se refusent
    l'une l'autre un instant (un `409` qu'on retente), sans jamais rendre la mauvaise réponse.
  - **24 heures** : une ligne échue ne compte plus (la requête suivante la remplace) ; `idempotence_purge()` les
    efface par lots chaque nuit à 03 h 17 UTC, par une tâche `pg_cron` (planifiée dans la migration si
    l'extension est là, sinon un avertissement le dit). `pg_cron` plutôt qu'une route interne : aucun secret, rien
    qui dépende de l'API. Le corps gardé est un contenu de la personne : 24 h, lisible d'elle seule, effacé avec son
    compte.
  - **Une route** : un routeur `APIRouter(route_class=RouteIdempotente)` (`security/idempotence.py`) ; ses `POST` et
    `PATCH` exigent la clé, déclarent l'en-tête et les `400`, `409`, `422` au contrat ; ses autres routes (`GET`…) ne
    changent pas, et une même route ne mêle pas une méthode sûre et un `POST` (`ValueError` à la construction). `tests/unit/test_posts_idempotents.py` garde que tout `POST` ou `PATCH` de `/api/v1` en vient, sauf
    ceux de sa liste blanche écrite.
  - **Un secret rendu une fois (`champs_secrets`, 0.4 T12a)** : `route_class=RouteIdempotente.avec(champs_secrets=("token",))`. Les champs nommés sont remis à `null` dans le corps AVANT l'écriture dans `idempotency_key` ; le client les reçoit à la première réponse, un rejeu rend le même statut et le même corps avec `null`. Une réponse qui n'est pas un objet JSON portant ces champs est une faute de programmation (`500`, effet annulé).
  - **Hors champ** : les `POST` sans session (connexion, acceptation d'invitation) n'ont pas de personne à qui
    rattacher une clé ; leur jeton à usage unique les protège du double envoi. Les effets longs (appel au modèle)
    sont des travaux asynchrones (§ 3.7) dont le `POST` de création est court, donc idempotent comme ci-dessus.
- **Concurrence** (RFC 9110, requêtes conditionnelles) : `ETag` tiré d'une colonne `version` (entier,
  incrémenté par déclencheur) sur chaque table que deux personnes peuvent éditer (charges, lignes du mois,
  recettes du foyer, réglages) ; `If-Match` obligatoire sur `PUT`, `PATCH` et `DELETE` de ces ressources :
  `412` si la version a changé, `428` s'il manque. Les colonnes `version` arrivent par les migrations de 0.5.
- **Outillage** : `popote_api/conditionnel.py`. `etag_de_version(n)` rend `"v<n>"` ; `etag_de_contenu(octets)`
  un SHA-256 tronqué à 128 bits en base64url ; tous deux sont **forts**. `exige_if_match(request, etag_actuel)`
  garde l'écriture et `repond_ou_304(request, etag, corps)` la lecture, à appeler une fois la ressource trouvée
  et la personne autorisée (un `404` passe avant toute précondition). La RFC 9110 s'applique ainsi :
  - `If-Match` : comparaison **forte** (§ 8.8.3.2), donc un `W/"…"` ne correspond jamais ; `*` correspond à toute
    ressource existante ; une liste correspond si un membre correspond. Absent : `428
    precondition_requise`. Sans correspondance : `412 precondition_echouee`, avec l'`ETag` **actuel** en
    en-tête, pour que le client relise sans second aller-retour. Jamais le « succès » facultatif d'une écriture
    déjà appliquée (§ 13.1.1) : deux personnes du foyer qui éditent ensemble doivent voir le conflit.
  - `If-None-Match` : comparaison **faible** ; `*` correspond à toute ressource existante. Si la condition est
    fausse, `304` pour `GET` et `HEAD`, `412` pour les autres méthodes (§ 13.1.2). Nos routes ne servent que `GET`
    (voir « `HEAD` » plus bas) : la règle de `repond_ou_304` pour `HEAD` n'a pas de route qui l'atteigne. Le `304` n'a pas de corps et
    reprend `ETag` et `Cache-Control` du `200` (§ 15.4.5), plus `Vary`, `Content-Location` et `Expires` si la route
    les pose. `Date` vient du serveur.
  - Ordre (§ 13.2.2) : `If-Match`, puis `If-None-Match`. Un `If-Match` faux l'emporte sur un `304`.
  - Listes : plusieurs lignes d'un même en-tête valent une liste ; les éléments vides sont ignorés ; une virgule
    peut se trouver dans une étiquette (`"a,b"`), on lit donc étiquette par étiquette. Une valeur vide est une
    liste vide : aucune correspondance.
  - Un en-tête conditionnel **mal formé** (guillemets manquants, `w/` minuscule, `*` mêlé à une étiquette,
    deux étiquettes sans virgule) rend `400 requete_mal_formee`, jamais ignoré : ignorer un `If-Match` ouvrirait
    la mise à jour perdue.
  - `If-Modified-Since`, `If-Unmodified-Since`, `Range`, `If-Range` sont ignorés : pas de date de modification.
    `If-Unmodified-Since` ne remplace pas `If-Match` (`428`).
  - Le client fait ses lectures conditionnelles lui-même (l'`ETag` gardé en mémoire et renvoyé dans
    `If-None-Match`) : `Cache-Control: no-store` et `304` ne se contredisent pas.

## 3.6 Limites

- **Débit** (`security/debit.py` ; `429` : RFC 6585 § 4), en mémoire par instance (approximatif, suffisant
  pour un foyer). Fenêtre fixe de 60 s, ouverte à la première requête de la clé : une rafale à cheval sur
  deux fenêtres peut doubler le plafond un instant. Écriture : toute méthode qui n'est pas `GET`, `HEAD` ou
  `OPTIONS`.
  - **Par adresse : 600 lectures et 120 écritures par minute**, par un **middleware ASGI pur** placé après la
    garde du relais et avant la lecture du corps. C'est l'exception assumée à la règle « le débit est une
    dépendance » : un refus doit coûter le moins possible (une `429` ne lit ni ne décode un corps de 1 Mio), et
    la limite doit compter aussi ce qu'une dépendance ne voit pas : routes inconnues (`404`), méthodes
    refusées (`405`), JSON invalides (`422`). Il rend `reponse(...)` et ne lève jamais. L'adresse est celle que
    le relais a vue (`ip_de`), regroupée : une adresse IPv6 par préfixe /64 (une seule personne en possède des
    milliards), une adresse IPv4 telle quelle. Sans adresse valable, la clé est commune (`sans-ip`). Aucun
    cookie n'est lu à ce niveau : un cookie inventé n'ouvre jamais un compteur neuf. Le plafond est plus large
    que celui de la personne : deux téléphones d'un foyer partagent une adresse et relisent la session toutes
    les 3 s. Les websockets ne sont pas comptés.
  - **Par personne : 120 lectures et 30 écritures par minute**, une dépendance FastAPI appelée par la
    dépendance de session avec l'identifiant de la personne validé en base (`person_id`, pas l'empreinte de
    la session : toutes les sessions d'une personne partagent un compteur) : `limite_par_personne(request,
    personne)`. L'état est distinct de celui de l'adresse. Le verdict est posé dans l'état de la requête et
    `LimiteParAdresse` écrit ses en-têtes `RateLimit*` au départ de toute réponse, y compris un `Response`
    rendu tel quel par la route (`200`/`304` conditionnels) ; ils priment sur ceux de l'adresse.
  - **Mémoire bornée** (10 000 clés par limiteur) sans jamais oublier un compteur actif : on retire d'abord
    les fenêtres expirées ; s'il n'y en a pas, la requête d'une clé *nouvelle* est refusée (`503
    limiteur_sature` + `Retry-After`) et l'événement est journalisé (au plus une fois par minute, sans adresse).
  - **Non limités** : `/api/healthz` et `/api/readyz`, quelle que soit la méthode, et `/internal/*` : ces
    routes n'ont ni relais ni adresse, leurs appelants partageraient la clé `sans-ip` avec un inconnu qui tape
    l'URL du conteneur ; la signature les garde.
  - **En-têtes** (brouillon IETF `draft-ietf-httpapi-ratelimit-headers`, **version -11 du 23/05/2026**, toujours
    un brouillon : un client ne doit pas en dépendre) : champs structurés (RFC 9651), listes d'éléments dont la
    valeur est une chaîne. `RateLimit-Policy: "read";q=600;w=60` (`q` quota, `w` fenêtre en secondes) ;
    `RateLimit: "read";r=57;t=30` (`r` restant, `t` secondes avant le renouvellement). Le nom du quota est
    `read` ou `write`. Posés sur chaque réponse limitée (`404`, `405` et `422` compris), `429` comprise. Sur la `429`, `Retry-After` est un
    nombre entier de secondes (RFC 9110, `delay-seconds`) égal à `t` : le brouillon demande qu'il ne soit
    pas antérieur à la fin de la fenêtre.
  Les limites qui protègent un compte sont comptées en base, donc justes quelle que soit l'instance :
  connexion 5 essais par couple (compte, IP) et 20 par IP en 15 min avec attente croissante, 20 refus par
  compte en 24 h pour 60 min, réinitialisation 3 par heure et par compte, invitations 10 par jour.
- **Modèles** : quotas par foyer et par usage, décomptés de façon atomique en base
  (`update … where appels < quota returning …`) AVANT l'appel ; plafond en euros appliqué.
- **Tailles, types et délais** (`src/popote_api/limites.py`, middlewares ASGI qui rendent leur réponse sans
  jamais lever) : corps 1 Mio au plus (`413 corps_trop_gros`), que `Content-Length` l'annonce ou non, les octets
  reçus en flux étant comptés ; une écriture (`POST`, `PUT`, `PATCH`) qui porte un corps est en
  `application/json` (`charset=utf-8` toléré ; `application/merge-patch+json` aussi, pour `PATCH`), sinon
  `415 type_non_supporte` ; photos à part (§ 6.1) ; délai serveur 25 s (le relais coupe à 30 s : l'API répond avant lui), au-delà `503 delai_depasse` avec
  `Retry-After: 10` (une requête qui a déjà commencé sa réponse ne peut plus changer de statut : sa
  connexion est coupée et l'événement journalisé), sauf les appels au modèle traités en travail asynchrone
  (§ 3.7). Un client qui retente un `POST` après un `503` le fait avec son `Idempotency-Key` (§ 3.5).
  Le refus de la garde du relais passe avant : sans le secret du relais, le corps n'est pas lu.
  **Règle des routes qui écrivent** : elles sont `async def`, jamais `def`. Une route `def` tourne dans un fil
  que le délai ne peut pas annuler : le client reçoit la `503` pendant que l'écriture se termine. Le travail
  bloquant d'une route (appel à une bibliothèque synchrone, base) s'exécute sous un délai interne plus court
  que 25 s (par exemple `statement_timeout` côté base : 8 s pour une personne, 20 s pour le contexte
  `service()`), pour qu'il échoue avant la `503`, jamais après.
  **Aucune attente hors SQL pendant une transaction de route** (appel réseau, `asyncio.sleep`, travail
  long) : la transaction resterait ouverte sans requête, et la base la coupe à 15 s d'inactivité
  (`idle_in_transaction_session_timeout`, SQLSTATE `25P03`, rendu `503 reessayer`). On fait l'attente
  avant d'ouvrir le contexte, ou après l'avoir fermé.
- La « dernière activité » d'une session et les compteurs ne s'écrivent pas plus d'une fois toutes les
  5 minutes par session : une lecture ne devient pas une écriture.

## 3.7 Opérations longues et temps réel

- Un appel au modèle de plus de quelques secondes devient une ressource de travail : `POST` → `202` +
  `Location: /api/v1/jobs/{id}`, puis lecture de l'état.
- Les graphes de l'IA (étapes 1 à 13) exposeront des fils : `POST /api/v1/threads/{id}/messages` reprend un
  graphe arrêté sur une question. Hors étape 0.
- **Temps réel de la session de cuisine** : aujourd'hui Supabase Realtime depuis le navigateur. À l'étape 0,
  les téléphones relisent l'état de la session toutes les 3 secondes pendant qu'elle est ouverte, avec un `ETag`
  calculé sur tout l'état de la session (tâches et convives, pas une seule ligne) et `304` quand rien n'a
  changé. C'est sans état, compatible avec plusieurs instances et avec le pooler. Un flux poussé (SSE) ne sera
  envisagé qu'au parcours « La session du dimanche », s'il apporte quelque chose.

## 3.8 Formats

- Instants en RFC 3339 avec décalage ; jours du calendrier en `YYYY-MM-DD`, toujours au sens de
  `Europe/Paris` ; argent en centimes entiers avec `currency: "EUR"` ; quantités avec leur unité.
- **Types à réutiliser** (`popote_api/formats.py`), dans tout modèle d'entrée ou de sortie :
  - `Instant` : texte RFC 3339 **avec** décalage (`Z` ou `+01:00`). Un instant sans décalage, un horodatage
    Unix, un espace à la place du `T`, un décalage sans deux-points, une seconde `60` sont refusés (`422`).
    En sortie, toujours en UTC avec le décalage écrit (`2026-11-12T09:00:00+00:00`) : l'écran convertit.
  - `Jour` : `YYYY-MM-DD` seul (un instant ou un `datetime` est refusé), au sens de `Europe/Paris`.
    `jour_a_paris(instant)` donne le jour de Paris d'un instant (heure d'été comprise : des journées de 23,
    24 ou 25 h) ; `aujourdhui_a_paris()` prend une horloge en paramètre pour les tests. Jamais `date.today()`,
    qui suit le fuseau du serveur.
  - `Montant` : `{"amount_cents": int, "currency": "EUR"}`. Entier strict (ni `12.5`, ni `12.0`, ni `"1250"`),
    de ±(2^53 − 1) (au-delà, un nombre JSON n'est plus exact dans le navigateur), négatif pour un avoir ;
    `currency` obligatoire et seulement `"EUR"` (casse comprise) ; champ inconnu refusé.

## 3.9 Cache, versions, contrat

- Données privées : `Cache-Control: no-store`, posé par défaut sur toute réponse de l'API qui n'en porte pas
  (middleware `SansCache` : un oubli d'une route ne rend jamais une réponse privée mise en cache par un
  intermédiaire). Référentiels publics (catalogue, aliments) : `ETag` et `Cache-Control: private, max-age=…`.
- **`no-store` et `304` ne se contredisent pas.** `no-store` interdit au cache HTTP (celui du navigateur, d'un
  intermédiaire) de garder la réponse. Les requêtes conditionnelles du § 3.5 et § 3.7 ne passent pas par ce
  cache : c'est le code du client qui garde l'`ETag` en mémoire (TanStack Query) et le renvoie dans
  `If-None-Match` ; la réponse `304` lui dit de garder la donnée qu'il a déjà, il n'y a rien à relire dans un
  cache HTTP. Ce qu'on économise, c'est le corps, pas la requête.
- Seuls des ajouts compatibles dans `/v1`. Une rupture ouvre `/v2`. Une route retirée annonce `Deprecation`
  (RFC 9745) et `Sunset` (RFC 8594) au moins 30 jours avant.
- Le contrat est produit par le code (FastAPI, OpenAPI 3.1), exporté dans `openapi.json` et versionné dans
  `popote-api`. L'intégration continue compare chaque branche à `main` (`oasdiff`) et refuse une rupture non
  annoncée. `popote-web` fixe une version du contrat et régénère son client ; un écart fait échouer son
  intégration continue.
- Avant la bascule (la nouvelle appli n'est pas en ligne), une demande de fusion peut annoncer une rupture : elle
  ajoute un fichier `docs/ruptures-admises/<AAAAMMJJ>-<sujet>.txt` produit par `scripts/ruptures_admises.py genere`,
  et son titre porte `!`. Le fichier ne vaut que dans cette demande ; la variable de dépôt
  `CONTRAT_RUPTURES_ADMISES` à `non` ferme cette porte le jour J (`docs/ruptures-admises/LISEZMOI.md`).
- Régénérer le contrat : `uv run python scripts/exporte_contrat.py` (application construite en `local`, sans base ;
  clés triées, fin de ligne finale). `openapi.json` est marqué `linguist-generated` : il ne s'écrit jamais à la
  main, et en cas de conflit on le régénère. Chaque route porte un `operation_id` stable et un `summary`.
- Les erreurs d'une route sont déclarées avec `responses=reponses_erreur(404, 409)` (`errors.py`) : le contrat
  les publie en `application/problem+json`, schéma `ProblemDetails` (la forme que `reponse()` produit).
  `readyz` déclare aussi `503`.
- **Les erreurs communes se déclarent une fois**, pour toute l'application (`contrat._declare_les_erreurs_communes`),
  pas route par route : `503` avec `Retry-After` (le délai `delai_depasse`, un limiteur saturé), `429` avec
  `Retry-After`, `RateLimit` et `RateLimit-Policy` (sauf `healthz` et `readyz`, non limitées), `404` sous
  `/api/v1/`, `403` sur toute écriture (la garde d'origine), `413` et `415` sur `POST`, `PUT` et `PATCH`. Une
  route qui déclare déjà un de ces statuts garde sa description. `X-Request-Id` est déclaré sur toute réponse.
- **Les en-têtes conditionnels sont des paramètres** : une route qui appelle `repond_ou_304` ou `exige_if_match`
  pose `dependencies=[EN_TETES_CONDITIONNELS]` (`If-None-Match`, `If-Match`, optionnels dans le contrat : leur
  absence est jugée par la route, `428` pour `If-Match`) et déclare son `304` avec `REPONSE_304` (`ETag` et
  `Cache-Control`, ceux du `200`).
- `tests/contract/test_schemathesis_authentifie.py` éprouve `GET /api/v1/me` avec une vraie session (base locale,
  marqueur `integration`) : les réponses `200` et `304` sont validées contre le contrat. `test_schemathesis.py`,
  sans base, n'atteint que le `401`.
- Gardes de la CI (job `contrat`) : le contrat régénéré doit être celui qui est versionné ; `oasdiff breaking`
  compare à `origin/main:openapi.json` et échoue sur une rupture (niveau `ERR`) ; retirer une route sans
  l'avoir marquée `deprecated: true` avec `x-sunset` (date au moins 30 jours après) est une rupture. Tant que
  `main` n'a pas de contrat, le contrôle le dit et passe. `tests/contract/` (Schemathesis, version figée)
  vérifie en mémoire : aucun 5xx (sauf le `503` de `readyz`), schéma, type de contenu et statut documentés. Le contrat décrit l'API derrière le relais.

## 3.10 Par défaut, fermé

- Toute route exige une session, sauf une liste écrite : connexion, lecture et acceptation d'une invitation,
  demande et usage d'une réinitialisation, `/api/healthz`, `/api/readyz`. La liste est la constante
  `ROUTES_PUBLIQUES` (`routes_publiques.py`, reprise par `main.py`), chaque entrée avec sa raison ; un test
  d'architecture exige `personne_connectee` sur toute autre route. Sous `/api/v1/`, une route publique rend ses
  propres `422` et `405` (les autres rendent `401` tant qu'aucune session n'est validée).
- **`POST /api/v1/sessions`** (connexion par le code reçu par mail, publique, 0.4bis S7b) : corps `{method: "email_code", email,
  code_request_id, code}` ; `201` + `Set-Cookie`, corps `{id}` sans jeton ; `401 code_incorrect` (un seul refus) ; `422` ; `429 trop_de_requetes` + `Retry-After` ; `503`. Sans `Idempotency-Key`
  (exemption écrite dans `tests/unit/test_posts_idempotents.py`). Détail : `docs/securite.md` § 4.5.
- **`POST /api/v1/login-codes`** (demande de code par mail, publique, 0.4bis S5b) : `202 {code_request_id, expires_in_s,
  resend_after_s, message}` **toujours**, que l'adresse ait un compte ou non ; `422` ; `429 trop_de_requetes` + `Retry-After` ;
  `503`. Sans `Idempotency-Key` (exemption écrite dans `tests/unit/test_posts_idempotents.py`). Détail : `docs/securite.md` § 4.13.
- **Les clés d'accès** (0.4bis S8b, session) : `POST /api/v1/me/passkey-challenges` `{purpose: "registration" | "reauthentication"}` : `200 {options}` (options de
  `navigator.credentials.create()`, JSON WebAuthn niveau 3) ; `403 cle_origine_non_admise` | `reauthentification_requise` ; `409 trop_de_cles` ; `422`. Sans
  `Idempotency-Key` (exemption écrite dans `tests/unit/test_posts_idempotents.py` : le défi est à usage unique, rejouer en crée un autre).
  `POST /api/v1/me/passkeys` `{credential, name?}` : `201 {id, name, created_at}` ; `403 reauthentification_requise` ; `409 trop_de_cles` |
  `cle_deja_enregistree` ; `422 cle_refusee` (un seul message pour toute réponse refusée ou défi inutilisable) ; `Idempotency-Key` obligatoire. Détail :
  `docs/securite.md` § 4.16.
- **La gestion des clés d'accès** (0.4bis S10, session) : `GET /api/v1/me/passkeys` : `200 {items, next_cursor: null}` (dix clés au plus ; `id`, `name`,
  `created_at`, `last_used_at`, `device_type`, `backed_up`, `transports`, jamais la clé publique ni son identifiant). `PATCH /api/v1/me/passkeys/{id}`
  (`application/merge-patch+json`, `Idempotency-Key` obligatoire) : `200` la clé ; `404 cle_introuvable` ; `422` ; ni `If-Match` ni `ETag` (une personne édite
  ses clés). `DELETE /api/v1/me/passkeys/{id}` : `204` (cookie vidé si la session courante avait été ouverte par la clé) ; `403 reauthentification_requise` ;
  `404 cle_introuvable` ; `422` ; sans `Idempotency-Key` (naturellement idempotent, exemption comme les appareils). Supprimer une clé ferme les sessions
  qu'elle a ouvertes. `GET /api/v1/me/sessions` gagne `opened_with` (`code`, `cle`, `invitation`, `autre` : ajout compatible). Détail : `docs/securite.md` § 4.18.
- **La connexion par clé d'accès** (0.4bis S9, publique) : `POST /api/v1/passkey-challenges` (sans corps) : `200 {options}` (options de
  `navigator.credentials.get()`, sans clé nommée ni nom) ; `403 cle_origine_non_admise` ; `429` + `Retry-After` (60 défis par IP et par 15 minutes, plafond de défis vivants) ;
  `503`. `POST /api/v1/sessions` `{method: "passkey", credential}` (16 Kio au plus) : `201 {id}` + cookie ; `401 cle_refusee` (un seul message pour tout refus) ; `422` ;
  `429` + `Retry-After` (20 vérifications par IP et par 15 minutes, escalade jusqu'à 1 h) ; `503`. Le corps est une union discriminée par `method`. Sans `Idempotency-Key`
  (exemptions écrites). Détail : `docs/securite.md` § 4.17.
- **Lire et accepter une invitation** (0.4 T13, publiques) : `POST /api/v1/invitations/inspections` `{token}` : `200 {host_first_name, invited_first_name, expires_at, needs_mail_code}` (jamais d'adresse) ; `404 invitation_inconnue` (inconnu **ou** mal formé, même corps) ; `410 invitation_expiree` (avec `host_first_name` sous sept jours), `invitation_utilisee`, `invitation_revoquee` ; `429` + `Retry-After`. `POST /api/v1/invitations/acceptances` `{token, first_name?, code_request_id?, code?}` : `201` `{id}` + cookie de session ; `401 code_incorrect` (le code d'invitation manque ou ne convient pas, uniforme, avant tout `409`) ; `409 compte_existant` / `foyer_complet` / `session_differente` / `deja_dans_un_foyer` (lien non consommé ; les deux derniers avec une session ouverte) ; `404` / `410` comme ci-dessus ; `422` (prénom refusé, code mal formé) ; `429` ; `503` + `Retry-After`. Le jeton est dans le corps, jamais dans l'adresse. Sans `Idempotency-Key` (exemption écrite dans `tests/unit/test_posts_idempotents.py` : sans personne il n'y a pas de clé, et rejouer la réponse garderait un cookie de session en base). Détail et ordre des étapes : `docs/securite.md` § 4.10.
- **Les invitations de l'hôte** (`POST /api/v1/me/invitations`, 0.4bis S12a) : corps `{first_name, email}` (`422` si le prénom ou l'adresse est refusé) ; `201` + `Location: /api/v1/me/invitations/{id}` et `{id, first_name, email, status: "sent", mail: {state: "queued"}, expires_at}` : **jamais le jeton**, le mail part après la réponse (rejeu : même statut, `first_name` et `email` à `null`, aucun mail de plus). `Idempotency-Key` obligatoire (`400`, `409`, `422` : § 3.5) ; `403 aucun_foyer` ; `429 quota_invitations` + `Retry-After` (10 par 24 h glissantes et par foyer, révoqués compris). `GET /api/v1/me/invitations` : liste paginée (§ 3.4) des seuls liens **en attente du foyer** (ni expirés, ni utilisés, ni révoqués), `{id, created_at, expires_at}` : jamais le jeton, l'empreinte ni le nom de qui l'a créé. `DELETE /api/v1/me/invitations/{id}` (0.4 T12b) : `204` (aussi pour un lien déjà révoqué ou échu), `404 invitation_introuvable` (autre foyer ou inconnu : jamais touché), `409 invitation_utilisee` (déjà accepté), `422` (non UUID). `DELETE` est naturellement idempotent : pas d'`Idempotency-Key` (exemption écrite, comme pour les appareils). Détail : `docs/securite.md` § 4.9. `409 invitation_deja_en_attente` (un lien en attente par adresse), `409 foyer_complet`. Détail : `docs/securite.md` § 4.20.
- **La suite des invitations de l'hôte** (0.4bis S12b) : `GET /api/v1/me/invitations` (`{items, next_cursor}` : `id`, `first_name`, `email` seulement avant l'acceptation, `status` `sent`/`opened`/`accepted`/`expired`, `mail.state`, `created_at`, `expires_at`, `last_sent_at`, `resend_count`, `renewal_requested_at`) ; `POST /{id}/deliveries` (Renvoyer : `201 {id, mail, expires_at}`, `429 renvois_epuises`, `429 renvoi_trop_proche` + `Retry-After`, `409 invitation_terminee`, `404`) ; `POST /{id}/links` (lien de secours : `201 {link, expires_at}`, `link` rendu une fois et `null` au rejeu) ; `DELETE /{id}` (`204`, `409 invitation_utilisee`, `404`). `Idempotency-Key` sur les deux `POST`. Détail : `docs/securite.md` § 4.21.
- **Le foyer et le rôle** (0.4ter F2, session) : `GET /api/v1/household` : `200 {id, name, seats, members: [{id, first_name, role, is_me}]}` (le responsable `owner` d'abord ; `first_name` `null` si vide ; `ETag` fort, `no-store`, `304`) ; `403 aucun_foyer` sans profil. `GET /api/v1/me` gagne `role` (`owner`, `member`, `null` sans profil) et `scheduled_deletion_at`, `left_household_at`, `left_reason`, `other_member_first_name` (`null` tant qu'on est dans un foyer) : ajouts compatibles. Détail : `docs/securite.md` § 4.24.
- **Quitter le foyer** (0.4ter F4, R3, session) : `POST /api/v1/me/household-departure`, sans corps : `200 {left_at, scheduled_deletion_at}` ; `403 aucun_foyer` (vérifié avant la preuve) ; `403 reauthentification_requise` (preuve de plus de 5 minutes) ; `409 seule_dans_le_foyer` (rien ne change). La session reste ouverte ; `GET /api/v1/me` montre ensuite la sortie. Sans `Idempotency-Key` (exemption écrite dans `tests/unit/test_posts_idempotents.py` : le départ efface les réponses gardées de la personne, rejouer rend `403 aucun_foyer`). Détail : `docs/securite.md` § 4.33.
- **Retirer l'autre personne** (0.4ter F5, R4, session, responsable) : `DELETE /api/v1/household/members/{member_id}` : `204` ; `403 aucun_foyer` ; `403 reserve_au_responsable` (un membre, vérifié avant la preuve) ; `403 reauthentification_requise` (aussi relue en base, sur la session du cookie) ; `401 pas_de_session` (session fermée pendant le retrait) ; `404 membre_introuvable` (inconnu ou d'un autre foyer, même corps) ; `409 retrait_de_soi` ; `422` (identifiant qui n'est pas un UUID). Toutes les sessions de la personne retirée sont fermées ; elle garde son compte 30 jours. Détail : `docs/securite.md` § 4.30.
- **La mise en place du Budget** (`/api/v1/budget`, voie Cœur C3a, `api/budget_mise_en_place.py`) : `GET /budget/catalog` (référentiel : sept thèmes, pastilles, oublis ; `ETag`, `no-store`) ; `GET /budget/setup` (le brouillon du foyer : étape, places, charges, un total par place, oublis sans aucune charge déjà posée dans le foyer ; la première lecture crée le brouillon et lie les places) ; `POST /budget/seats` `{id, display_name}` (prénom filtré par `prenom_valide`, `422` à `/display_name`) ; `PUT /budget/seats/{seat_id}/income` `{amount}` ; `GET|POST /budget/charges`, `PATCH|DELETE /budget/charges/{id}`. Tout le foyer lit tout, l'un ou l'autre écrit toute charge. **Versions** : le brouillon donne `plan_version`, l'écriture du plan la renvoie dans `If-Match: "v<plan_version>"` (absent `428`, mal formé `400`) et la base la compare sous verrou : périmée, `409 plan_perime` avec le brouillon à jour dans `draft` (et `ETag` courant). Une charge a sa version : `If-Match: "v<version>"`, périmée `412 precondition_echouee` avec `current` et l'`ETag` courant. Une charge dite deux fois n'en fait qu'une : `201 outcome: created`, `200 outcome: already_exists`, `409 charge_existe` (`existing`) si le montant diffère. Les statuts de la base (`ok`, `plan_perime`, `charge_existe`…) sont traduits par `REFUS` ; un test les rapproche des migrations. `POST` et `PATCH` exigent `Idempotency-Key`, `PUT` et `DELETE` non. **Brouillon et accord** (C3b) : `PATCH /budget/plan` `{step?, theme?}` (Merge Patch, `If-Match` du plan, l'étape et le thème se reprennent sur un autre appareil ; ils s'écrivent encore une fois le budget posé, la banque vient après ; un plan en pause : `409 plan_non_modifiable`) ; `POST /budget/acceptances` `{plan_version}` : « D'accord » de l'autre, la première fois seulement (`201 {already_accepted: false, transfers_from}`, rejoué `200`) ; `409 plan_non_pose` avant la pose, `409 plan_perime` (avec `draft`) si le récapitulatif a changé, `422 budget_incomplet` sans revenu ou sans règle de partage. Le changement de revenu ou de charge à deux d'un plan posé n'est pas une écriture directe : c'est une proposition (voir plus bas). **Le partage et la validation** (C4a, `api/budget_partage.py`) : `GET /budget/share-options?custom_bps=` (les règles `income`, `half` et, si `custom_bps` est donné, `custom` : parts à l'euro supérieur, somme, `effort_percent` ; `income` est `available: false` quand les deux revenus valent 0 ; `custom_bps` hors 0 à 10 000 : `422 parts_invalides`) ; `PUT /budget/share` `{rule, custom_bps?}` (`If-Match` du plan ; aucune règle n'est choisie d'avance) ; `POST /budget/plan-validations` `{plan_version}` : pose le budget (`201`, rejeu à la même version `200`, autre version `409 budget_deja_pose`, `409 plan_en_pause`, `422 budget_incomplet` avec `reasons` : `revenu_manquant`, `place_de_l_autre_manquante`, `aucune_charge_a_deux`, `regle_manquante`, `revenus_nuls`, `parts_manquantes`). Celui qui valide devient l'auteur du plan et donne son accord ; `tracking_from` est le 1er du mois de la première pose, `transfers_from` le 1er du mois suivant (revu au « D'accord » de l'autre). **Les propositions** (C4d, `api/budget_propositions.py`) : sur un budget posé, un changement qui touche aux virements (revenu, charge à deux, règle de partage) ne s'écrit pas seul : il ouvre une proposition que l'autre accepte ou refuse, et le dernier budget accepté vaut tant qu'elle est ouverte ; une seule est ouverte à la fois (`409 proposition_en_cours` pour tout autre changement, `POST /budget/acceptances` compris). Un changement qui ne modifie le virement de personne d'autre que son auteur est accepté d'office, et celui qui a posé le budget dit le revenu de l'autre sans proposition tant qu'elle ne l'a pas confirmé ; une charge de place n'en ouvre jamais. `GET /budget/proposals/current` (`proposal`, `last_answered`), `POST /budget/proposals/{id}/answers` `{answer: accept|refuse}` (seul l'autre répond : `403 auteur_ne_repond_pas` ; `201`, rejeu `200`, l'autre réponse `409 proposition_close`), `POST /budget/proposals/{id}/withdrawals` (seul l'auteur : `403 seul_l_auteur_retire`). Refuser ou retirer restaure le plan depuis le dernier budget accepté ; accepter en fait le budget accepté, à partir du premier virement pas encore préparé. Les écritures du plan (revenu, charge posée ou corrigée, règle de partage) rendent `proposal_id` (la proposition ouverte, ou nul) et `auto_accepted` (vrai si le changement vaut accord d'office) ; le retrait d'une charge reste `204` : la proposition se lit sur `GET /budget/proposals/current`. **Les gestes sur un virement** (C7a, `api/budget_virements.py`) : `POST /budget/transfers/{id}/declarations` et `…/retractions` `{transfer_version}` (« C'est fait », « Pas encore fait » : `201`, rejeu `200` `outcome: already_done`, la réponse rend `transfer`, le virement tel que `GET /me/budget` le lit ; `404 virement_introuvable` pour celui de l'autre, `409 part_a_confirmer`, `virement_recu`, `virement_perime`) ; `POST /budget/transfers/{id}/reminders` (« Lui rappeler » : seulement le virement de l'autre, `403 rappel_de_soi`, `409 virement_deja_annonce` une fois annoncé, un par jour de Paris : `429 rappel_deja_envoye` avec `Retry-After` jusqu'à minuit, `422 autre_absent`, aucun montant). **L'état du Budget** (C5, `api/budget_etat.py`) : `GET /me/budget`, projeté sur la personne (`ETag` fort, `304`, `no-store`, `403 aucun_foyer`) : une requête SQL (`public.budget_etat()`), aucun texte rédigé, tout code est d'une énumération fermée ; la première lecture d'un mois l'ouvre. **Les règles retenues** (C6a, `api/budget_regles.py`) : `GET /budget/label-rules` (page, la plus récente d'abord : motif normalisé, cible, origine `history|correction|model`, auteur) et `DELETE /budget/label-rules/{id}` (`204`, `404 regle_introuvable` si elle est d'un autre foyer ou n'existe pas). Le classement lui-même est pur (`domain/budget/classement.py`) : règle retenue, charge fixe au centime près et par un mot du libellé, virement attendu (`whose_transfer` quand deux virements ont le même montant), dictionnaire public de commerçants (estimé), sinon « À toi de dire » ; un libellé n'est qu'une donnée comparée, jamais une consigne. **Le rangement des opérations du joint** (C6, `api/budget_operations.py`) : `GET /budget/operations?status=to_sort|validated|all&month=YYYY-MM&charge_id=` (page, la plus récente d'abord par jour puis identifiant ; montant signé et `direction`, libellé de banque rendu tel quel, étiquette, `estimated`, `question`, validation ; ni l'historique d'avant le suivi ni le perso, qui vient avec C15a) ; `GET /budget/label-choices?operation_id=` (la liste fermée selon le sens : débit → postes, charges fixes, remboursement d'avance ; crédit → virements des places ; les deux → `not_shared`, `other`) ; `PATCH /budget/operations/{id}` `{label: {kind, charge_id?, seat_id?}, remember_rule}` (`If-Match: "v<version>"`, périmée `412` avec `current` ; `422 etiquette_hors_liste`, `409 mois_valide`, `409 trop_de_regles` ; rend l'opération et la règle retenue) ; `POST /budget/operation-validations` `{operations: [{id, version}]}` (500 au plus, un résultat par ligne : `validated`, `already_validated`, `stale_version`, `needs_label`, `not_found`, ce dernier aussi pour une ligne d'un autre foyer).
- **Le retour de la banque** (voie Banque K4b, publique, `api/budget_banque_retour.py`) : `POST /api/v1/budget/bank-authorizations/returns` `{state, code?, error?}` (le front
  recopie les paramètres de l'adresse de retour) : `200 {outcome: received | refused | no_accounts}`, jamais un compte ; **jamais `401`** : la session est lue sans être exigée,
  celle d'une autre personne, une demande inconnue, périmée, en cours d'échange, dont le foyer ou l'adhésion a changé, ou dont la banque n'est pas celle demandée rendent le même
  `404 autorisation_introuvable` ; un `state` mal formé aussi, sans toucher la base. Recharger la page rend la même issue sans second échange pendant les 15 minutes de la demande.
  `422` ; `429` (débit par adresse) ; `503 banque_indisponible`. Sans `Idempotency-Key` (exemption écrite dans `tests/unit/test_posts_idempotents.py` : sans personne, pas de clé ;
  la demande rejoue son issue). Détail : `docs/securite.md`, « La banque : revenir de la banque ».
- **Les banques branchées** (voie Banque K4c, `api/budget_banque_choix.py`) : `GET /api/v1/budget/bank-connections` (page, `no-store`) : le joint d'abord, puis
  les perso de la personne, puis ceux de l'autre membre ; par consentement `id`, `account_use`, `owner {first_name, is_me}`, `can_manage` (le donneur seul), `state`,
  `valid_until`, `read_state` (issue de la dernière lecture, nulle sans lecture), `version`, `accounts [{id, last4, kind, chosen}]` ; jamais un secret. `PUT
  /budget/bank-connections/{id}/accounts` `{account_ids, confirmation: confirm_joint | confirm_personal}` (`If-Match: "v<version>"`) : `200` + `ETag` avec le
  consentement ; joint : un seul compte courant (`422 un_seul_compte`, `422 compte_non_courant`) ; la mauvaise confirmation `422 confirmation_requise` (`expected`) ;
  `422 compte_inconnu` ; `409 compte_deja_branche`, `connexion_existante`, `budget_non_commence`, `plan_en_pause`, `acces_arrete`, `compte_absent`,
  `comptes_changes` (l'accès remplacé a changé pendant le choix : réessayer) ; `503
  banque_indisponible` (rien n'est écrit). Le même choix rejoué rend le même résultat. `DELETE /budget/bank-connections/{id}` (`If-Match`) : `204`, rejoué `204`.
  Pour les deux écritures : `404 connexion_introuvable` hors du foyer, `403 compte_d_un_autre` pour l'autre membre, `428`, `400`, `412 precondition_echouee` avec
  `current` et l'`ETag` courant. `confirmation` est une valeur et non deux booléens : elle suit `p_confirm` de la base et ne peut pas être incohérente. Sans
  `Idempotency-Key` (`PUT` et `DELETE`). Détail : `docs/securite.md`, « La banque : choisir les comptes et débrancher ».
- **Plus de réinitialisation du mot de passe** (0.4bis S3) : `POST /api/v1/password-resets` est retirée (`401` sans session, comme toute route inconnue) ; le code par mail la remplace (S5, S7). L'interface d'envoi des mails : `docs/securite.md` § 4.12.
- **Supprimer son compte** (`DELETE /api/v1/me`, 0.4 T14b) : `204` + cookie vidé ; `403 reauthentification_requise` (réauth de plus de 5 minutes) ; `401` ; `503 suppression_incomplete` (données et sessions effacées, compte Auth resté sans aucun accès et supprimé ensuite par `POST /internal/accounts/deletions`, S14) avec cookie vidé. **Exemption d'`Idempotency-Key` écrite** : la table d'idempotence référence le profil, que la route efface (enregistrer la réponse violerait la clé étrangère) ; la route est de toute façon rejouable (l'effacement est idempotent sans profil) et un second `DELETE` avec le même cookie rend `401`. Détail : `docs/securite.md` § 4.11.
- **Les appareils** (`/api/v1/me/sessions`, 0.4 T9) : `GET` liste paginée (§ 3.4) ; `DELETE /me/sessions/{id}` (UUID ou
  `current`) : `204`, `404 session_introuvable` pour une session d'une autre personne ou inconnue, `204` si déjà fermée,
  `401` si `current` est déjà fermée ; `DELETE /me/sessions?scope=others` : `scope` obligatoire (`others`), sinon
  `422`. Les `DELETE` n'ont pas d'`Idempotency-Key` (exemption écrite : effet idempotent par nature, `Idempotency-Key`
  ne vaut que pour les `POST`). Détail : `docs/securite.md` § 4.6.
- **Les notifications push** (`api/push_abonnements.py`, N2b) : `GET /api/v1/push-config` `{enabled, public_key}` (`public_key` : la clé VAPID publique, `applicationServerKey` ; `enabled` faux sans clés ou interrupteur d'urgence coupé). `POST /api/v1/me/push-subscriptions` `{endpoint, keys: {p256dh, auth}}` (`PushSubscription.toJSON()`) : `201` + `Location` et `{id}` seul, **jamais l'adresse ni les clés** ; l'abonnement se range sous la session de la requête (un par session, cinq par personne). `Idempotency-Key` obligatoire (§ 3.5 ; une clé neuve par tentative : un rejeu rend le `201` gardé sans relire la base) ; `422` à `/endpoint` si l'adresse n'est pas celle d'un service de push connu (liste blanche, SSRF) et à `/keys/p256dh` ou `/keys/auth` si une clé est mal formée, sans jamais citer la valeur ; `409 trop_d_abonnements_push` (sixième) ; `409 abonnement_push_conflit` (adresse déjà inscrite par une autre personne avec d'autres clés) ; `401` (session fermée entre-temps) ; `503 push_indisponible` sans clés VAPID. `GET /api/v1/me/push-subscriptions` : page (§ 3.4) `{id, browser, os, created_at, current}`. `DELETE /api/v1/me/push-subscriptions/{id}` : `204`, `404 abonnement_push_introuvable` (autre personne ou inconnu), `422` (non UUID) ; pas d'`Idempotency-Key` (effet idempotent). Détail : `docs/securite.md` § 4.28.
- **Les recettes** (voie Cuisiner R3, `api/recipes.py`) : `GET /api/v1/recipes?q=&filters=&cursor=&limit=` : page (§ 3.4, **10 au plus et par défaut** : la spec en montre dix) des recettes du foyer et du catalogue, `public.cuisiner_recettes` sous la RLS de la personne. `q` : 100 caractères au plus, sans caractère de contrôle (tabulation et saut de ligne exceptés), espaces resserrés ; sans accents ni casse, classée par mots trouvés dans le titre. `filters` répétable (`quick`, `protein`, `freezable`, `with_fridge`, `never_cooked`, `liked`, `mine`), tous combinés ; hors liste `422`. Curseur composite (`domain/recipes/list_cursor.py`) : celui d'une recherche ne vaut pas pour la liste, ni l'inverse, `400 curseur_invalide`. Un élément : `id`, `title` (tel qu'écrit, peut être nul), `image_id`, `active_min`, `kcal`, `protein_g`, `freezable`, `missing_count` (avec `with_fridge`), `provenance` (`catalogue | added | invented`). `GET /api/v1/recipes/{id}?servings=` (1 à 20) : la fiche à l'échelle (ingrédients, étapes, temps « pour toi » et « en tout », où la durée apprise ou dite par le foyer, `household_step_duration`, remplace la durée écrite : `time_origin` `learned` ou `said`, `learned_from` le nombre de mesures retenues ; valeurs par part de la recette écrite avec leur fourchette, préférence du foyer) ; `422 recette_sans_parts` si la recette n'écrit pas ses parts et qu'on en demande ; une recette d'un autre foyer, même publique, ou inconnue : `404 recette_introuvable`. Les deux : `ETag` de contenu et `304`. `PUT /api/v1/recipes/{id}/preference` `{kind: like | never | null}` (R4) : `If-Match: "v<preference.version>"` lu sur la fiche (`"v0"` sans préférence), `412 precondition_echouee` avec `current` si elle a changé ; redemander ce qui est posé rend `200` quelle que soit la version ; `200` rend `{kind, version}` et l'`ETag` neuf. `DELETE /api/v1/recipes/{id}` : `If-Match: "v<version>"` de la fiche, `204` pour une recette du foyer que rien n'a cuisinée (`public.cuisiner_supprime_une_recette`) ; `403 recette_du_catalogue`, `409 recette_deja_cuisinee` (« Plus jamais » à la place), `404 recette_introuvable` (d'un autre foyer, inconnue, ou déjà supprimée : le rejeu).
- **Le menu proposé** (voie Cuisiner S6, `api/menu.py`) : `POST /api/v1/cooking-sessions/{id}/menu-proposals` `{mode: propose | another | change | complete, rank?, menu_hash?, card?, phrase?, filters?}` (`Idempotency-Key` obligatoire ; `rank`, de 0 à 9, avec `another` (obligatoire) ou `complete` ; `menu_hash` et `card` avec `change` seulement ; `phrase`, de 1 à 300 caractères, avec `propose` seulement ; `422` sinon) lit `public.cuisiner_entrees_du_menu`, classe (`domain/menu.py`, déterministe) et rend le menu de rang 0, ou celui qui suit `rank`, après l'avoir gardé par `public.cuisiner_propose_un_menu`. « Changer » (`change`) relit le menu affiché dans `cook_menu_proposal` (sous la sécurité des lignes, même époque, moins d'une heure, `409 menu_perime` sinon ; `422 carte_hors_du_menu`) : `card` cède sa place, aux mêmes parts, à la recette qui la suit dans le classement des recettes hors du reste du menu, notées avec lui, et `rank` est nul. « J'en propose » (`complete`) garde les recettes retenues de la session (`cook_session_recipe`, sans `dropped_at`) et leurs parts, et les complète comme un menu des parts qui manquent (une recette au moins, huit en tout au plus). Filtres (voie Cuisiner S6c2) : `filters: {exclude_dish_types, exclude_foods, want_appliance, max_minutes}` écartent des recettes proposées les types de plat et les aliments (identifiants) nommés et celles de plus de `max_minutes` (de 1 à 1440) ; `want_appliance` (un code de `appliance_catalog`) veut au moins un plat du menu qui s'en sert. Ils ne touchent ni les recettes retenues ni le reste d'un menu à changer ; ils ne sont pas gardés : la réponse les rend, le client les renvoie avec la demande suivante. `phrase` (« Pas de soupe ») est lue par `app.state.menu_filter_reader`, qui ne reçoit que la phrase et les codes du catalogue des appareils ; `domain/menu_filters.py` n'en garde que les types de plat connus, les aliments des recettes proposables (nommés par mots entiers, sans accent ni pluriel : provisoire jusqu'à R8a), les appareils du catalogue et une durée de 1 à 1440 minutes, puis les ajoute aux filtres reçus (les exclusions s'unissent, l'appareil et la durée remplacent) ; `422 trop_de_filtres` si les aliments écartés dépassent alors les 50 qu'une demande accepte. Tant qu'aucun lecteur n'est branché (le routeur et le jeu d'évaluation `extraire_filtres` manquent), une phrase rend `503 lecture_indisponible`. Réponse : `{menu_hash, rank, menu: [{recipe_id, title, image_id, servings, reason}], summary: {servings, minutes_two, minutes_job_id, estimate_cents}, reduced_to, all_freeze, allergy_notice, filters, understood}`, `filters` les filtres appliqués (de la forme de la demande), `understood` ce que la phrase y a ajouté, aliments nommés (`{food_id, name}`), nul sans phrase ou quand elle n'en dit aucun (le client garde le menu affiché). `reason` d'une liste fermée, discriminée par `code` : `with_stock` (`food_id`, `food_name`), `protein` (`grams`), `never_tried` (`minutes`), `liked`, `quick` (`minutes`), `freezes_well`. `minutes_two`, le temps du plan du menu (avec l'équipage de la session, sinon de la dernière, sinon les membres et tout le catalogue), se calcule dans un travail `preview` que `public.cuisiner_propose_un_menu` met en file, ou reprend pour le même menu à la même époque ; la route le lance après la validation de la transaction (`BackgroundTasks`) et rend son identifiant, `minutes_job_id`, que suit `GET …/plan-jobs/{job_id}` ; `minutes_two` est nul tant qu'il n'est pas fini, `minutes_job_id` nul quand la session a changé pendant la proposition. `estimate_cents` nul tant qu'il n'est pas calculé ; `reduced_to` les parts du menu quand la cible ne se fait pas ; `allergy_notice: unknown` tant que les allergies du foyer ne sont pas connues. `409 plus_de_menu` au-delà du classement, sans recette, sans part qui manque ou avec une recette retenue qu'on ne peut plus proposer, `409 session_etat_incompatible` (avec `state`) une fois la cuisine lancée, `404 session_introuvable`. `POST /api/v1/cooking-sessions/{id}/menu-confirmations` `{key, menu_hash}` (« Ça me va », `Idempotency-Key` obligatoire) appelle `public.cuisiner_valide_un_menu` : `200 {id, version, state}` et l'`ETag` de la session ; la même `key` rejoue ; `409 menu_perime` (menu inconnu, de plus d'une heure, proposé avant un changement de la session, ou dont une recette n'est plus proposable), `409 session_etat_incompatible`, `404 session_introuvable`.
- **L'équipage d'une session** (voie Cuisiner S7, `api/plans.py`) : `GET /api/v1/cooking-sessions/{id}/crew` rend `{version, source, cooks, appliances}` et l'`ETag` `"v<version>"` de la session, sans `304` (le départ d'un membre change l'équipage lu sans changer la version). `source` : `session` (l'équipage posé), `last_session` (celui de la dernière session du foyer dont un cuisinier reste : membre encore visible ou prénom), `default` (toi seul, four et plaques allumés). Les cuisiniers dans l'ordre de l'écran, `{person_id, name}` ; les appareils : tout le catalogue par code, ceux que la source ne nomme pas éteints à leur capacité par défaut. `PUT /api/v1/cooking-sessions/{id}/crew` `{cooks: [{person_id} | {name}], appliances: [{code, places, available}]}` appelle `public.cuisiner_pose_l_equipage` : `If-Match` obligatoire (`428` sans), `412 precondition_echouee` avec l'`ETag` courant ; reposer l'équipage posé rend `200` quelle que soit la version ; `409 session_etat_incompatible` (avec `state`) une fois la cuisine lancée, `409 cuisinier_hors_du_foyer`, `422 equipage_invalide` (refus de la base), `422 donnees_invalides` (corps hors contrat), `404 session_introuvable`. `200` rend l'équipage posé et l'`ETag` neuf.
- **Le calcul du plan** (voie Cuisiner S7, `api/plans.py`) : `POST /api/v1/cooking-sessions/{id}/plans` `{job_id}` (l'identifiant du travail, choisi par le client ; `Idempotency-Key` obligatoire) lit l'époque des entrées de la session puis appelle `public.cuisiner_demande_un_plan` : `202` `{id, state, error_code, plan_version, minutes_two}` et `Location: …/plan-jobs/{job_id}` ; un calcul des mêmes entrées déjà en file ou en cours est rendu à la place d'un nouveau ; `200 {plan_version}` sans calcul quand le plan courant répond aux entrées ; `409 session_etat_incompatible` (avec `state`) hors des courses et de la session prête, `409 entrees_perimees` (les entrées ont changé pendant la demande), `409 identifiant_pris`, `404 session_introuvable`. Un travail neuf ou partagé n'est rendu qu'une fois les entrées relues sous le verrou de la session (`public.cuisiner_entrees_de_la_session`, celles que lit le travailleur) et passées au contrôle du calcul (`check_before_queueing`) ; un refus annule la transaction, donc le travail : `409 recette_introuvable` (`recipe_ids`, des recettes du menu qui n'existent plus), `422 plan_trop_gros` (`max_steps`), `409 appareil_manquant` (`appliance`, `recipe_ids`), `422 appareil_trop_petit` (`appliance`, `needed`, `places`), `422 dependance_en_boucle` (`recipe_id`, `steps`), puis `422 durees_manquantes` (`steps` : `{recipe_id, rank}`) ; une demande rejouée rend son travail sans contrôle. `GET /api/v1/cooking-sessions/{id}/plan-jobs/{job_id}` rend le travail (`plan_version` du plan posé par un travail `done`, `minutes_two` le temps d'un menu proposé `done`), `404 travail_introuvable` hors de la session. La demande et la lecture lancent, après la validation de la transaction (`BackgroundTasks`), un travail en file ou dont le bail est échu, dans le travailleur du processus (`PlanWorker.start`, une tâche par travail au plus) : le conteneur réveillé par la lecture termine le calcul interrompu.
- **La lecture du plan** (voie Cuisiner S7, `api/plans.py`) : `GET /api/v1/cooking-sessions/{id}/plans/current` rend le plan courant tel que le calcul l'a posé (`cook_plan`, un instantané : une recette corrigée depuis n'y change rien), avec `ETag: "<version>"` et sans `304` (`finish_at` avance avec l'heure du serveur, un prénom change sans changer la version) : `{version, plan, no_plan_reason, exits}`. `plan` porte `leave_min`, `finish_min`, `sequential_min`, `finish_at` (`public.maintenant()` plus `finish_min`), `cooks` (`{ref, person_id, name}` : le rang que portent les étapes ; les présents, plus un parti depuis la pose qui garde des étapes ; un membre parti du foyer est anonyme), `steps` (`{step_id, recipe_ids, label_code, cook_ref, start_min, duration_min, nature, appliance, temperature}`), `phrases` (des codes et leurs nombres, l'écran compose le texte), `bottleneck` et `bounds.gap` (`leave_min` moins la borne basse). Sans plan possible, `plan` est nul et `exits` liste `add_cook` (moins de quatre cuisiniers présents) puis `gap_5` (un écart d'enchaînement sous 5 minutes). Le plan et l'équipage se lisent en une requête. `404 plan_introuvable` quand la session n'a pas de plan à jour, `404 session_introuvable` hors du foyer.
- **Le lancement de la session** (voie Cuisiner S7, `api/plans.py`) : `POST /api/v1/cooking-sessions/{id}/starts` `{plan_version}` (`Idempotency-Key` obligatoire) relit les entrées de la session (`public.cuisiner_entrees_de_la_session`), recalcule la version du plan qu'elles donnent (`plan_version`, nulle si aucun calcul ne les lirait) et appelle `public.cuisiner_lance_la_session` : sous le verrou du foyer puis de la session, la session `ready` passe en cuisine à l'heure du serveur et son plan est copié dans `cook_step_state` ; corriger une recette ensuite ne change pas la cuisine. `200 {id, version, state, started_at}` et `ETag: "v<version>"`, aussi pour une session déjà lancée (son état actuel : deux téléphones ne lancent qu'une fois). `409 session_etat_incompatible` (avec `state`), `409 autre_session_en_cuisine` (avec l'`id` de la session du foyer en cuisine, en pause ou à ranger), `409 plan_perime` (le plan lu n'est pas le plan courant, ou le menu, l'équipage ou une recette a changé depuis), `409 recette_introuvable` (`recipe_ids`, quand une recette du menu n'existe plus), `409 aucun_plan`, `404 session_introuvable`.
- **La cuisine** (voie Cuisiner S8, `api/kitchen.py`) : `GET /api/v1/cooking-sessions/{id}/kitchen?cook_id=` rend l'écran d'un cuisinier, calculé par la base (`public.cuisiner_cuisine`) : sa carte en cours, ce qu'il attend, ses cartes d'avance, l'avancement, la fin prévue, les autres cuisiniers, les étapes des autres qu'il peut prendre (`others_todo`) et les minuteurs, avec `server_now` ; `finished` porte le bilan une fois la session cuite (`{real_min, planned_min, delta_min}`), nul avant et pour une session arrêtée ; `forced_finish` offre « Terminer quand même » (`{steps, recipe_ids}`, voir plus bas), nul sinon. Le cuisinier lu est celui de la personne, ou `cook_id`, un cuisinier sans compte qu'elle a ajouté (`403 geste_d_un_autre_compte` sinon) ; `404 session_introuvable` hors du foyer. L'écran la relit toutes les 3 s : `ETag` fort sur le corps sans `server_now`, `304`, `Cache-Control: no-store`. Chaque lecture, `304` compris, lance en tâche de fond le recalcul du plan qui attend (S13c : un geste qui défait le plan le met en file dans sa transaction), sans attendre la reprise de `pg_cron`.
- **« Fait »** (voie Cuisiner S8, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/gestures` `{key, kind: "done", target_id, cook_id?}` (`key`, l'identifiant du geste choisi par l'écran ; `Idempotency-Key` obligatoire ; aucun instant dans le corps, `at` est refusé) appelle `public.cuisiner_fait` : la carte en cours du cuisinier est faite à l'heure du serveur et les minuteurs qu'elle libère démarrent. `200 {kind: done, step_id, done_at, finished}`, un accusé : l'écran relit sa cuisine. Si c'était la dernière étape à finir, la session passe à ranger (`to_store`) et `finished` porte le bilan (« C'est cuit ! », `{real_min, planned_min, delta_min, proposals}`) ; il est nul sinon. Une session dont la dernière étape est un repos finit sans geste, à la fin de son minuteur (`pg_cron`, chaque minute). La même `key` renvoyée par la même personne rend le même accusé sans rien refaire. `409 etape_deja_prise` (l'étape d'un autre cuisinier) et `409 plan_perime` (une étape qui n'est pas la carte en cours) portent la cuisine à jour (`kitchen`, celle du `GET`) ; `409 session_etat_incompatible` (avec `state`) hors de la cuisson ; `409 identifiant_pris` (la `key` d'un autre geste) ; `403 geste_d_un_autre_compte` (la `key` d'une autre personne, ou un `cook_id` qui n'est pas le sien) ; `404 session_introuvable`.
- **Annuler un « Fait »** (voie Cuisiner S8, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/gesture-cancellations` `{key}` (la `key` du « Fait » ; `Idempotency-Key` obligatoire) appelle `public.cuisiner_annule_un_fait` : l'étape redevient à faire et les minuteurs des étapes qu'elle avait libérées s'arrêtent, sans limite de temps. `200 {step_id, cancelled_at}` ; une annulation rejouée rend le même accusé. `409 annulation_impossible` dès qu'une étape qui en dépend est finie ou donnée à un cuisinier, même pas commencée (critère 31), avec la cuisine à jour (`kitchen`, celle du cuisinier de l'étape s'il est le sien) ; `409 session_etat_incompatible` (avec `state`) hors de la cuisson ; `403 geste_d_un_autre_compte` (le « Fait » d'une autre personne) ; `404 geste_introuvable` (aucun « Fait » de la session sous cette `key`) ; `404 session_introuvable`. L'annulation ne se rejoue pas hors ligne.
- **Prendre une étape de l'autre** (voie Cuisiner S8, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/steps/{step_id}/claims` `{cook_id?, helped_cook_id}` (`Idempotency-Key` obligatoire) appelle `public.cuisiner_prend_une_etape` : une étape de `others_todo` (à faire, ses dépendances finies, pas la carte en cours de `helped_cook_id`) passe au cuisinier de la personne ou à `cook_id`. `200 {step_id}`, un accusé : l'écran relit sa cuisine ; une étape déjà à ce cuisinier rend le même accusé sans rien écrire. De deux prises simultanées, une seule l'obtient (critère 17). `409 etape_deja_prise` (faite, à un autre cuisinier, ou devenue la carte en cours) et `409 plan_perime` (inconnue, retirée, sans cuisinier, qui attend encore, ou `helped_cook_id` hors de la session) portent la cuisine à jour (`kitchen`) ; `409 session_etat_incompatible` (avec `state`) hors de la cuisson ; `403 geste_d_un_autre_compte` (un `cook_id` qui n'est pas le sien) ; `404 session_introuvable`. La prise ne se rejoue pas hors ligne.
- **« Terminer quand même »** (voie Cuisiner S12, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/forced-finishes` `{cooked: {recipe_id: boolean}}` (`Idempotency-Key` obligatoire) appelle `public.cuisiner_termine_quand_meme`, offert quand la cuisine rend `forced_finish` : il reste des étapes non finies, passées comprises (`steps`), et plus aucune n'est en cours, ni la carte d'un cuisinier ni un plat pas sorti. `cooked` répond pour chaque recette de `forced_finish.recipe_ids`, ni plus ni moins ; les recettes finies sont cuites, les retirées ne le sont pas. `200 {state, finished}` : `to_store` avec le bilan si une recette est cuite, `stopped` sans bilan sinon. Le placard n'est pas débité (il le sera avec l'arrêt). `409 terminer_impossible` (rien à terminer quand même) et `409 recettes_a_revoir` (des réponses qui ne sont pas celles des recettes à demander) portent la cuisine à jour (`kitchen`) ; `409 session_etat_incompatible` (avec `state`) hors de la cuisson, aussi pour le second de deux envois simultanés ; `404 session_introuvable`.
- **« Sorti » et « + 5 min »** (voie Cuisiner S9, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/gestures` `{key, kind: "out" | "plus5", target_id}` (`target_id`, l'identifiant d'un minuteur de `timers` ; ni `cook_id` ni `at`) appelle `public.cuisiner_geste_de_minuteur`, ouvert à tout membre du foyer : qui entend sonner sort le plat. « Sorti » arrête le minuteur et, pour celui d'une étape, finit l'étape et le geste de sortie que le plan lui ajoute, démarre ce qu'ils libèrent et peut finir la cuisine. « + 5 min » repousse la fin à 5 minutes après la plus tardive de sa fin et de maintenant. `200`, un accusé discriminé par `kind` : `{kind: out, timer_id, outcome, step_id, done_at, finished}` ou `{kind: plus5, timer_id, outcome, ends_at}` ; `outcome: already_done` (sans effet) quand un autre téléphone a devancé le geste, ou pour « + 5 min » sur un repos déjà fini. Mêmes règles de `key` que « Fait » ; `404 minuteur_introuvable` (pas un minuteur de la session) ; `409 session_etat_incompatible` (avec `state`) pour le minuteur d'une étape hors de la cuisson et de la pause ; un minuteur à la demande s'arrête même après la cuisine.
- **Minuteur à la demande** (voie Cuisiner S9, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/timers` `{id, minutes, label_code?}` (`id` choisi par l'écran, 1 à 600 minutes, `label_code` un code `^[a-z][a-z_]{0,39}$` ; `Idempotency-Key` obligatoire) appelle `public.cuisiner_lance_un_minuteur`, pendant la cuisson ou la pause. `201 {id, minutes, label_code, started_at, ends_at}` ; le même `id` relancé par la même personne rend le même minuteur. Il apparaît dans `timers` de la cuisine. `409 identifiant_pris` (l'`id` d'un autre minuteur), `409 session_etat_incompatible` (avec `state`), `409 trop_de_minuteurs` (10 en cours) ; `404 session_introuvable`.
- **« Passer » et « Pause »** (voie Cuisiner S10, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/gestures` `{key, kind: "skip", target_id, cook_id?}` appelle `public.cuisiner_passe` : une étape à faire du cuisinier, carte en cours ou suivante, que rien n'attend (`passable`), est remise à plus tard ; elle ne revient plus comme carte, la fin normale l'attend et « Terminer quand même » la nomme. `200 {kind: skip, step_id}`. `409 etape_non_passable` porte `needed_by` (`[{step_id, label_code, text, recipe_ids}]`, les étapes à faire qui l'attendent) et la cuisine à jour ; `409 etape_deja_prise` et `409 plan_perime` (une étape qui n'est plus à faire) aussi. `{key, kind: "pause"}` (ni `target_id` ni `cook_id`) appelle `public.cuisiner_met_en_pause`, ouvert à tout membre du foyer : la session passe en pause pour tout le monde, les minuteurs continuent. `200 {kind: pause, outcome, paused_at}` ; `outcome: already_done` si la session était déjà en pause, `paused_at` étant le début de cette pause. Mêmes règles de `key` que « Fait » ; `409 session_etat_incompatible` (avec `state`) hors de la cuisson.
- **« Reprendre »** (voie Cuisiner S10, `api/kitchen.py`) : `POST /api/v1/cooking-sessions/{id}/resumptions`, sans corps (`Idempotency-Key` obligatoire), appelle `public.cuisiner_reprend`, ouvert à tout membre du foyer : la pause se ferme, la session revient en cuisine et l'heure de fin prévue recule d'autant. `200 {state, finished}` : `state: to_store` et le bilan si la dernière étape a fini pendant la pause (un repos, à son minuteur), la cuisine finissant à l'heure de cette étape ; `state: cooking` sinon, et aussi, sans rien changer, pour une session déjà en cuisine. `409 session_etat_incompatible` (avec `state`) pour une session ni en pause ni en cuisine ; `404 session_introuvable`.
- **Départs, arrivées et pannes** (voie Cuisiner S11, `api/kitchen_crew.py`) : `POST /api/v1/cooking-sessions/{id}/cooks/{cook_id}/departures` et `…/arrivals`, sans corps, appellent `public.cuisiner_change_de_presence` ; `POST …/appliance-outages` `{appliance}` (1 à 40 caractères) appelle `public.cuisiner_signale_une_panne`. `Idempotency-Key` obligatoire ; ouverts à tout membre du foyer, pendant la cuisson ou la pause. `200 {cook_id, present, outcome, state}` (`state: paused` quand le dernier cuisinier part) et `200 {appliance, outcome}` ; `outcome: already_done` pour un geste déjà fait, sans rien changer. `404 cuisinier_introuvable`, `404 appareil_introuvable`, `409 cuisinier_hors_du_foyer` (l'arrivée d'un compte qui a quitté le foyer), `409 session_etat_incompatible` (avec `state`), `404 session_introuvable`. Ni étape ni minuteur ne changent : les entrées du plan changent, que le recalcul relit.
- **« Raté »** (voie Cuisiner S11, `api/kitchen_problems.py`) : `POST /api/v1/cooking-sessions/{id}/problems` `{key, kind: failed, step_id, choice: redo | drop}` appelle `public.cuisiner_signale_un_rate`. `Idempotency-Key` obligatoire, et `key` rend le geste rejouable comme « Fait » ; ouvert à tout membre du foyer, pendant la cuisson. `200 {step_id, choice, redo, dropped_recipe_ids, state, finished}` : `redo` nomme les étapes à refaire dans l'ordre du plan ; `drop` nomme les recettes retirées du menu, et `state` dit si la cuisine continue (`cooking`), passe à ranger (`to_store`, avec `finished`) ou s'arrête (`stopped`). `409 etape_pas_commencee`, `409 plan_perime`, `409 session_etat_incompatible` (avec `state`), `409 identifiant_pris`, `403 geste_d_un_autre_compte`, `404 session_introuvable`. Les 409 ne portent pas la cuisine : l'écran la relit.
- **Arrêter la session** (voie Cuisiner S12a2, `api/kitchen_stop.py`) : `GET /api/v1/cooking-sessions/{id}/stop-preview?not_cooked=` (répétable, 8 au plus) appelle `public.cuisiner_avant_l_arret` et rend `{recipes: [{recipe_id, started}], pantry}` : les recettes pas finies, dans l'ordre du menu, et si chacune est commencée (une étape finie, la carte d'un cuisinier, ou un minuteur au four) ; `pantry` (la forme de `storage-preview`) est ce que les recettes commencées parmi `not_cooked` ont pris au placard. Une recette pas commencée laisse ses ingrédients ; une recette retirée n'est pas demandée. `409 recettes_a_revoir` (avec `recipes`) si `not_cooked` nomme une recette qui n'est pas à demander. `POST /api/v1/cooking-sessions/{id}/stops` `{cooked: {recipe_id: boolean}, pantry_corrections, touch_pantry}` (`Idempotency-Key` obligatoire) recalcule la carte et ses retraits (comme ranger), puis appelle `public.cuisiner_arrete_la_session` dans sa propre transaction (réservée à `popote_api`) : la pause ouverte se ferme, le placard est débité, les cuites vont au rangement avec les recettes finies (`to_store` et le bilan), sans recette cuite la session est `stopped`, et les minuteurs encore en marche s'arrêtent. `200 {state, finished}`. `409 recettes_a_revoir` (avec `recipes` à jour) si `cooked` n'a pas exactement les recettes à demander ou qu'une recette a commencé depuis la lecture : rien n'est arrêté ; `422 correction_hors_carte`. Les deux : en `cooking` ou `paused`, sinon `409 session_etat_incompatible` (avec `state`), aussi pour le second de deux arrêts simultanés ; `404 session_introuvable`. Les recettes cuites ne sont pas débitées ici : ranger les débitera.
- **La fin de la cuisine** (voie Cuisiner S12c, `api/kitchen_end.py`) : chaque « + 5 min » sur le minuteur d'une étape compte 5 minutes de rallonge, ramenées aux parts écrites. Le bilan (`finished`) porte `proposals` (`[{recipe_id, step_rank, new_minutes}]`) : les étapes rallongées aux trois dernières sessions finies qui les ont faites, avec la durée du foyer plus la plus petite des trois rallonges. `POST /api/v1/cooking-sessions/{id}/duration-proposals` `{recipe_id, step_rank, accept}` appelle `public.cuisiner_decide_d_une_duree` : « Oui » fait de `new_minutes` la durée du foyer pour l'étape (la recette écrite ne change pas), « Non » ne change rien et la proposition attend trois nouvelles sessions rallongées. `200 {recipe_id, step_rank, accepted, minutes, outcome}`, `outcome: already_done` avec la première réponse si le foyer avait déjà répondu depuis la fin de la session ; `404 proposition_introuvable`. `POST …/thumbs` `{recipe_id, kind: up | down, reason?: never | not_now}` appelle `public.cuisiner_donne_un_pouce` : `up` « On aime », `down` + `never` « Plus jamais » (la préférence de `PUT /recipes/{id}/preference`, version avancée), `down` + `not_now` n'écrit rien ; `422` pour `down` sans `reason` ou `up` avec. `200 {recipe_id, preference}` ; `404 recette_introuvable` (pas au menu de la session). Les deux : `Idempotency-Key` obligatoire, tout membre du foyer, sur une session `to_store` ou `stored`, sinon `409 session_etat_incompatible` (avec `state`) ; `404 session_introuvable`.
- **Les gestes hors ligne** (voie Cuisiner S10b, `api/kitchen.py`) : la cuisine (`GET …/kitchen` et la `kitchen` d'un `409`) porte `sync_token`, qui signe `server_now` (à la milliseconde) pour la personne et la session : `base64url(contenu) + "." + base64url(HMAC-SHA256(clé, contenu))`, contenu `{s: session, p: personne, t: millisecondes}` ; il est exclu de l'`ETag`. Un geste fait sans réseau part plus tard sur la même route, avec `sync_token` (le dernier lu) et `elapsed_ms` (0 à 12 h, le temps écoulé depuis la lecture, mesuré par l'horloge monotone de l'appareil) : les deux ou aucun, sinon `422`. Le client ne donne jamais d'instant (`at` est refusé). L'heure de l'appui est `t + elapsed_ms` : ni plus de 2 s dans le futur, ni plus de 12 h après le jeton, ni plus vieille que 12 h, sinon `422 geste_hors_bornes` ; un jeton que la clé n'a pas signé, ou signé pour une autre session ou une autre personne, rend `422 jeton_de_synchro_invalide` (comparaison en temps constant ; l'ancienne clé lit encore pendant une rotation). Le geste passe alors par `public.cuisiner_geste_hors_ligne`, réservée à `popote_api` (`base.connexion()`) : la base revérifie les bornes et ajoute les siennes (`422 geste_hors_bornes`), puis le geste suit les mêmes règles, accusés et refus qu'en ligne, à l'heure de l'appui. Sans `POPOTE_SYNC_TOKEN_KEY`, `sync_token` est nul et tout geste hors ligne rend `422 jeton_de_synchro_invalide`.
- **Ranger** (voie Cuisiner C7, `api/rangement.py`) : `GET /api/v1/cooking-sessions/{id}/storage-preview?cooked_on=` rend `{version, cooked_on, to_eat_before: {fridge, freezer}, placements, warnings, pantry}` : au frigo, pour chacun, une barquette par déjeuner ou dîner prévu sans barquette d'ici la veille de la limite du frigo (deux sans rien de prévu), en alternant les recettes ; au congélateur, le reste ; une recette qui ne se congèle pas, ou dont on ne le sait pas, reste au frigo (`warnings` : `{kind: not_freezable, recipe_id, count, until}`) ; `pantry` : `{items: [{food_id, label, measure, before, after}], uncountable}`, ce que la session a pris au placard (grammes, ou pièces arrondies vers le bas sur la somme). `cooked_on` : aujourd'hui par défaut, trois jours en arrière au plus (`422 cuit_le_invalide`) ; `409 pesee_requise` (avec `recipe_ids`), `409 session_etat_incompatible` (avec `state`), `404 session_introuvable`. `POST /api/v1/cooking-sessions/{id}/storages` `{key, dressing_version, cooked_on, placements: [{recipe_id, person_id, fridge, freezer}], pantry_corrections: [{food_id, remaining}], touch_pantry}` (`Idempotency-Key` obligatoire) recalcule les barquettes et les retraits du placard du dressage lu, puis appelle `public.cuisiner_range_la_session` dans sa propre transaction (réservée à `popote_api`) : `200 {portion_ids}`, aussi pour une session déjà rangée, quelle que soit la `key` (« Tout ranger » deux fois range une fois, critère 20). `409 dressage_change` avec `dressing` (la vue du `GET …/dressing`) : rien n'est rangé (critère 38) ; `422 rangement_invalide` (chaque barquette une fois), `422 correction_hors_carte`, `422 cuit_le_invalide`, `422 barquette_invraisemblable` ; `409 pesee_requise`, `409 session_etat_incompatible`, `404 session_introuvable`. Une barquette d'une recette sans valeurs connues est rangée à zéro.
- **`POST /api/v1/me/reauthentication-codes`** (0.4bis S11) : sans corps ; `202 {code_request_id, expires_in_s,
  resend_after_s, message}` (le code part par mail après la réponse, à l'adresse de la session) ; `429 trop_de_requetes` +
  `Retry-After` (3 par 15 minutes) ; `401` ; `403` (garde d'origine, compte sans adresse) ; `503`. Sans `Idempotency-Key` (exemption écrite dans
  `tests/unit/test_posts_idempotents.py` : comptée et limitée par personne).
- **`POST /api/v1/me/reauthentication`** (0.4bis S11) : corps `{method: "email_code", code_request_id, code}` ou
  `{method: "passkey", credential}` (`extra="forbid"`, discriminant `method`, 16 Kio au plus pour la clé) ; `204` ;
  `403 preuve_incorrecte` (une seule réponse pour toute preuve refusée) ; `422` ; `429 trop_de_requetes` + `Retry-After` ;
  `503`. Sans `Idempotency-Key` (exemption écrite : poser de nouveau l'instant est idempotent). Le défi de la clé vient de
  `POST /me/passkey-challenges` `{purpose: "reauthentication"}` (`409 aucune_cle` sans clé). **`PUT /me/password` n'existe plus.**
  **`403 reauthentification_requise`** : rendu par la dépendance `exige_reauth` (`security/reauth.py`) à tout geste
  sensible dont `reauth_at` date de plus de 300 s (horloge `app.state.horloge`, avancée à la main par les tests) ;
  un `403` et non un `401` (session valide), le front ne se déconnecte que sur `401`. À déclarer sur la route avec
  `reponses_erreur(403)`. Détail : `docs/securite.md` § 4.7.
- **La session se lit au niveau du routeur `/api/v1`** (`api/v1.py`) : toute route qu'on y monte l'exige, sans
  que l'auteur de la route y pense. La dépendance `personne_connectee` (`security/session.py`) lit le cookie
  (`__Host-popote_session` ; en local le nom se règle par `POPOTE_SESSION_COOKIE_NAME`), en tire l'empreinte
  SHA-256 des 32 octets du jeton et appelle `session_courante` (0.4 T8 : elle refuse aussi un compte banni ou supprimé) ; elle rend la personne **et** le curseur de sa
  transaction (un seul emprunt au pool par requête, session et contexte personne dans la même transaction).
  Un cookie absent, mal formé, inconnu, échu, révoqué, au bout des 90 jours, d'une personne bannie ou
  supprimée rend le même `401 pas_de_session`, pour qu'on n'apprenne rien sur les jetons.
- **`WWW-Authenticate`** : la RFC 9110 § 15.5.2 exige un défi dans tout `401`. Aucun schéma enregistré ne décrit
  un cookie de session ; nous annonçons `WWW-Authenticate: Cookie realm="popote"`, un nom de schéma à nous
  (RFC 9110 § 11.1 : un `auth-scheme` est un `token`, enregistré ou non). Jamais `Basic`, `Digest` ou
  `Negotiate` : le navigateur ouvrirait une fenêtre de saisie, et `Bearer` promettrait un en-tête
  `Authorization` que personne n'envoie.
- **Sous `/api/v1/`, tout refus est un `401` tant qu'aucune session n'a été validée** (`errors._route_fermee`,
  état `session_validee` posé par `personne_connectee`). FastAPI lit le corps avant les dépendances et le
  routeur répond avant elles pour une adresse ou une méthode inconnue : sans cette règle, un JSON invalide
  rendait `422`, une méthode inconnue `405` avec `Allow`, une adresse inconnue `404`, et la présence d'une
  route se devinait sans session. Le `401` est celui de l'absence de session, sans `Allow` ; le journal
  garde la raison (`refus_405_avant_la_session`). Conséquence assumée : une méthode ou une adresse que le
  routeur n'a pas servie rend `401` même pour une personne connectée (la dépendance n'a pas tourné) ; un
  refus levé par une route qui a lu la session (`404` d'un objet, `422` d'un champ) garde son statut.
  `413` et `415` des middlewares précèdent encore le `401` : ils ne disent rien de la route (taille et type
  du corps, vus avant toute lecture). Hors local, tout passe d'abord par le relais (en-tête secret), et le
  contrat est publié ; ce dernier risque est accepté. La limite par adresse compte les refus avant la session.
- **Fermé par défaut, et prouvé** : `tests/unit/test_routes_fermees.py` énumère toutes les routes de
  l'application. Hors de la liste blanche écrite dans le test (`/api/healthz`, `/api/readyz`, et le contrat
  `/api/openapi.json` que FastAPI sert hors prod), chacune exige `personne_connectee`. Une route ajoutée sans
  session fait échouer ce test ; une route sous `/api/v1` l'a d'office, par le routeur.
- **Matrice d'autorisation** (`tests/authz/test_matrice.py`) : chaque route de `/api/v1`, énumérée sur l'application,
  est éprouvée avec trois acteurs : une personne de mon foyer, une personne d'un autre foyer, personne (sans
  session). Une route sans cas dans `MATRICE` fait échouer son test : la route nouvelle se déclare dans la matrice,
  avec ce que chaque acteur doit obtenir (`404` d'une ressource désignée d'un autre foyer, `401` sans session).
  Une route « de soi » comme `/me` rend à l'autre foyer sa propre fiche, jamais la mienne.
- **`GET /api/v1/me`** (`api/moi.py`) : `{"id", "email", "display_name", "household": {"id", "name"} | null}`.
  Contexte personne : `user_profile` et `household` passent par la RLS ; l'adresse vient de `mon_email()`
  (fonction `security definer`, migration 0134), car `authenticated` ne lit pas `auth.users`. Une personne sans
  profil rend `display_name` et `household` nuls. `Cache-Control: no-store`, `ETag` fort des octets rendus,
  `304` sur `If-None-Match` (`conditionnel.repond_ou_304`) : la lecture conditionnelle est faite par le client.
- **Modèles** : `schemas/base.py` donne `Entree` (`extra="forbid"`) et `Sortie`. Tout modèle de `schemas/`
  descend de l'une ou de l'autre, tout corps de requête descend d'`Entree` à toute profondeur
  (`tests/unit/test_modeles.py`).
- Les routes `/internal/*` (rappels, purges) n'acceptent ni cookie ni session : seulement une signature
  HMAC de la requête, avec horodatage (5 minutes de validité), clé propre à chaque environnement.
  - **Format** : `X-Popote-Signature: t=<secondes unix>,v1=<hex>`, avec `v1 = HMAC-SHA256(secret,
    "<t>.<MÉTHODE>.<chemin>.<sha256 hex du corps>")`. Le chemin est celui des **octets reçus** (`raw_path`),
    non décodé ; toute chaîne de requête est refusée (une route interne n'en prend pas) ; un écart d'horloge de
    plus de 300 s dans un sens ou l'autre est refusé ; plusieurs `v1` sont admis ; la comparaison se fait en temps
    constant sur des octets. Un instant ou un `v1` hors forme (signe, point, zéro de tête, chiffres non ASCII,
    majuscules), un champ autre que `t` et `v<n>` (les `v2`… d'une version future sont ignorés), un `t` ou plus
    de quatre `v1`, ou deux en-têtes `X-Popote-Signature` : refus. Un `?` final sans rien après ne se voit pas
    au niveau ASGI (`query_string` vide) : la signature couvre le chemin, donc rien n'est contournable.
  - **Tout refus est un `404`** `introuvable`, jamais `401` ou `403` : on ne révèle pas la route. Pour la même
    raison, une `405` (mauvaise méthode) ou une `422` (corps JSON invalide, lu par FastAPI avant les dépendances)
    qui précède la vérification se rend `404` ; la raison du refus (`signature_fausse`, `hors_fenetre`…) va au
    journal, jamais une valeur reçue (un avertissement au plus par minute et par motif, les autres en `info`).
    Un corps de mauvais type, signé, rend `422`.
  - **Corps** : la borne de 1 Mio (`limites.TailleMax`, qui lit le corps avant l'application) et l'exigence de
    `Content-Type: application/json` pour un corps (`limites.TypeJson`) valent aussi pour `/internal/*`, avant la
    vérification de signature : `413` et `415` ne disent rien de la route. La garde d'origine exempte `/internal/`
    comme le relais. Une déconnexion pendant la lecture du corps rend `404`, sans erreur. Journal : `warning`
    pour une signature fausse, périmée ou une clé absente ; `info` pour le reste.
  - **Fermé par défaut** : `POPOTE_INTERNAL_SECRET` est facultatif pour l'instant. Sans lui, toute route interne
    répond `404`, même bien signée, et le démarrage journalise un avertissement. Posé, il fait 32 caractères ASCII
    au moins, sans retour à la ligne final (sinon l'application ne démarre pas, ou la base ne signera pas la
    même chose) ; `internal_secret`, `internal_secret_precedent` et `relay_secret` sont trois valeurs distinctes
    (le Worker du relais connaît la dernière). **Rotation** : le nouveau secret va dans
    `POPOTE_INTERNAL_SECRET`, l'ancien dans `POPOTE_INTERNAL_SECRET_PRECEDENT` (les deux sont acceptés), puis on
    retire l'ancien une fois les appelants à jour.
  - **Une dépendance sur le routeur** (`api/internes.py`, `nouveau_routeur()`), pas route par route : une route
    ajoutée à ce routeur ne peut pas y échapper. Un test énumère toutes les routes de l'application sous
    `/internal` et échoue si l'une n'a pas la dépendance. `relais.EXEMPTIONS = ("/internal/",)` : `/internal` et
    `/internalx` restent derrière le relais.
  - **Toute route interne est idempotente par construction.** La signature ne se consomme pas : une requête
    interceptée se rejoue pendant 300 s, et un appelant sans réponse renvoie la sienne. Une route interne ne
    change donc rien de plus la seconde fois (clé naturelle, `upsert`, purge qui retrouve la même chose).
  - **Hors du contrat OpenAPI** (`include_in_schema=False`), comme les routes de preuve : elles ne passent pas par
    le relais, ne sont pas publiques, n'ont pas de client généré, et leurs changements ne cassent personne que
    nous ne maîtrisons pas ; le garde de rupture (`oasdiff`) sert l'API que le front consomme. Leurs règles sont
    ici et dans `api/internes.py`, leurs tests dans `tests/unit/test_internes.py`.
  - Outil : `ops/signe_interne.py` signe une requête (secret lu dans l'environnement, jamais en argument).
    Comment `pg_cron` signera : [`exploitation.md`](exploitation.md).
- Les modèles d'entrée refusent les champs inconnus (`extra="forbid"`) ; les modèles de sortie ne listent que
  les champs à montrer.
- Pas de CORS : une seule origine. Une écriture dont l'`Origin` n'est pas celle de l'environnement est refusée ;
  sur l'essai, la liste admet aussi le motif des adresses d'aperçu.
- **Garde d'origine** (`security/origine.py`, dépendance de l'application entière : une route d'écriture
  future est gardée sans y penser). Sur toute méthode qui n'est pas `GET`, `HEAD` ou `OPTIONS` (une méthode inattendue est donc gardée), trois preuves, toutes exigées, sinon
  `403 origine_refusee` (un seul message, pour ne pas dire laquelle manque) :
  1. `Origin` est exactement l'une des origines de l'environnement (`Settings.origines` : prod
     `https://notre-popote.fr` ; essai `https://essai.notre-popote.fr` ; local `http://localhost:5173` et
     `http://127.0.0.1:5173`) ; absente, `null` ou en double, elle est refusée ;
  2. `Sec-Fetch-Site`, s'il est présent, vaut `same-origin` (le navigateur le pose, la page ne peut pas le
     modifier) ;
  3. `X-Popote-Client: web` (une requête inter-sites « simple », comme un formulaire, ne peut pas poser
     d'en-tête personnalisé sans demande préalable que l'API ne permet pas).
  La poignée de main d'un websocket est gardée aussi (un `GET` avec cookie est détournable depuis un site
  tiers) : `Origin` et `Sec-Fetch-Site` y sont exigés, mais pas `X-Popote-Client`, qu'un navigateur ne peut pas
  poser sur un websocket ; le refus ferme la poignée de main (code 1008, vu comme un `403`).
  Les routes `/internal/*` en sont exemptées : sans cookie ni navigateur, leur signature HMAC les garde.
  Le relais Cloudflare retransmet ces trois en-têtes tels quels (il copie ceux de la requête et n'écrase que
  `Host`, `X-Popote-Relais` et `X-Popote-IP`).
  **Les aperçus de fusion** (essai seulement) : `POPOTE_APERCU_COMPTE` donne le sous-domaine `workers.dev` du
  compte Cloudflare ; l'origine admise est alors `https://<préfixe>-popote-web-essai.<compte>.workers.dev`
  (format des « Preview URLs » de Cloudflare Workers : `<préfixe>-<nom du Worker>.<sous-domaine>.workers.dev`,
  préfixe = alias ou empreinte de version, étiquette de 63 caractères au plus). Le nom du Worker et le compte
  sont écrits en entier dans le motif : le Worker homonyme d'un autre compte ne passe pas. La variable est
  refusée au démarrage hors de l'essai (la prod n'a pas d'aperçu), et sans elle aucun aperçu n'est admis.
  **Ce que cela protège** : la falsification de requête depuis un navigateur (CSRF), c'est-à-dire un site
  tiers qui fait écrire le navigateur d'une personne connectée avec son cookie. **Ce que cela ne protège pas** :
  un client hors navigateur (curl, un script, un programme) écrit les trois en-têtes à la main. Ce client
  n'est arrêté que par la session (`401`), le secret du relais et les limites ; la garde d'origine n'est
  pas une authentification. Une erreur de corps (`422`, JSON mal formé) précède la garde : elle ne change rien.

## 3.11 Suivi

- En-tête `traceparent` (W3C Trace Context niveau 1, Recommandation du 23/11/2021, § 3.2) lu, et son `trace-id`
  repris ; journaux JSON sur la sortie standard, avec l'identifiant de trace ; aucune donnée personnelle dans les
  journaux (pas de montant, pas de prénom, pas d'e-mail en clair).
- `traceparent` valide : version `00` de 55 caractères exactement, ou version inconnue (`01` à `fe`) d'au moins 55
  caractères dont la suite commence par `-` ; `trace-id` 32 et `parent-id` 16 chiffres hexadécimaux **minuscules**,
  non nuls ; drapeaux sur 2 chiffres. Version `ff`, majuscule, mauvaise longueur, tout à zéro, deux lignes
  `traceparent`, plus de 512 caractères : l'en-tête est **ignoré** et une trace neuve commence. Le `span-id` est
  toujours celui de la requête (neuf), jamais le `parent-id` reçu ; `tracestate` n'est pas interprété. Pas de SDK
  OpenTelemetry à cette étape : le format est le sien, l'export viendra avec D4.
- Journaux : une ligne = un objet JSON (`ts`, `level`, `logger`, `msg`, `request_id`, `trace_id`, `span_id`).
  L'accès n'écrit que le gabarit de la route (jamais le chemin brut, la requête, l'IP, l'agent utilisateur). Aucune exception n'est
  écrite par son message, quel que soit son type (il peut recopier une valeur) : seulement son type et sa pile ;
  pour `psycopg.Error`, en plus `sqlstate`, contrainte, table. La forme exacte d'une ligne :
  [`exploitation.md`](exploitation.md) § 10.
- `suivi.signale(exc, request_id)` : la prise du suivi hébergé (D4), sans effet ; elle ne fait jamais échouer
  la réponse d'une 500.
- `/api/healthz` (le processus vit ; rend aussi `version`, le SHA du commit de l'image) et `/api/readyz` (la base répond), publics et sans donnée. Le réveil
  quotidien de chaque projet Supabase (prod et essai) passe par une vraie requête de l'API sur `/api/readyz`.
  La sonde ouvre une transaction, prend le rôle `authenticated` (`set local role`, car `popote_api` n'a aucun
  droit sur les tables) et lit une ligne de `public.instance_setting` : table de référence lisible sans foyer,
  semée par la migration 0009. Une table sans ligne lisible vaut « base indisponible ». Aucune donnée n'est rendue
  ni journalisée ; le résultat reste en cache 5 s, et connexion plus requête tiennent en 3 s.
