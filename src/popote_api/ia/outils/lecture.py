"""Les outils qui lisent (plan socle 0.5 IA, I6) : chacun appelle une lecture `public.ia_lit_…` (0320, 0321)
sous la session de la personne, puis en garde une projection en liste blanche.

La base impose ce qui est lisible : aucune lecture ne prend d'identifiant de personne. La journée et la
semaine lisent `auth.uid()`, ou l'autre membre du foyer courant (`qui = l_autre`, 0471), dont la projection
part sous l'origine `autre` : ce que l'écran du foyer montre de lui, rien de ce qui reste à lui. Ici, on
choisit champ par champ ce qui part au modèle (un champ que la lecture ajoutera ne passe pas sans qu'on
l'écrive), on remplace les identifiants par des alias du tour, et on raccourcit les listes jusqu'à tenir le
budget de jetons ; le total que donne la lecture dit toujours ce qui reste de côté.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, LiteralString, Self, get_args
from uuid import UUID

from psycopg.errors import InvalidParameterValue
from pydantic import Field, StringConstraints

from popote_api.domain.budget.catalogue import Nature, Periode
from popote_api.ia.charge import (
    NEVER_FROM_THE_OTHER_MEMBER,
    SENT_FROM_THE_OTHER_MEMBER,
    Projection,
    Provenance,
    TurnAliases,
    delimit,
)
from popote_api.ia.outils.outil import Arguments, Limits, Outcome, ToolContext, refuse
from popote_api.ia.prix import BYTES_PER_TOKEN
from popote_api.schemas.budget_etat import EtatDuBloc, EtatDuPlan, ModeDuBloc

type Data = Mapping[str, Any]
MealName = Literal["breakfast", "lunch", "dinner", "snack"]
MealState = Literal["planned", "eaten", "skipped", "away"]
Place = Literal["frigo", "congelateur", "placard"]
Who = Literal["moi", "l_autre"]
# Qui mange un plat du foyer, dit par rapport à la personne qui parle, quelle que soit la semaine lue.
Eaters = Literal["moi", "l_autre", "nous_deux"]
Weekday = Literal["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
NearDay = Literal["hier", "aujourd'hui", "demain"]

# Les refus que les lectures lèvent sur un argument (SQLSTATE 22023), dits au modèle sans rien de la base.
_REFUSALS: Final = {
    "ia_jour_hors_de_portee": "Ce jour est trop loin : un an avant ou après aujourd'hui, au plus.",
    "ia_recherche_invalide": "Cette recherche ne contient ni lettre ni chiffre.",
    "ia_pas_d_autre_membre": "Le foyer n'a pas d'autre membre.",
}
# Ce qu'une lecture rend sans rien à lire, dit au modèle comme un refus.
_UNREADABLE: Final = {"aucun_foyer": "La personne n'a pas de foyer : il n'y a pas de budget à lire."}
_TOO_LONG: Final = "Le résultat est trop long, même raccourci."
_PLACES: Final[dict[Place, str]] = {"frigo": "fridge", "congelateur": "freezer", "placard": "cupboard"}
_PLACE_NAMES: Final = {place: name for name, place in _PLACES.items()}
_WEEKDAYS: Final[tuple[Weekday, ...]] = get_args(Weekday)
_NEAR_DAYS: Final[Mapping[int, NearDay]] = {-1: "hier", 0: "aujourd'hui", 1: "demain"}


# --- Ma journée ---------------------------------------------------------------------------------------------


class Dish(Projection):
    provenance = Provenance.MINE

    name: str
    energy: int
    protein: int


class Extra(Projection):
    provenance = Provenance.MINE

    name: str
    energy: int | None
    protein: int | None
    planned: bool


class Meal(Projection):
    provenance = Provenance.MINE

    meal: MealName
    state: MealState
    dish: Dish | None
    extras: tuple[Extra, ...]
    extras_total: int


class Goals(Projection):
    provenance = Provenance.MINE

    defined: bool
    energy: int | None
    protein: int | None


class Day(Projection):
    """Ma journée : mes repas, mes extras, mes totaux et mes objectifs ; jamais ceux de l'autre membre."""

    provenance = Provenance.MINE

    day: date
    not_noted: bool
    energy: int
    protein: int
    goals: Goals
    meals: tuple[Meal, ...]

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls.model_validate({**_day(data, rows), "not_noted": data["not_noted"]})


def _day(data: Data, rows: int) -> dict[str, Any]:
    """Les champs d'une journée, en liste blanche, communs à la mienne et à celle de l'autre membre."""
    goals = data["goals"]
    return {
        "day": data["day"],
        "energy": data["energy"],
        "protein": data["protein"],
        "goals": {"defined": goals["set"], "energy": goals["energy"], "protein": goals["protein"]},
        "meals": [
            {
                "meal": meal["meal"],
                "state": meal["state"],
                "dish": None if meal["dish"] is None else _pick(meal["dish"], Dish),
                "extras": [_pick(extra, Extra) for extra in meal["extras"][:rows]],
                "extras_total": meal["extras_total"],
            }
            for meal in data["meals"]
        ],
    }


# --- La semaine ---------------------------------------------------------------------------------------------


class PlannedMeal(Projection):
    provenance = Provenance.MINE

    meal: MealName
    state: MealState
    dish: str | None


class MyDay(Projection):
    provenance = Provenance.MINE

    day: date
    weekday: Weekday
    near: NearDay | None
    meals: tuple[PlannedMeal, ...]


class MyWeek(Projection):
    """Mes repas des sept jours."""

    provenance = Provenance.MINE

    start: date
    days: tuple[MyDay, ...]


class HouseholdDish(Projection):
    provenance = Provenance.HOUSEHOLD

    meal: MealName
    dish: str
    people: int
    who: Eaters


class HouseholdDay(Projection):
    provenance = Provenance.HOUSEHOLD

    day: date
    weekday: Weekday
    near: NearDay | None
    dishes: tuple[HouseholdDish, ...]
    dishes_total: int


class HouseholdWeek(Projection):
    """Les plats prévus du foyer, combien et qui en mangent : la semaine est partagée, pas les repas notés."""

    provenance = Provenance.HOUSEHOLD

    days: tuple[HouseholdDay, ...]


# --- L'autre membre du foyer --------------------------------------------------------------------------------
# Les mêmes champs que les miens, sous l'origine `autre` : une projection ne change pas de provenance en
# héritant, d'où ces classes sœurs.


class OtherDish(Projection):
    provenance = Provenance.OTHER_MEMBER

    name: str
    energy: int
    protein: int


class OtherExtra(Projection):
    provenance = Provenance.OTHER_MEMBER

    name: str
    energy: int | None
    protein: int | None
    planned: bool


class OtherMeal(Projection):
    provenance = Provenance.OTHER_MEMBER

    meal: MealName
    state: MealState
    dish: OtherDish | None
    extras: tuple[OtherExtra, ...]
    extras_total: int


class OtherGoals(Projection):
    provenance = Provenance.OTHER_MEMBER

    defined: bool
    energy: int | None
    protein: int | None


class OtherDay(Projection):
    """Sa journée telle que l'écran du foyer la montre : sans son jour « pas noté », qui reste à lui."""

    provenance = Provenance.OTHER_MEMBER

    day: date
    energy: int
    protein: int
    goals: OtherGoals
    meals: tuple[OtherMeal, ...]

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls.model_validate(_day(data, rows))


class OtherPlannedMeal(Projection):
    provenance = Provenance.OTHER_MEMBER

    meal: MealName
    state: MealState
    dish: str | None


class OtherWeekDay(Projection):
    provenance = Provenance.OTHER_MEMBER

    day: date
    weekday: Weekday
    near: NearDay | None
    meals: tuple[OtherPlannedMeal, ...]


class OtherWeek(Projection):
    """Ses repas des sept jours."""

    provenance = Provenance.OTHER_MEMBER

    start: date
    days: tuple[OtherWeekDay, ...]


_DAYS: Final[Mapping[Who, type[Day] | type[OtherDay]]] = {"moi": Day, "l_autre": OtherDay}
_WEEKS: Final[Mapping[Who, type[MyWeek] | type[OtherWeek]]] = {"moi": MyWeek, "l_autre": OtherWeek}


def week(
    data: Data, rows: int, person: type[MyWeek] | type[OtherWeek], today: date
) -> tuple[Projection, HouseholdWeek]:
    """Chaque jour dit son nom, et « hier », « aujourd'hui » ou « demain » : le modèle ne tire pas le jour
    d'une date, il le recopie."""
    days = [{**day, **_named(date.fromisoformat(day["day"]), today)} for day in data["days"]]
    meals = person.model_validate(
        {
            "start": data["from"],
            "days": [
                {
                    "day": day["day"],
                    "weekday": day["weekday"],
                    "near": day["near"],
                    "meals": [_pick(meal, PlannedMeal) for meal in day["mine"]],
                }
                for day in days
            ],
        }
    )
    household = HouseholdWeek(
        days=tuple(
            HouseholdDay(
                day=day["day"],
                weekday=day["weekday"],
                near=day["near"],
                dishes=tuple(HouseholdDish(**_pick(dish, HouseholdDish)) for dish in day["household"][:rows]),
                dishes_total=len(day["household"]),
            )
            for day in days
        )
    )
    return meals, household


def _named(day: date, today: date) -> dict[str, Any]:
    return {"weekday": _WEEKDAYS[day.weekday()], "near": _NEAR_DAYS.get((day - today).days)}


# --- Le frigo, les courses, les recettes --------------------------------------------------------------------


class StoredDish(Projection):
    provenance = Provenance.HOUSEHOLD

    dish: str
    place: Place
    portions: int
    taken_out: bool
    days_left: int | None


class Product(Projection):
    provenance = Provenance.HOUSEHOLD

    name: str
    quantity: Decimal | None
    unit: str | None
    place: Place
    days_left: int | None


class Fridge(Projection):
    provenance = Provenance.HOUSEHOLD

    place: Place | None
    dishes: tuple[StoredDish, ...]
    dishes_total: int
    products: tuple[Product, ...]
    products_total: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        def placed(entry: Data, model: type[Projection]) -> dict[str, Any]:
            return _pick(entry, model) | {"place": _PLACE_NAMES[entry["place"]]}

        return cls(
            place=None if data["place"] is None else _PLACE_NAMES[data["place"]],
            dishes=tuple(StoredDish(**placed(dish, StoredDish)) for dish in data["dishes"][:rows]),
            dishes_total=data["dishes_total"],
            products=tuple(Product(**placed(product, Product)) for product in data["products"][:rows]),
            products_total=data["products_total"],
        )


class ShoppingItem(Projection):
    provenance = Provenance.HOUSEHOLD

    name: str
    quantity: Decimal | None
    unit: str | None
    aisle: str | None


class Shopping(Projection):
    """La liste de courses ouverte : ce qui reste à prendre, et combien est déjà coché."""

    provenance = Provenance.HOUSEHOLD

    items: tuple[ShoppingItem, ...]
    items_total: int
    checked: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls(
            items=tuple(ShoppingItem(**_pick(item, ShoppingItem)) for item in data["items"][:rows]),
            items_total=data["items_total"],
            checked=data["checked"],
        )


class Recipe(Projection):
    """Une recette du foyer ; `ref` est son alias du tour, que le serveur retraduit."""

    provenance = Provenance.HOUSEHOLD

    ref: str
    title: str
    servings: int | None
    total_time: int | None
    plannable: bool


class Recipes(Projection):
    provenance = Provenance.HOUSEHOLD

    recipes: tuple[Recipe, ...]
    total: int

    @classmethod
    def of(cls, data: Data, rows: int, aliases: TurnAliases) -> Self:
        return cls(
            recipes=tuple(
                Recipe(**_pick(recipe, Recipe, ref=aliases.alias(UUID(recipe["id"]))))
                for recipe in data["recipes"][:rows]
            ),
            total=data["total"],
        )


def _pick(entry: Data, model: type[Projection], **computed: Any) -> dict[str, Any]:
    """Les champs que la projection connaît, et eux seuls : la lecture peut en ajouter sans qu'ils partent."""
    return {name: computed[name] if name in computed else entry[name] for name in model.model_fields}


# --- Le budget ----------------------------------------------------------------------------------------------


def _euros(cents: int | None) -> Decimal | None:
    """Le modèle lit et redit des euros : un montant à diviser serait un chiffre de plus à inventer."""
    return None if cents is None else Decimal(cents) / 100


class MonthEnd(Projection):
    provenance = Provenance.HOUSEHOLD

    mode: ModeDuBloc
    state: EtatDuBloc
    amount_euros: Decimal | None
    per_day_euros: Decimal | None


class Post(Projection):
    provenance = Provenance.HOUSEHOLD

    label: str
    planned_euros: Decimal | None
    spent_euros: Decimal | None
    over_by_euros: Decimal | None


class Charge(Projection):
    """Une charge du foyer ; `owner` dit à qui, jamais par le prénom, qui ne quitte pas le serveur."""

    provenance = Provenance.HOUSEHOLD

    label: str
    owner: Literal["household", "me", "other"]
    amount_euros: Decimal
    period: Periode
    due_month: int | None
    nature: Nature


class Budget(Projection):
    """Le budget du foyer ce mois-ci : le reste, les postes, toutes les charges (B-C4) ; aucune opération."""

    provenance = Provenance.HOUSEHOLD

    month: str
    days_left: int
    setup: EtatDuPlan
    to_finish: MonthEnd | None
    posts: tuple[Post, ...]
    posts_total: int
    charges: tuple[Charge, ...]
    charges_total: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        end = data["to_finish"]
        return cls(
            month=data["month"],
            days_left=data["days_left"],
            setup=data["setup"],
            to_finish=None
            if end is None
            else MonthEnd(
                mode=end["mode"],
                state=end["state"],
                amount_euros=_euros(end["amount_cents"]),
                per_day_euros=_euros(end["per_day_cents"]),
            ),
            posts=tuple(
                Post(
                    label=post["label"],
                    planned_euros=_euros(post["planned_cents"]),
                    spent_euros=_euros(post["spent_cents"]),
                    over_by_euros=_euros(post["over_by_cents"]),
                )
                for post in data["posts"][:rows]
            ),
            posts_total=data["posts_total"],
            charges=tuple(
                Charge(**_pick(charge, Charge, amount_euros=_euros(charge["amount_cents"])))
                for charge in data["charges"][:rows]
            ),
            charges_total=data["charges_total"],
        )


class MyShare(Projection):
    """Ma part du foyer par mois : la mienne, sous mon origine."""

    provenance = Provenance.MINE

    state: Literal["accepted", "to_confirm"]
    amount_euros: Decimal | None


def budget(data: Data, rows: int) -> tuple[Projection, ...]:
    share = data["my_share"]
    if share is None:
        return (Budget.of(data, rows),)
    return Budget.of(data, rows), MyShare(state=share["state"], amount_euros=_euros(share["amount_cents"]))


# --- Le budget de jetons ------------------------------------------------------------------------------------


def fit(build: Callable[[int], tuple[Projection, ...]], limits: Limits) -> Outcome:
    """Le résultat avec `limits.rows` lignes par liste, puis la moitié, jusqu'à tenir `limits.tokens` ;
    un refus s'il ne tient pas, même sans ligne."""
    budget = limits.tokens * BYTES_PER_TOKEN
    rows = limits.rows
    while True:
        # Au-delà du budget, `delimit` tronquerait au milieu du JSON : le contenu serait alors trop long, et
        # la boucle raccourcit plutôt.
        content = "\n".join(
            delimit(projection.provenance, projection.model_dump_json(), max_chars=budget)
            for projection in build(rows)
        )
        if len(content.encode()) <= budget:
            return Outcome(content)
        if rows == 0:
            return refuse(_TOO_LONG)
        rows //= 2


# --- Les outils ---------------------------------------------------------------------------------------------


class PersonalArguments(Arguments):
    qui: Who = Field(
        default="moi",
        description=(
            "« moi » : la personne qui parle ; « l_autre » : l'autre membre du foyer, dont se lisent "
            f"{', '.join(SENT_FROM_THE_OTHER_MEMBER)}, jamais {', '.join(NEVER_FROM_THE_OTHER_MEMBER)}."
        ),
    )


class DayArguments(PersonalArguments):
    jour: date | None = Field(default=None, description="Le jour lu ; aujourd'hui sans jour donné.")


class WeekArguments(PersonalArguments):
    depuis: date | None = Field(
        default=None, description="Le premier des sept jours ; aujourd'hui sans jour donné."
    )


class FridgeArguments(Arguments):
    lieu: Place | None = Field(default=None, description="Un seul lieu ; tous sans lieu donné.")


class ShoppingArguments(Arguments):
    pass


class BudgetArguments(Arguments):
    pass


class RecipeArguments(Arguments):
    recherche: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = Field(
        description="Des mots du titre de la recette."
    )


@dataclass(frozen=True, slots=True)
class Reading[A: Arguments]:
    """Un outil qui appelle une lecture de l'assistant, une seule, dans une transaction courte."""

    arguments: type[A]
    query: LiteralString
    parameters: Callable[[A], tuple[object, ...]]
    shape: Callable[[A, Data, int, ToolContext], tuple[Projection, ...]]

    async def run(self, context: ToolContext, arguments: A, limits: Limits) -> Outcome:
        try:
            async with context.base.personne(context.person) as cursor:
                await cursor.execute(self.query, self.parameters(arguments))
                row = await cursor.fetchone()
        except InvalidParameterValue as error:
            if (reason := _REFUSALS.get(error.diag.message_primary or "")) is None:
                raise
            return refuse(reason)
        if row is None:
            raise RuntimeError("une lecture de l'assistant rend toujours une ligne")
        data = row["result"]
        if (reason := _UNREADABLE.get(data.get("status"))) is not None:
            return refuse(reason)
        return fit(lambda rows: self.shape(arguments, data, rows, context), limits)


READINGS: Final[Mapping[str, Reading[Any]]] = {
    "lire_ma_journee": Reading(
        DayArguments,
        "select public.ia_lit_ma_journee(%s, %s) as result",
        lambda arguments: (arguments.jour, arguments.qui),
        lambda arguments, data, rows, _: (_DAYS[arguments.qui].of(data, rows),),
    ),
    "lire_la_semaine": Reading(
        WeekArguments,
        "select public.ia_lit_la_semaine(%s, %s) as result",
        lambda arguments: (arguments.depuis, arguments.qui),
        lambda arguments, data, rows, context: week(data, rows, _WEEKS[arguments.qui], context.today),
    ),
    "lire_le_frigo": Reading(
        FridgeArguments,
        "select public.ia_lit_le_frigo(%s) as result",
        lambda arguments: (None if arguments.lieu is None else _PLACES[arguments.lieu],),
        lambda _, data, rows, __: (Fridge.of(data, rows),),
    ),
    "lire_les_courses": Reading(
        ShoppingArguments,
        "select public.ia_lit_les_courses() as result",
        lambda _: (),
        lambda _, data, rows, __: (Shopping.of(data, rows),),
    ),
    "lire_le_budget": Reading(
        BudgetArguments,
        "select public.ia_lit_le_budget() as result",
        lambda _: (),
        lambda _, data, rows, __: budget(data, rows),
    ),
    "chercher_recettes": Reading(
        RecipeArguments,
        "select public.ia_lit_recettes(%s) as result",
        lambda arguments: (arguments.recherche,),
        lambda _, data, rows, context: (Recipes.of(data, rows, context.aliases),),
    ),
}
