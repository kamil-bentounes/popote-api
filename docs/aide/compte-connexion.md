---
id: compte-connexion
titre: Entrer sans mot de passe, le code, l’empreinte, déconnexion
ecrans: [/entrer, /entrer/code, /entrer/cle, /compte]
questions:
  - Comment je me connecte ? Il n’y a pas de mot de passe ?
  - Je n’ai pas reçu le code, que faire ?
  - À quoi sert « Activer » l’empreinte ?
  - Comment déconnecter un autre appareil ?
  - L’appli dit « Ta session a expiré », pourquoi ?
  - J’ai oublié mon mot de passe, comment faire ?
# Les écrans sont ceux du front (dépôt popote-web), relus sur son commit dea8c6b ; `verifie_sur` est le commit de ce
# dépôt du même jour (le script du manuel ne connaît que celui-ci).
sources:
  - src/textes/entrer.ts
  - src/textes/compte.ts
  - src/textes/session.ts
  - src/textes/settings.ts
  - src/entrer/Porte.tsx
  - src/entrer/PageCode.tsx
  - src/entrer/PageCle.tsx
  - src/entrer/Renvoi.tsx
  - src/routes/entrer.cle.tsx
  - src/routes/entrer.index.tsx
  - src/compte/PageCompte.tsx
  - src/compte/MesEmpreintes.tsx
  - src/compte/usePreuveAuBesoin.tsx
  - src/settings/SettingsTopics.tsx
verifie_sur: 5d6a2db4
---
## Entrer

Popote n’a pas de mot de passe. Sur l’écran d’entrée, écris « Ton e-mail », puis « Continuer » : « Pas de mot de passe. Je t’envoie un code. » Une adresse mal écrite : « Il manque quelque chose dans cette adresse. »

## Le code par mail

« Regarde tes mails » : un code à 6 chiffres part vers ton adresse. Il marche 10 minutes. Tape-le dans « Code à 6 chiffres » : « C’est le bon ! », et tu entres. Un code faux ou trop vieux : « Ce code ne marche pas (faux ou expiré). »

Rien reçu ? Regarde dans les indésirables, puis « Recevoir un nouveau code » (le bouton attend un peu : « Nouveau code dans … s »). Après trop de demandes : « Trop de demandes. Réessaie dans … », et l’écran du code affiche « Nouveau code possible dans … ». « Retour » ramène à l’adresse.

## L’empreinte

Après une entrée par code, sur un appareil qui n’a pas encore d’empreinte, Popote propose « La prochaine fois, ton doigt suffit ». « Activer » l’enregistre : ton empreinte, ton visage, ou le code de ton ordinateur. « Plus tard » passe. L’écran ne vient pas si ton navigateur ne sait pas le faire.

Ensuite, l’écran d’entrée dit « Content de te revoir » : « Entrer avec mon empreinte », ou « Recevoir un code par mail ». Annulée ou refusée : « Pas grave. Réessaie, ou reçois un code. »

## Mon compte

Dans les réglages, la ligne « Mon compte » :

- **« Mes appareils »** : les appareils connectés, « ici » pour celui que tu tiens. « Déconnecter » en ferme un ; « Déconnecter tous les autres » les ferme tous sauf celui-ci.
- **« Mes empreintes »** : « Renommer », « Retirer », « En ajouter une » (dix au plus).
- **« Me déconnecter »** : cet appareil seulement, retour à l’écran d’entrée.

Toucher à une empreinte, télécharger tes données, quitter le foyer ou supprimer ton compte peut demander « Prouve que c’est toi » : ton empreinte, ou un code par mail.

## Quand la session expire

L’écran d’entrée revient avec « Ta session a expiré. Reconnecte-toi pour continuer. » Une fois entré, tu retrouves la page où tu étais.

## Ce que l’appli ne fait pas

- Il n’y a plus de mot de passe : ni « mot de passe oublié », ni mot de passe à changer. Tu entres par un code reçu par mail ou par ton empreinte.
- Je n’ai pas trouvé de connexion par Google ou Apple, ni de moyen de changer l’adresse e-mail d’un compte.
