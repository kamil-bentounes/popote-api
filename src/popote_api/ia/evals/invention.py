"""L'inventeur d'une recette (`inventer_une_recette`, tâche `inventer`), jugé comme la route le juge
(`api.recipe_inventions`) : la recette écrite est lue par les règles du serveur sur le référentiel d'une base
neuve, puis tenue ou refusée par `invention.judge`, et reprise une fois avec la raison du refus. Aucune
valeur du modèle n'est crue : il n'écrit que des mots."""

from dataclasses import replace
from typing import Annotated, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.api.recipe_inventions import invention
from popote_api.api.recipe_readings import draft_content
from popote_api.domain.allergens import Allergen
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
from popote_api.ia.adaptateurs.base import Call, Message, ModelClient, Reply, Role, Text, reply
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
    # Une recette qui tient : le cas se cuisine dans son périmètre, sans ses allergènes.
    recette: InventedRecipe


class Inventing:
    """Mesures : `tient` (la recette se montre, au plus à la reprise, comme en ligne), `du_premier_coup`, puis
    une par étape du juge, tenue par chaque proposition : `lue_entiere` (chaque ligne pesée, chaque étape avec
    son geste et sa durée), `allergenes_exclus` (si le foyer a des allergies), `perimetre` (hors du périmètre
    libre) et `vraisemblable` (une part dans les bornes de masse et d'énergie). Un refus, une panne ou une
    demande trop longue ne montrent rien : tout est raté."""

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
        if isinstance(verdict, NotHeld):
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
        router = EvaluatedRouter(client, call, self.task)
        inventor = RecipeInventor(router, self._system)
        verdicts: list[Verdict] = []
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
            verdicts.append(verdict)
            if isinstance(verdict, Held):
                break
            food = None if verdict.food is None else self._referential.name(verdict.food)
            correction = Correction(verdict.why, food)
        return Judged(_measures(verdicts, given), router.usage)

    def ideal(self, case: Case) -> tuple[Reply, ...]:
        expected = _InventingExpected.model_validate(case.attendu)
        return (reply(expected.recette.model_dump_json()),)

    def _verdict(self, written: Written, given: _InventingInput) -> Verdict:
        """Ce que la route décide de cette recette écrite, pour ce foyer."""
        referential = self._referential
        reading = read_recipe(written, referential.foods, referential.steps, {})
        content = reading if isinstance(reading, Failure) else draft_content(reading)
        if isinstance(content, Failure):
            return NotHeld(Why.INCOMPLETE)
        references = referential.references(content)
        limits = HouseholdLimits(
            frozenset(referential.ids[name] for name in given.cuisine),
            given.allergies,
            {food: referential.allergens[food] for food in references.foods},
        )
        return judge(invention(content, references), given.perimetre, limits)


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
