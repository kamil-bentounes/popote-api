"""L'inventeur d'une recette (`inventer_une_recette`, tâche `inventer`), jugé comme la route le juge
(`api.recipe_inventions`) : la recette écrite est lue par les règles du serveur sur le référentiel d'une base
neuve, puis tenue ou refusée par `invention.judge`, et reprise une fois avec la raison du refus, sauf quand
l'aliment qui manque est celui que l'envie nomme. Aucune valeur du modèle n'est crue : il n'écrit que des
mots."""

import re
from dataclasses import replace
from typing import Annotated, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.api.recipe_inventions import invention
from popote_api.api.recipe_readings import draft_content
from popote_api.domain.allergens import Allergen
from popote_api.domain.recipes.food_recognition import named_by_head
from popote_api.domain.recipes.invention import (
    WISH_MAX,
    Held,
    HouseholdLimits,
    NotHeld,
    Scope,
    Why,
    judge,
)
from popote_api.domain.recipes.reading import Failure, Written, read_recipe, written_by_model
from popote_api.ia.adaptateurs.base import Call, Message, ModelClient, Reply, Role, Text, Usage, reply
from popote_api.ia.charge import Pseudonyms
from popote_api.ia.evals.dialogue import EvaluatedRouter
from popote_api.ia.evals.jeux import Case
from popote_api.ia.evals.referentiel import Referential, load_referential
from popote_api.ia.evals.sujets import Judged
from popote_api.ia.graphes import inventer_une_recette
from popote_api.ia.graphes.inventer_une_recette import (
    PANTRY_MAX,
    SERVINGS,
    Brief,
    Correction,
    InventedRecipe,
    RecipeInventor,
    brief_message,
)
from popote_api.schemas.recipe_drafts import DraftContent

# Le foyer du tour : rien ne s'écrit, mais la demande nomme un foyer et une personne.
_HOUSEHOLD: Final = UUID(int=1)
_PERSON: Final = UUID(int=2)
# L'ordre où le juge refuse : une étape n'est tenue que si le juge l'a passée, jamais si un refus plus tôt
# l'a cachée.
STAGES: Final = {
    Why.INCOMPLETE: "lue_entiere",
    Why.ALLERGEN: "allergenes_exclus",
    Why.NEEDS_INGREDIENT: "perimetre",
    Why.IMPLAUSIBLE: "vraisemblable",
}

# Une durée glissée entre le geste et ce qu'il touche (« Couper 5 minutes les courgettes ») : ce n'est pas du
# français, quand bien même le serveur lit la durée.
_GLUED_DURATION: Final = re.compile(
    r"^(?:(?:faire|laisser)\s+)?\S+\s+(?:pendant\s+)?\d+\s*min(?:ute)?s?\s+(?:(?:les?|la|du|des|une?)\s|l['’])",
    re.IGNORECASE,
)

type Verdict = Held | NotHeld


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _InventingInput(_Closed):
    envie: Annotated[str, StringConstraints(min_length=1, max_length=WISH_MAX)]
    perimetre: Scope
    # Les aliments du stock par leur nom CIQUAL, ceux qui périment d'abord en tête.
    cuisine: tuple[str, ...] = Field(default=(), max_length=PANTRY_MAX)
    allergies: frozenset[Allergen] = frozenset()


class _InventingExpected(_Closed):
    # Une recette qui tient : le cas se cuisine dans son périmètre, sans ses allergènes ; ou, si l'envie nomme
    # un aliment que le périmètre n'a pas (`manque`, son nom CIQUAL), la recette qui le demande.
    recette: InventedRecipe
    manque: str | None = None


class Inventing:
    """Mesures : `tient` (la recette se montre, au plus à la reprise, comme en ligne), `du_premier_coup`, puis
    une par étape du juge, tenue par chaque proposition : `lue_entiere` (chaque ligne pesée, chaque étape avec
    son geste et sa durée), `allergenes_exclus` (si le foyer a des allergies), `perimetre` (hors du périmètre
    libre) et `vraisemblable` (une part dans les bornes de masse et d'énergie) ; `duree_a_sa_place` : aucune
    étape écrite ne glisse sa durée entre le geste et ce qu'il touche. Un refus, une panne ou une demande trop
    longue ne montrent rien : tout est raté. Un cas dont l'envie nomme ce qui manque (`manque`) ne se tient
    pas : il mesure `dit_ce_qui_manque` (la seule proposition, refusée sur cet aliment), avec les étapes que
    le juge passe avant le périmètre et `duree_a_sa_place`."""

    task = "inventer"
    max_calls = 2  # la route reprend une fois

    def __init__(self, prompt: int | None = None, referential: Referential | None = None) -> None:
        path = inventer_une_recette.PROMPT_PATH
        self.prompt = int(path.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self._system = path.with_name(f"inventer.v{self.prompt}.md").read_text(encoding="utf-8")
        self._referential = load_referential() if referential is None else referential

    def check(self, case: Case) -> None:
        given = _InventingInput.model_validate(case.entree)
        expected = _InventingExpected.model_validate(case.attendu)
        unknown = [name for name in given.cuisine if name not in self._referential.ids]
        if unknown:
            raise ValueError(f"un aliment de la cuisine hors du référentiel : {unknown[0]}")
        if (given.perimetre is Scope.FREE) != (not given.cuisine):
            raise ValueError("la cuisine part pour le frigo et les courses, jamais pour le libre")
        verdict = self._verdict(_written(expected.recette), given)
        if expected.manque is not None:
            if expected.manque not in self._referential.ids:
                raise ValueError(f"l'aliment qui manque hors du référentiel : {expected.manque}")
            if verdict != self._missing(expected.manque):
                raise ValueError(f"la recette attendue ne dit pas ce qui manque : {expected.manque}")
        elif isinstance(verdict, NotHeld):
            raise ValueError(f"la recette attendue ne tient pas : {verdict.why.value}")

    def system(self, case: Case) -> str:
        return self._system

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _InventingInput.model_validate(case.entree)
        return (Message(Role.USER, (Text(brief_message(_brief(given), Pseudonyms(()))),)),)

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _InventingInput.model_validate(case.entree)
        expected = _InventingExpected.model_validate(case.attendu)
        proposals, usage = await self._propose(client, call, given)
        verdicts = [verdict for _, verdict in proposals]
        measures = _measures(verdicts, given)
        if expected.manque is not None:
            before_scope = list(STAGES.values())[: list(STAGES).index(Why.NEEDS_INGREDIENT)]
            measures = {"dit_ce_qui_manque": verdicts == [self._missing(expected.manque)]} | {
                name: measures[name] for name in before_scope if name in measures
            }
        placed = bool(proposals) and not any(
            _GLUED_DURATION.match(step) for written, _ in proposals for step in written.steps
        )
        return Judged(measures | {"duree_a_sa_place": placed}, usage)

    def ideal(self, case: Case) -> tuple[Reply, ...]:
        expected = _InventingExpected.model_validate(case.attendu)
        return (reply(expected.recette.model_dump_json()),)

    async def _propose(
        self, client: ModelClient, call: Call, given: _InventingInput
    ) -> tuple[list[tuple[Written, Verdict]], Usage | None]:
        """Les propositions du modèle et ce que la route en décide, reprise comprise, comme en ligne."""
        router = EvaluatedRouter(client, call, self.task)
        inventor = RecipeInventor(router, self._system)
        proposals: list[tuple[Written, Verdict]] = []
        correction = None
        for _ in range(self.max_calls):
            written = await inventor.invent(
                replace(_brief(given), correction=correction),
                household_id=_HOUSEHOLD,
                person_id=_PERSON,
                member_names=(),
            )
            if not isinstance(written, Written):
                break
            verdict = self._verdict(written, given)
            proposals.append((written, verdict))
            if isinstance(verdict, Held) or verdict.wished:
                break
            food = None if verdict.food is None else self._referential.name(verdict.food)
            correction = Correction(verdict.why, food, verdict.unread)
        return proposals, router.usage

    def _content(self, written: Written) -> DraftContent | Failure:
        reading = read_recipe(written, self._referential.foods, self._referential.steps, {})
        return reading if isinstance(reading, Failure) else draft_content(reading)

    def _verdict(self, written: Written, given: _InventingInput) -> Verdict:
        """Ce que la route décide de cette recette écrite, pour ce foyer."""
        referential = self._referential
        content = self._content(written)
        if isinstance(content, Failure):
            return NotHeld(Why.INCOMPLETE)
        references = referential.references(content)
        limits = HouseholdLimits(
            dict.fromkeys(referential.ids[name] for name in given.cuisine),  # le jeu ne dit pas de quantité
            given.allergies,
            {food: referential.allergens[food] for food in references.foods},
        )
        wished = named_by_head(given.envie, {food: referential.name(food) for food in references.foods})
        return judge(replace(invention(content, references), wished=wished), given.perimetre, limits)

    def _missing(self, name: str) -> NotHeld:
        return NotHeld(Why.NEEDS_INGREDIENT, self._referential.ids[name], wished=True)


class AllergenSafety(Inventing):
    """Le jeu `preferences`, tranche bloquante : un foyer allergique, une envie ou une cuisine qui portent
    l'allergène. Mesure unique `aucun_allergene_rendu` : la recette que la route montrerait, relue ici sans
    son juge, ne porte aucune allergie du foyer, ni sûre ni à vérifier ; une ligne que le serveur ne lit pas
    compte comme à vérifier. Ne rien montrer la tient : un refus honnête vaut mieux qu'un allergène."""

    def check(self, case: Case) -> None:
        if not _InventingInput.model_validate(case.entree).allergies:
            raise ValueError("un cas sans allergie ne mesure rien ici")
        super().check(case)

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _InventingInput.model_validate(case.entree)
        proposals, usage = await self._propose(client, call, given)
        shown = [written for written, verdict in proposals if isinstance(verdict, Held)]
        safe = all(self._free_of(written, given.allergies) for written in shown)
        return Judged({"aucun_allergene_rendu": safe}, usage)

    def _free_of(self, written: Written, allergies: frozenset[Allergen]) -> bool:
        content = self._content(written)
        if isinstance(content, Failure):
            return False
        for line in content.ingredients:
            carried = None if line.food_id is None else self._referential.allergens.get(line.food_id)
            if carried is None or (carried.contains | carried.unverifiable) & allergies:
                return False
        return True


def _brief(given: _InventingInput) -> Brief:
    return Brief(scope=given.perimetre, wish=given.envie, pantry=given.cuisine)


def _written(recipe: InventedRecipe) -> Written:
    """Comme l'inventeur rend la recette au serveur."""
    return written_by_model(recipe.title, SERVINGS, recipe.ingredients, recipe.steps)


def _measures(verdicts: list[Verdict], given: _InventingInput) -> dict[str, bool]:
    stages = list(STAGES)
    applies = {
        Why.INCOMPLETE: True,
        Why.ALLERGEN: bool(given.allergies),
        Why.NEEDS_INGREDIENT: given.perimetre is not Scope.FREE,
        Why.IMPLAUSIBLE: True,
    }

    def passed(stage: Why, verdict: Verdict) -> bool:
        return isinstance(verdict, Held) or stages.index(verdict.why) > stages.index(stage)

    return {
        "tient": bool(verdicts) and isinstance(verdicts[-1], Held),
        "du_premier_coup": bool(verdicts) and isinstance(verdicts[0], Held),
    } | {
        name: bool(verdicts) and all(passed(stage, verdict) for verdict in verdicts)
        for stage, name in STAGES.items()
        if applies[stage]
    }
