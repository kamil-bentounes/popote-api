# État de l'API (14/12/2026)

Court par choix : le détail est dans les documents cités.

## Le socle (étapes 0.2 à 0.4ter)

- **HTTP** : `problem+json`, journal JSON et trace W3C, limites de taille, de type et de délai, débit par adresse puis
  par personne, `Idempotency-Key`, `ETag`, pagination par curseur, contrat `openapi.json` gardé en CI
  ([`normes-api.md`](normes-api.md)).
- **Base** : deux pools (`popote_api`, `popote_internal`) par Supavisor, contextes personne et service, migrations
  appliquées sur l'essai par la CI (`migre-essai`) avant le déploiement ([`exploitation.md`](exploitation.md) § 5.3).
- **Connexion sans mot de passe** (0.4bis) : code par mail (Scaleway TEM), clés d'accès, invitation par mail,
  appareils, réauthentification, suppression du compte ; plus aucun mot de passe lu ni vérifié. Ce qui est accepté et
  la grille ASVS : [`securite.md`](securite.md) § 4.
- **Le foyer** (0.4ter) : rôles, départ et retrait d'une personne, export de ses données, nouveau lien d'invitation.

## Les preuves de 0.2 ([`preuves-0.2.md`](preuves-0.2.md))

Six sur six faites : clés historiques coupées puis réactivées, mot de passe de GoTrue coupé sans perdre son
administration (15/12/2026 ; l'API de l'essai a sa clé secrète dédiée), réveil (l'essai n'a jamais été mis en
pause), Supavisor, relais, démarrage à froid (5 à 7 s ; D1 bis : pas d'instance allumée en permanence), sauvegarde et
restauration.

## Les mondes

Aujourd'hui, Semaine et Frigo, Cuisiner, Budget (cœur et banque), réglages du foyer, assistant et notifications push
ont leurs routes ; leurs preuves de bout en bout et en 100 ms sont dans [`preuves-0.2.md`](preuves-0.2.md), leurs
règles dans [`budget.md`](budget.md), [`ia.md`](ia.md) et [`securite.md`](securite.md).

## « Foyer et réglages » (plan api-foyer-reglages)

Fait : les réglages et leur état en une lecture (`GET /me/settings`), la cuisine, les objectifs et ceux de l'autre, la
couleur, les signalements, l'export et l'effacement, appliquer un réglage validé et régler en parlant, la carte
« Popote et moi », « Ce que j'ai retenu » avec les faits et les habitudes, « Tout oublier de moi », et « Ce que je sais
de toi » (`GET /me/popote-knows`). Preuves : la matrice (`tests/authz/`), les interblocages, les sorties préfixées, et
les critères qui passent par l'assistant ([`preuves-0.2.md`](preuves-0.2.md), « Foyer et réglages » G24). Revue
adverse faite (15/12) : l'effacement emporte aussi les faits et les habitudes de la personne, désormais prouvé.

## Le parcours « Entrer » (popote-web)

Revue « œil frais » faite (E8, popote-web #523), et ses deux décisions livrées : l'appareil retient qu'il connaît une
clé (« Content de te revoir » après réouverture) ; une session fermée ailleurs rend `401 session_fermee`, et le front
affiche « Cet appareil a été déconnecté » (#1047, popote-web #531). La réponse perdue de `DELETE /me` (E8 n° 11),
rejouée avec le même cookie, rend `401 compte_supprime` (« Ce compte a été supprimé. », migration 0606) ; l'écran du
front reste à brancher sur ce code.

## Ce qui attend Kamil

1. **D4**, le suivi des erreurs : branché sur Sentry (`suivi.py`), éteint tant que `POPOTE_SENTRY_DSN` n'est pas posé
   sur le conteneur (`docs/exploitation.md`, « Le suivi des erreurs »).
2. Le jeton de gestion de Supabase pour la preuve 1, puis la clé TEM de la prod avant la bascule (sans mail, plus de
   première connexion).
3. Sur une copie de la prod, la répétition de l'index de la couleur (0303) ; le p95 de l'écran des réglages est
   mesuré sur l'essai (19,7 ms, [`preuves-0.2.md`](preuves-0.2.md)).
4. Rejouer dans Playwright, au premier domaine de 0.5, la connexion par code, par clé, l'invitation par mail et les
   appareils, sur l'essai (`ops/parcours_sans_mot_de_passe.py` en donne la version API).
5. Les neuf notifications du Budget sur son téléphone (`ops/demontre_les_pushs_budget.py`), et le parcours sans mot
   de passe (`ops/parcours_sans_mot_de_passe.py`) ; les charges k6 sont passées sur l'essai le 15/12 (« Les relevés
   sur l'essai », [`preuves-0.2.md`](preuves-0.2.md)).
6. Trancher le plafond de refus du code de connexion sur le compte entier : 20 par jour aujourd'hui, 5 pour les ≈ 0,2 %
   visés par 0.4bis (`docs/securite.md`, #1041).

## Après la bascule

Contractions (J+2, [`exploitation.md`](exploitation.md) § 11) : hachages d'`auth.users` et `password_set`, fonctions de
créneaux de 0138, verrouillage de Supabase Auth ; `execute` de `PUBLIC` sur les fonctions de déclencheur et rôle de
lecture de la sauvegarde (0.7).
