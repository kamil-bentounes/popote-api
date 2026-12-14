"""Lire la photo d'un ticket de caisse (plan socle 0.6, J8 ; nœud `cuisiner_ticket` du plan d'API Cuisiner).

Un seul appel, sans outil : la photo arrive préparée (`infra.photos` : un JPEG neuf, sans métadonnées, jamais
gardé), et ce qui y est écrit est une donnée. Le schéma `Receipt` retire de la sortie tout numéro de carte, de
fidélité ou code-barres avant que le routeur ne la garde ou ne la rende. La route de C8c (`POST
/receipt-readings`) appelle `Router.structure(receipt_request(...), Receipt, cache_input(photo))`, en fait le
brouillon et le rapproche de la liste.
"""

from pathlib import Path
from typing import Final
from uuid import UUID

from popote_api.ia.adaptateurs.base import Image, Message, Role
from popote_api.ia.cache import CacheInput
from popote_api.ia.routeur import Request
from popote_api.infra.photos import PreparedPhoto

GRAPH: Final = "lire_ticket"
# Le nom du nœud est celui du plan Cuisiner ; `llm-config.yaml` le mène à la tâche `lire_ticket`.
NODE: Final = "cuisiner_ticket"
TASK: Final = "lire_ticket"
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "lire_ticket" / "lire.v1.md"
PROMPT_VERSION: Final = "lire_ticket/lire.v1"
# La lecture ne passe par aucune table de correspondance : la clé du cache n'en a pas de version.
NO_TABLE: Final = "aucune"
JPEG: Final = "image/jpeg"


def receipt_request(
    photo: PreparedPhoto,
    *,
    household_id: UUID,
    person_id: UUID,
    reading_id: UUID,
    member_names: tuple[str, ...],
) -> Request:
    return Request(
        graph=GRAPH,
        node=NODE,
        household_id=household_id,
        person_id=person_id,
        turn_id=reading_id,
        system=PROMPT_PATH.read_text(encoding="utf-8"),
        messages=(receipt_message(photo),),
        member_names=member_names,
    )


def receipt_message(photo: PreparedPhoto) -> Message:
    """La photo seule : la route et les évaluations (`ia.evals.image`) envoient la même."""
    return Message(Role.USER, (Image(photo.jpeg, JPEG),))


def cache_input(photo: PreparedPhoto) -> CacheInput:
    """La même photo, ré-encodée à l'identique, est la même lecture."""
    return CacheInput(
        prompt_version=PROMPT_VERSION, table_version=NO_TABLE, normalized_input=photo.fingerprint
    )
