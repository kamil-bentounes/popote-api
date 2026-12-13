"""Aides communes aux tests unitaires."""

from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI

from popote_api.config import Settings

SECRET = "s" * 32
POIVRE = "p" * 32
DSN = "postgresql://x:y@127.0.0.1:1/rien"
PROJET = "00000000-0000-4000-8000-000000000001"
CLE_D_ENVOI = "00000000-0000-4000-8000-000000000002"
# Hors local, l'envoi réel complet est obligatoire (S7) : un fournisseur que ces tests n'appellent jamais.
COURRIER = {
    "mail_provider": "scaleway",
    "scaleway_tem_secret_key": CLE_D_ENVOI,
    "scaleway_tem_project_id": PROJET,
}
RELAIS = {"X-Popote-Relais": SECRET}
# Une clé par palier de modèle, construites à l'exécution : une pile recopie le code, pas les valeurs.
CLE_DE_MODELE = "-".join(["cle", "de", "modele"])
CLE_PAYANTE = "-".join(["cle", "payante"])
CLES_DES_MODELES = {
    "gemini_api_key": CLE_DE_MODELE,
    "gemini_api_key_payant": CLE_PAYANTE,
    "groq_api_key": CLE_DE_MODELE,
    "cloudflare_account_id": "0123456789abcdef0123456789abcdef",
    "cloudflare_ai_token": CLE_DE_MODELE,
    "anthropic_api_key": CLE_DE_MODELE,
}
# Ce qu'envoie le front dans une écriture : l'origine de l'environnement et l'en-tête propre à l'appli.
ECRITURE_LOCALE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
ECRITURE_ESSAI = {"Origin": "https://essai.notre-popote.fr", "X-Popote-Client": "web"}


def reglages(env: str, **autres: Any) -> Settings:
    """Des réglages valides pour l'environnement demandé (secret et base fournis hors local)."""
    # Le journal JSON est coupé par défaut : les tests ne touchent pas à la configuration du journal.
    valeurs: dict[str, Any] = {"env": env, "json_logs": False}
    if env != "local":
        valeurs |= {"relay_secret": SECRET, "database_url": DSN, "identity_pepper": POIVRE}
        # Hors local, l'envoi réel est obligatoire (S7) : un fournisseur complet, jamais appelé par ces tests.
        valeurs |= COURRIER
    return Settings.model_validate(valeurs | autres)


@dataclass
class Retour:
    status: int
    en_tetes: dict[str, str]
    corps: bytes


EnTetes = dict[str, str] | list[tuple[str, str]]


def _en_tetes_asgi(en_tetes: EnTetes | None) -> list[tuple[bytes, bytes]]:
    """Une liste de paires permet de répéter un en-tête, ce qu'un dict ne sait pas dire."""
    paires = en_tetes.items() if isinstance(en_tetes, dict) else (en_tetes or [])
    return [(k.lower().encode(), v.encode()) for k, v in paires]


async def appeler(
    app: FastAPI,
    methode: str,
    chemin: str,
    en_tetes: EnTetes | None = None,
    requete: str = "",
    corps: bytes = b"",
    receptions: list[dict[str, Any]] | None = None,
) -> Retour:
    """Appelle l'application en ASGI brut, pour maîtriser le chemin exact (httpx le normalise).

    `receptions` remplace le corps par une suite de messages ASGI (corps par morceaux, déconnexion) ; une fois
    épuisée, le client est déconnecté. La liste est consommée.
    """
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": methode,
        "scheme": "http",
        "path": unquote(chemin),
        "raw_path": chemin.encode(),
        "query_string": requete.encode(),
        "root_path": "",
        "headers": _en_tetes_asgi(en_tetes),
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
    }
    messages: list[dict[str, Any]] = []

    restantes = receptions  # consommée au fil des lectures : l'appelant voit ce qui reste

    async def receive() -> dict[str, Any]:
        if restantes is None:
            return {"type": "http.request", "body": corps, "more_body": False}
        return restantes.pop(0) if restantes else {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, receive, send)  # type: ignore[arg-type]
    debut = next(m for m in messages if m["type"] == "http.response.start")
    reponse = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return Retour(
        debut["status"],
        {k.decode().lower(): v.decode() for k, v in debut["headers"]},
        reponse,
    )


async def appeler_websocket(
    app: FastAPI, chemin: str, en_tetes: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """Ouvre un websocket en ASGI brut et rend les messages que l'application a envoyés."""
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": chemin,
        "raw_path": chemin.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (en_tetes or {}).items()],
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
        "subprotocols": [],
    }
    messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    await app(scope, receive, send)  # type: ignore[arg-type]
    return messages
