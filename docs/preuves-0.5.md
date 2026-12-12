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

Vérifié dans le paquet installé (la tâche ne s'arrête pas : le SDK porte les outils et la vision) :

- `client.ai.run(model_name, account_id=…, messages=…, tools=…, response_format=…, max_tokens=…)` ;
  `response_format` prend `json_object` ou `json_schema`.
- La vision : une variante prend `image` (base64) et des `messages` dont le contenu mêle des parties `text`
  et `image_url` (`{"url": "data:image/jpeg;base64,…"}`).
- `AIRunResponse` est une union ; la forme texte rend `response`, `tool_calls` (`name`, `arguments` déjà en
  objet) et `usage` (`prompt_tokens`, `completion_tokens`, `total_tokens`). La dictée (Whisper) prend
  `audio` en liste d'octets et rend `text`, `word_count`, `words`, `vtt`. Aucun neurone n'est rendu : le
  compteur est à nous (40 909 et 290 909 neurones par million de jetons, 46,63 par minute d'audio).
- Le client lit `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_API_KEY`, `CLOUDFLARE_EMAIL`,
  `CLOUDFLARE_API_USER_SERVICE_KEY`, `CLOUDFLARE_BASE_URL` et `CLOUDFLARE_CUSTOM_HEADERS` ; ses en-têtes
  d'authentification préfèrent **l'e-mail et la clé globale au jeton** : un `CLOUDFLARE_EMAIL` ou un
  `CLOUDFLARE_API_KEY` posé sur l'hôte passerait avant le jeton de l'IA. L'adaptateur doit les écarter.
