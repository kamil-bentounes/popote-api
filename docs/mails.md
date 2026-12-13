# Les e-mails

> Cette page décrit ce qui part **après la bascule de 0.4bis** (connexion sans mot de passe) : elle est fusionnée le
> jour J par la fiche de bascule (`docs/exploitation.md` § 11), pas avant.

## Ce qui part

Tous les mails de compte partent de l'API, par **Scaleway Transactional Email**. Les réglages, la clé d'envoi, la
lecture d'un envoi et le rendu sont dans `docs/exploitation.md` (« Les mails : le code de connexion et
l'invitation », « La file d'envoi », « L'envoi réel »). Les textes sont dans `src/popote_api/infra/mails_textes.py`.

| Mail | Objet | Quand | Chemin |
|---|---|---|---|
| **Code de connexion** | « Ton code de connexion Popote » | L'adresse saisie à l'entrée, ou « Recevoir un nouveau code ». Six chiffres, dix minutes. | Direct, après la réponse |
| **Code d'un geste sensible** | « Confirme ton geste sur Popote » | « Prouve que c'est toi » par code (empreintes, données, départ). | Direct |
| **Invitation** | « <prénom de l'hôte> t'a gardé une place en cuisine » | L'hôte invite (prénom et adresse), ou « Renvoyer ». Le lien `/invitation#<jeton>` vaut jusqu'à la date écrite dans le mail. | Direct |
| **Code d'invitation** | « Ton code pour rejoindre Popote » | L'invité ouvre un lien que l'hôte lui a transmis lui-même (lien de secours) : le code part à l'adresse de l'invitation, jamais ailleurs. | Direct |
| **Avis de sécurité** | « Nouvelle connexion à ton compte Popote », « Une clé d'accès a été ajoutée à Popote », « … retirée de Popote » | Une entrée par code sur un compte qui a une empreinte (sans empreinte, le code est la voie ordinaire), une empreinte ajoutée ou retirée. | Direct |
| **Demande de nouveau lien** | « Une demande de nouveau lien » | À l'hôte : l'invité dont le lien est mort en demande un autre. | File `mail_outbox` |
| **Retrait** | « Tu n'es plus dans le foyer de <prénom> » | À la personne retirée du foyer. | File |
| **Départ de l'autre** | « Un départ dans ton foyer » | À la personne qui reste quand l'autre quitte le foyer. | File |
| **Rappel d'effacement** | « Ton compte Popote s'efface dans 7 jours » | À une personne sans foyer, sept jours avant l'effacement de son compte. | File |

« Direct » : envoyé après la réponse, une fois ; un échec est journalisé sans adresse ni code. « File » : la base le met
en file dans la transaction de son effet et le renvoie jusqu'à son échéance ; un mail abandonné écrit `mail_abandonne`
dans `security_event` (l'alerte).

**Supabase Auth n'envoie plus rien.** Plus de lien magique ni de réinitialisation : les gabarits `recovery.html` et
`magic_link.html` sont retirés (S15). Sur l'essai et la prod, le gabarit de récupération est vidé et les inscriptions
fermées par `PATCH /v1/projects/$REF/config/auth` (le script de A9 pour l'essai, la fiche de bascule pour la prod).

## Les rappels de l'appli actuelle : Gmail

Les rappels par mail (« Sortir du congélateur », « Choisir les repas »…) partent de la fonction `rappels`, par le SMTP de
Gmail avec un **mot de passe d'application** (secrets de la fonction : `GMAIL_USER`, `GMAIL_APP_PASSWORD`). Ils ne
passent ni par Supabase Auth, ni par Scaleway.

Le mot de passe d'application ne se génère pas depuis un script : il demande le compte Google.

1. La validation en deux étapes doit être **active** : `myaccount.google.com/security` → « Validation en deux étapes ».
   Sans elle, la page suivante n'existe pas.
2. `myaccount.google.com/apppasswords`, nom de l'application : `Popote rappels`.
3. Google affiche **seize caractères en quatre groupes**, une seule fois. Les copier sans les espaces dans le secret
   `GMAIL_APP_PASSWORD` de la fonction (tableau de bord, **Edge Functions** → **Secrets**).

> Ce n'est **pas** le mot de passe du compte Google, et il ne donne accès qu'à l'envoi. Il se révoque depuis la même
> page, sans toucher au compte. Gmail plafonne à **500 envois par jour**.

## ⚠️ Ne jamais lancer `supabase config push` sur ce projet

`supabase/config.toml` porte les réglages du développement local (`site_url = http://localhost:5173`, inscriptions
ouvertes : `enable_signup = true`). `config push` **écraserait ceux du projet hébergé** : adresse du site, inscriptions fermées, gabarit de
récupération vidé. `supabase config diff` est en lecture seule et reste sans danger.

## Pourquoi l'invitation repart par mail

Jusqu'à la bascule, l'invitation n'envoyait aucun mail (décision du 19/10/2026) : elle passait par `inviteUserByEmail`,
dont le lien de connexion mourait au bout d'une heure, que les antivirus de messagerie consommaient en l'ouvrant avant
la personne, et qui partait par le SMTP intégré (deux mails par heure, souvent en indésirables).

Ce qui a changé (0.4bis S12 et S13) : l'envoi passe par Scaleway et un domaine à nous ; le lien vaut des jours, pas une
heure ; l'ouvrir ne consomme rien (le jeton est après `#`, l'acceptation est un geste) ; « Renvoyer » existe, borné ; et
un lien que l'hôte transmet lui-même demande un code envoyé à l'adresse de l'invitation, pour que l'hôte ne puisse pas
entrer à sa place.
