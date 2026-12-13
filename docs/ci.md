# La CI

Le compte gratuit fait tourner 20 jobs à la fois, pour `popote-api` et `popote-web` ensemble ; une dizaine de
chantiers poussent en même temps. Ce qui compte n'est donc pas la durée d'un run, mais le nombre de jobs
multiplié par leur durée (les minutes-jobs) : c'est elle qui fait la file d'attente.

## Ce qui tourne, et quand

| Job (`ci.yml`, `workflows.yml`, `codeql.yml`) | Brouillon | Prête, `main` |
|---|---|---|
| `python` : ruff, mypy, tests unitaires (`-n auto`), pip-audit | oui | oui |
| `secrets` : gitleaks (dépôt public : un secret poussé est exposé tout de suite) | oui | oui |
| `base` : pile Supabase, tests d'intégration (en série), Vitest | non | oui |
| `contrat`, `image` (trivy), `semgrep`, `workflows` (actionlint, zizmor), `dependances` | non | oui |
| `analyse` (CodeQL : actions, JavaScript et TypeScript, Python ; aussi chaque lundi) | non | oui |
| `migre-essai`, `deploie-essai` | non | `main` seulement |

Le passage en prêt (`ready_for_review`) lance la CI complète et annule celle du brouillon (`concurrency`).
CodeQL tourne dans `codeql.yml`, un seul job pour les trois langages, et plus dans la configuration par défaut
du dépôt : elle lançait trois jobs à chaque poussée, brouillons compris (2,9 minutes-jobs). Les deux ne
coexistent pas : GitHub refuse les analyses d'un workflow tant que la configuration par défaut est active.
Les workflows de sauvegarde, de restauration et de réveil de l'essai ne changent pas.

## Pourquoi un brouillon ne peut pas être fusionné sans la CI complète

La protection de `main` exige `base`, `secrets`, `semgrep`, `python`, `image`, `contrat`, `workflows` et
`dependances`. Un job sauté par `if:` compte comme **réussi** pour elle. Sur un brouillon, chaque job sauté
porte donc un autre nom : GitHub n'évalue pas le `name:` d'un job sauté et affiche l'expression brute,
`github.event.pull_request.draft && 'base (au passage en prêt)' || 'base'`. Le contrôle requis `base` reste
absent, et la fusion bloquée, tant que la CI complète n'a pas réussi sur le dernier commit (un brouillon ne se
fusionne pas, et une demande prête rejoue tout à chaque poussée).

Les scripts de fusion des intégrateurs (`file.sh`, `fusionne.py`, hors dépôt) passent la demande en prêt,
attendent la CI complète, et refusent de fusionner tant qu'un contrôle requis par la protection n'a pas
réussi sur ce commit. Ils ne s'en remettent pas à GitHub : leur jeton est celui d'un administrateur, et la
protection ne s'applique pas aux administrateurs.

## Mesures

Relevées par l'API REST (runs, puis jobs, puis étapes ; `started_at` → `completed_at`), avec
`outils-orchestration/mesure-ci.py`, hors dépôt. Une minute-job est une minute d'un runner occupé.

Avant : les 50 derniers runs de chaque workflow au matin du 12/12. Après : les runs de la demande #567.

| Par poussée | Avant | Après, brouillon | Après, prête ou `main` |
|---|---|---|---|
| `ci.yml` + `workflows.yml` | 20,1 min-jobs, 8 jobs | 2,5 min-jobs, 2 jobs | ≈ 20 min-jobs, 8 jobs (inchangé) |
| CodeQL | 2,9 min-jobs, 3 jobs | rien | 1 job (durée à relever au premier run) |

| Job ou étape (médiane, minutes) | Avant | Après |
|---|---|---|
| `python` | 3,8 | 2,4 |
| › tests unitaires (`-n auto`) | 3,4 | 2,0 |
| `base` | 14,0 | inchangé (en série, de 11 à 17 selon le run) |
| › tests d'intégration | 8,5 | inchangé |
| › Vitest | 3,4 | inchangé |
| › démarrage de la pile Supabase | 1,2 | inchangé |
| `image`, `semgrep`, `contrat`, `secrets` | 0,8 ; 0,6 ; 0,3 ; 0,2 | identiques |
| `workflows`, `dependances` | 0,2 ; 0,1 | identiques |

Run complet de #567 (12/12) : 22,4 minutes-jobs, dont `base` 17,4. Le même matin, sans changement de code
du job, `base` a duré de 11,2 à 17,4 minutes selon les demandes : la durée d'un run complet varie plus que ce
que cette demande y change.

94 des 100 derniers runs de `ci.yml` venaient d'un brouillon : une poussée coûte en moyenne
0,94 × 2,5 + 0,06 × 23 ≈ 3,7 minutes-jobs, CodeQL compris, au lieu de 23.

Tests d'intégration sous `-n 4` (essai du 12/12) : 5,1 minutes au lieu de 8,5, mais dix-neuf tests tombent ; ils
comptent des lignes de toute la base (départs, mails sortants, plafond de défis vivants) et voient celles des
autres processus. Ils restent en série tant qu'ils ne sont pas rendus sûrs en parallèle.

Le soir du 12/12, `base` dure de 22 à 24 minutes sur une demande prête, dont 17 à 18 pour les tests
d'intégration (1012 à 1082 s) : son délai passe de 25 à 40 minutes, après deux runs coupés au délai (#423, #389).
Le 13/12, `base` dure de 25 à plus de 40 minutes (vitest 4 à 6, intégration 16 à 33, en série) et trois
demandes saines sont coupées à 40 minutes : le délai passe à 60, le temps de rendre le job plus court.

`base` ne dépend pas de `python` : un job qui en attend un autre n'entre dans la file qu'à sa fin, et la file
dure plus que `python` (mesuré : `base` est entré dans la file 36 minutes après le reste du run).

## Ce qui n'a pas été fait, et pourquoi

- **Filtres de chemins** (docs seules → pas de tests) : 2 demandes sur les 58 dernières fusionnées ; des
  tests lisent `docs/` (`aide.test.ts`, `test_moi`, ruptures admises) ; un workflow filtré ne rapporte pas ses
  contrôles requis, et la demande ne se fusionne plus.
- **Regrouper les petits jobs** (`contrat`, `image`, `semgrep`, `secrets`, `workflows`, `dependances`) en
  un seul : six places de moins par run complet, mais les noms des contrôles requis changent ; c'est un
  réglage de la protection, à décider par Kamil.
- **Cache des images Docker de Supabase** : le démarrage prend 1,2 minute et tire de `ghcr.io` ; un cache de
  plusieurs gigaoctets se restaure à peine plus vite et chasse les caches `uv` et `npm` (10 Go par dépôt).
- **uv, npm, ruff, mypy** : déjà en cache, chaque étape dure moins de 5 secondes.
