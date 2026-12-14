"""Le juge (plan des évaluations, § 1 et § 7, I14 étendue) : le plus fort de Gemini note de 1 à 5 une
recette que l'inventeur a écrite, là où aucune règle ne dit si elle est bonne. Il ne sert qu'une fois mesuré :
le jeu `juge` confronte ses notes aux nôtres, et l'accord doit tenir son seuil, borne basse de l'intervalle
comprise (`rapport.FLOORS`).

Sa tâche, `juger`, n'appartient qu'aux évaluations : aucun nœud ne la sert en ligne, elle s'ajoute à la
configuration chargée, jamais à `llm-config.yaml`."""

from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.ia.adaptateurs.base import Call, Message, ModelClient, Reply, Role, Text, reply
from popote_api.ia.charge import Provenance, delimit
from popote_api.ia.evals.jeux import Case
from popote_api.ia.evals.sujets import Judged, structured
from popote_api.ia.graphes.inventer_une_recette import InventedRecipe
from popote_api.ia.llm_config import Capability, DataClass, LlmConfig, Task, ThinkingLevel

TASK: Final = "juger"
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "juge" / "noter.v1.md"
# Une recette qu'on cuisinerait ce soir, un détail près : le verdict que le juge doit partager avec nous.
GOOD: Final = 4
# La réflexion compte dans la sortie ; un appel ordinaire lit 1 500 jetons et en écrit 800, au prix d'argon.
GRADING_TASK: Final = Task(
    data_class=DataClass.D1,
    exactness=True,
    required_capabilities=frozenset({Capability.JSON}),
    max_input_tokens=4_000,
    max_output_tokens=2_000,
    thinking=ThinkingLevel.MEDIUM,
    timeout_seconds=20,
    target_cost_microusd=22_000,
    result_cache=False,
)

Score = Annotated[int, Field(ge=1, le=5)]


def with_grading_task(config: LlmConfig) -> LlmConfig:
    return config.model_copy(update={"tasks": {**config.tasks, TASK: GRADING_TASK}})


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _GradingInput(_Closed):
    envie: Annotated[str, StringConstraints(min_length=1)]
    recette: InventedRecipe


class _GradingExpected(_Closed):
    note: Score


class Grade(_Closed):
    score: Score


def _good(score: int) -> bool:
    return score >= GOOD


class Grading:
    """Le juge sur le jeu `juge` : une envie, la recette inventée pour elle, et notre note. Mesure : `accord`,
    le même verdict que nous de part et d'autre de 4 ; une note illisible ne s'accorde pas."""

    task = TASK
    max_calls = 1

    def __init__(self, prompt: int | None = None) -> None:
        self.prompt = int(PROMPT_PATH.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self._system = PROMPT_PATH.with_name(f"noter.v{self.prompt}.md").read_text(encoding="utf-8")

    def check(self, case: Case) -> None:
        _GradingInput.model_validate(case.entree)
        _GradingExpected.model_validate(case.attendu)

    def system(self, case: Case) -> str:
        return self._system

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _GradingInput.model_validate(case.entree)
        recipe = given.recette
        written = "\n".join(
            [
                recipe.title,
                "Ingrédients :",
                *(f"- {line}" for line in recipe.ingredients),
                "Étapes :",
                *(f"{rank}. {step}" for rank, step in enumerate(recipe.steps, start=1)),
            ]
        )
        # Sans troncature : le plafond d'entrée de la tâche refuse une recette trop longue.
        text = (
            f"L'envie : {delimit(Provenance.MINE, given.envie, max_chars=None)}\n"
            f"La recette : {delimit(Provenance.GENERATED, written, max_chars=None)}"
        )
        return (Message(Role.USER, (Text(text),)),)

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        expected = _GradingExpected.model_validate(case.attendu)
        output, usage = await structured(client, call, Grade)
        agrees = output is not None and _good(output.score) == _good(expected.note)
        return Judged({"accord": agrees}, usage)

    def ideal(self, case: Case) -> tuple[Reply, ...]:
        expected = _GradingExpected.model_validate(case.attendu)
        return (reply(Grade(score=expected.note).model_dump_json()),)
