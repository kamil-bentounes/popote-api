# Preuves sur Enable Banking (plan Budget, K0)

Ce document répond aux inconnues du plan d'API Budget avant le code qui en dépend. Il ne contient que des noms
de champs, des valeurs d'énumération et des nombres : jamais un libellé, un IBAN, un `uid`, un jeton, un `code`
ni un `state`. Les sections « Relevé » sont écrites par `ops/banque_essai.py`, les sections « Preuve » par
`ops/preuve_banque.py` ; les autres se tiennent à la main.

## Produire les relevés

La clé privée de l'application se copie dans le presse-papiers de Windows ; le script le vide ensuite. Les
identifiants d'application sont des UUID, pas des secrets.

```bash
uv run python ops/banque_essai.py --a-blanc --bac-a-sable --application-id <uuid>   # dit ce qu'il ferait
uv run python ops/banque_essai.py --bac-a-sable --application-id <uuid> [--avec-refus]
uv run python ops/banque_essai.py --reel --application-id <uuid>
```

`--bac-a-sable` demande de coller l'adresse où le navigateur atterrit après l'accord chez le « Mock ASPSP ».
`--reel` (application PRODUCTION restreinte) n'appelle que `GET /application` et `GET /aspsps?country=FR` et
écrit aussi `tests/fixtures/banque/aspsps_fr.json` (noms publics de banques).

## Ce que le contrat publié dit déjà

Contrat lu le 2026-12-01 : `https://enablebanking.com/docs/api/reference/enablebanking-api.yaml`, version
`1.0.0-0e1a1bdd` (le plan citait `1.0.0-d18bda50` : le contrat a bougé, K2 doit copier celle-ci).

| Inconnue | Ce que le contrat dit | Reste à relever par l'essai |
|---|---|---|
| N12 compte sans `uid` | `uid` est facultatif dans `AccountResource`, le compte que rend `POST /sessions` (absent pour un compte bloqué ou clos) ; il n'est obligatoire que dans `SessionAccount` (`GET /sessions/{id}`, `accounts_data`) | une session du Mock ou d'une banque réelle avec un compte sans `uid` (le script compte `comptes_sans_uid` sur la réponse de `POST /sessions`) ; K2 tolère l'absence et n'offre jamais ce compte |
| N14 ajouter un compte à un consentement | `StartAuthorizationRequest` n'a aucun paramètre de session : un compte de plus passe par un nouvel accord (D39) ; `Access.accounts` (comptes demandés) et `psu_id` se posent à ce nouvel accord | rien : le repli du plan est la règle |
| N4 types de solde | énumération `BalanceStatus` : `CLAV CLBD FWAV INFO ITAV ITBD OPAV OPBD PRCD OTHR VALU XPCD` | les types réellement rendus par le Mock (K0) et par la banque du propriétaire (K9) |
| N6 date | `booking_date`, `value_date`, `transaction_date` sont facultatives ; `transaction_id` existe désormais à côté de `entry_reference` | la présence de `booking_date` chez le Mock |
| N5 pages | `continuation_key` facultative, taille de page non documentée | la taille chez le Mock |
| N7 débit | `ErrorResponse` porte `error` ; `ASPSP_RATE_LIMIT_EXCEEDED` figure dans `ErrorCode` (le `429` est en partie documenté) ; un `429` sans `error` n'est pas exclu | non provocable : relevé à K9 si une banque le rend |
| N9 conservation | la déclaration de confidentialité d'Enable Banking (`/privacy-policy`) est une page rendue par JavaScript : non lue ici | geste G5 du propriétaire (lecture, ou mail à `info@enablebanking.com`) |
| N8 compte joint, N10 adresses de retour | non documenté | N10 : G2 ; N8 : K9 |
| N15 libellé d'un virement sortant | non documenté | K9, avec le compte du propriétaire, en nombres seulement |

Historique : le script demande `transactions_extended_history = false` (défaut du contrat : vrai, avec une SCA de plus au-delà de 90 jours) ; K5 fait de même et lit à partir de J-90.

Valeurs de repli, si la réponse est défavorable : celles du plan (tableau des inconnues de K0), inchangées.

## Relevé : bac à sable

<!-- essai:bac-a-sable:debut -->
Pas encore relevé : `ops/banque_essai.py --bac-a-sable` n'a pas été lancé (geste du propriétaire G1, G2 a).
<!-- essai:bac-a-sable:fin -->

## Relevé : application de production restreinte

<!-- essai:reel:debut -->
Pas encore relevé : `ops/banque_essai.py --reel` n'a pas été lancé (geste du propriétaire G1, G2 b ou c, G3).
<!-- essai:reel:fin -->

## La preuve de bout en bout (K9)

Une fois le parcours joué dans l'appli de l'essai (accord, choix des comptes, première lecture, lectures du
soir), `ops/preuve_banque.py` relève en nombres ce que les lectures du foyer d'essai ont laissé en base, dans une
transaction en lecture seule, avant l'effacement (`docs/exploitation.md`, « Effacer la preuve réelle de la
banque »). Le DSN et le secret interne ne se lisent que dans l'environnement ; la base est l'essai (`ESSAI_REF`)
ou un hôte local, la prod est refusée en dur.

```bash
POPOTE_PREUVE_DSN='postgresql://postgres.<réf>:…@<pooler>:5432/postgres' ESSAI_REF=<réf de l'essai> \
  uv run python ops/preuve_banque.py --bac-a-sable <foyer> --a-blanc          # affiche, n'écrit rien
POPOTE_PREUVE_DSN=… ESSAI_REF=… POPOTE_INTERNAL_SECRET=… \
  uv run python ops/preuve_banque.py --reel <foyer> --n15 --passe https://<API de l'essai>
```

`--passe` lance d'abord une passe des lectures planifiées signée, comme le réveil, et la chronomètre : sur un
conteneur endormi, c'est le démarrage à froid de la lecture du soir ; au-delà de 18 s, le relevé s'écrit et la
sortie vaut `1`. `--n15` demande sans écho le nom du compte destinataire tel que la banque l'écrit (au moins
3 caractères) : seuls les deux comptes s'écrivent, jamais le nom ni un libellé. Codes de sortie : `0` relevé ;
`1` aucun consentement dans le foyer, ou passe trop lente ; `2` usage, garde-fou, réponse inattendue de la
passe, valeur refusée (forme d'IBAN, texte libre) ou erreur de la base (son code seul).

| Relevé | Sens | Inconnue, et ce qu'on en fait |
|---|---|---|
| `consentements_joints`, `consentements_perso` | les consentements du foyer, révoqués compris | K9 : le parcours perso est joué ; le joint dépend de N8 |
| `lectures_<issue>` | les lectures par issue (`ok`, `partial`, `unreachable`, `rate_limited`, `lost_access`, `failed`) | K9 ; `partial` : N5 ; `rate_limited` : N13 |
| `lecture_p50_ms`, `lecture_p95_ms` | la durée des lectures abouties (`ok`, `partial`) | C5 : une lecture est coupée à 12 s (`DUREE_MAX_S`) ; un p95 qui s'en approche laisse des lectures coupées et une seule par passe de 18 s |
| `en_tetes_psu_exiges` | les en-têtes `Psu-*` que la banque exige | N3 : une liste que Popote ne sait pas fournir, aucun en-tête (D8) |
| `types_de_solde` | les types de solde rendus | N4 : ordre de préférence D5, sinon « lu sans solde » |
| `pages_max` | le plus de pages d'une lecture | N5 : la boucle reste bornée à 8 pages |
| `operations_gardees`, `operations_sans_date` | les opérations rangées, et celles sans `booking_date` | N6 : chaîne de repli D5 |
| `en_attente_max_par_lecture` | le plus d'opérations en attente d'une lecture | K9 : relues plus tard |
| `joint_lu` | une lecture aboutie du joint | N8 : faux si la banque refuse de lier le compte joint |
| `requetes_sans_psu_max_par_lecture` | le plus de requêtes d'une lecture sans la personne | N13 : le coût réservé (le solde et une page) |
| `requetes_24h_jusqu_au_premier_429` | les requêtes sans la personne des 24 h qui finissent au premier `429` (absent sans `429`) | N13 : sans `429`, le plafond de D7 (4 par 24 h) reste |
| `virements_sortants_perso`, `dont_nomment_le_joint` | les débits perso qui ressemblent à un virement (`VIR`, `VIREMENT`), et ceux dont le libellé porte le nom | N15 : si le second est nul, le virement perso vers joint se reconnaît sans le nom (C15c) |
| `passe_ms` | la durée d'une passe signée, de l'appel à la réponse | C5 : moins de 18 s exigé |

Une mesure sans valeur (aucune lecture aboutie, aucun `429`) ne s'écrit pas.

## Preuve : bac à sable

<!-- preuve:bac-a-sable:debut -->
Pas encore relevé : `ops/preuve_banque.py --bac-a-sable` n'a pas été lancé (gestes du propriétaire G3, G6).
<!-- preuve:bac-a-sable:fin -->

## Preuve : réelle

<!-- preuve:reel:debut -->
Pas encore relevé : `ops/preuve_banque.py --reel` n'a pas été lancé (gestes du propriétaire G3, G6, puis G7).
<!-- preuve:reel:fin -->
