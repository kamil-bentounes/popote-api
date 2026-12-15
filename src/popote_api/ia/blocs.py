"""Les blocs de l'assistant (plan 0.5 IA, I13c) : ce que le serveur compose et que la personne valide.

Un bloc vit dans `ia_bloc` (0317), un seul en attente par fil : le nouveau remplace l'ancien. Sa charge est
écrite par le serveur, jamais par le client, et la validation (`public.ia_valide_le_bloc`, I13b) la relit
pour écrire : la cible et les lignes qui s'écrivent, le réglage (`gabarits_reglage.py`), la dépense ou
l'avance (`gabarits_argent.py`) sont ceux que la personne a vus. Les fonctions qui font bouger un bloc sont
réservées à `popote_api` (`base.connexion()`), avec la personne et le foyer de la session ; le résultat
d'une validation se lit sous la RLS de la personne.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from popote_api.domain.budget.catalogue import CODES, Nature, Periode
from popote_api.domain.moment import Repas
from popote_api.ia.faits import FactContent
from popote_api.ia.gabarits_argent import ProposedMoney
from popote_api.ia.gabarits_reglage import SettingContent
from popote_api.ia.graphes.etat import BlockRef, MealTarget, TurnContext
from popote_api.infra.db import Base

Unit = Literal["g", "piece", "portion"]
# `compris` : des valeurs de la personne, d'un aliment ou du plat prévu ; `estime` : une valeur au moins
# vient d'un modèle ou d'une moyenne d'aliments proches ; `a_preciser` : il manque la quantité, la ligne
# pose sa question.
Mark = Literal["compris", "estime", "a_preciser"]
Source = Literal["dit", "foyer", "plat_prevu", "ciqual", "modele"]

MAX_LINES: Final = 20
MAX_QUANTITY: Final = 5000
MAX_KCAL: Final = 5000
MAX_PROTEIN_G: Final = 500
MAX_ANSWERS: Final = 4
# Les bornes de `private.budget_refus_de_charge` (0159).
MAX_CHARGE_CENTS: Final = 9_999_900
MEAL_QUESTION: Final = "C'était à quel repas ?"

CREATE: Final[LiteralString] = "select private.ia_cree_le_bloc(%s, %s, %s, %s, %s, %s, %s) as bloc"
# La version suivante, recomposée : le motif `a_recomposer` est levé.
MODIFY: Final[LiteralString] = (
    "select issue, bloc from private.ia_modifie_le_bloc(%s, %s, %s, %s, %s, %s, %s, null)"
)
# Un bloc qui n'est pas `valide` n'a rien écrit : son résultat n'est pas une conclusion.
RESULT: Final[LiteralString] = (
    "select resultat from public.ia_bloc where id = %s and fil_id = %s and person_id = %s and etat = 'valide'"
)


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# Des nombres JSON, pas des chaînes : `float`, arrondis par le serveur avant d'entrer ici.
class RecapQuantity(_Closed):
    value: Annotated[float, Field(gt=0, le=MAX_QUANTITY, allow_inf_nan=False)]
    unit: Unit


class Choice(_Closed):
    """Un bouton de la question : ce qu'il dit, et la valeur qu'il pose, que l'écran envoie sans lire le
    libellé. Ni quantité ni repas : la personne le dit elle-même (« Autre »)."""

    label: Annotated[str, Field(min_length=1, max_length=40)]
    quantity: RecapQuantity | None
    meal: Repas | None


class Question(_Closed):
    text: str
    answers: Annotated[list[Choice], Field(max_length=MAX_ANSWERS)]


class RecapLine(_Closed):
    """`food_id` : l'aliment du foyer d'une ligne `foyer`, que la validation écrit comme tel. `packaged` : un
    produit vendu avec son étiquette, dont la photo rendrait la ligne exacte ; faux quand l'estimation le dit
    d'un fruit, d'un plat maison ou servi."""

    id: UUID
    mark: Mark
    label: Annotated[str, Field(min_length=1, max_length=80)]
    quantity: RecapQuantity | None
    kcal: Annotated[int, Field(ge=0, le=MAX_KCAL)] | None
    protein_g: Annotated[float, Field(ge=0, le=MAX_PROTEIN_G, allow_inf_nan=False)] | None
    source: Source | None
    food_id: UUID | None
    question: Question | None
    already_noted: bool
    # Sans avis de l'estimation, l'étiquette reste proposée ; une ligne enregistrée avant ce champ aussi.
    packaged: bool = True


class Total(_Closed):
    kcal: int
    protein_g: float
    estimated: bool


class MealRecap(_Closed):
    """La charge d'un bloc `recapitulatif`. `question` : le repas à préciser, quand rien ne le dit."""

    person_id: UUID | None = Field(
        None,
        description="L'autre membre du foyer, quand le repas est le sien (le rattrapage pour lui) ; `null` "
        "pour le repas de la personne qui parle. Il reste quand le repas change.",
    )
    target: MealTarget | None
    lines: Annotated[list[RecapLine], Field(min_length=1, max_length=MAX_LINES)]
    total: Total
    missing: int
    can_validate: bool
    question: Question | None


# Au moins un caractère visible, aucun caractère de contrôle (`[[:cntrl:]]` du Budget).
_LABEL: Final = r"^[^\x00-\x1f\x7f-\x9f]*\S[^\x00-\x1f\x7f-\x9f]*$"


def _from_the_catalogue(code: str | None) -> str | None:
    if code is not None and code not in CODES:
        raise ValueError("une pastille ou un oubli du catalogue")
    return code


class DeclaredCharge(_Closed):
    """Une charge dite, telle que `budget_pose_une_charge` la pose : `shared`, à deux ; `mine`, à la place
    de la personne, jamais à celle de l'autre. Les contrôles du Budget, ici aussi : une ligne qui ne les
    passe pas ne se compose pas."""

    label: Annotated[str, Field(min_length=1, max_length=80, pattern=_LABEL)]
    code: Annotated[str | None, AfterValidator(_from_the_catalogue)]
    theme: Annotated[int, Field(ge=1, le=7)]
    amount_cents: Annotated[int, Field(ge=1, le=MAX_CHARGE_CENTS)]
    period: Periode
    due_month: Annotated[int, Field(ge=1, le=12)] | None
    nature: Nature
    scope: Literal["shared", "mine"]

    @model_validator(mode="after")
    def _due_month_unless_monthly(self) -> "DeclaredCharge":
        if (self.period == "month") != (self.due_month is None):
            raise ValueError("une échéance pour une charge trimestrielle ou annuelle, et pour elle seule")
        return self


class DeclaredCharges(_Closed):
    """La charge d'un bloc `charges` : les lignes posées ensemble à la validation, toutes ou aucune."""

    lines: Annotated[list[DeclaredCharge], Field(min_length=1, max_length=MAX_LINES)]


MEAL_CHOICES: Final = [
    Choice(label="Déjeuner", quantity=None, meal="lunch"),
    Choice(label="Dîner", quantity=None, meal="dinner"),
]


def compose_recap(
    target: MealTarget | None, lines: list[RecapLine], *, person_id: UUID | None = None
) -> MealRecap:
    """Le total, ce qui manque, et si le bloc se valide : décidés ici, jamais par le front."""
    missing = sum(line.mark == "a_preciser" for line in lines) + (target is None)
    return MealRecap(
        person_id=person_id,
        target=target,
        lines=lines,
        total=Total(
            kcal=sum(line.kcal or 0 for line in lines),
            # Au dixième, sans l'erreur d'une somme de flottants.
            protein_g=float(sum((Decimal(str(line.protein_g or 0)) for line in lines), Decimal(0))),
            estimated=any(line.mark == "estime" for line in lines),
        ),
        missing=missing,
        can_validate=missing == 0,
        question=Question(text=MEAL_QUESTION, answers=MEAL_CHOICES) if target is None else None,
    )


class StaleTurnError(Exception):
    """Le jeton du tour n'est plus celui du fil : un autre tour l'a repris, aucun bloc ne s'écrit."""


@dataclass(frozen=True, slots=True)
class Modified:
    """`issue` : `modifie`, `bloc_introuvable` (sans bloc), `bloc_version_perimee`, `bloc_expire` ou
    `bloc_deja_traite` ; `block` : la ligne de `ia_bloc` après l'appel, telle que `to_jsonb` la rend."""

    issue: str
    block: Mapping[str, Any] | None


@dataclass(frozen=True, slots=True)
class DatabaseBlocks:
    base: Base

    async def create(self, turn: TurnContext, recap: MealRecap) -> BlockRef:
        """Un bloc `recapitulatif` en attente, à la version 1 ; celui qui attendait est abandonné."""
        return await self._create(turn, "recapitulatif", recap.model_dump(mode="json"), recap.can_validate)

    async def create_fact(self, turn: TurnContext, fact: FactContent) -> BlockRef:
        """Un bloc `fait` en attente : sa charge n'a que les clés que `private.ia_enregistre_le_fait` lit."""
        return await self._create(turn, "fait", fact.model_dump(mode="json", exclude_none=True), True)

    async def create_charges(self, turn: TurnContext, charges: DeclaredCharges) -> BlockRef:
        """Un bloc `charges` en attente : ses lignes sont posées par la validation."""
        return await self._create(turn, "charges", charges.model_dump(mode="json"), True)

    async def create_setting(self, turn: TurnContext, setting: SettingContent) -> BlockRef:
        """Un bloc `reglage` en attente, à la version 1 ; celui qui attendait est abandonné."""
        return await self._create(turn, "reglage", setting.model_dump(mode="json"), setting.can_validate)

    async def create_money(self, turn: TurnContext, money: ProposedMoney) -> BlockRef:
        """Un bloc `depense` ou `avance` en attente : sa charge garde la demande que la validation rejoue."""
        return await self._create(turn, money.kind, money.charge(), True)

    async def _create(
        self, turn: TurnContext, kind: str, content: Mapping[str, Any], can_validate: bool
    ) -> BlockRef:
        parameters = (turn.household, turn.person, turn.thread, turn.token, kind, Jsonb(content))
        async with self.base.connexion() as cursor:
            await cursor.execute(CREATE, (*parameters, can_validate))
            row = await cursor.fetchone()
        block: Mapping[str, Any] | None = None if row is None else row["bloc"]
        if block is None:
            raise StaleTurnError
        return BlockRef(id=str(block["id"]), version=block["version"])

    async def modify(
        self,
        *,
        household: UUID,
        person: UUID,
        thread: UUID,
        block: UUID,
        version: int,
        content: MealRecap | SettingContent,
    ) -> Modified:
        """La charge `content` en version suivante de `block`, s'il est encore à cette `version`."""
        charge = Jsonb(content.model_dump(mode="json"))
        parameters = (household, person, thread, block, version, charge, content.can_validate)
        async with self.base.connexion() as cursor:
            await cursor.execute(MODIFY, parameters)
            row = await cursor.fetchone()
        if row is None:
            raise RuntimeError("ia_modifie_le_bloc rend toujours une issue")
        return Modified(row["issue"], row["bloc"])

    async def result(self, turn: TurnContext, block: UUID) -> Mapping[str, Any] | None:
        """Ce que la validation a écrit, ou `None` si le bloc n'a pas été validé."""
        async with self.base.personne(turn.person) as cursor:
            await cursor.execute(RESULT, (block, turn.thread, turn.person))
            row = await cursor.fetchone()
        return None if row is None else row["resultat"]
