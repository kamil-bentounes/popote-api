# Les e-mails

## Ce qui part aujourd’hui

L’API envoie elle-même ses mails, derrière l’interface `EnvoiMail` (`src/popote_api/infra/mails.py`) : Scaleway
Transactional Email sur l’essai et la prod, Mailpit en local (réglages et preuves : `docs/exploitation.md`,
« L’envoi réel »). Sept messages : le code de connexion (et ses variantes de réauthentification et d’invitation),
l’invitation, l’avis de sécurité (connexion par code, clé d’accès ajoutée ou retirée), la demande de nouveau lien,
le retrait du foyer, le départ de l’autre et le rappel d’effacement. Les rappels du quotidien, eux, partent de la
fonction Edge `rappels`, par SMTP, hors de cette interface (`supabase/functions/_shared/rappels/`).

- **Les textes** sont dans `src/popote_api/infra/mails_textes.py`, et nulle part ailleurs. Ils écrivent
  l’apostrophe typographique (’), comme les écrans ; un test le vérifie sur l’objet, le texte et le HTML.
- **La mise en page** est dans `src/popote_api/infra/mails_gabarit.py` : un HTML et un texte tirés d’un même
  contenu, au style de l’appli, en clair et en sombre. Sous le bouton, le lien reste en clair, en petit, précédé de
  « Le bouton ne marche pas ? Copie ce lien : » : un client de messagerie peut casser le bouton.
- **Les instantanés** de chaque mail sont dans `tests/unit/snapshots/mails/`. Après un changement voulu :
  `REGENERE_LES_INSTANTANES=1 uv run pytest tests/unit/test_mails_html.py -k instantane`, puis relire le diff.
  Regarder aussi le rendu à 390 px de large, en clair et en sombre (un navigateur sans tête suffit : ouvrir le
  `.html` de l’instantané avec `colorScheme` à `light` puis `dark`).

## L’ancienne appli, jusqu’à la bascule

L’ancienne appli (GitHub Pages) n’envoie pas de mail d’invitation, exprès (décision du 19/10/2026) : la fonction
`invite` rend le lien `/invite/<jeton>`, que l’hôte envoie lui-même. Son lien magique passe par le SMTP intégré de
Supabase (2 mails par heure, souvent en indésirables). Les sections suivantes ne concernent qu’elle.

### Le réglage à faire : SMTP applicatif

Il couvre **tout** d'un coup — lien magique, réinitialisation, confirmation — là
où Resend ne couvrirait que l'invitation. C'est la seule raison de le préférer.

#### 1 · Le mot de passe d'application Gmail

Il ne se génère pas depuis un script : il demande le compte Google.

1. La validation en deux étapes doit être **active** :
   `myaccount.google.com/security` → « Validation en deux étapes ».
   Sans elle, la page suivante n'existe pas.
2. `myaccount.google.com/apppasswords`
3. Nom de l'application : `Supabase batchcooking`.
4. Google affiche **seize caractères en quatre groupes**. Ils ne seront plus
   jamais affichés. Copier sans les espaces.

> Ce n'est **pas** le mot de passe du compte Google, et il ne donne accès qu'à
> l'envoi. Il se révoque depuis la même page, sans toucher au compte.

#### 2 · Le réglage, dans le tableau de bord

`supabase.com/dashboard/project/mjlxfffdirlqmmjzhorg` → **Authentication** →
**Emails** → onglet **SMTP Settings** → *Enable Custom SMTP*.

| Champ | Valeur |
|---|---|
| Sender email | l'adresse Gmail elle-même |
| Sender name | `Popote` |
| Host | `smtp.gmail.com` |
| Port | `465` |
| Username | l'adresse Gmail |
| Password | les seize caractères, **sans espaces** |
| Minimum interval between emails | `60` secondes |

Puis, juste en dessous, **Rate limits** → `Emails per hour` : le passer de **2**
à `30`. C'est ce plafond-là qui bloque aujourd'hui, pas le SMTP.

#### 3 · Vérifier

Se déconnecter, « Première fois, ou mot de passe oublié ? », entrer l'adresse.
Le mail doit arriver en moins d'une minute, expédié de l'adresse Gmail. S'il
n'arrive pas : Dashboard → **Logs** → **Auth Logs**, l'erreur SMTP y est en
clair (presque toujours un mot de passe recopié avec ses espaces).

Gmail plafonne à **500 envois par jour**. Pour deux personnes, c'est sans objet.

### ⚠️ Ne jamais lancer `supabase config push` sur ce projet

Le projet hébergé porte les bonnes valeurs :

```
site_url                 = https://kamil-bentounes.github.io/batchcooking/
additional_redirect_urls = https://kamil-bentounes.github.io/batchcooking/**
```

`supabase/config.toml` porte celles du développement local
(`http://localhost:5173`), et `config push` **écraserait les premières par les
secondes** — les liens magiques renverraient alors vers une machine locale, et
plus personne ne pourrait se connecter.

`supabase config diff` est en lecture seule et reste sans danger.

### Pourquoi l'invitation de l'ancienne appli n'envoie pas de mail

Elle passait par `inviteUserByEmail` : le mail portait un lien de connexion
Supabase, mort au bout d'**une heure** (`mailer_otp_exp`), consommé par les
antivirus de messagerie qui l'ouvrent avant la personne, et parti par le SMTP
intégré (deux mails par heure, souvent en indésirables). Cinq invitées réelles
n'ont jamais dépassé la création de compte ; le 30 septembre, l'une a ouvert un
mail vieux de huit jours.

Le lien de l'application, lui, vaut trente jours et ne dépend d'aucun mail.
`APP_BASE_URL` reste un secret de la fonction `invite` : il fait le lien qu'elle
rend à l'ancien paquet.
