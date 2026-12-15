"""L'application complète contre la base locale, et le cookie d'une session de test."""

import json
import random

import httpx
import pytest
from _fabrique import SessionDeTest
from fastapi import APIRouter, FastAPI

from popote_api.api import v1
from popote_api.config import Settings
from popote_api.infra.db import Base
from popote_api.main import create_app

NOM_DU_COOKIE = "__Host-popote_session"


def ip_de_banc() -> str:
    """Une IP à un seul banc : un /64 tiré parmi 2³² du préfixe de documentation `2001:db8::/32`.

    Les limites de connexion et le journal de sécurité se rangent par IP (une IPv6 par /64), sous le même
    poivre dans tous les tests. Deux bancs en parallèle sur la même IP se prendraient leurs essais, et le
    nettoyage de l'un effacerait les événements de l'autre : 254 IPv4 ne suffisaient pas.
    """
    prefixe = random.getrandbits(32)
    return f"2001:db8:{prefixe >> 16:x}:{prefixe & 0xFFFF:x}::1"


def application_de_test(
    base: Base, monkeypatch: pytest.MonkeyPatch, *routeurs: APIRouter, **reglages: object
) -> FastAPI:
    """L'application, ses routes de `/api/v1` remplacées par `routeurs` si on en donne, sur la base du test.

    `reglages` complète ceux du test (le poivre, par exemple). `base` vient de la fixture du conftest :
    ses pools sont déjà ouverts, l'application ne gère pas leur vie.
    """
    if routeurs:
        monkeypatch.setattr(v1, "SOUS_ROUTEURS", routeurs)
    app = create_app(Settings.model_validate({"env": "local", "json_logs": False} | reglages))
    app.state.base = base
    return app


def client_de(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def cookie(session: SessionDeTest) -> dict[str, str]:
    return {"Cookie": f"{NOM_DU_COOKIE}={session.jeton}"}


def corps_sans_instance(reponse: httpx.Response) -> str:
    """Le corps d'un problème sans `instance`, où chercher une fuite.

    `instance` est un identifiant hexadécimal tiré au hasard : il contient parfois le nombre cherché.
    """
    return json.dumps({cle: valeur for cle, valeur in reponse.json().items() if cle != "instance"})
