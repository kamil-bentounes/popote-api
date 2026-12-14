# Preuves sur Enable Banking (plan Budget, K0)

Ce document répond aux inconnues du plan d'API Budget avant le code qui en dépend. Il ne contient que des noms
de champs, des valeurs d'énumération et des nombres : jamais un libellé, un IBAN, un `uid`, un jeton, un `code`
ni un `state`. Les sections « Relevé » sont écrites par `ops/banque_essai.py`, les sections « Preuve » par
`ops/preuve_banque.py` ; les autres se tiennent à la main.

## Produire les relevés

La clé privée de l'application se copie dans le presse-papiers de Windows ; le script le vide ensuite. Si elle
est enregistrée sur le poste, `--cle <fichier>` la lit à la place (fichier à soi, `chmod 600` exigé). Les
identifiants d'application sont des UUID, pas des secrets.

```bash
uv run python ops/banque_essai.py --a-blanc --bac-a-sable --application-id <uuid>   # dit ce qu'il ferait
uv run python ops/banque_essai.py --bac-a-sable --application-id <uuid> [--avec-refus]
uv run python ops/banque_essai.py --reel --application-id <uuid> [--cle ~/.config/popote/banque/<uuid>.pem]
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
Relevé le 2026-12-14.

| Inconnue | Relevé | Valeur |
|---|---|---|
| contrat | `champs_de_l_application` | active, countries, description, environment, kid, name, redirect_urls, services |
| contrat | `application_active` | oui |
| contrat | `adresses_de_retour_enregistrees` | 1 |
| contrat | `pays_de_l_application` | AT, BE, BG, CY, DE, DK, EE, ES, FI, FR, GR, HR, HU, IE, IS, IT, LI, LT, LU, LV, MT, NL, NO, PL, PT, RO, SE, SI, SK |
| contrat | `services_de_l_application` | AIS, PIS |
| N3 | `en_tetes_psu_requis_du_mock` | aucun |
| contrat | `validite_maximale_du_mock_s` | 15552000 |
| N2 | `parametres_du_retour_accepte` | code, state |
| contrat | `champs_de_la_session` | access, accounts, aspsp, psu_type, session_id |
| contrat | `champs_d_un_compte_de_session` | account_id, account_servicer, all_account_ids, cash_account_type, credit_limit, currency, details, identification_hash, identification_hashes, legal_age, name, postal_address, product, psu_status, uid, usage |
| N12 | `comptes_dans_la_session` | 1 |
| N12 | `comptes_sans_uid` | 0 |
| N2 | `statut_du_rejeu_du_code` | 422 |
| N2 | `erreur_du_rejeu_du_code` | ALREADY_AUTHORIZED |
| contrat | `champs_du_detail_de_session` | access, accounts, accounts_data, aspsp, authorized, closed, created, psu_id_hash, psu_type, status |
| contrat | `statut_de_session` | AUTHORIZED |
| N4 | `types_de_solde_compte_0` | ITAV, ITBD, OTHR |
| N5 | `taille_des_pages_compte_0` | p100, p100, p100 |
| N5 | `suite_apres_la_derniere_page_compte_0` | oui |
| N6 | `operations_sans_booking_date_compte_0` | 0 |
| N6 | `operations_booked_sans_entry_reference_compte_0` | 0 |
| contrat | `statuts_d_operation_vus_compte_0` | BOOK |
| N13 | `requetes_de_donnees_faites` | 6 |
| N13 | `limite_atteinte` | non |
| N13 | `code_du_premier_refus` | aucun |
| N13 | `lectures_reussies_apres_les_pages_compte_0` | 2 |
| N2 | `parametres_du_retour_refuse` | error, error_description, state |
| N2 | `valeur_de_error_au_refus` | access_denied |
<!-- essai:bac-a-sable:fin -->

Ce que le relevé du 14/12 apprend :

- **la liste des banques** : sans pays, celle du bac à sable dépasse 1 Mio et le premier lancement s'est arrêté
  (« réponse trop grosse »). Le script cherche désormais le Mock ASPSP dans la liste de France (il existe dans
  chaque pays). Le client de l'appli ne lit que la liste d'un pays, sous sa borne à elle
  (`OCTETS_MAX_LISTE_DE_BANQUES`, 8 Mio ; 1 Mio pour les autres réponses) ; `octets_de_la_liste_fr`, relevé
  par les deux parcours, en mesure la marge ;
- **N2** : le rejeu du code rend `422 ALREADY_AUTHORIZED` ; le client le range sur son code (`CodeRefuse`),
  quel que soit le statut. Le faux d'Enable Banking rend désormais ce `422`. `access_denied` au refus est lu
  par le retour comme un accord refusé ;
- **N4** : `ITBD` est rendu ; il est le premier de l'ordre de préférence ;
- **N5** : pages de 100, et encore une suite après la troisième : la lecture de l'appli s'arrête à 8 pages
  (`PAGES_MAX`) et finit en `partial`.

## Relevé : application de production restreinte

<!-- essai:reel:debut -->
Relevé le 2026-12-14.

| Inconnue | Relevé | Valeur |
|---|---|---|
| contrat | `champs_de_l_application` | active, countries, description, environment, kid, name, redirect_urls, services |
| contrat | `application_active` | oui |
| contrat | `adresses_de_retour_enregistrees` | 1 |
| contrat | `pays_de_l_application` | AT, BE, BG, CY, DE, DK, EE, ES, FI, FR, GR, HR, HU, IE, IS, IT, LI, LT, LU, LV, MT, NL, NO, PL, PT, RO, SE, SI, SK |
| contrat | `services_de_l_application` | AIS |
| contrat | `octets_de_la_liste_fr` | 49076 |
| N1 | `banques_de_france` | 132 |
| N3 | `banques_avec_en_tetes_psu_requis` | 8 |
| N3 | `en_tetes_psu_vus` | psu-ip-address, psu-user-agent |
| contrat | `validite_maximale_du_consentement_min_s` | 7776000 |
| contrat | `validite_maximale_du_consentement_max_s` | 15552000 |
| N1 | `entrees_credit_agricole` | 40 |
| N1 | `groupes_distincts_credit_agricole` | 0 |
| N1 | `entrees_caisse_d_epargne` | 15 |
| N1 | `groupes_distincts_caisse_d_epargne` | 0 |
| N1 | `entrees_banque_populaire` | 13 |
| N1 | `groupes_distincts_banque_populaire` | 0 |
<!-- essai:reel:fin -->

Ce que le relevé réel du 14/12 apprend (application « Popote essai », clé lue par `--cle`) :

- **N1** : une entrée par caisse (40 pour le Crédit Agricole, dont « Crédit Agricole de Provence Côtes
  d'Azur » ; 15 Caisse d'Épargne ; 13 Banque Populaire), et **aucune n'a de `group`**. L'annuaire montre donc
  chaque caisse à la racine, sans l'étape « Et ta caisse ? » (`entities_count` vaut 1) ; la recherche
  (« provence ») la trouve. C'est le repli prévu par le plan, sans code à changer ;
- **N3** : 8 banques sur 132 exigent `psu-ip-address` et `psu-user-agent` ; aucune caisse de ces trois groupes.
  Les lectures en présence de la personne les transmettent déjà ;
- **contrat** : consentement de 90 jours au moins et 180 au plus ; la liste de France pèse 49 076 octets, loin
  de la borne de l'appli (8 Mio) ; une seule adresse de retour enregistrée, service `AIS` seul.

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
