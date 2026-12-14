# AIPD : les photos et le son lus par un modèle

Structure de la méthode PIA de la CNIL (contexte, principes fondamentaux, risques, validation), qui couvre le
contenu minimal de l'article 35 § 7 du RGPD. Même cadre que [l'analyse de la banque](aipd-budget-banque.md).

| Champ | Valeur |
|---|---|
| Traitement | envoyer à un modèle de langage la photo d'une étiquette, d'un ticket, du frigo ou d'une recette, le son d'une dictée, et le texte d'une réponse que Popote dit à voix haute |
| Rôle | responsable de traitement : le propriétaire de Popote (foyer de deux personnes). Pas de DPO. |
| Version et date | 0.1, 2026-12-14 (tâche J11 du socle 0.6, part écrite) |
| Auteur | l'agent de la tâche J11, pour le propriétaire |
| Avis du DPO | sans objet : aucun DPO ; le propriétaire décide |
| Documents liés | `docs/securite.md` § 4.70, § 6.1 et § 6.4 ; `docs/ia.md` (« La dictée », « La voix de Popote », « La lecture d'une étiquette », « Lire un ticket », « Le cache de résultats », « Ce qui ne sort pas ») ; `src/popote_api/ia/llm-config.yaml` (fournisseurs, classes de données, chaînes) |

**Aucun maillon n'est admis aujourd'hui** (`llm-config.yaml`, chaînes `lire_*`, `transcrire`, `parler`) :
aucune photo ni aucun son ne part à un modèle, les routes rendent `503`. Les admissions viennent des passes
réelles de J11 ; **elles attendent aussi la décision du § 4.2**.

## 0. Pourquoi une analyse d'impact

Deux critères sur neuf (lignes directrices du CEPD) sont réunis :

- [x] Données sensibles ou hautement personnelles : une photo peut montrer **un visage, une ordonnance ou une
  boîte de médicament (santé), un numéro de carte bancaire ou de fidélité, un nom sur un ticket** ; une voix
  est une donnée personnelle, et deviendrait biométrique (art. 9) si on s'en servait pour reconnaître qui parle
- [x] Usage innovant : des modèles de langage qui voient et entendent
- [ ] Évaluation ou notation, décision automatisée, surveillance systématique : non (rien n'est écrit sans
  que la personne relise et valide)
- [ ] Grande échelle, personnes vulnérables, croisement de jeux de données, exclusion d'un droit : non (deux
  adultes, leurs propres données)

**L'exception du cadre domestique** (RGPD art. 2 § 2 c) s'applique tant que Popote ne sert que le foyer de son
propriétaire ; l'analyse se refait dès le premier foyer de plus. Elle est écrite par prudence : les
fournisseurs des modèles, eux, traitent bien ces données.

**Pas de biométrie** : Popote ne reconnaît personne à la voix. La dictée rend du texte ; la voix de Popote est
une des 30 voix préconstruites de Gemini, jamais une voix dessinée ni répliquée (`llm-config.yaml` refuse
`voice_…` et `voicekey_…`), et ce qui part au fournisseur est le texte de la réponse, pas une voix de
personne.

## 1. Contexte

### 1.1 Les traitements

| N° | Traitement | Route | Finalité | Classe |
|---|---|---|---|---|
| 1 | lire une étiquette (J7) | `POST /assistant/etiquettes` | proposer l'énergie et les protéines d'un aliment | D2 image |
| 2 | lire un ticket (J8) | `POST /receipt-readings` | proposer le brouillon des courses | D2 image |
| 3 | ranger en photo (J9) | `POST /stock-photo-recaps` | proposer ce qui entre au frigo | D2 image |
| 4 | lire une recette en photo (J10) | `POST /recipe-readings` | proposer le brouillon d'une recette | D2 image |
| 5 | la dictée (J1) | `POST /assistant/transcriptions` | écrire à Popote en parlant | D3 son |
| 6 | la voix de Popote (J2) | `POST /assistant/voix` | entendre une réponse déjà écrite à l'écran | D1 texte, le son revient |

Les études de J3 (écoute à l'aveugle), J4 (latence) et J5 (mains libres) ne traitent aucune donnée d'une
personne : les jeux d'évaluation n'ont ni photo ni voix d'une personne (`evals/ia/ATTRIBUTIONS.md`), la page
des mains libres lit le micro dans le navigateur sans rien envoyer. **Exception à surveiller** : la mesure de
latence (J4) envoie le clip `--clip` à chaque maillon **sans le routeur**, donc sans les lignes datées du § 1.2 :
le clip doit venir d'un jeu public, jamais de la voix d'un membre (§ 4.1).

### 1.2 Responsables, sous-traitants, destinataires

| Acteur | Rôle | Contrat (art. 28) ou base | Lieu | Ce qu'il reçoit, ce qu'il en fait |
|---|---|---|---|---|
| le propriétaire de Popote | responsable de traitement | n/a | France | — |
| Scaleway (conteneur de l'API) | sous-traitant | contrat Scaleway | UE | la photo et le son, **en mémoire seulement** |
| Supabase (base) | sous-traitant | CGU et DPA de Supabase | UE | jamais l'image ni le son : les lectures nettoyées, le texte dicté, les traces sans contenu |
| Google, service payant de l'API Gemini (`gemini_payant`) | sous-traitant : conditions des services payants (https://ai.google.dev/gemini-api/terms) et avenant de Google sous-traitant (https://business.safety.google/processorterms/), qui porte les clauses types | tout pays | photos (en ligne, jamais un fichier déposé), son, texte à dire ; **n'entraîne pas** ; garde requêtes et réponses **55 jours** pour la détection des abus (https://ai.google.dev/gemini-api/docs/usage-policies) ; stockage transitoire ou cache dans tout pays |
| Groq (`groq`) | sous-traitant ; clients de l'EEE : Groq UK Limited, clauses types | États-Unis | le son seulement, **après la ligne `ia_groq_zdr_confirme_le`** ; aucune image (l'adaptateur lève avant l'envoi) ; n'entraîne pas ; journaux 30 jours, rien une fois la rétention nulle activée |
| Cloudflare Workers AI (`cloudflare`) | sous-traitant ; **avenant non lu** | non indiqué | image et son seulement **après la ligne `ia_cloudflare_dpa_lu_le`** ; selon le relevé du plan 0.5, n'entraîne pas et ne garde rien (à confirmer par l'avenant) |
| Google, service gratuit (`gemini_gratuit`) | **exclu** | — | — | jamais une image ni un son, quelle que soit la classe écrite (`llm_config.py`, refus au chargement) |

Ce tableau est celui que la personne lit dans l'appli : `GET /assistant/services` le tire de
`llm-config.yaml` (lieu, ce qu'il garde, entraînement, relecture humaine, tâches), et l'écran « Ce que Popote
sait » des réglages l'affiche.

### 1.3 Données, durées, destinataires

| Donnée | Exemples | Personnes | Durée chez nous | Chez le fournisseur |
|---|---|---|---|---|
| photo (1 à 3, 4 Mio et 25 Mpx au plus) | étiquette, ticket, frigo, page de recette ; par mégarde un visage, une ordonnance, une carte, un nom | les deux membres, des tiers sur l'image | **jamais gardée** : lue en mémoire, redressée, réduite à 1600 px, ré-encodée sans EXIF (position GPS, appareil), ICC ni XMP, puis oubliée | § 1.2 |
| empreinte de la photo (SHA-256 du JPEG ré-encodé) | dans la clé du cache de résultats | idem | 10 minutes, 30 jours si la lecture est validée ; jamais journalisée | jamais envoyée |
| lecture d'une photo | cases d'une étiquette, lignes d'un ticket, aliments vus | idem | cache : 10 minutes, 30 jours validée ; brouillon de ticket 7 jours ; puis ce que la personne enregistre | la réponse du modèle |
| ticket nettoyé | libellés, quantités, prix | idem | numéros de carte (masqués compris), de fidélité, codes-barres et suites de 8 chiffres **retirés deux fois** : la consigne du modèle les interdit, `domain/receipt.py` les ôte avant le cache et la réponse | la photo entière |
| son d'une dictée (WAV, 60 s au plus) | une phrase | la personne qui parle, un tiers dans la pièce | **jamais gardé** : ni fichier, ni journal, ni corps d'erreur | § 1.2 |
| texte dicté | « deux poireaux » | idem | 24 h avec la clé d'idempotence, puis le message si la personne l'envoie | — |
| vocabulaire de la dictée | 100 aliments du foyer au plus | le foyer | — | avec le son (Gemini seulement) ; un libellé qui nomme un membre, une adresse ou un identifiant est retiré |
| phrase dite par Popote | « Mets le four à 180. » | le foyer | — | le texte ; jamais un montant, un prénom, un identifiant ni une adresse (`parlable.py`, la phrase va à l'appareil) |
| trace d'un appel | maillon, durée, jetons, coût, issue | le foyer | 90 jours ; **sans photo, son ni texte** | — |

Cycle de vie :

```mermaid
flowchart LR
  A["téléphone : photo ou son"] --> B["popote-api (Scaleway, UE) : en mémoire, préparé, jamais écrit"]
  B --> C["Gemini payant (tout pays)"]
  B -. "après ia_groq_zdr_confirme_le : son" .-> D["Groq (États-Unis)"]
  B -. "après ia_cloudflare_dpa_lu_le : image, son" .-> E["Cloudflare (lieu non indiqué)"]
  C --> F["lecture nettoyée"]
  D --> F
  E --> F
  F --> G["base (UE) : cache 10 min ou 30 j, brouillon 7 j, ce que la personne valide"]
```

## 2. Principes fondamentaux

### 2.1 Proportionnalité et nécessité

| Principe | Mesure | Où |
|---|---|---|
| Finalité | chaque route a une tâche du routeur et un schéma fermé ; rien n'est écrit sans la personne | `docs/ia.md`, § 4.70 de `securite.md` |
| Minimisation | photo réduite et sans métadonnées ; ticket nettoyé ; vocabulaire sans prénom ; voix sans montant ni prénom ; 3 photos au plus, 60 s de son au plus | § 6.1 et § 6.4 de `securite.md` |
| Exactitude | la personne relit toute lecture ; une valeur hors bornes est nulle ; le modèle copie, le code calcule | `ia/etiquette.py`, `domain/receipt.py` |
| Conservation | ni image ni son gardés ; lectures 10 minutes ou 30 jours ; traces 90 jours sans contenu | § 1.3 |
| Information | l'écran « Ce que Popote sait » liste les services et ce qu'ils gardent, lu de la configuration | § 1.2 |
| Transferts hors UE | Google : clauses types de l'avenant ; Groq : clauses types (Groq UK Limited). L'analyse du droit et des pratiques des pays de destination (AITD) **n'est pas écrite** (§ 4.1) | § 1.2 |

### 2.2 Droits des personnes

| Droit | Comment |
|---|---|
| Information | « Ce que Popote sait » ; la politique de confidentialité publique reste à écrire (analyse de la banque, § 4.1) |
| Accès, portabilité | l'export du compte (`GET /me/export/{section}`) rend les fils, les appels sans contenu et ce que la personne a enregistré ; le cache de résultats, une copie de lectures, n'y est pas (`docs/ia.md`, « L'export ») ; il n'y a ni image ni son à rendre |
| Effacement | `private.efface_ia_cache(personne)` à tout départ, le foyer supprimé emporte le cache ; rien à effacer chez nous pour l'image et le son. Chez le fournisseur : ses durées (§ 1.2), que nous ne pouvons pas abréger |
| Opposition | ne pas photographier, ne pas dicter, couper la voix : chaque geste a son équivalent à la main |
| Un tiers sur une photo ou dans la pièce | rien de lui n'est gardé chez nous ; chez le fournisseur, l'image ou le son vit au plus la durée du § 1.2 |

## 3. Risques

### 3.1 Mesures

| Mesure | Effet | Preuve |
|---|---|---|
| chemin transitoire de la photo (J6) : flux en mémoire, jamais un `UploadFile`, ré-encodage sans métadonnées | aucune photo sur le disque ni dans le seau | `tests/unit/test_photos.py`, `tests/integration/test_stock_photo_recaps.py` |
| le son lu en mémoire, tu dans `repr`, absent des journaux | aucun son gardé | `test_le_son_n_est_ecrit_nulle_part` (`tests/integration/ia/test_transcription_route.py`) |
| jamais le palier gratuit pour une image ou un son | pas d'entraînement, pas de relecture humaine | `tests/unit/ia/test_llm_config.py` (refus au chargement), `tests/unit/ia/test_routeur.py` (`test_le_son_ne_part_jamais_au_gratuit_de_gemini_meme_quand_toute_la_chaine_tombe`) |
| le son chez Groq après la rétention nulle, chez Cloudflare après l'avenant lu ; l'image chez Cloudflare après l'avenant lu | pas de journal de 30 jours, pas de lieu inconnu sans décision | `test_le_son_ne_part_ni_chez_groq_ni_chez_cloudflare_avant_leur_ligne_datee` (`tests/unit/ia/test_routeur.py`) |
| numéro de carte retiré deux fois (consigne, `nettoie`) | aucun numéro dans le brouillon, le cache ni la réponse | `tests/unit/test_receipt.py` |
| le texte d'une image est une donnée (consigne, schéma fermé, rien d'écrit sans la personne) | une consigne glissée sur un emballage n'agit pas | § 4.70 de `securite.md` |
| la voix ne dit ni montant, ni prénom, ni identifiant, ni adresse | rien de tel ne part au fournisseur de la voix | `tests/unit/ia/test_parlable.py`, `tests/unit/ia/test_voix.py` |
| aucune voix répliquée ni dessinée | pas de donnée biométrique | `tests/unit/ia/test_llm_config.py` |

### 3.2 Appréciation (échelle 1 négligeable à 4 maximal)

| Événement redouté | Impacts | Menaces principales | Mesures | Gravité | Vraisemblance |
|---|---|---|---|---|---|
| Une photo qui porte plus que l'objet visé (visage, ordonnance, carte, nom) part au fournisseur | révélation d'une donnée de santé ou d'un numéro de carte à un tiers hors UE, gardée 55 jours | photo prise sans regarder le cadre ; ticket nominatif | rien gardé chez nous ; carte retirée de la lecture ; Gemini payant n'entraîne pas ; le garde des prénoms ne lit pas une image : **le cadre reste le geste de la personne** | 2 | 2 |
| Une image ou un son garde une trace chez nous | une fuite de base révèle des photos ou des voix | `UploadFile` qui déborde sur disque, journal d'un SDK en `debug`, corps d'erreur | flux en mémoire, journaux des SDK relevés à `WARNING` et réduits, `repr` muets | 3 | 1 |
| La voix d'un membre gardée 30 jours aux États-Unis | écoute ultérieure, réidentification | Groq sans rétention nulle ; mesure de J4 qui contourne le routeur | ligne datée ZDR exigée par le routeur ; consigne de J4 (§ 4.1) | 2 | 1 |
| Un fournisseur entraîne sur nos photos ou nos voix | réutilisation hors de notre contrôle | palier gratuit | refus au chargement, test | 2 | 1 |
| Savoir que le foyer a lu une photo donnée | inférence faible (« ce ticket est passé par Popote ») | accès à la base **et** à la photo | table du cache sans droit direct, par foyer ; la clé n'est pas poivrée : risque accepté | 1 | 1 |
| Une consigne écrite sur une image fait agir Popote | écriture non voulue | texte d'emballage ou de post-it | rien n'est écrit sans validation ; schéma fermé | 2 | 1 |

Risques restants : le lieu de traitement de Cloudflare et le contenu de son avenant ; l'analyse du transfert
(AITD) vers Google et Groq ; une donnée de santé visible sur une photo prise par mégarde.

## 4. Validation

### 4.1 Plan d'action

| Action | Risque réduit | Responsable | Échéance |
|---|---|---|---|
| activer la rétention nulle dans la console de Groq, puis poser `ia_groq_zdr_confirme_le` (`ops/ia_pose_les_acceptations.py`) | voix gardée 30 jours | propriétaire | avant d'admettre un maillon Groq de `transcrire` |
| lire l'avenant de traitement de Cloudflare (lieu, transferts, conservation), le citer au § 1.2, puis poser `ia_cloudflare_dpa_lu_le` | lieu inconnu | propriétaire | avant d'admettre un maillon Cloudflare d'image ou de son |
| écrire l'analyse du transfert vers Google et Groq (droit du pays, mesures complémentaires) | transfert hors UE | propriétaire | avant la première admission d'image ou de son |
| faire la mesure de latence (J4) avec un clip d'un jeu public, jamais la voix d'un membre, ou après la rétention nulle de Groq | voix envoyée hors routeur | propriétaire | J4 |
| passes réelles de J11 (`etiquette`, `ticket`, `frigo`, `recette_photo`, `injection_photo`, `dictee`, `voix`) sur chaque maillon candidat, admissions écrites maillon par maillon | maillon qui lit mal | propriétaire | J11 |
| vérifier que l'écran de prise de photo mène à « Ce que Popote sait » (où part la photo) | information | front (`popote-web`) | avant la première admission d'image |

Admissions (renseignées par les passes réelles, une ligne par maillon admis ; vide tant qu'aucune n'est faite) :

| Tâche | Maillon | Niveau | Rapport (SHA-256) | Date |
|---|---|---|---|---|

### 4.2 Avis et décision

- Avis du DPO : sans objet (aucun DPO).
- Avis des personnes concernées : les deux membres du foyer sont les deux utilisateurs ; chacun choisit de
  photographier, de dicter ou d'écouter, et peut s'en passer.
- **Décision du responsable**, en une phrase : `à remplir` (« J'accepte que les photos et le son partent aux
  services listés au § 1.2, aux conditions du § 4.1 »), `nom : à remplir`, `date : à remplir`. Tant que
  cette ligne n'est pas remplie, aucun maillon d'image ni de son n'est admis.
- Consultation préalable de la CNIL (art. 36) : non, le risque résiduel n'est pas élevé.
- Prochaine revue : à la première admission, à l'arrivée d'un deuxième foyer ou d'un changement de
  fournisseur, et au plus tard le 2027-03-01.
