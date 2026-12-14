"""Le graphe `ranger_une_phrase` : ce que Popote comprend d'une phrase de rangement (plan Semaine et Frigo
W18b ; S10).

Un seul nœud, `lire`, sans branche : un appel au modèle, donc pas de `StateGraph`. La phrase part comme une
donnée (`delimit`), les prénoms du foyer remplacés par un marqueur ; le modèle n'a aucun outil et ne rend
qu'un brouillon fermé (`RecapDraft`). La route en fait le récapitulatif (`api.recapitulatif`) ; rien n'est
écrit.

La tâche est celle d'un repas dit (`repas_dit`) : le même genre de phrase, la même exactitude, la même chaîne.
Une phrase qui dit une contrainte de santé part en classe D5 (amendement n° 14 du plan IA), comme celle du
menu : le lexique est celui de la garde des faits.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from uuid import UUID

from pydantic import ValidationError

from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.outils.sante import HealthLexicon, load_health_lexicon
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable
from popote_api.schemas.recapitulatif import RecapDraft

GRAPH: Final = "ranger_une_phrase"
NODE: Final = "lire"
TASK: Final = "repas_dit"
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "ranger" / "lire.v2.md"


@dataclass(frozen=True, slots=True)
class PhraseReader:
    """Le lecteur de `POST /stock-recaps` (`api.recapitulatif.StockRecapReader`)."""

    router: Structurer
    system: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))
    health: HealthLexicon = field(default_factory=load_health_lexicon)

    async def read(
        self,
        text: str,
        *,
        household_id: UUID,
        person_id: UUID,
        recap_id: UUID,
        member_names: tuple[str, ...],
    ) -> RecapDraft | Unavailable | None:
        pseudonyms = Pseudonyms(member_names)
        request = Request(
            graph=GRAPH,
            node=NODE,
            task=TASK,
            household_id=household_id,
            person_id=person_id,
            turn_id=recap_id,
            system=self.system,
            messages=(phrase_message(text, pseudonyms),),
            member_names=member_names,
            carries_health_data=self.health.mentioned_in((text,)),
        )
        match await self.router.structure(request, RecapDraft):
            case Served(value=structured):
                return _unmasked(structured.value, pseudonyms)
            case Unavailable() as unavailable:
                return unavailable
            case Declined() | Restart():
                return None


def phrase_message(text: str, pseudonyms: Pseudonyms) -> Message:
    return Message(Role.USER, (Text(delimit(Provenance.MINE, pseudonyms.mask(text))),))


def _unmasked(draft: RecapDraft, pseudonyms: Pseudonyms) -> RecapDraft | None:
    """Les noms rendus avec leurs prénoms, puis revalidés : un prénom plus long que son marqueur peut porter
    un nom au-delà de sa borne, et le brouillon est alors refusé entier, comme toute sortie hors bornes."""

    def unmask(value: object) -> object:
        if isinstance(value, str):
            return pseudonyms.unmask(value)
        if isinstance(value, dict):
            return {key: unmask(item) for key, item in value.items()}
        if isinstance(value, list):
            return [unmask(item) for item in value]
        return value

    try:
        return RecapDraft.model_validate(unmask(draft.model_dump()))
    except ValidationError:
        return None
