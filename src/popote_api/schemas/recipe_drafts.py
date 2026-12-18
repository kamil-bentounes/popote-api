"""Le brouillon d'une recette : ce qu'il garde, ce qu'il montre, ce qu'on y écrit (spec Cuisiner § 8.2-8.4).

`DraftContent` est la forme fermée de `recipe_draft.content` : seulement ce que la source ou la personne a dit
(le texte de chaque ligne, sa quantité, l'aliment reconnu et la confiance de la reconnaissance, chaque étape).
L'état des lignes, les poids, les valeurs et les questions n'y sont jamais : ils se recalculent à chaque
lecture. La lecture d'une recette (R8), l'invention (R10) et les réponses (R9c) écrivent cette forme et rien
d'autre ; la base n'en vérifie que la taille, l'API la revalide à chaque lecture.

Un texte qui contient plusieurs recettes (« J'en vois deux : une tarte, et sa pâte ») garde ses parties
(`StoredPart`) jusqu'à ce que la personne choisisse : ensemble, ou séparées (`DraftSplit`).

`DraftEdit` est ce que la personne écrit (« L'écrire moi-même », chaque correction) : la même forme, sans ce
que seul le serveur sait (confiance, candidats, ce qu'une étape cuit). `DraftAnswer` répond à la première
question, par un code (`{kind: "grams", grams: 125}`), jamais par une phrase. `DraftKeep` le garde en recette
du foyer.

Les bornes sont celles de la spec § 4.2 : un brouillon qui les passe est refusé, jamais tronqué.
"""

from collections.abc import Mapping
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.recipes.durations import ScaleRule, StepNature, TimeOrigin
from popote_api.domain.recipes.plausibility import CheckCode, CookedFood
from popote_api.domain.recipes.quantity import Container, LineState
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.household_learning import Grams
from popote_api.schemas.recipes import Appliance, IngredientFood, ServingValues, ValuesUnknown

TITLE_MAX: Final = 120
LINE_MAX: Final = 200
STEP_TEXT_MAX: Final = 600
VERB_MAX: Final = 60
INGREDIENTS_MAX: Final = 60
STEPS_MAX: Final = 40
PARTS_MAX: Final = 3
CANDIDATES_MAX: Final = 3
SERVINGS_MAX: Final = 20
# Une marinade d'une nuit tient ; au-delà de deux jours, ce n'est plus une étape de cuisine.
STEP_MINUTES_MAX: Final = 2880
QUANTITY_MAX: Final = 100_000
UNIT_MAX: Final = 30
NAME_MAX: Final = 120
# Large exprès : une température aberrante se garde et se marque « à vérifier » (critère 35), sans refus.
TEMPERATURE_MAX: Final = 1000
# Un caractère de contrôle n'est pas du texte (le NUL ferait refuser l'écriture par Postgres) ; la tabulation
# et le saut de ligne d'un texte collé passent.
TEXT: Final = r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]*$"

Source = Literal["text", "link", "dictation", "photo", "manual", "invented", "correction"]
SOURCE = (
    "`text`, `link`, `dictation`, `photo` : lue ; `manual` : écrite à la main ; `invented` : inventée ; "
    "`correction` : la correction d'une recette gardée."
)

Title = Annotated[str, Field(min_length=1, max_length=TITLE_MAX, pattern=TEXT)]
Servings = Annotated[int, Field(ge=1, le=SERVINGS_MAX)]
Quantity = Annotated[float, Field(gt=0, le=QUANTITY_MAX, allow_inf_nan=False)]
Unit = Annotated[
    str,
    Field(
        min_length=1,
        max_length=UNIT_MAX,
        pattern=TEXT,
        description="Le libellé rangé (`g`, `ml`, `c. à soupe`, `pot`...) ; nul pour une pièce.",
    ),
]
Minutes = Annotated[int, Field(ge=1, le=STEP_MINUTES_MAX)]
Temperature = Annotated[int, Field(ge=0, le=TEMPERATURE_MAX)]
Counted = Annotated[
    bool,
    Field(
        description="Faux : la personne a dit « pas compté » (un filet d'huile) ; la ligne compte pour rien."
    ),
]


def _unique(identifiers: list[UUID], what: str) -> None:
    if len(set(identifiers)) != len(identifiers):
        msg = f"Deux {what} portent le même identifiant."
        raise ValueError(msg)


class StoredIngredient(Entree):
    id: UUID
    text: str = Field(min_length=1, max_length=LINE_MAX, pattern=TEXT)
    quantity: Quantity | None = None
    unit: Unit | None = None
    name: str | None = Field(
        default=None,
        max_length=NAME_MAX,
        pattern=TEXT,
        description="Le nom de l'ingrédient tel que la source l'écrit : le mot que le foyer apprend.",
    )
    food_id: UUID | None = None
    confidence: float = Field(default=1.0, ge=0, le=1, allow_inf_nan=False)
    candidates: list[UUID] = Field(default_factory=list, max_length=CANDIDATES_MAX)
    counted: Counted = True
    grams_reference: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description="Le poids que la recette corrigée donnait à la ligne, ou que le foyer a dit pour elle : "
        "il vaut tant qu'elle dit la même quantité du même aliment.",
    )


class StoredStep(Entree):
    id: UUID
    text: str = Field(min_length=1, max_length=STEP_TEXT_MAX, pattern=TEXT)
    verb: str | None = Field(
        default=None,
        min_length=1,
        max_length=VERB_MAX,
        description="Le geste lu, un verbe du référentiel : la fiche y reconnaît un préchauffage.",
    )
    nature: StepNature | None = None
    minutes: Minutes | None = None
    time_origin: TimeOrigin | None = None
    scale_rule: ScaleRule | None = None
    appliance_type: Appliance | None = None
    temperature_c: Temperature | None = None
    cooks: CookedFood | None = Field(
        default=None, description="Ce que l'étape cuit et qui demande une cuisson."
    )
    verified: bool = Field(
        default=False, description="La personne a relu l'étape « à vérifier » et la garde."
    )
    hands_minutes: Minutes | None = Field(
        default=None,
        description="Une étape sans toi : les gestes écrits avant son attente, hors de `minutes`.",
    )

    @model_validator(mode="after")
    def _timed_with_origin(self) -> Self:
        if (self.minutes is None) != (self.time_origin is None):
            msg = "Une durée a son origine, et seulement une durée."
            raise ValueError(msg)
        if self.hands_minutes is not None and self.nature is not StepNature.ALONE:
            msg = "Seule une étape sans toi a des gestes à part."
            raise ValueError(msg)
        return self


class StoredPart(Entree):
    """Une des recettes d'un texte qui en contient plusieurs : ses lignes et ses étapes, par identifiant."""

    title: Title
    ingredient_ids: list[UUID] = Field(default_factory=list, max_length=INGREDIENTS_MAX)
    step_ids: list[UUID] = Field(default_factory=list, max_length=STEPS_MAX)


class DraftContent(Entree):
    """`recipe_draft.content` d'un brouillon lu, écrit ou gardé. Vide : « L'écrire moi-même » qui commence."""

    title: Title | None = None
    servings: Servings | None = None
    servings_origin: ServingsOrigin = ServingsOrigin.WRITTEN
    ingredients: list[StoredIngredient] = Field(default_factory=list, max_length=INGREDIENTS_MAX)
    steps: list[StoredStep] = Field(default_factory=list, max_length=STEPS_MAX)
    parts: list[StoredPart] = Field(default_factory=list, max_length=PARTS_MAX)

    @model_validator(mode="after")
    def _identified_once(self) -> Self:
        _unique([line.id for line in self.ingredients] + [step.id for step in self.steps], "lignes ou étapes")
        return self

    @model_validator(mode="after")
    def _parts_share_the_draft(self) -> Self:
        """Chaque ligne et chaque étape est à une partie et une seule ; deux parties au moins, aucune vide."""
        if not self.parts:
            return self
        lines = [line for part in self.parts for line in part.ingredient_ids]
        steps = [step for part in self.parts for step in part.step_ids]
        if (
            len(self.parts) < 2
            or not all(part.ingredient_ids or part.step_ids for part in self.parts)
            or sorted(lines) != sorted(line.id for line in self.ingredients)
            or sorted(steps) != sorted(step.id for step in self.steps)
        ):
            msg = "Les parties se partagent toutes les lignes et les étapes, chacune une fois."
            raise ValueError(msg)
        return self


ReadingFailure = Literal[
    "illegible",
    "too_large",
    "link_refused",
    "not_held",
    "declined",
    "quota_exhausted",
    "assistant_limited",
    "not_yet",
    "unavailable",
]


class FailedContent(Entree):
    """`recipe_draft.content` d'une lecture qui n'a pas abouti."""

    reason: ReadingFailure


# ── Ce que la personne écrit ──────────────────────────────────────────────────


class IngredientEdit(Entree):
    id: UUID = Field(description="Choisi par le client pour une ligne neuve ; celui de la ligne lue sinon.")
    text: str = Field(min_length=1, max_length=LINE_MAX, pattern=TEXT)
    quantity: Quantity | None = None
    unit: Unit | None = None
    food_id: UUID | None = Field(
        default=None,
        description="L'aliment du référentiel. Le même que celui lu garde la reconnaissance et son doute ; "
        "un autre est le choix de la personne.",
    )
    counted: Counted = True


class StepEdit(Entree):
    id: UUID = Field(description="Choisi par le client pour une étape neuve ; celui de l'étape lue sinon.")
    text: str = Field(min_length=1, max_length=STEP_TEXT_MAX, pattern=TEXT)
    nature: StepNature | None = None
    minutes: Minutes | None = Field(
        default=None,
        description="La durée lue rendue telle quelle garde son origine (`estimated`...) ; une autre est "
        "dite.",
    )
    appliance_type: Appliance | None = None
    temperature_c: Temperature | None = None


class DraftEdit(Entree):
    """Le brouillon entier tel que la personne le veut : les lignes et les étapes dans leur ordre."""

    title: Title | None = None
    servings: Servings | None = Field(
        default=None,
        description="Les parts lues rendues telles quelles gardent leur origine ; d'autres sont dites.",
    )
    ingredients: list[IngredientEdit] = Field(default_factory=list, max_length=INGREDIENTS_MAX)
    steps: list[StepEdit] = Field(default_factory=list, max_length=STEPS_MAX)

    @model_validator(mode="after")
    def _identified_once(self) -> Self:
        _unique([line.id for line in self.ingredients] + [step.id for step in self.steps], "lignes ou étapes")
        return self


class DraftVersion(Sortie):
    """L'accusé d'une écriture : le brouillon se relit par `GET`, la version sert l'`If-Match` suivant."""

    id: UUID
    version: int


class DraftSplit(Entree):
    mode: Literal["together", "apart"] = Field(
        description="`together` : « Ensemble », une seule recette ; `apart` : « Séparées », un brouillon par "
        "recette."
    )


class SplitDrafts(Sortie):
    drafts: list[DraftVersion] = Field(
        description="Le brouillon, puis ceux ouverts pour les recettes suivantes (`apart`), dans l'ordre du "
        "texte ; chacun se relit par `GET`."
    )


class CorrectionOpening(Entree):
    id: UUID = Field(
        description="L'identifiant du brouillon, choisi par le client : le rejouer rend le même."
    )


class DraftKeep(Entree):
    force: bool = Field(
        default=False,
        description="« Garder quand même » : les questions restantes restent marquées sur la fiche.",
    )
    as_new: bool = Field(
        default=False,
        description=(
            "Une correction dont la recette a été supprimée depuis (`409 recette_supprimee`) : la garder"
            " comme une recette neuve du foyer. Sans effet sur un autre brouillon."
        ),
    )


class KeptRecipe(Sortie):
    recipe_id: UUID = Field(description="La recette du foyer, à relire par `GET /recipes/{id}`.")


class ServingsAnswer(Entree):
    """À `servings` : les parts dites."""

    kind: Literal["servings"]
    servings: Servings


class FoodAnswer(Entree):
    """À `confirm_food` : l'aliment choisi, parmi les proches ou par une recherche (« Autre »)."""

    kind: Literal["food"]
    food_id: UUID


class GramsAnswer(Entree):
    """À `container_weight` et `piece_weight` : le poids qu'apprend le foyer ; à `measure_weight` : celui de
    la ligne seule."""

    kind: Literal["grams"]
    grams: Grams


class QuantityAnswer(Entree):
    """À `quantity` : la quantité dite ; sans unité, des pièces."""

    kind: Literal["quantity"]
    quantity: Quantity
    unit: Unit | None = None


class NotCountedAnswer(Entree):
    """À `quantity` : « Un filet (pas compté) »."""

    kind: Literal["not_counted"]


class MinutesAnswer(Entree):
    """À `duration` : la durée dite."""

    kind: Literal["minutes"]
    minutes: Minutes


class KeepStepAnswer(Entree):
    """À `verify_step` : l'étape est gardée telle quelle ; la corriger passe par `PUT`."""

    kind: Literal["keep_step"]


Answer = Annotated[
    ServingsAnswer
    | FoodAnswer
    | GramsAnswer
    | QuantityAnswer
    | NotCountedAnswer
    | MinutesAnswer
    | KeepStepAnswer,
    Field(discriminator="kind"),
]


class DraftAnswer(Entree):
    question_id: str = Field(
        max_length=80, description="L'`id` de la première question du brouillon, tel que `GET` l'a rendu."
    )
    answer: Answer


# ── Ce que le brouillon montre ────────────────────────────────────────────────

SERVINGS_CHOICES: Final = (2, 4, 6, 8)
# En grammes, à l'échelle de chaque contenant : une boîte de légumes pèse 400 g, pas un pot de yaourt (boîtes
# 1/4, 1/2 et 4/4).
CONTAINER_CHOICES: Final[Mapping[Container, tuple[int, ...]]] = {
    Container.POT: (125, 150, 200),
    Container.BOX: (200, 400, 800),
    Container.CAN: (200, 400, 800),
    Container.BAG: (10, 100, 200),
    Container.PACK: (250, 500, 1000),
    Container.BOTTLE: (500, 750, 1000),
    Container.JAR: (200, 350, 500),
}
DURATION_CHOICES: Final = (10, 30, 60)
SPOON: Final = "c. à soupe"


class ServingsQuestion(Sortie):
    """« Pour combien de parts ? Ce n'était pas écrit. »"""

    id: str
    kind: Literal["servings"] = "servings"
    choices: list[int] = Field(description="Les pastilles ; « Autre » en plus.")


class ConfirmFoodQuestion(Sortie):
    """« La crème : laquelle ? »"""

    id: str
    kind: Literal["confirm_food"] = "confirm_food"
    ingredient_id: UUID
    choices: list[IngredientFood] = Field(
        description="L'aliment de la ligne, puis les plus proches lus ; « Autre » : une recherche."
    )


class ContainerWeightQuestion(Sortie):
    """« Un pot, c'est combien ? » : la réponse vaut pour cet aliment, dans ce contenant, pour le foyer."""

    id: str
    kind: Literal["container_weight"] = "container_weight"
    ingredient_id: UUID
    food: IngredientFood
    container: Container
    choices: list[int] = Field(description="En grammes ; « Autre » en plus.")


class PieceWeightQuestion(Sortie):
    """« Un oignon, c'est combien ? » : la réponse vaut pour cet aliment, pour tout le foyer."""

    id: str
    kind: Literal["piece_weight"] = "piece_weight"
    ingredient_id: UUID
    food: IngredientFood


class MeasureWeightQuestion(Sortie):
    """Une mesure qu'on ne sait pas peser pour cet aliment : le poids de cette ligne seule."""

    id: str
    kind: Literal["measure_weight"] = "measure_weight"
    ingredient_id: UUID


class QuantityChoice(Sortie):
    quantity: float
    unit: str | None = Field(description="Sans unité, des pièces (« 2 » jaunes d'œufs).")


class QuantityQuestion(Sortie):
    """« L'huile : quelle quantité ? »"""

    id: str
    kind: Literal["quantity"] = "quantity"
    ingredient_id: UUID
    choices: list[QuantityChoice] = Field(
        description="Les pastilles ; « Un filet (pas compté) » et « Autre » en plus."
    )


class DurationQuestion(Sortie):
    """« “Laisser reposer” : combien de temps ? »"""

    id: str
    kind: Literal["duration"] = "duration"
    step_id: UUID
    choices: list[int] = Field(description="En minutes ; « Autre » en plus.")


class VerifyStepQuestion(Sortie):
    """Une valeur de l'étape sort des bornes (§ 8.6) : la corriger, ou la garder telle quelle."""

    id: str
    kind: Literal["verify_step"] = "verify_step"
    step_id: UUID
    checks: list[CheckCode]


DraftQuestion = Annotated[
    ServingsQuestion
    | ConfirmFoodQuestion
    | ContainerWeightQuestion
    | PieceWeightQuestion
    | MeasureWeightQuestion
    | QuantityQuestion
    | DurationQuestion
    | VerifyStepQuestion,
    Field(discriminator="kind"),
]


class DraftIngredient(Sortie):
    id: UUID
    text: str = Field(description="La ligne telle qu'elle est écrite, rendue telle quelle.")
    quantity: float | None
    unit: str | None = Field(description="Nulle pour une pièce.")
    counted: bool
    state: LineState = Field(
        description="`to_confirm` : « laquelle ? » ; `how_much` : « combien ? » ; `seasoning` : « pas "
        "compté » ; `no_quantity` : « quelle quantité ? » ; `not_recognized` : « pas reconnu »."
    )
    food: IngredientFood | None = Field(description="L'aliment reconnu, même douteux ; nul si aucun.")


class DraftStep(Sortie):
    id: UUID
    text: str
    nature: StepNature | None
    minutes: int | None
    hands_minutes: int | None = Field(
        description="Une étape sans toi : les gestes écrits avant son attente (`minutes`). Nulle sans gestes."
    )
    time_origin: TimeOrigin | None = Field(
        description="`estimated` : « estimé » ; nulle : « combien de temps ? »."
    )
    appliance_type: Appliance | None
    temperature_c: int | None
    checks: list[CheckCode] = Field(description="Ce qui est « à vérifier » ; vide une fois l'étape relue.")


class DraftPart(Sortie):
    """« J'en vois deux : une tarte, et sa pâte. »"""

    title: str
    ingredient_ids: list[UUID]
    step_ids: list[UUID]


Missing = Literal["title", "servings", "ingredient_or_step"]


class _DraftHead(Sortie):
    id: UUID
    version: int = Field(description="L'`If-Match` d'une écriture : `\"v<version>\"`.")
    source: Source = Field(description=SOURCE)


class ReadingDraft(_DraftHead):
    """La lecture tourne encore : « Je lis… »."""

    state: Literal["reading"] = "reading"


class FailedDraft(_DraftHead):
    """La lecture n'a pas abouti ; la même demande la reprend."""

    state: Literal["failed"] = "failed"
    reason: ReadingFailure = Field(
        description="`illegible` : « Je n'arrive pas à lire. » ; `too_large` : trop long ; `link_refused` : "
        "la page ne se lit pas ; `not_held` : aucune invention n'a tenu ; `declined` : le modèle a refusé "
        "l'envie ; `quota_exhausted` : le mois est épuisé ; `assistant_limited` : Popote se "
        "repose ; `not_yet` : Popote ne sait pas encore faire cette lecture (aucun modèle admis) ; "
        "`unavailable` : l'assistant est en pause, ou la lecture a été coupée."
    )


class KeptDraft(_DraftHead):
    """Gardé : la recette est rangée. Nulle si elle a été supprimée depuis."""

    state: Literal["kept"] = "kept"
    recipe_id: UUID | None


class ReadyDraft(_DraftHead):
    """Le récapitulatif : chaque état, chaque question et les valeurs, recalculés à la lecture."""

    state: Literal["ready"] = "ready"
    title: str | None
    servings: int | None
    servings_origin: ServingsOrigin = Field(
        description="`assumed` : « supposé » ; `said` : dit par la personne."
    )
    ingredients: list[DraftIngredient]
    steps: list[DraftStep]
    values: ServingValues | None
    values_unknown: ValuesUnknown | None = Field(
        description="`no_servings` aussi tant que les parts sont supposées : elles ne sont pas encore sûres. "
        "Nul avec `values` : rien à peser encore (aucun ingrédient, ou des assaisonnements seuls)."
    )
    questions: list[DraftQuestion] = Field(
        description="Ce qui manque, dans l'ordre où le demander ; une réponse ne vaut que pour la première."
    )
    missing: list[Missing] = Field(
        description="Ce qui manque pour garder la recette ; vide : « Garder la recette » est possible."
    )
    without_steps: bool = Field(
        description="Des ingrédients mais aucune étape : « Et les étapes ? », sans empêcher de la garder ; "
        "une recette sans étape n'entre dans aucun plan. Faux sans ingrédient : `missing` le dit déjà."
    )
    parts: list[DraftPart] = Field(
        description="Les recettes que le texte contient, s'il en contient plusieurs : à garder ensemble ou "
        "séparées (`POST …/splits`) avant toute autre écriture ; vide sinon."
    )


RecipeDraft = Annotated[ReadingDraft | FailedDraft | KeptDraft | ReadyDraft, Field(discriminator="state")]
