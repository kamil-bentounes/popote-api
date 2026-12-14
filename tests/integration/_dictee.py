"""Ce que les tests de la dictée (plan socle 0.6, J1) partagent : un maillon de transcription à soi, inconnu
du catalogue livré, et l'envoi d'un son."""

from collections.abc import Iterator
from uuid import uuid4

import httpx
import pytest
import yaml
from _budget_http import Acteur
from _fabrique import Fabrique
from psycopg import sql

from popote_api.ia.adaptateurs.base import SimulatedModel, Step, TranscriptionCall
from popote_api.ia.assistant import Assistant
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, LlmConfig
from popote_api.ia.manuel import load_manual
from popote_api.ia.outils.ecrans import load_catalogue
from popote_api.ia.outils.registre import load_registry

DICTATION = "/api/v1/assistant/transcriptions"
CATALOGUE = load_catalogue()
REGISTRY = load_registry(CATALOGUE)
MANUAL = load_manual(CATALOGUE)
LINK_TABLES = ("ia_maillon_reservation", "ia_maillon_conso", "ia_maillon_limite", "ia_maillon_etat")
ADMITTED = {"report": "0" * 64, "level": "equivalent", "date": "2026-11-20"}


def dictation_config(link: str) -> LlmConfig:
    """Le catalogue livré, la transcription servie d'abord par le maillon du test. Ceux livrés chez Groq
    sortent de la chaîne ; les autres restent, sans client ils ne servent pas. Le son est admis chez Groq
    comme si la rétention nulle était confirmée, sans poser la ligne datée que d'autres tests retirent."""
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    groq = data["providers"]["groq"]
    del groq["dated_classes"]["D3"]
    groq["data_classes"].append("D3")
    data["models"][link.split("/", 1)[1]] = {"capabilities": ["audio"], "status": "ga"}
    data["links"][link] = {"prices": {"input": 0, "cached_input": 0, "output": 0}}
    shipped = [
        {**entry, "admission": ADMITTED}
        for entry in data["chains"]["transcrire"]
        if not entry["link"].startswith("groq/")
    ]
    data["chains"]["transcrire"] = [{"link": link, "admission": ADMITTED}, *shipped]
    return LlmConfig.model_validate(data)


def dictation_assistant(link: str, *steps: Step) -> tuple[Assistant, SimulatedModel]:
    """L'assistant dont seul `link` transcrit, en jouant `steps`."""
    model = SimulatedModel({link: list(steps)})
    return Assistant(dictation_config(link), {ProviderTier.GROQ: model}, CATALOGUE, REGISTRY, MANUAL), model


@pytest.fixture
def dictation_link(fabrique: Fabrique) -> Iterator[str]:
    name = f"groq/essai-{uuid4().hex[:12]}"
    yield name
    for table in LINK_TABLES:
        fabrique.admin.execute(
            sql.SQL("delete from {} where maillon = %s").format(sql.Identifier("public", table)), (name,)
        )


async def dictate(
    actor: Acteur, body: bytes, *, key: str | None = None, content_type: str = "audio/wav"
) -> httpx.Response:
    headers = actor.entetes(**{"Content-Type": content_type, "Idempotency-Key": f'"{key or uuid4()}"'})
    return await actor.client.post(DICTATION, content=body, headers=headers)


def transcriptions(model: SimulatedModel) -> list[TranscriptionCall]:
    return [call for call in model.sent if isinstance(call, TranscriptionCall)]
