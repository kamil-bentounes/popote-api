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

Cinq sur six faites : réveil (l'essai n'a jamais été mis en pause), Supavisor, relais, démarrage à froid (5 à 7 s ;
D1 bis : pas d'instance allumée en permanence), sauvegarde et restauration. La preuve 1 (clés historiques) attend le
jeton de gestion de Supabase.

## Les mondes

Aujourd'hui, Semaine et Frigo, Cuisiner, Budget (cœur et banque), réglages du foyer, assistant et notifications push
ont leurs routes ; leurs preuves de bout en bout et en 100 ms sont dans [`preuves-0.2.md`](preuves-0.2.md), leurs
règles dans [`budget.md`](budget.md), [`ia.md`](ia.md) et [`securite.md`](securite.md).

## Le parcours « Entrer » (popote-web)

Revue « œil frais » faite (E8) : ses corrections sont dans popote-web #523. Deux points attendent une décision. Le
premier : retenir sur l'appareil qu'il connaît une clé, pour « Content de te revoir » après réouverture. Le second :
distinguer, par un `code` de la `401`, une session fermée ailleurs d'une session expirée.

## Ce qui attend Kamil

1. **D4**, le suivi des erreurs : `suivi.signale` reste une prise sans effet.
2. Le jeton de gestion de Supabase pour la preuve 1, puis la clé TEM de la prod avant la bascule (sans mail, plus de
   première connexion).
3. Rejouer dans Playwright, au premier domaine de 0.5, la connexion par code, par clé, l'invitation par mail et les
   appareils, sur l'essai (`ops/parcours_sans_mot_de_passe.py` en donne la version API).

## Après la bascule

Contractions (J+2, [`exploitation.md`](exploitation.md) § 11) : hachages d'`auth.users` et `password_set`, fonctions de
créneaux de 0138, verrouillage de Supabase Auth ; `execute` de `PUBLIC` sur les fonctions de déclencheur et rôle de
lecture de la sauvegarde (0.7).
