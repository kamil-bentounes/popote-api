# Popote — documentation

| Doc | Contenu |
|---|---|
| [`api.md`](api.md) | Surface d'API : tables, verbes autorisés, fonctions RPC, Edge Functions |
| [`cycle.md`](cycle.md) | Le cycle : les états, la séquence, ce que produit une session |
| [`plan-de-cuisine.md`](plan-de-cuisine.md) | Le plan d'une session de cuisine : ce que la recherche cherche, ses candidats, ses essais |
| [`schema.md`](schema.md) | Modèle de données et règles d'isolation |
| [`ingestion.md`](ingestion.md) | Remplir le catalogue de recettes |
| [`llm.md`](llm.md) | Quel modèle, où, ce qu'il voit, ce qu'il coûte |
| [`ia.md`](ia.md) | L'assistant de la 0.5 : les clés des modèles, ce qui ne sort pas, les licences |
| [`prix.md`](prix.md) | Le ticket de caisse, le rapprochement, les prix appris |
| [`suivi.md`](suivi.md) | Le tableau de bord : jours non renseignés, deux graphiques, budget |
| [`prompts.md`](prompts.md) | Les prompts, le schéma strict, la lecture de photo |
| [`mails.md`](mails.md) | Ce qui part par e-mail, et le réglage SMTP à faire |
| [`dev.md`](dev.md) | Lancer le projet en local |
| [`normes-api.md`](normes-api.md) | Les normes d'API : adresses, codes, erreurs, écritures sûres, limites, contrat (§ 3 de la spec du socle) |
| [`securite.md`](securite.md) | Connexion, sessions, rôles de base, photos, sécurité de l'API (§ 4, 5.1, 6, 7 de la spec du socle) |
| [`exploitation.md`](exploitation.md) | Opérations sur un projet hébergé : droits d'un projet neuf, migrations, sauvegardes, environnements, bascule |
| [`ci.md`](ci.md) | La CI : ce qui tourne sur un brouillon et sur une demande prête, la garde de la fusion, les mesures |
| [`preuves-0.2.md`](preuves-0.2.md) | Les six preuves de l'étape 0.2 et leur état |
| [`inventaire-surface.md`](inventaire-surface.md) | Les appels que le front fait aujourd'hui à Supabase : la liste des routes de l'étape 0.5 |
| [`preuves-banque.md`](preuves-banque.md) | Ce qu'Enable Banking fait vraiment : les inconnues du Budget, leurs relevés (script `ops/banque_essai.py`) |
| [`preuves-0.6.md`](preuves-0.6.md) | Les critères de voix et de photo des specs et la preuve de 0.6 qui ferme chacun (script `ops/releve_criteres_voix_photo.py`) |
| [`security/aipd-budget-banque.md`](security/aipd-budget-banque.md) | L'analyse d'impact de la lecture de la banque |
| [`security/aipd-images-et-son.md`](security/aipd-images-et-son.md) | L'analyse d'impact des photos et du son lus par un modèle |
| [`security/threat-models/budget-banque.md`](security/threat-models/budget-banque.md) | Le modèle de menaces de la banque |

## Référence

La [spec du socle](https://github.com/kamil-bentounes/popote-web/blob/main/docs/superpowers/specs/2026-11-12-socle-design.md) et le [plan de l'étape 0.2](https://github.com/kamil-bentounes/popote-web/blob/main/docs/superpowers/plans/2026-11-12-socle-0-2.md) sont dans `popote-web`, `docs/superpowers/`.
Les documents ci-dessus en sont découpés et renvoient à elle ; en cas d'écart, la spec fait foi.
Les conventions du front sont dans `popote-web/docs/conventions.md`.
