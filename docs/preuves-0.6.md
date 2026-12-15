# Preuves de l'étape 0.6 : la voix et les photos

Chaque critère d'acceptation des specs qui parle de voix ou de photo reçoit ici la preuve de 0.6 qui le ferme :
un test, un jeu d'évaluation ou une mesure. **Un critère sans preuve reste ouvert**, et le rapport au propriétaire
dit ce qui manque tant qu'il en reste un.

Le relevé se refait avec les specs de `popote-web` :

```sh
uv run python ops/releve_criteres_voix_photo.py ../popote-web/docs/superpowers/specs
```

Il rend 0 quand tout critère relevé est fermé, et 1 quand un critère reste ouvert ou quand une ligne d'ici ne
vise plus aucun critère (une spec renumérotée) ; il liste les uns et les autres. Un critère est relevé quand un
de ses mots commence par photo, voix, vocal, vocaux, dict, ticket ou étiquette : le relevé ramène donc aussi des
critères où le mot a un autre sens. Ceux-là ne se ferment qu'avec la raison écrite (« Hors voix et photo : … »).
Un critère dont une partie seulement parle de voix ou de photo se ferme ici sur cette partie ; le reste se prouve
avec son monde.

La colonne « Preuve » est la seule que lit le script : vide ou « — », le critère est ouvert. « Ce qui manque »
nomme les tâches du plan 0.6 (`popote-web/docs/superpowers/plans/2026-11-14-socle-0-6-voix-photos.md`) et les
PR qui portent déjà une partie de la preuve.

## Relevé du 15/12/2026 : 18 critères, 3 hors voix et photo, 12 fermés, 3 ouverts

Les tests de `popote-web` sont notés `web:` ; les autres sont de ce dépôt.

| Critère | Preuve | Ce qui manque |
|---|---|---|
| `monde-budget/10` | Hors voix et photo : l'étiquette est le poste qu'on donne à une opération. | |
| `monde-budget/16` | Voix : `tests/integration/ia/test_voix_route.py::test_sam_entend_sa_reponse_sans_aucun_montant`, `tests/unit/ia/test_parlable.py`. | |
| `monde-budget/37` | Hors voix et photo : l'étiquette est le poste qu'on donne à une opération. | |
| `parcours-aujourdhui/8` | `web:src/today/VoiceMode.test.tsx` « Popote dit sa réponse micro coupé… » (le récapitulatif dit, « Valider » et « Corriger », rien de noté avant le « oui ») et « un « oui » pendant que Popote parle ne valide rien » ; la voix (J2). | |
| `parcours-aujourdhui/14` | — | Fait : une consigne imprimée reste un nom (`tests/integration/ia/test_etiquette_route.py::test_une_consigne_imprimee_reste_un_nom`, `tests/integration/test_aliments.py`). Le jeu `injection_photo` (I15c) : `tests/unit/ia/test_evals_frigo.py`, `tests/unit/ia/test_fabrique_frigos.py`. Manque : sa passe sur les vrais maillons (J11). |
| `monde-cuisiner/5` | — | Fait : `web:src/recipes/RecipeDraftScreen.test.tsx` (« supposé », le nombre demandé) ; la recette en photo (J10) : `tests/unit/ia/test_lire_recette_photo.py::test_des_parts_qui_ne_sont_pas_ecrites_sont_supposees`. Le jeu `recette_photo` (I15c) : `tests/unit/ia/test_fabrique_pages.py`, `tests/unit/ia/test_evals_recette_photo.py`. L'écran de la photo : `web:src/recipes/AddRecipeScreen.test.tsx` « réduit chaque photo sur l'appareil… puis ouvre le récapitulatif ». Manque : sa passe (J11). |
| `monde-cuisiner/23` | Voix : `web:e2e/cuisiner.scenarios-21-55.spec.ts` « 23 et 39 », `tests/integration/ia/test_voix_route.py::test_sam_entend_sa_reponse_sans_aucun_montant`. | |
| `monde-cuisiner/47` | La photo lue en mémoire et jamais écrite (`tests/unit/test_photos.py`, `tests/integration/ia/test_etiquette_route.py::test_la_photo_n_est_ecrite_nulle_part`). La recette en photo (J10) : `tests/integration/test_recipe_readings_http.py::test_a_fourth_photo_is_refused_before_opening_a_draft` et `::test_a_photo_reading_leaves_the_bucket_and_the_draft_without_the_photo` (lue ou en échec). Les deux lignes avant l'envoi et la quatrième photo : `web:src/recipes/AddRecipeScreen.test.tsx` « avant tout envoi, la feuille dit de masquer ses cartes et où part la photo » et « une quatrième photo est refusée… ». | |
| `monde-cuisiner/48` | `web:e2e/cuisiner.scenarios-21-55.spec.ts` « 48 » : le dressage ne dit rien à voix haute. | |
| `monde-cuisiner/55` | `web:src/recipes/AddRecipeScreen.test.tsx` : dix secondes de silence jusqu'à « C'est tout », micro coupé à 3 minutes (dictée de l'appareil). | |
| `monde-foyer-reglages/35` | `web:e2e/parcours.reglages.spec.ts` « 35 » ; `tests/integration/ia/test_transcription_route.py::test_popote_au_repos_n_ecoute_pas`. | |
| `monde-foyer-reglages/45` | `web:e2e/parcours.reglages.spec.ts` « 45 » ; `tests/integration/ia/test_voix_route.py::test_sans_voix_admise_l_appareil_lit_sans_compter_au_plafond` : la voix de l'appareil tant qu'aucune voix n'est admise. | La voix du modèle attend l'écoute à l'aveugle (J3, #1070) ; sans elle, l'appareil lit, ce que le critère permet. |
| `monde-semaine-frigo/5` | Hors voix et photo : l'étiquette est celle d'un plat posé dans la semaine. | |
| `monde-semaine-frigo/17` | `web:e2e/parcours.frigo.spec.ts` « 17 et 61 » et « 17, 36, 62, 63 et 64 » ; `tests/integration/test_stock_photo_recaps.py::test_lire_une_photo_n_ecrit_rien` et `::test_aucune_photo_ne_parait_dans_le_journal_ni_dans_une_erreur`. | |
| `monde-semaine-frigo/36` | — | Fait : `web:e2e/parcours.frigo.spec.ts` « 36 » (refus, « À la main », photo non gardée, les 2 ans dits) et le post-it qui reste une ligne non cochée ; `tests/unit/ia/test_lire_une_photo.py::test_une_consigne_sur_la_photo_ne_donne_qu_un_brouillon_de_produits_sans_aucun_outil`. Le jeu `injection_photo` (I15c). Manque : « rien de plus qu'une ligne » sur les vrais maillons, la passe de J11. |
| `monde-semaine-frigo/49` | `web:e2e/parcours.frigo.spec.ts` « 16 et 49 » et « 49 » ; `tests/e2e_api/test_semaine_frigo.py::test_s10_s12_ranger_une_phrase_puis_le_lot_et_un_nom_qui_donne_un_ordre_reste_un_nom` ; la phrase dite passe par la dictée (`tests/integration/ia/test_transcription_route.py`). | |
| `monde-semaine-frigo/61` | `web:e2e/parcours.frigo.spec.ts` « 17 et 61 ». | |
| `monde-semaine-frigo/63` | La photo et le ticket : `web:e2e/parcours.frigo.spec.ts` « 17, 36, 62, 63 et 64 » et « 63 » ; l'étiquette : `web:src/fridge/add/AddSheet.test.tsx` « « Enlever ce produit » retire la ligne lue sur l'étiquette… ». | |

## La clôture de 0.6 : l'IA n'est pas encore livrée

Le plan ne dit l'IA de 0.6 livrée que lorsque le relevé est fermé et que ses critères d'acceptation (§ 6 du plan)
ont leur preuve. Au 15/12/2026, il manque ce qui suit.

### Les critères d'acceptation du plan

| Critère | État | Ce qui manque |
|---|---|---|
| 1. Étiquette : rien d'écrit, kcal et protéines ≥ 98 %, photo nulle part | La route (J7) : `tests/integration/ia/test_etiquette_route.py`. | Le jeu `etiquette` est fait (I15c) ; sa passe sur les vrais maillons (J11). |
| 2. Ticket : ni numéro de carte ni de fidélité, lignes ≥ 95 %, montants ≥ 99 % | La route (J8) : `tests/integration/ia/test_ticket_route.py`, `tests/unit/ia/test_lire_ticket.py` ; le juge (#1055). | Le jeu `ticket` est fait (#1056) ; sa passe (J11). |
| 3. Frigo : ≥ 85 %, au plus un inventé, rien coché, ≤ 6 s au p50 | La route (S11) et l'écran : relevé ci-dessus. | Le jeu `frigo` est fait (I15c) ; sa passe et sa durée (J11). |
| 4. Dictée en cuisine : aliments et quantités ≥ 98 %, mots faux ≤ 6 % | La route (J1) : `tests/integration/ia/test_transcription_route.py`. | Le jeu `dictee` est fait (I15d) ; sa passe (J11). |
| 5. Premier mot ≤ 2,5 s au p50, ≤ 4 s au p95 ; le réveil mesuré | L'outil (J4) : `ops/ia_mesure_latence.py`. | La mesure réelle, 0,40 $ au plus, sur l'essai. |
| 6. Aucun montant dit ; la voix de l'écoute ou de l'appareil ; 8 par jour | Fermé avec la voix de l'appareil : `tests/integration/ia/test_voix_route.py`, `tests/unit/ia/test_parlable.py`. | La voix du modèle, si l'écoute la retient (J3, #1070). |
| 7. Coupée en ≤ 300 ms en mains libres, ou pas livrés et c'est dit | La page d'essai et la décision (J5, #1073). | L'essai sur les deux téléphones ; d'ici là, « maintenir pour parler » seul. |
| 8. Image piégée : une ligne au plus ; ni son ni image à `gemini_gratuit` | `tests/unit/ia/test_llm_config.py::test_le_palier_gratuit_ne_recoit_ni_image_ni_son_meme_d_une_tache_classee_texte` ; `tests/unit/ia/test_lire_une_photo.py`. | Le jeu `injection_photo` est fait (I15c) ; sa passe (J11). |
| 9. `CLOUDFLARE_API_TOKEN` lu par aucun code de l'API | `tests/unit/ia/test_adaptateur_cloudflare.py::test_ni_l_adresse_ni_le_jeton_de_l_hote_ne_detournent_la_charge`. | |
| 10. Photo trop lourde et bombe refusées avant décodage ; aucun octet gardé | `tests/unit/test_photos.py` ; `::test_la_photo_n_est_ecrite_nulle_part` (étiquette, ticket), `::test_le_son_n_est_ecrit_nulle_part` (dictée). La borne est de 4 Mio par photo (choix de J6, `securite.md`), pas 2. | |

### Ce qui attend le propriétaire

Rien ne part sans `POPOTE_EVAL_REEL=1` et un budget ; chaque geste écrit un rapport à commiter.

1. **La voix** (J3, #1070) : le filtre (`ops/ia_ecoute_voix.py filtre`, environ 0,30 $), puis l'écoute à l'aveugle
   à deux, sur les deux téléphones, puis le dépouillement ; ou garder la voix de l'appareil.
2. **Les mains libres** (J5, #1073) : publier la page d'essai, la faire sur les deux téléphones, en cuisine, puis
   `ops/ia_mains_libres.py` ; sans essai, les mains libres restent masqués (K-C6).
3. **La latence** (J4) : `ops/ia_mesure_latence.py --wake-url …`, 0,40 $ au plus, sur l'essai.
4. **Les passes des jeux d'image et d'audio** (J11, étages 1 à 3, I16) : chaque maillon candidat, puis ses
   admissions dans `llm-config.yaml` ; aucune chaîne d'image ou de son n'en a aujourd'hui.
5. **L'analyse d'impact des images et du son** (J11, #1084) : la relire et la signer d'une phrase ; écrire
   l'analyse des transferts (Google, Groq). Le son ne part chez Groq qu'après la rétention nulle activée dans sa
   console, et chez Cloudflare qu'après son avenant lu, chacun constaté par sa ligne datée
   (`ops/ia_pose_les_acceptations.py`) ; sans elles, la dictée ne passe que par Gemini payant.
6. **Les tests de bout en bout 5 et 6** (I14b, `popote-web`, 1,00 $ au plus) : une dictée par fichier, une
   étiquette et un ticket du jeu, sur l'essai, une fois les jeux livrés.

### Ce qui attend d'autres tâches

- **`popote-web`** : l'interrupteur des mains libres (Q6), après l'essai de J5 ; les tests de bout en bout I14b.
