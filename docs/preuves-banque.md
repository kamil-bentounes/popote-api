# Preuves sur Enable Banking (plan Budget, K0)

Ce document répond aux inconnues du plan d'API Budget avant le code qui en dépend. Il ne contient que des noms
de champs, des valeurs d'énumération et des nombres : jamais un libellé, un IBAN, un `uid`, un jeton, un `code`
ni un `state`. Les sections « Relevé » sont écrites par `ops/banque_essai.py` ; les autres se tiennent à la main.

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
