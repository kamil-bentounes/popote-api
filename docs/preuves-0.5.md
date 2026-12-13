# Preuves de l'étape 0.5

Chaque section dit ce qui est vérifié, comment, et ce qui reste une hypothèse à confirmer par un appel réel.
Aucun appel payant n'a été fait : les SDK installés ont été lus (introspection, sources du paquet) et exercés
contre un transport HTTP simulé.

## Reconnaissance des SDK Groq et Cloudflare (I3c)

### Groq 1.7.0

Vérifié dans le paquet installé et par les tests de `tests/unit/ia/test_adaptateur_groq.py` :

- `AsyncGroq(api_key, base_url, max_retries, http_client)` ; `chat.completions.with_raw_response.create(...)`
  rend la réponse HTTP (`.headers`) et `await .parse()` l'objet, un `AsyncStream` quand `stream=True` (à
  fermer par `await stream.close()`). Il n'y a pas de `stream_options` : l'usage d'un flux arrive dans le
  dernier morceau, sous `x_groq.usage`.
- L'usage : `prompt_tokens` (cache compris, `prompt_tokens_details.cached_tokens`), `completion_tokens`
  (raisonnement compris, `completion_tokens_details.reasoning_tokens`).
- `include_reasoning=False` retire le raisonnement de la réponse ; il exclut `reasoning_format`.
  `reasoning_effort` prend `low`, `medium`, `high` (Qwen accepte aussi `none` et `default`).
- La sortie structurée stricte (`response_format: json_schema, strict: true`) veut chaque propriété dans
  `required` et `additionalProperties: false` sur chaque objet ; elle ne se combine ni avec le flux ni avec
  les outils (documentation de Groq).
- Les erreurs : `APIStatusError` (avec statut, `body` = l'objet JSON entier) ; une erreur au milieu d'un
  flux SSE lève `APIError` sans statut, `body` = l'objet `error` seul ; `APITimeoutError` hérite
  d'`APIConnectionError`, qui hérite d'`APIError`.
- Les en-têtes de limite : `x-ratelimit-remaining-requests` et `-reset-requests` parlent du **jour**,
  `-remaining-tokens` et `-reset-tokens` de la **minute** ; la remise s'écrit en durée Go (`2m59.56s`,
  `250ms`) ; `retry-after`, en secondes, n'accompagne qu'un `429`.
- La dictée : `audio.transcriptions.create(model, file, language, response_format, timeout)` ; le type
  `Transcription` ne déclare que `text`, la durée d'un `verbose_json` se lit dans `model_extra`. Groq facture
  10 s au moins et refuse un fichier de plus de 25 Mo.
- Le client lit `GROQ_API_KEY`, `GROQ_BASE_URL` et `GROQ_CUSTOM_HEADERS` dans l'environnement de l'hôte.
  L'adaptateur passe la clé et l'adresse lui-même. Les en-têtes de `GROQ_CUSTOM_HEADERS` sont posés **après**
  la clé (`default_headers`) : un `Authorization` y remplacerait la nôtre. L'adaptateur refuse de se
  construire quand la variable existe.
- Une réponse `200` qui n'est pas du JSON (la page d'un intermédiaire) est rendue telle quelle, en `str` ; un
  JSON tronqué lève `JSONDecodeError`, dans un flux aussi.
- Une requête plus grosse que la limite de la minute est refusée en `413`, code `rate_limit_exceeded`.

Hypothèses, à confirmer au premier appel réel :

- un `429` d'une limite du jour sur les jetons ou les secondes d'audio dit `per day` dans son message
  (« … on tokens per day (TPD) … ») : seule la limite du jour sur les requêtes a son en-tête ;
- la durée d'une dictée arrive dans le champ `duration` d'un `verbose_json` (sinon l'adaptateur compte les
  10 s du minimum) ;
- Groq accepte, pour un tour d'outils, les identifiants d'appel que l'adaptateur synthétise (`appel_<tour>_<n>`) :
  nos blocs ne gardent pas ceux que le modèle avait rendus.

### Cloudflare 5.9.0

Vérifié dans le paquet installé, sur un transport simulé, et dans la documentation du modèle (12/12/2026). Le
SDK porte les outils et la vision ; la tâche ne s'arrête donc pas, mais **`ai.run` ne sert pas** :

- **`ai.run` encode les `/` du modèle** : `path_template` fait de `@cf/qwen/qwen3.8-27b` un
  `@cf%2Fqwen%2Fqwen3.8-27b`, et Cloudflare répond `400` « No route for that URI » (code 7000). Le défaut est
  connu et ouvert depuis le 10/05/2026 : <https://github.com/cloudflare/cloudflare-python/issues/2718>.
  L'adaptateur appelle donc `client.post` **du même client** (même jeton, mêmes erreurs typées, même
  `max_retries=0`) sur `/accounts/{compte}/ai/run/@cf/…`, barres gardées ; un test vérifie le chemin brut.
- `ai.run` ne transmet que ses paramètres nommés (`max_tokens`, pas `max_completion_tokens` ni
  `reasoning_effort`) et lit toute réponse en JSON, `stream=True` compris : **pas de flux**, le texte arrive
  d'un bloc. `parse()` rend un `dict` : l'union `AIRunResponse` ne type rien ; l'adaptateur valide le
  `result` par ses propres modèles Pydantic.
- **`@cf/qwen/qwen3.8-27b` rend la forme de chat d'OpenAI** (`choices[].message`, `finish_reason`, `usage`
  avec `prompt_tokens_details.cached_tokens` et `completion_tokens_details.reasoning_tokens`), pas
  l'ancienne forme `response` de Workers AI ; il prend `messages` (parties `text` et
  `image_url` en `data:<type>;base64,…`), `tools` au format `function`, `response_format` en
  `json_schema` (`strict` admis) et une réflexion `low`, `medium` ou `xhigh` (**`xhigh` par défaut**).
- **`@cf/openai/whisper-large-v3-turbo`** prend `audio` en base64 (le SDK le type en liste de nombres) et
  `language` ; il rend `text` et `transcription_info.duration`, en secondes.
- **Aucun neurone n'est rendu** : le compteur est à nous (`prix.neurons_used` : 40 909 et 290 909 neurones par
  million de jetons, l'entrée lue du cache comptée pleine ; 46,63 par minute d'audio), arrondi au supérieur.
- Le client lit `CLOUDFLARE_API_KEY`, `CLOUDFLARE_EMAIL`, `CLOUDFLARE_API_USER_SERVICE_KEY`,
  `CLOUDFLARE_BASE_URL`, `CLOUDFLARE_CUSTOM_HEADERS` et le jeton de l'API de l'hôte ; ses en-têtes
  préfèrent **l'e-mail et la clé globale au jeton**, et `X-Auth-Key` part à côté du jeton. L'adaptateur passe
  son jeton et l'adresse explicitement, et refuse de se construire si l'hôte pose l'une des quatre autres.
- **Les erreurs** (<https://developers.cloudflare.com/workers-ai/platform/errors/>) : enveloppe
  `{"errors": [{"code", "message"}], "success": false}` ; `3036` (`429`, « daily free allocation ») est le
  quota du jour ; `4006`, non documenté, dit la même chose et arrive aussi en `400`
  (<https://github.com/cloudflare/developer-platform/issues/90>) ; `3040` (`429`) est la capacité pleine ;
  `401`, `403` (`5035`, `3023`, `5018`, `3041`) un accès refusé ; `408` (`3007`, `3008`) un délai ; `400`,
  `404` (`3042`), `410` (`5028`) et `413` (`3006`) une requête invalide.
- **La remise à zéro de 00:00 UTC n'est pas fiable** : des comptes gratuits ont reçu `4006` jusqu'à 24 h
  après l'épuisement, et un passage a dépassé le pool de 3 000 neurones sans échec
  (<https://github.com/cloudflare/cloudflare-docs/issues/34137>). Le routeur (I17b) et les compteurs de
  maillon (I4c) ne doivent pas tenir le maillon pour revenu à minuit sur la seule foi de l'heure.

Le niveau de réflexion part donc toujours écrit (`reasoning_effort`), et une réponse arrêtée au plafond
(`finish_reason: "length"`) est écartée comme `transitoire`.

Non vérifié sans appel réel, à confirmer au premier jeu d'évaluation : que `reasoning_effort: low` laisse de la
place à la réponse dans `max_tokens` (qui compte la réflexion) et que la réflexion n'arrive pas dans `content` ; que `arguments` d'un
appel d'outil est une chaîne JSON (la forme d'OpenAI) ; que `usage` est toujours rendu (sans lui, la réponse
est refusée : les neurones ne se compteraient plus).

## Le checkpointer à travers Supavisor (tête de I2a)

Question du plan : `AsyncPostgresSaver` et le mode pipeline de psycopg passent-ils le pooler Supavisor en
mode transaction (port 6543) ? Si non, la branche de repli pose `supports_pipeline = False`.

**Conclusion : le pipeline passe. Branche retenue : garder le saver officiel tel quel, sans
`supports_pipeline = False`.**

### Montage

Le 12/12/2026, sur l'instance d'essai (jamais la prod), Postgres 17.11 ; langgraph 1.2.18,
langgraph-checkpoint-postgres 3.2.0, psycopg 3.3.6 et psycopg-pool 3.3.3, libpq 18.0.

- Le saver tourne sous le rôle `popote_api` (ses réglages : `statement_timeout` 8 s, `lock_timeout` 5 s,
  `idle_in_transaction_session_timeout` 15 s), sur le réglage de pool de `cree_pool` : autocommit,
  `prepare_threshold=None`, 0 à 3 connexions. Sérialiseur strict (`LANGGRAPH_STRICT_MSGPACK=true`).
- Ses tables vivent dans un schéma jetable `popote_api`, créé par `postgres` : `"$user"` le met en tête du
  `search_path` du rôle, sans rien changer au rôle. `nettoie` le supprime ; vérifié absent ensuite.
- Le graphe est celui de la preuve P1 du plan (appel de modèle, `interrupt`, reprise validée, écriture), et
  chaque étape tourne dans un processus neuf, comme une reprise après le sommeil du conteneur.
- La même preuve tourne en direct sur un conteneur jetable `supabase/postgres:17.11.0.006` (même rôle, mêmes
  réglages, sans pooler) pour séparer ce qui tient au pooler.

```sh
set -a; . ~/.config/popote/secrets.env; set +a     # lu sans rien afficher
uv run python ops/preuve_supavisor_checkpointer.py prepare
uv run python ops/preuve_supavisor_checkpointer.py preuve
uv run python ops/preuve_supavisor_checkpointer.py preuve --sans-pipeline
uv run python ops/preuve_supavisor_checkpointer.py nettoie
```

Les quatre commandes sortent en 0. Extraits de la sortie (essai, avec le pipeline ; la référence n'est
jamais affichée) :

```text
== init
init : 10 migrations du saver, schéma popote_api
== verifie
select session_user -> popote_api
show search_path -> "$user", public
select current_schema() -> popote_api
== run
effets : {'appel_modele': 1, 'avant_interrupt': 1}
pipelines ouverts : 12 explicites, 0 d'executemany | supports_pipeline : True
== ecritures
aput_writes, relue : [('preuve', 'recap', {'note': 'écriture de preuve'})]
== mauvaise_reprise
mauvaise reprise -> ValidationError
toujours en attente : ('noter',) | points de contrôle avant, après : 6, 6
== elague
élagage : points de contrôle 6 -> 2 | toujours interrompu : ('noter',)
== reprise
reprise : [{"noter": {"phrase": "pâtes au pesto", "recap": {"repas": "pâtes au pesto", "kcal": 620, "confirme": true}, "ecrit": true}}]
effets : {'appel_modele': 1, 'avant_interrupt': 3, 'ecriture': 1}
== rejeu
rejeu : []
== efface
effacement : {'checkpoints': 0, 'checkpoint_blobs': 0, 'checkpoint_writes': 0}
== course
course : [1, 1]
écritures après deux reprises simultanées : 2
== charge
charge : 24 fils, erreurs : 0 | points après élagage : [1] | tous finis : True
écritures uniques : 24 / 24 | points restants : 0
pipelines ouverts : 480 explicites, 0 d'executemany | supports_pipeline : True
== melange
mélange : connexions clientes qui ont vu plus d'un serveur : 40 / 40 | pipelines coupés entre deux serveurs : 0 | serveurs distincts : 16
fils du saver en même temps : erreurs 0 | tous finis : True | lignes des pipelines : 600 / 600
== pipeline_en_erreur
pipeline en erreur -> DivisionByZero
connexion suivante : 1 | lignes du pipeline gardées : 0
```

### Résultats

| Étape | Essai, port 6543 | Direct |
|---|---|---|
| `setup` (10 migrations), `aput`, `aput_writes` relue, `aget_tuple` | OK | OK |
| Mauvaise reprise (`Command(resume=...)` invalide) | `ValidationError`, 6 → 6 points, toujours en attente | idem |
| `aprune` (garde le dernier) | 6 → 2 points, toujours interrompu | idem |
| Reprise valide, puis rejeu | une écriture, puis rien | idem |
| `adelete_thread` | 0 ligne restante dans les trois tables | idem |
| Deux reprises simultanées du même fil | deux écritures | idem |
| Charge : 24 fils, un saver chacun, 480 pipelines | 0 erreur, 24 / 24 finis | idem |
| Mélange : 40 connexions × 15 pipelines, en même temps que 24 fils du saver | 40 / 40 connexions ont changé de serveur, 0 pipeline coupé, 16 serveurs, 600 / 600 lignes | 0 / 40, 40 serveurs, 600 / 600 |
| Pipeline en erreur (`1/0` au milieu) | `DivisionByZero`, connexion suivante saine, 0 ligne gardée | idem |
| Tout ce qui précède avec `supports_pipeline = False` | OK | non rejoué |

Ce que cela établit :

- Supavisor en mode transaction rend la connexion serveur au `Sync` qui termine le pipeline, pas avant : le
  mélange fait changer de serveur chacune des 40 connexions clientes entre deux pipelines, et aucun pipeline
  ne voit deux serveurs (le `pg_backend_pid()` lu au début et à la fin de chaque pipeline est le même).
- Un pipeline qui échoue au milieu annule sa transaction implicite jusqu'au `Sync` : rien ne reste, et la
  connexion rendue au pool repart propre.
- Sans instructions préparées (`prepare_threshold=None`), rien ne dépend de la connexion serveur d'un appel
  à l'autre.

### Ce que la preuve ajoute au plan

- **Le repli ne suffirait pas seul.** Avec `supports_pipeline = False`, le saver n'ouvre plus de pipeline
  lui-même, mais `executemany` de psycopg en ouvre un pour son propre compte (`_pipeline_nolock`), même dans
  la transaction du repli : 360 pipelines sur la charge, alors que le saver n'en ouvre aucun. Si le pipeline
  avait échoué à travers Supavisor, il aurait fallu aussi écarter `executemany`.
- **Deux reprises simultanées écrivent deux fois** (séquence B, essai comme direct) : le saver ne sérialise
  pas un fil. C'est le constat de P1, et la raison du verrou de reprise de C4 (`ia_fil` pris `for update` en
  premier, § Ordre des verrous du plan) ; I2a ne s'en passe pas.
- `aprune` ouvre une transaction `repeatable read` par fil : courte, elle reste sous les 15 s de
  `idle_in_transaction_session_timeout`.

### Limites

- Un seul moment, une seule région (`eu-west-1`) et une charge modeste : 16 serveurs distincts pour 40
  connexions. Le changement de serveur est prouvé par le mélange, pas sous la charge de la prod.
- Le graphe est celui de P1, pas les graphes de I6 à I10 ; leurs tests d'intégration repassent sur la pile
  locale, sans pooler.
