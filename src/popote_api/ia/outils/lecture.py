"""Les outils qui lisent (plan socle 0.5 IA, I6) : chacun appelle une lecture `public.ia_lit_…` (0320, 0321)
sous la session de la personne, puis en garde une projection en liste blanche.

La base impose ce qui est lisible : aucune lecture ne prend de personne, c'est `auth.uid()`. Ici, on choisit
champ par champ ce qui part au modèle (un champ que la lecture ajoutera ne passe pas sans qu'on l'écrive), on
remplace les identifiants par des alias du tour, et on raccourcit les listes jusqu'à tenir le budget de
jetons ; le total que donne la lecture dit toujours ce qui reste de côté.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, LiteralString, Self
from uuid import UUID

from psycopg.errors import InvalidParameterValue
from pydantic import Field, StringConstraints

from popote_api.ia.charge import Projection, Provenance, TurnAliases, delimit
from popote_api.ia.outils.outil import Arguments, Limits, Outcome, ToolContext, refuse
from popote_api.ia.prix import BYTES_PER_TOKEN

type Data = Mapping[str, Any]
MealName = Literal["breakfast", "lunch", "dinner", "snack"]
MealState = Literal["planned", "eaten", "skipped", "away"]
Place = Literal["frigo", "congelateur", "placard"]

# Les refus que les lectures lèvent sur un argument (SQLSTATE 22023), dits au modèle sans rien de la base.
_REFUSALS: Final = {
    "ia_jour_hors_de_portee": "Ce jour est trop loin : un an avant ou après aujourd'hui, au plus.",
    "ia_recherche_invalide": "Cette recherche ne contient ni lettre ni chiffre.",
}
_OTHER_MEMBER_NOT_YET: Final = "La journée de l'autre membre du foyer ne se lit pas encore."
_TOO_LONG: Final = "Le résultat est trop long, même raccourci."
_PLACES: Final[dict[Place, str]] = {"frigo": "fridge", "congelateur": "freezer", "placard": "cupboard"}
_PLACE_NAMES: Final = {place: name for name, place in _PLACES.items()}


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
        goals = data["goals"]
        return cls(
            day=data["day"],
            not_noted=data["not_noted"],
            energy=data["energy"],
            protein=data["protein"],
            goals=Goals(defined=goals["set"], energy=goals["energy"], protein=goals["protein"]),
            meals=tuple(
                Meal(
                    meal=meal["meal"],
                    state=meal["state"],
                    dish=None if meal["dish"] is None else Dish(**_pick(meal["dish"], Dish)),
                    extras=tuple(Extra(**_pick(extra, Extra)) for extra in meal["extras"][:rows]),
                    extras_total=meal["extras_total"],
                )
                for meal in data["meals"]
            ),
        )


# --- La semaine ---------------------------------------------------------------------------------------------


class PlannedMeal(Projection):
    provenance = Provenance.MINE

    meal: MealName
    state: MealState
    dish: str | None


class MyDay(Projection):
    provenance = Provenance.MINE

    day: date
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


class HouseholdDay(Projection):
    provenance = Provenance.HOUSEHOLD

    day: date
    dishes: tuple[HouseholdDish, ...]
    dishes_total: int


class HouseholdWeek(Projection):
    """Les plats prévus du foyer et combien en mangent : la semaine est partagée, pas les repas notés."""

    provenance = Provenance.HOUSEHOLD

    days: tuple[HouseholdDay, ...]


def week(data: Data, rows: int) -> tuple[MyWeek, HouseholdWeek]:
    days = data["days"]
    mine = MyWeek(
        start=data["from"],
        days=tuple(
            MyDay(
                day=day["day"], meals=tuple(PlannedMeal(**_pick(meal, PlannedMeal)) for meal in day["mine"])
            )
            for day in days
        ),
    )
    household = HouseholdWeek(
        days=tuple(
            HouseholdDay(
                day=day["day"],
                dishes=tuple(HouseholdDish(**_pick(dish, HouseholdDish)) for dish in day["household"][:rows]),
                dishes_total=len(day["household"]),
            )
            for day in days
        )
    )
    return mine, household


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
    qui: Literal["moi", "l_autre"] = Field(
        default="moi", description="« moi » : la personne qui parle ; « l_autre » : l'autre membre du foyer."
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
    shape: Callable[[Data, int, TurnAliases], tuple[Projection, ...]]

    async def run(self, context: ToolContext, arguments: A, limits: Limits) -> Outcome:
        if isinstance(arguments, PersonalArguments) and arguments.qui == "l_autre":
            return refuse(_OTHER_MEMBER_NOT_YET)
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
        return fit(lambda rows: self.shape(data, rows, context.aliases), limits)


READINGS: Final[Mapping[str, Reading[Any]]] = {
    "lire_ma_journee": Reading(
        DayArguments,
        "select public.ia_lit_ma_journee(%s) as result",
        lambda arguments: (arguments.jour,),
        lambda data, rows, _: (Day.of(data, rows),),
    ),
    "lire_la_semaine": Reading(
        WeekArguments,
        "select public.ia_lit_la_semaine(%s) as result",
        lambda arguments: (arguments.depuis,),
        lambda data, rows, _: week(data, rows),
    ),
    "lire_le_frigo": Reading(
        FridgeArguments,
        "select public.ia_lit_le_frigo(%s) as result",
        lambda arguments: (None if arguments.lieu is None else _PLACES[arguments.lieu],),
        lambda data, rows, _: (Fridge.of(data, rows),),
    ),
    "lire_les_courses": Reading(
        ShoppingArguments,
        "select public.ia_lit_les_courses() as result",
        lambda _: (),
        lambda data, rows, _: (Shopping.of(data, rows),),
    ),
    "chercher_recettes": Reading(
        RecipeArguments,
        "select public.ia_lit_recettes(%s) as result",
        lambda arguments: (arguments.recherche,),
        lambda data, rows, aliases: (Recipes.of(data, rows, aliases),),
    ),
}
