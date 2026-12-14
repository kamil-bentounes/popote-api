"""Le correcteur d'une recette lue ou écrite (« Dire ce qui ne va pas », spec Cuisiner § 8.4) : la recette du
brouillon et ce que la personne en dit (« Tu as coupé l'étape 3 en deux ») deviennent la même recette,
changée seulement là où la remarque le demande. Le serveur la relit ensuite par ses propres règles, comme
une lecture.

Un appel au nœud `cuisiner_corriger` (tâche `inventer`, la même réécriture d'une recette), sans outil. La
recette et la remarque partent comme des données (`delimit`), sans prénom du foyer ni adresse. Le modèle ne
rend que des mots ; les parts restent celles du brouillon, qu'il ne peut pas changer. Une demande trop
longue pour la tâche ne part pas : la recette est alors « trop grande ».
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

from popote_api.domain.recipes.reading import Failure, Written, written_by_model
from popote_api.ia.adaptateurs.base import InputTooLongError, Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit, redact_contacts
from popote_api.ia.graphes.inventer_une_recette import InventedRecipe, recipe_text
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable

GRAPH: Final = "corriger_une_recette"
NODE: Final = "cuisiner_corriger"  # sa tâche, `inventer`, vient de `nodes` dans llm-config.yaml
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "corriger.v1.md"


@dataclass(frozen=True, slots=True)
class RecipeFixer:
    """Le correcteur de `POST /recipe-drafts/{id}/adjustments`, pour une recette qui n'est pas inventée."""

    router: Structurer
    prompt: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))

    async def fix(
        self,
        recipe: Written,
        remark: str,
        *,
        household_id: UUID,
        person_id: UUID,
        member_names: tuple[str, ...],
    ) -> Written | Declined | Unavailable | Failure:
        pseudonyms = Pseudonyms(member_names)

        def said(origin: Provenance, text: str) -> str:
            # Borné par l'entrée de la tâche, pas par `delimit` : une donnée n'est jamais tronquée en silence.
            return delimit(origin, pseudonyms.mask(redact_contacts(text)), max_chars=None)

        def restored(words: str) -> str:
            # `delimit` a changé chaque chevron de la recette ; rendu tel quel, il ferait une ligne changée.
            return pseudonyms.unmask(words).replace("\u2039", "<")

        message = (
            f"La recette : {said(Provenance.HOUSEHOLD, recipe_text(recipe))}\n"
            f"Ce qui ne va pas : {said(Provenance.MINE, remark)}"
        )
        request = Request(
            graph=GRAPH,
            node=NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.prompt,
            messages=(Message(Role.USER, (Text(message),)),),
            member_names=member_names,
            carries_health_data=False,
        )
        try:
            outcome = await self.router.structure(request, InventedRecipe)
        except InputTooLongError:
            return Failure.TOO_LARGE
        match outcome:
            case Served(value=structured):
                fixed = structured.value
                return written_by_model(
                    restored(fixed.title),
                    recipe.servings,
                    map(restored, fixed.ingredients),
                    map(restored, fixed.steps),
                )
            case Declined() | Restart():
                # Sans tour d'outils, un `Restart` n'arrive pas : il vaut un refus.
                return Declined(outcome.task)
            case Unavailable():
                return outcome
