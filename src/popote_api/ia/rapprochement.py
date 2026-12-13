"""Rapprocher une ligne dite de valeurs connues (plan 0.5 IA, I13a) : du code, jamais un modèle.

Par ordre de confiance : les valeurs dites par la personne, le plat prévu du repas, un aliment du foyer
(« Nos produits »), puis le référentiel CIQUAL. Les valeurs d'un aliment connu se calculent ici (pour 100 g
fois les grammes, l'arrondi de `note_un_repas`) ; une valeur qui ne vient ni de la personne, ni d'un
aliment, ni du plat prévu est estimée par le modèle et la ligne le dit (`estime`) : une règle, pas un choix
du modèle. Sans quantité, la ligne est « à préciser » et pose sa question.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, LiteralString, Protocol
from uuid import UUID, uuid4

from popote_api.domain.moment import REPAS_BASE
from popote_api.domain.valeurs import valeurs_pour
from popote_api.ia.blocs import Quantity, Question, RecapLine
from popote_api.ia.graphes.etat import MealTarget
from popote_api.ia.outils.ecrans import fold
from popote_api.infra.db import Base

QUANTITY_QUESTION: Final = Question(
    text="Quelle quantité, à peu près ?", answers=["Une poignée, 30 g", "Un paquet, 150 g", "Autre"]
)
_TENTH: Final = Decimal("0.1")
MAX_GRAMS: Final = Decimal(5000)
VALUES_QUESTION: Final = Question(text="Combien de calories, à peu près ?", answers=[])
# Ce que la personne dit du plat prévu sans le nommer, articles retirés.
_PLANNED_DISH_WORDS: Final = frozenset({"plat", "plat prevu"})
_ARTICLES: Final = frozenset(
    {"le", "la", "les", "l", "un", "une", "du", "de", "des", "d", "mon", "ma", "mes"}
)

# Un nom, une fois par foyer (`aliment_label_unique`) : au plus une ligne.
HOUSEHOLD_FOOD: Final[LiteralString] = """
    select a.id, a.kcal_100g, a.protein_100g, a.unite_g
      from public.aliment a
     where a.household_id = public.current_household()
       and public.nom_comparable(a.label) = public.nom_comparable(%s)
"""
# Le plus proche par les mots (`<%` : le seuil de `pg_trgm`, l'index de 0321) ; à égalité, le nom qui commence
# par ce qui est dit (« pomme » : la pomme crue, pas la compote), puis le plus court. Un nom sans valeurs
# n'aide pas.
REFERENCE_FOOD: Final[LiteralString] = """
    with demande as (select public.nom_comparable(%s) as texte)
    select (f.nutrients ->> 'energie_kcal')::numeric as kcal_100g,
           (f.nutrients ->> 'proteines_g')::numeric as protein_100g
      from public.food f, demande d
     where f.source = 'ciqual'
       and f.nutrients ->> 'energie_kcal' is not null and f.nutrients ->> 'proteines_g' is not null
       and d.texte operator(extensions.<%%) public.nom_comparable(f.name)
     order by extensions.word_similarity(d.texte, public.nom_comparable(f.name)) desc,
              starts_with(public.nom_comparable(f.name), d.texte) desc, char_length(f.name), f.id
     limit 1
"""
PLANNED_DISH: Final[LiteralString] = """
    select p.label, p.kcal, p.protein_g,
           exists (select from public.meal_slot s
                    where s.user_profile_id = auth.uid() and s.day = %s and s.meal = %s
                      and s.state = 'mange' and s.portion_id = p.id) as already_noted
      from public.portion p
     where p.id = %s
"""


@dataclass(frozen=True, slots=True, kw_only=True)
class SaidLine:
    """Une ligne telle que la personne l'a dite, bornes déjà vérifiées."""

    label: str
    quantity: Quantity | None
    kcal: int | None
    protein_g: Decimal | None


@dataclass(frozen=True, slots=True)
class HouseholdFood:
    id: UUID
    kcal_100g: Decimal
    protein_100g: Decimal
    unit_grams: Decimal


@dataclass(frozen=True, slots=True)
class ReferenceFood:
    kcal_100g: Decimal
    protein_100g: Decimal


@dataclass(frozen=True, slots=True)
class PlannedDish:
    label: str
    kcal: Decimal
    protein_g: Decimal
    already_noted: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Found:
    """Ce que les lectures ont trouvé pour une ligne : un aliment du foyer, sinon une référence."""

    household: HouseholdFood | None = None
    reference: ReferenceFood | None = None


class FoodFinder(Protocol):
    async def planned_dish(self, person: UUID, target: MealTarget) -> PlannedDish | None: ...

    async def foods(self, person: UUID, labels: Sequence[str]) -> list[Found]: ...


@dataclass(frozen=True, slots=True)
class DatabaseFoodFinder:
    """Sous la RLS de la personne : un aliment ou une part d'un autre foyer n'existe pas."""

    base: Base

    async def planned_dish(self, person: UUID, target: MealTarget) -> PlannedDish | None:
        if target.portion_id is None:
            return None
        async with self.base.personne(person) as cursor:
            await cursor.execute(PLANNED_DISH, (target.day, REPAS_BASE[target.meal], target.portion_id))
            row = await cursor.fetchone()
        return (
            None
            if row is None
            else PlannedDish(row["label"], row["kcal"], row["protein_g"], row["already_noted"])
        )

    async def foods(self, person: UUID, labels: Sequence[str]) -> list[Found]:
        found: list[Found] = []
        async with self.base.personne(person) as cursor:
            for label in labels:
                await cursor.execute(HOUSEHOLD_FOOD, (label,))
                if (row := await cursor.fetchone()) is not None:
                    food = HouseholdFood(row["id"], row["kcal_100g"], row["protein_100g"], row["unite_g"])
                    found.append(Found(household=food))
                    continue
                await cursor.execute(REFERENCE_FOOD, (label,))
                row = await cursor.fetchone()
                found.append(
                    Found(
                        reference=None
                        if row is None
                        else ReferenceFood(row["kcal_100g"], row["protein_100g"])
                    )
                )
        return found


def _words(text: str) -> list[str]:
    return [word for word in fold(text).split() if word not in _ARTICLES]


def is_planned_dish(label: str, dish: PlannedDish) -> bool:
    """« le plat », ou le début du nom du plat : « les lasagnes » pour « Lasagnes bolognaise », jamais
    « yaourt » pour « Poulet au yaourt »."""
    said = _words(label)
    return bool(said) and (" ".join(said) in _PLANNED_DISH_WORDS or _words(dish.label)[: len(said)] == said)


def _grams(quantity: Quantity | None, unit_grams: Decimal | None = None) -> Decimal | None:
    """Les grammes d'une quantité, au dixième comme `note_un_repas` les garde : dits, ou des pièces d'un
    aliment qui sait ce que pèse la sienne ; aucun au-delà de ce qu'un repas peut noter."""
    if quantity is None:
        return None
    value = Decimal(str(quantity.value))
    if quantity.unit != "g":
        if unit_grams is None:
            return None
        value *= unit_grams
    grams = value.quantize(_TENTH, ROUND_HALF_UP)
    return grams if _TENTH <= grams <= MAX_GRAMS else None


def _line(said: SaidLine, **fields: object) -> RecapLine:
    values: dict[str, object] = {
        "id": uuid4(),
        "label": said.label,
        "quantity": said.quantity,
        "kcal": None,
        "protein_g": None,
        "source": None,
        "food_id": None,
        "question": None,
        "already_noted": False,
    }
    return RecapLine.model_validate(values | fields)


def _to_estimate(said: SaidLine, source: str) -> RecapLine:
    """Les valeurs dites restent ; le modèle donnera les autres (`estimer`)."""
    protein = None if said.protein_g is None else float(said.protein_g)
    return _line(said, mark="estime", source=source, kcal=said.kcal, protein_g=protein)


def _known(said: SaidLine, found: Found) -> tuple[int, Decimal] | None:
    """Les valeurs d'un aliment connu pour la quantité dite, s'il y en a un et que ses grammes se savent."""
    food: HouseholdFood | ReferenceFood
    if found.household is not None:
        food, grams = found.household, _grams(said.quantity, found.household.unit_grams)
    elif found.reference is not None:
        food, grams = found.reference, _grams(said.quantity)
    else:
        return None
    return None if grams is None else valeurs_pour(food.kcal_100g, food.protein_100g, grams)


def reconcile(said: SaidLine, found: Found, planned: PlannedDish | None) -> RecapLine:
    """La ligne du récapitulatif ; `estime` sans valeurs : `estimer` les donnera. Le plat prévu passe avant
    un aliment du même nom : l'écran l'a montré pour ce repas."""
    if said.kcal is not None or said.protein_g is not None:
        return _from_said_values(said, found)
    if planned is not None and is_planned_dish(said.label, planned):
        return _from_planned_dish(said, planned)
    if found.household is not None:
        return _from_household(said, found.household)
    if said.quantity is None:
        return _line(said, mark="a_preciser", question=QUANTITY_QUESTION)
    if found.reference is not None and (grams := _grams(said.quantity)) is not None:
        kcal, protein = valeurs_pour(found.reference.kcal_100g, found.reference.protein_100g, grams)
        return _line(said, mark="compris", source="ciqual", kcal=kcal, protein_g=float(protein))
    return _to_estimate(said, "modele")


def _from_said_values(said: SaidLine, found: Found) -> RecapLine:
    """La personne fait foi pour ce qu'elle dit ; un aliment connu complète, sinon le modèle."""
    if said.kcal is not None and said.protein_g is not None:
        return _line(said, mark="compris", source="dit", kcal=said.kcal, protein_g=float(said.protein_g))
    known = _known(said, found)
    if known is None:
        return _to_estimate(said, "dit")
    kcal = said.kcal if said.kcal is not None else known[0]
    protein = said.protein_g if said.protein_g is not None else known[1]
    return _line(said, mark="compris", source="dit", kcal=kcal, protein_g=float(protein))


def _from_household(said: SaidLine, food: HouseholdFood) -> RecapLine:
    """Écrite comme un aliment du foyer, au gramme : `note_un_repas` en recalcule les mêmes valeurs."""
    grams = _grams(said.quantity, food.unit_grams)
    if grams is None:
        return _line(said, mark="a_preciser", source="foyer", food_id=food.id, question=QUANTITY_QUESTION)
    kcal, protein = valeurs_pour(food.kcal_100g, food.protein_100g, grams)
    return _line(
        said,
        mark="compris",
        source="foyer",
        food_id=food.id,
        quantity=Quantity(value=float(grams), unit="g"),
        kcal=kcal,
        protein_g=float(protein),
    )


def _from_planned_dish(said: SaidLine, dish: PlannedDish) -> RecapLine:
    """Les valeurs de la part, figées à son dressage."""
    return _line(
        said,
        mark="compris",
        source="plat_prevu",
        quantity=Quantity(value=1, unit="portion"),
        kcal=int(dish.kcal.quantize(Decimal(1), ROUND_HALF_UP)),
        protein_g=float(dish.protein_g.quantize(_TENTH, ROUND_HALF_UP)),
        already_noted=dish.already_noted,
    )
