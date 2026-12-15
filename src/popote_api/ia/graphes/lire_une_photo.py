"""Le graphe `lire_une_photo` : ce que Popote voit sur une photo du frigo, d'un ticket ou d'une étiquette
(plan Semaine et Frigo W18c ; S11).

Un seul nœud, `lire`, sans branche, comme `ranger_une_phrase`. Les photos arrivent préparées (`infra.photos` :
un JPEG neuf, sans métadonnées, jamais gardé) ; ce qui y est écrit est une donnée. Le modèle n'a aucun outil
et ne rend qu'un brouillon fermé de produits (`PhotoDraft`), d'où le schéma retire tout long numéro. La route
en fait le récapitulatif (`api.recapitulatif`) ; rien n'est écrit.

Chaque genre de photo a sa tâche, déjà réglée pour la vision : le ticket est plus long à lire que l'étiquette.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from uuid import UUID

from popote_api.ia.adaptateurs.base import Image, Message, Role, Text
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable
from popote_api.infra.photos import PreparedPhoto
from popote_api.schemas.recapitulatif import PhotoDraft, PhotoKind

GRAPH: Final = "lire_une_photo"
NODE: Final = "lire"
TASKS: Final[Mapping[PhotoKind, str]] = {
    "fridge": "lire_frigo",
    "receipt": "lire_ticket",
    "label": "lire_etiquette",
}
KIND_TEXTS: Final[Mapping[PhotoKind, str]] = {
    "fridge": "Photos de l'intérieur d'un frigo, d'un congélateur ou d'un placard.",
    "receipt": "Photos d'un ticket de caisse.",
    "label": "Photos de l'emballage d'un produit.",
}
JPEG: Final = "image/jpeg"
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "ranger" / "photo.v1.md"


def photo_message(photos: tuple[PreparedPhoto, ...], kind: PhotoKind) -> Message:
    """Le genre puis les photos : la route et les évaluations (`ia.evals.image`) envoient le même."""
    return Message(Role.USER, (Text(KIND_TEXTS[kind]), *(Image(photo.jpeg, JPEG) for photo in photos)))


@dataclass(frozen=True, slots=True)
class PhotoReader:
    """Le lecteur de `POST /stock-photo-recaps` (`api.recapitulatif.StockPhotoReader`)."""

    router: Structurer
    system: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))

    async def read(
        self,
        photos: tuple[PreparedPhoto, ...],
        kind: PhotoKind,
        *,
        household_id: UUID,
        person_id: UUID,
        recap_id: UUID,
        member_names: tuple[str, ...],
    ) -> PhotoDraft | Unavailable | None:
        request = Request(
            graph=GRAPH,
            node=NODE,
            task=TASKS[kind],
            household_id=household_id,
            person_id=person_id,
            turn_id=recap_id,
            system=self.system,
            messages=(photo_message(photos, kind),),
            member_names=member_names,
        )
        match await self.router.structure(request, PhotoDraft):
            case Served(value=structured):
                return structured.value
            case Unavailable() as unavailable:
                return unavailable
            case Declined() | Restart():
                return None
