# L'assistant

Le socle de l'assistant de la 0.5 (plan `popote-web/docs/superpowers/plans/2026-11-13-socle-0-5-ia.md`) : un
routeur de modèles devant des adaptateurs, des graphes `langgraph`, aucune clé dans le dépôt. Le code vit dans
`src/popote_api/ia/`. `docs/llm.md` décrit l'ancienne génération (« Envie spéciale »), qu'il remplacera.

## Les clés

Une clé par fournisseur-palier, toutes facultatives, lues par `ia/config.py` :

| Variable | Palier | Note |
|---|---|---|
| `POPOTE_GEMINI_API_KEY` | `gemini_gratuit` | la clé de l'ancienne appli : quotas du jour partagés avec elle |
| `POPOTE_GEMINI_API_KEY_PAYANT` | `gemini_payant` | un autre projet Google, prépayé ; égale à la précédente, le démarrage échoue |
| `POPOTE_GROQ_API_KEY` | `groq` | |
| `POPOTE_CLOUDFLARE_ACCOUNT_ID` et `POPOTE_CLOUDFLARE_AI_TOKEN` | `cloudflare` | l'un ne va pas sans l'autre ; le jeton n'a que Workers AI |
| `POPOTE_ANTHROPIC_API_KEY` | `anthropic` | dormant |

- **Une clé absente écarte son palier** : le démarrage le dit en une ligne, sans jamais écrire une clé.
- **Aucune clé** : l'assistant est indisponible, le reste de l'API démarre.
- **Le jeton de déploiement Cloudflare n'est jamais lu** : ni le code, ni l'image, ni les workflows ne le
  nomment (`tests/unit/test_architecture.py`).
- Les SDK des fournisseurs ne s'importent que dans `ia/adaptateurs/`, et aucun module n'importe `langchain*`.

## Ce qui ne sort pas

- **Télémétrie** : `ia/telemetrie.py` pose `LANGSMITH_TRACING`, `LANGCHAIN_TRACING` et leurs variantes `_V2` à
  `false` au démarrage, et vide le cache où LangSmith les garde ; un test refuse toute connexion sortante
  pendant qu'un graphe tourne.
- **Journaux** : ceux des SDK de modèles, de `httpx`, de `langgraph` et de `langsmith` sont relevés à
  `WARNING` et réduits au modèle du message (`journal.Reduction`), même si un diagnostic les rabaisse à
  `debug` : à ce niveau, ils écriraient le corps des requêtes. Un avertissement sans arguments a pu être
  formé avant l'appel (f-string, l'état du graphe dedans) : il est retiré.
- **Points de reprise** : l'image pose `LANGGRAPH_STRICT_MSGPACK=true` ; un point de reprise ne désérialise
  que les types qu'il connaît.

## Licences

`tests/unit/test_licences.py` lit les métadonnées des paquets installés et n'admet que MIT, MIT-CMU (Pillow),
BSD, Apache-2.0, PSF, ISC et MPL-2.0 ; la LGPL-3.0 seulement pour `psycopg`. Une licence illisible est refusée.

## Failles acceptées

`orjson` 3.13.0, tiré par langsmith, `langgraph-sdk` et `langgraph-checkpoint-postgres`, porte
CVE-2026-111182, -111186, -111189 et -120506, sans version corrigée ; langgraph ne s'importe pas sans lui.
Rien ne l'appelle : un graphe et ses points de reprise passent par `ormsgpack`, la télémétrie est coupée
(`tests/unit/ia/test_orjson_inutilise.py` piège ses entrées), et aucun module n'importe `orjson`,
`langgraph_sdk`, `langgraph.pregel.remote` ni `langgraph.store.postgres` (`test_architecture.py`).
`pip-audit` ignore ces quatre failles (`.github/workflows/ci.yml`) jusqu'au correctif.
