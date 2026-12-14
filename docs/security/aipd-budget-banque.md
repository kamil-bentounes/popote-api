# AIPD : la lecture de la banque et le Budget de Popote

Structure de la méthode PIA de la CNIL (contexte, principes fondamentaux, risques, validation), qui couvre le
contenu minimal de l'article 35 § 7 du RGPD. Modèle : `assets/aipd.md` du skill `protecting-personal-data`.

| Champ | Valeur |
|---|---|
| Traitement | lire le compte joint du foyer (et, en option, les comptes personnels de chacun) chez la banque, ranger les opérations, calculer ce que chacun verse |
| Rôle | responsable de traitement : le propriétaire de Popote (foyer de deux personnes). Pas de DPO. |
| Version et date | 0.2, 2026-12-13 (le fournisseur du classement par un modèle : tâche I21 du plan IA) ; 0.1, 2026-12-01 (brouillon de la tâche K0) |
| Auteur | l'agent de la tâche K0, pour le propriétaire |
| Avis du DPO | sans objet : aucun DPO ; le propriétaire décide |
| Documents liés | modèle de menaces `docs/security/threat-models/budget-banque.md` ; preuves `docs/preuves-banque.md` ; durées et purge : plan d'API Budget, K8 |

**Aucune donnée bancaire réelle n'entre dans l'essai (preuve K9) avant la validation écrite du § 4.2.**

## 0. Pourquoi une analyse d'impact

Deux critères sur neuf (lignes directrices du CEPD) sont réunis dès le premier traitement : données hautement
personnelles (financières) et évaluation de la situation économique (classement des dépenses, calcul de ce que
chacun verse) ; le traitement 2 en ajoute un troisième (usage innovant). Une AIPD est donc nécessaire.

- [x] Données sensibles ou hautement personnelles (coordonnées et opérations bancaires)
- [x] Évaluation ou notation (classement, calcul des parts et des virements)
- [ ] Traitement à grande échelle : non (deux personnes)
- [x] Usage innovant, seulement pour le traitement 2 (un modèle de langage)
- [ ] Surveillance systématique, décision automatisée à effet juridique, croisement de jeux de données : non

**L'exception du cadre domestique** (RGPD art. 2 § 2 c) s'applique tant que Popote ne sert que le foyer de son
propriétaire. Elle ne couvre plus l'application si elle sert d'autres foyers : le propriétaire tranche, et cette
analyse se refait alors dès le premier foyer de plus. Elle est écrite par prudence, parce que le prestataire
et la banque, eux, traitent bien ces données.

## 1. Contexte

### 1.1 Les quatre traitements

| N° | Traitement | Finalité |
|---|---|---|
| 1 | la lecture quotidienne du compte joint et le classement par règles | ranger les dépenses, calculer ce que chacun verse |
| 2 | le classement assisté par un modèle (tâche C6b) | ranger ce que les règles ne reconnaissent pas |
| 3 | la visibilité du compte joint par les deux membres | décider à deux de l'argent commun |
| 4 | la lecture, le classement et la visibilité des comptes personnels de chacun | suivre son budget personnel ; l'autre membre voit les opérations, aucun total n'est gardé |

### 1.2 Responsables, sous-traitants, destinataires

| Acteur | Rôle | Contrat (art. 28) ou base | Lieu |
|---|---|---|---|
| le propriétaire de Popote | responsable de traitement | n/a | France |
| Enable Banking Oy (Espoo) | prestataire d'accès aux comptes. **Rôle non établi, deux hypothèses** : (a) prestataire agréé (AISP) responsable de son propre traitement : il n'y a pas de DPA, c'est la personne qui lui donne son consentement chez la banque et l'information passe par sa déclaration de confidentialité ; (b) sous-traitant de Popote : il faut alors un DPA (art. 28) | conditions d'utilisation (https://enablebanking.com/terms) : usage limité aux « Linked Accounts », pour l'évaluation ou l'usage personnel d'un particulier ; **rien de publié ne tranche (a) ou (b)** (N9) | Finlande (UE) ; lieu de traitement non établi |
| la banque du foyer | responsable de son propre traitement | contrat bancaire de chaque titulaire | France |
| Supabase | sous-traitant (base, authentification) | CGU et DPA de Supabase | région du projet dans l'UE (à vérifier : société américaine, accès du support) |
| Scaleway | sous-traitant (conteneur, fichiers) | contrat Scaleway | UE |
| Apple, Google (service push) | destinataires d'un rappel : la charge (qui peut porter le prénom de l'autre membre) est chiffrée de bout en bout (RFC 8291) ; ils voient l'adresse d'abonnement et l'horaire, pas le prénom | cadre de protection des données UE-États-Unis ; à vérifier | hors UE |
| Google, service payant de l'API Gemini (palier `gemini_payant`, un projet Google prépayé), **seulement si C6b est ouvert** | sous-traitant : conditions des services payants de l'API Gemini (https://ai.google.dev/gemini-api/terms, « Paid Services ») et avenant de traitement de Google sous-traitant (https://business.safety.google/processorterms/), qui porte les clauses contractuelles types | n'entraîne pas sur les données ; garde requêtes et réponses **55 jours**, pour la seule détection des abus (https://ai.google.dev/gemini-api/docs/usage-policies) ; une relecture humaine seulement d'un projet signalé pour abus ; stockage transitoire ou cache **dans tout pays** où Google a des installations |
| autres destinataires de traces (suivi d'erreurs, hébergeur du front, envoi de mails) | à inventorier : aucun ne doit recevoir un montant ni un libellé (journaux sans donnée) | à vérifier | à vérifier |

La déclaration de confidentialité d'Enable Banking (`https://enablebanking.com/privacy-policy`) est une page
rendue par JavaScript : elle n'a pas pu être lue pour ce document. **Ce que la lecture doit établir** (geste G5 du
propriétaire) : qui est responsable du traitement, où les données sont traitées, combien de temps elles sont
gardées. Si la page ne le dit pas : mail à `info@enablebanking.com` ; la production attend la réponse.
**Question à poser en même temps :** les conditions bornent l'usage aux comptes de l'utilisateur du Control Panel qui les a liés ; les comptes personnels de **l'autre membre** et le compte joint (co-titulaire) y entrent-ils ? Tant qu'Enable Banking n'a pas répondu, **le traitement 4 est gelé pour l'autre membre** et le joint n'est branché qu'avec le compte du propriétaire. D'ici là,
la preuve réelle n'utilise que le compte du propriétaire.

### 1.3 Données, durées, destinataires

| Donnée | Exemples | Personnes | Source | Lue par | Durée |
|---|---|---|---|---|---|
| opérations d'un compte (**90 jours au plus au branchement : `transactions_extended_history = false`, `date_from` = J-90**) | date, montant, libellé, statut `BOOK` (un libellé peut nommer un tiers ou révéler une catégorie particulière : cotisation syndicale, mutuelle, don) | les deux membres, des tiers cités | la banque, par Enable Banking | le foyer ; un compte perso : les deux membres en lecture, son titulaire en écriture | **12 mois**, puis effacées ; **les totaux par mois et par poste du foyer restent** ; aucun total pour un compte perso ; **un perso est effacé tout de suite au débranchement ou au départ** |
| historique brut d'avant le budget | 90 jours lus au branchement | idem | idem | jamais affiché | **effacé le jour même**, après extraction des règles (filet : 24 h) |
| solde du compte joint, débits en attente (un nombre) | un montant | les deux membres | idem | le foyer | le dernier seulement |
| quatre derniers chiffres, type de compte | `1234`, « courant » | les titulaires | idem | le foyer | non choisis : effacés à la fin du choix ; choisi : jusqu'au débranchement + 7 jours |
| jeton de session et `uid` de compte | secrets | les titulaires | Enable Banking | personne (fonctions de base) ; chiffrés (AES-256-GCM) | jusqu'au débranchement ; **7 jours au plus** après un départ |
| `state` et `code` du retour | secrets à usage unique | le titulaire | le navigateur | personne | 15 minutes, haché ; le `code` n'est jamais gardé |
| adresse IP, agent, langue du titulaire | en-têtes `Psu-*` | le titulaire | la requête de « Actualiser » | Enable Banking, la banque | **transmis, jamais gardés ni journalisés** |
| une ligne par lecture (**une lecture = un tour planifié ou un « Actualiser » ; le quota de 4 compte des requêtes au prestataire, voir le modèle de menaces**) | instant, issue, compteurs | le foyer | notre base | le foyer | 30 jours |
| revenus, charges, parts, virements, avances, reste du mois | montants | les deux membres | saisis | le foyer | tant que le compte existe ; effacés avec le compte de la personne |
| libellé nettoyé (**C6b ouvert seulement**) : 60 caractères au plus, ni montant, ni date, ni IBAN, ni adresse e-mail ou lien, ni prénom du foyer, ni tiers après « vir … de », ni nombre de plus de 3 chiffres ; par lots de 25, avec les noms des postes et charges du foyer sous un alias (`p1`…) | texte | des tiers | notre base | Google (service payant de l'API Gemini) | 55 jours chez Google (détection des abus) ; non journalisé chez nous ; un motif ne part qu'une fois |
| prénom de l'autre membre dans un rappel | `Léa` | l'autre membre | calculé à l'envoi | Apple, Google (chiffré) | le temps de l'envoi |

**Ce qui se passe à la fin, une phrase par cas** (reprise telle quelle dans le modèle de menaces) :
- joint débranché : les secrets sont supprimés et la session fermée ; les opérations non validées et le solde sont effacés ; **les opérations validées et les totaux du foyer restent**, jusqu'à 12 mois ;
- perso débranché : toutes ses opérations, lectures, règles apprises et son numéro masqué sont effacés tout de suite, sans total gardé ;
- départ d'un membre : tous ses consentements sont coupés dans la transaction (joint et perso) ; la fermeture chez la banque est différée, 7 jours au plus ; ses opérations perso et règles sont effacées ; le joint reste au foyer ;
- effacement du compte : comme le départ, plus l'effacement de ses revenus et avances ;
- **sauvegardes** : une opération effacée reste dans la sauvegarde nocturne chiffrée jusqu'à sa rotation (durée à écrire dans `docs/exploitation.md`) ; une restauration est suivie d'une purge.

Cycle de vie :

```mermaid
flowchart LR
  A["la banque (comptes, opérations)"] --> B["Enable Banking (api.enablebanking.com)"]
  B --> C["popote-api (Scaleway, UE) : lecture, classement"]
  C --> D["base Supabase (UE) : opérations 12 mois, secrets chiffrés"]
  D --> E["le foyer : lecture ; le titulaire : écriture"]
  D --> F["purge : 12 mois, débranchement, départ, effacement du compte"]
  C -. "C6b ouvert seulement : libellés nettoyés" .-> G["Google, API Gemini payante (tout pays)"]
```

## 2. Principes fondamentaux

### 2.1 Proportionnalité et nécessité

| Principe | Mesure | Appréciation |
|---|---|---|
| Finalités déterminées | quatre traitements nommés ci-dessus ; rien d'autre ne lit les opérations (registre des lecteurs de la table, test d'introspection) | Acceptable |
| Base légale (art. 6) | lecture du compte : le consentement chez la banque est un consentement DSP2, **pas** celui de l'article 6 ; la base est **le consentement de la personne dans Popote**, donné à l'écran de confirmation du compte (« l'autre verra toutes les opérations de ce compte »), distinct du consentement bancaire, retirable (« Débrancher »), renouvelé tous les 180 jours avec l'accord bancaire ; classement et calcul : même consentement (aucun contrat n'existe : pas d'article 6 § 1 b) ; classement par un modèle : le consentement écrit du propriétaire (case du § 4.2) | À confirmer par le propriétaire |
| Catégories particulières (art. 9) | un libellé peut en révéler une ; jamais journalisé, jamais envoyé hors du cadre « donnée », effacé avec les opérations ; condition : consentement explicite (art. 9 § 2 a) **du titulaire qui branche**. Il ne couvre ni l'autre co-titulaire du joint, ni les tiers nommés dans un libellé : l'autre membre est une partie silencieuse, son accord est **enregistré dans Popote** (« D'accord ») avant que le joint soit lu ; les tiers ne sont pas informés individuellement (art. 14 § 5 b : effort disproportionné, et usage domestique) | À confirmer par le propriétaire |
| Minimisation | date, montant, libellé, statut, solde du joint, quatre derniers chiffres ; **jamais** IBAN, nom du titulaire, `creditor` et `debtor`, `entry_reference` brute, comptes non choisis, solde d'un compte perso ; les opérations en attente ne sont pas gardées (seul leur nombre l'est) | Acceptable |
| Exactitude | relecture à chaque lecture ; dédoublonnage par clé HMAC ; la personne valide ou corrige le classement | Acceptable |
| Durées et mise en œuvre | 12 mois par une purge qui agrège avant de supprimer (joint seulement) ; effacement au débranchement et au départ selon le cas (§ 1.3, « à la fin ») ; lectures de plus de 30 jours effacées | Acceptable (purge : K8) |

### 2.2 Droits des personnes

| Droit | Mise en œuvre |
|---|---|
| Retrait du consentement | « Débrancher » coupe la lecture tout de suite ; **le consentement reste ouvert chez la banque jusqu'à 7 jours** (fermeture différée), inutilisable sans notre clé |
| Information | l'écran de départ de l'accord annonce deux lectures automatiques par jour, « Actualiser », au plus quatre lectures sans présence par 24 h et par consentement, la durée de l'accord ; un compte perso : « sans solde » |
| Consentement | donné chez la banque, par passage ; retirable à tout moment (« Débrancher ») |
| Accès et portabilité | l'export de la personne suit le registre d'export de la base : ses opérations perso en font partie, jamais celles de l'autre ; le joint est du foyer |
| Rectification | la personne corrige le classement et les montants qu'elle a saisis ; la donnée bancaire se corrige à la banque |
| Effacement | « Débrancher et effacer ce que j'ai lu » ; le départ du foyer ; l'effacement du compte |
| Opposition, limitation | « Débrancher » ; un compte perso n'est lu que si son titulaire l'a branché |
| Matrice des articles 15 à 21 | accès, rectification, effacement, opposition, portabilité : applicables ; décision automatisée (art. 22) : sans objet, aucune décision n'est prise sans validation de la personne |
| Sous-traitants | voir § 1.2 ; Enable Banking : DPA à obtenir (N9) |
| Transferts hors UE | **aucun transfert de donnée bancaire** tant que C6b est fermé ; le service push d'Apple et de Google reçoit une charge chiffrée de bout en bout (métadonnées seulement : adresse d'abonnement, horaire). Si C6b est ouvert : clauses contractuelles types de l'avenant de traitement de Google, **analyse du droit et des pratiques du pays de destination avec mesures complémentaires** (nettoyage du libellé, aucun montant, dédoublonnage, aucune conservation chez nous, aucun entraînement chez Google), à écrire avant de poser la ligne datée `ia_aipd_banque_le` |

## 3. Risques

### 3.1 Mesures

| Mesure | État | Référence |
|---|---|---|
| Chiffrement en transit (TLS) et au repos (AES-256-GCM des secrets, clé dans le conteneur) | Prévu (K1, K3) | décisions D3, D4 du plan |
| Pseudonymisation | Prévu : `dedupe_key` et `identity_hmac` sont des HMAC, jamais l'identifiant brut | K1, K5 |
| Contrôle d'accès et cloisonnement | Prévu : RLS de foyer, écritures par fonctions bornées au foyer, titulaire seul pour un compte perso, test inter-foyers par donnée | K3 à K5, matrice d'autorisation |
| Journalisation sans donnée | Prévu : aucun montant, libellé, solde, jeton, `state`, `code`, IP ou nom de banque dans un journal ; test sur `caplog` | `docs/normes-api.md` § 3.11 |
| Sauvegardes | Existant : `pg_dump` nocturne chiffré `age` ; **risque nommé** : des opérations réelles dans l'essai entreraient dans cette archive (voir § 4.1) | `docs/exploitation.md` |
| Purge | Prévu (K8) | plan, K8 |
| Fournisseurs | Existant : Supabase, Scaleway (UE) ; Enable Banking : à établir (N9) | § 1.2 |

### 3.2 Appréciation (échelle 1 négligeable à 4 maximal)

| Événement redouté | Impacts | Menaces principales | Mesures | Gravité | Vraisemblance |
|---|---|---|---|---|---|
| Accès illégitime aux opérations (confidentialité) | révélation de dépenses, de tiers, de catégories particulières ; usurpation | autre foyer, ancien membre, fuite de base, clé privée volée, libellé dans un journal | RLS, secrets chiffrés, rotation de clé, coupure immédiate au départ, journaux sans donnée | 3 | 1 |
| Modification non voulue (intégrité) | un virement faux, une dépense mal rangée, une banque étrangère branchée | injection d'un `code`, avance forgée, retour rejoué | `state` lié à la personne, confirmation du compte, validation par la personne, un seul écrivain de « Annoncé » | 2 | 1 |
| Surveillance ou contrainte entre les deux membres (impact sur l'autre) | contrôle d'un conjoint sur les dépenses de l'autre, pression pour brancher ; un perso lisible de l'autre | la lecture mutuelle est **voulue** (décision du propriétaire) ; consentement distinct de l'autre dans Popote, retrait à tout moment, aucun total perso, le départ efface le perso | 2 | 2 |
| Disparition ou indisponibilité | plus de lecture, un point du mois sans chiffres | quota de lectures, panne du prestataire, consentement expiré | rotation des comptes, états « Banque pas à jour », renouvellement tous les 180 jours | 1 | 3 |
| Fuite vers le prestataire du modèle (C6b ouvert) | noms de tiers hors UE, gardés 55 jours chez Google | transfert ; une consigne glissée dans un libellé | fermé par défaut ; nettoyage, sans montant, dédoublonné ; service payant seul (jamais le palier gratuit, qui entraîne, ni un autre fournisseur) ; le pare-feu de la charge refuse un appel qui porterait un prénom du foyer ; le libellé part comme une donnée délimitée, seul un alias de la liste du lot est retenu | 3 | 1 si fermé ; 2 ouvert |

Risques restants (modèle de menaces, acceptés par le propriétaire, revue au 2027-02-01) : fenêtre de 7 jours de
fermeture du consentement chez la banque ; compromission simultanée du conteneur et de la base ; refus d'« Actualiser »
par une banque qui compte toutes les lectures ; fuite du `state` d'une demande en cours ; prestataire dont la
conservation des données n'est pas établie (N9).

## 4. Validation

### 4.1 Plan d'action

| Action | Risque réduit | Responsable | Échéance |
|---|---|---|---|
| lire la déclaration de confidentialité d'Enable Banking, la citer ici, demander un DPA si elle ne dit rien (N9) | prestataire inconnu | propriétaire | avant K3 |
| écrire la politique de confidentialité publique (exigée pour une application de production) | information des personnes | propriétaire | avant G2 b et c |
| ne pas mettre de donnée bancaire réelle dans l'essai : la sauvegarde nocturne de l'essai l'archiverait ; compte du propriétaire seul, preuve effacée à la fin (K9) | fuite par la sauvegarde | propriétaire | K9 |
| poser à Enable Banking la question des comptes d'un second titulaire (joint, perso de l'autre membre) ; geler le traitement 4 pour l'autre membre en attendant | usage hors conditions | propriétaire | avant K3 |
| écrire l'analyse du transfert vers Google (§ 2.2), puis poser la ligne datée `ia_aipd_banque_le` (`ops/ia_pose_les_acceptations.py`) : sans elle, aucun maillon n'admet un libellé bancaire | transfert hors UE | propriétaire | avant d'ouvrir C6b |
| écrire la durée de rotation des sauvegardes et la règle « purger après restauration » | effacement non effectif | propriétaire | avant K8 |
| revoir le modèle de menaces | risques restants | propriétaire | 2027-02-01 |

### 4.2 Avis et décision

- Avis du DPO : sans objet (aucun DPO).
- Avis des personnes concernées : les deux membres du foyer sont les deux utilisateurs ; chacun consent chez sa banque (DSP2) et **dans Popote** (« D'accord » enregistré) ; pour le joint, une seule personne passe l'authentification forte : l'accord de l'autre co-titulaire est celui enregistré dans Popote.
- **Décision sur le classement par un modèle (C6b, question Q1) :** envoyer des libellés nettoyés, sans montant, au
  service payant de l'API Gemini de Google (tout pays, clauses types, 55 jours de garde contre les abus).
  - [x] oui, le propriétaire l'accepte par écrit (12/12/2026) : C6b est livré derrière l'interrupteur
    `POPOTE_BUDGET_CLASSEMENT_PAR_MODELE`, fermé par défaut ; le classeur du plan IA est branché (I21, 13/12/2026) ;
    il s'ouvre une fois l'analyse du transfert (§ 2.2, « Transferts hors UE ») écrite et la ligne datée
    `ia_aipd_banque_le` posée. **Retour arrière :** l'interrupteur à `false`, la ligne datée retirée
    (`delete from public.instance_setting where key = 'ia_aipd_banque_le';`)
  - [ ] non : C6b reste fermé, « À toi de dire » pour ce que les règles ne reconnaissent pas
- **Décision du responsable :** `à remplir` (accepté / accepté avec plan d'action / refusé), `nom : à remplir`,
  `date : à remplir`. Tant que cette ligne n'est pas remplie, aucune donnée bancaire réelle n'entre dans l'essai.
- Consultation préalable de la CNIL (art. 36) : non, le risque résiduel n'est pas élevé.
- Prochaine revue : 2027-02-01, ou à l'arrivée d'un deuxième foyer, d'un changement de prestataire ou de l'ouverture de C6b.
