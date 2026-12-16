# syntax=mirror.gcr.io/docker/dockerfile:1
FROM mirror.gcr.io/library/python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
# L'image amont tarde à reprendre les correctifs de sécurité de Debian (Trivy les relève) : on les applique ici.
RUN apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.10.7@sha256:edd1fd89f3e5b005814cc8f777610445d7b7e3ed05361f9ddfae67bebfe8456a /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY src ./src
# pip ne sert pas à l'exécution (uv installe dans .venv) et ses paquets embarqués portent des CVE
# (Trivy, 12/11/2026) : on le retire de l'image.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev \
    && python -m pip uninstall --yes pip \
    && useradd --uid 10001 --no-create-home popote
USER 10001
# La valeur la plus stricte par défaut : l'essai la remplace au déploiement.
ENV POPOTE_ENV=prod
# langgraph la lit à l'import : un point de reprise ne désérialise que les types qu'il connaît.
ENV LANGGRAPH_STRICT_MSGPACK=true
# Le SHA du commit, rendu par /api/healthz : le déploiement vérifie que c'est cette image qui répond.
# En dernier, pour que sa variation n'invalide aucune couche de dépendances.
ARG POPOTE_VERSION=inconnue
ENV POPOTE_VERSION=$POPOTE_VERSION
EXPOSE 8080
CMD ["/app/.venv/bin/uvicorn", "--factory", "popote_api.main:create_app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--no-access-log"]
