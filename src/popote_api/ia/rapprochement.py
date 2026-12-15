"""Rapprocher une ligne dite de valeurs connues (plan 0.5 IA, I13a) : du code, jamais un modèle.

Par ordre de confiance : les valeurs dites par la personne, le plat prévu du repas, un aliment du foyer
(« Nos produits »), un aliment de tous les jours (une pièce du référentiel : « une banane », 120 g), puis le
référentiel CIQUAL. Les valeurs d'un aliment connu se calculent ici (pour 100 g fois les grammes, l'arrondi de
`note_un_repas`). Un nom que plusieurs aliments proches du référentiel portent (« des chips », sans marque)
prend leur moyenne, dite estimée ; une valeur qui ne vient ni de la personne, ni d'un aliment, ni du plat
prévu est estimée par le modèle et la ligne le dit (`estime`) : une règle, pas un choix du modèle. Sans
quantité, la ligne est « à préciser » et pose sa question.

Recomposer (I13b2 : une correction de la personne, le repas qu'elle répond, le repas qui a changé) se fait
sans modèle : une valeur qu'il faudrait estimer reprend celle de la ligne d'avant, à l'échelle de la
quantité, ou la ligne demande ses calories.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, LiteralString, Protocol
from uuid import UUID, uuid4

from popote_api.domain.moment import REPAS_BASE, REPAS_SAISI_BASE, Repas
from popote_api.domain.valeurs import valeurs_pour
from popote_api.ia.blocs import (
    MAX_KCAL,
    MAX_PROTEIN_G,
    MEAL_CHOICES,
    Choice,
    MealRecap,
    Question,
    RecapLine,
    RecapQuantity,
    compose_recap,
)
from popote_api.ia.graphes.etat import MealTarget
from popote_api.ia.outils.ecrans import fold
from popote_api.infra.db import Base

QUANTITY_QUESTION: Final = Question(
    text="Quelle quantité, à peu près ?",
    answers=[
        Choice(label="Une poignée", quantity=RecapQuantity(value=30, unit="g"), meal=None),
        Choice(label="Un paquet", quantity=RecapQuantity(value=150, unit="g"), meal=None),
        Choice(label="Autre", quantity=None, meal=None),
    ],
)
# Les boutons des questions d'un récapitulatif, par leur libellé plié.
_RECAP_BUTTONS: Final = {
    fold(choice.label): choice.label for choice in (*QUANTITY_QUESTION.answers, *MEAL_CHOICES)
}
_UNIT: Final = Decimal(1)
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
# Les pièces du référentiel (« banane », 120 g) : une cinquantaine, lues d'un coup ; la plus sûre d'abord. Une
# pièce sans valeurs (la pomme du CIQUAL n'a pas ses calories) se lit aussi : son nom reste le sien.
EVERYDAY_FOODS: Final[LiteralString] = """
    select f.name, w.label, w.grams,
           (f.nutrients ->> 'energie_kcal')::numeric as kcal_100g,
           (f.nutrients ->> 'proteines_g')::numeric as protein_100g
      from public.unit_weight w
      join public.food f on f.id = w.food_id
     where f.source = 'ciqual'
     order by w.confidence desc, w.id
"""
# Les plus proches par les mots (`<%` : le seuil de `pg_trgm`, l'index de 0321), et parmi eux ceux dont le nom
# commence par ce qui est dit (« pomme » : pas la compote). Un seul : ses valeurs. Plusieurs : leur moyenne
# s'ils sont assez proches pour qu'elle dise quelque chose (« chips » : de 463 à 570 kcal), sinon aucun
# (« riz » va du riz cuit au riz cru). Un nom sans valeurs n'aide pas.
REFERENCE_FOOD: Final[LiteralString] = """
    with demande as (select public.nom_comparable(%s) as texte),
         proches as (
           select (f.nutrients ->> 'energie_kcal')::numeric as kcal_100g,
                  (f.nutrients ->> 'proteines_g')::numeric as protein_100g,
                  rank() over (
                    order by extensions.word_similarity(d.texte, public.nom_comparable(f.name)) desc,
                             starts_with(public.nom_comparable(f.name), d.texte) desc
                  ) as rang
             from public.food f, demande d
            where f.source = 'ciqual'
              and f.nutrients ->> 'energie_kcal' is not null and f.nutrients ->> 'proteines_g' is not null
              and d.texte operator(extensions.<%%) public.nom_comparable(f.name))
    select avg(kcal_100g) as kcal_100g, avg(protein_100g) as protein_100g, count(*) > 1 as averaged
      from proches
     where rang = 1
    having count(*) > 0 and max(kcal_100g) <= 1.25 * min(kcal_100g)
"""
PLANNED_DISH: Final[LiteralString] = """
    select p.label, p.kcal, p.protein_g,
           exists (select from public.meal_slot s
                    where s.user_profile_id = %s and s.day = %s and s.meal = %s
                      and s.state = 'mange' and s.portion_id = p.id) as already_noted
      from public.portion p
     where p.id = %s
"""

# La part prévue au repas de `eater`, que `note_un_repas` (0286) accepte : au frais ou décongelée, et pas à
# jeter, sauf sur un repas déjà fini (le rattrapage, A-1). La fin du repas est celle de
# `private.fin_du_repas` (0272), que la personne ne peut pas appeler. La RLS des cases couvre le foyer : un
# membre d'un autre foyer n'a pas de case.
PLANNED_PORTION: Final[LiteralString] = """
    select s.portion_id
      from public.meal_slot s
      join public.portion p on p.id = s.portion_id
     where s.user_profile_id = %(eater)s and s.day = %(day)s and s.meal = %(meal)s and s.state = 'prevu'
       and p.state in ('au_frais', 'decongelee')
       and (p.due_on > public.aujourdhui()
            or (%(day)s + case %(meal)s when 'dejeuner' then time '15:00' else time '24:00' end)
               at time zone 'Europe/Paris' <= public.maintenant())
"""


@dataclass(frozen=True, slots=True, kw_only=True)
class SaidLine:
    """Une ligne telle que la personne l'a dite, bornes déjà vérifiées."""

    label: str
    quantity: RecapQuantity | None
    kcal: int | None
    protein_g: Decimal | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Correction:
    """Ce que la personne corrige d'une ligne : ce qu'elle donne remplace ce qu'elle avait dit."""

    quantity: RecapQuantity | None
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
    """`unit_grams` : ce que pèse une pièce, s'il se sait ; `averaged` : la moyenne de plusieurs aliments."""

    kcal_100g: Decimal
    protein_100g: Decimal
    unit_grams: Decimal | None = None
    averaged: bool = False


@dataclass(frozen=True, slots=True)
class EverydayFood:
    """`reference` : aucune quand le référentiel n'a pas les valeurs de l'aliment."""

    name: str
    unit_label: str
    reference: ReferenceFood | None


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
    """`person` : qui parle, sous sa RLS ; `eater` : le membre du foyer dont c'est le repas."""

    async def planned_dish(self, person: UUID, target: MealTarget, *, eater: UUID) -> PlannedDish | None: ...

    async def foods(self, person: UUID, labels: Sequence[str]) -> list[Found]: ...


@dataclass(frozen=True, slots=True)
class DatabaseFoodFinder:
    """Sous la RLS de la personne : un aliment ou une part d'un autre foyer n'existe pas."""

    base: Base

    async def planned_dish(self, person: UUID, target: MealTarget, *, eater: UUID) -> PlannedDish | None:
        if target.portion_id is None:
            return None
        async with self.base.personne(person) as cursor:
            await cursor.execute(
                PLANNED_DISH, (eater, target.day, REPAS_SAISI_BASE[target.meal], target.portion_id)
            )
            row = await cursor.fetchone()
        return (
            None
            if row is None
            else PlannedDish(row["label"], row["kcal"], row["protein_g"], row["already_noted"])
        )

    async def planned_portion(self, person: UUID, day: date, meal: Repas, *, eater: UUID) -> UUID | None:
        """La part prévue à ce repas, si sa validation l'accepterait : la cible d'un récapitulatif recomposé
        la reprend du planning, jamais d'un client."""
        async with self.base.personne(person) as cursor:
            await cursor.execute(PLANNED_PORTION, {"eater": eater, "day": day, "meal": REPAS_BASE[meal]})
            row = await cursor.fetchone()
        portion: UUID | None = None if row is None else row["portion_id"]
        return portion

    async def foods(self, person: UUID, labels: Sequence[str]) -> list[Found]:
        found: list[Found] = []
        async with self.base.personne(person) as cursor:
            await cursor.execute(EVERYDAY_FOODS)
            everyday = [
                EverydayFood(
                    row["name"],
                    row["label"],
                    None
                    if row["kcal_100g"] is None or row["protein_100g"] is None
                    else ReferenceFood(row["kcal_100g"], row["protein_100g"], unit_grams=row["grams"]),
                )
                for row in await cursor.fetchall()
            ]
            for label in labels:
                await cursor.execute(HOUSEHOLD_FOOD, (label,))
                if (row := await cursor.fetchone()) is not None:
                    food = HouseholdFood(row["id"], row["kcal_100g"], row["protein_100g"], row["unite_g"])
                    found.append(Found(household=food))
                    continue
                if (reference := everyday_food(label, everyday)) is None:
                    await cursor.execute(REFERENCE_FOOD, (label,))
                    if (row := await cursor.fetchone()) is not None:
                        reference = ReferenceFood(
                            row["kcal_100g"], row["protein_100g"], averaged=row["averaged"]
                        )
                found.append(Found(reference=reference))
        return found


def everyday_food(label: str, foods: Iterable[EverydayFood]) -> ReferenceFood | None:
    """La pièce qui porte exactement ce nom (« des pommes de terre ») ; sinon le seul aliment dont le nom
    commence par le premier mot dit et porte les autres (« yaourt nature »), jamais « lait de vache » pour la
    mozzarella au lait de vache ; sinon aucun. Une pièce reconnue sans valeurs n'en donne aucune : « pomme »
    n'est pas la pomme de terre. `foods` vient la plus sûre d'abord."""
    said = _stems(label)
    if not said:
        return None
    matching: dict[str, ReferenceFood | None] = {}
    for food in foods:
        if _stems(food.unit_label) == said:
            return food.reference
        named = _stems(food.name)
        if named[:1] == said[:1] and set(said) <= set(named):
            matching.setdefault(food.name, food.reference)
    return next(iter(matching.values())) if len(matching) == 1 else None


def _stems(text: str) -> list[str]:
    """Les mots sans leur marque du pluriel : « pommes » et « pomme » se valent."""
    return [word[:-1] if len(word) > 3 and word[-1] in "sx" else word for word in _words(text)]


def _words(text: str) -> list[str]:
    return [word for word in fold(text).split() if word not in _ARTICLES]


def recap_answer(demand: str) -> str | None:
    """Le bouton d'un récapitulatif que la demande tape mot pour mot (« une poignée. »), nul sinon."""
    return _RECAP_BUTTONS.get(fold(demand))


def is_planned_dish(label: str, dish: PlannedDish) -> bool:
    """« le plat », ou le début du nom du plat : « les lasagnes » pour « Lasagnes bolognaise », jamais
    « yaourt » pour « Poulet au yaourt »."""
    said = _words(label)
    return bool(said) and (" ".join(said) in _PLANNED_DISH_WORDS or _words(dish.label)[: len(said)] == said)


def _grams(quantity: RecapQuantity | None, unit_grams: Decimal | None = None) -> Decimal | None:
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
        food, grams = found.reference, _grams(said.quantity, found.reference.unit_grams)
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
    reference = found.reference
    if reference is not None and (grams := _grams(said.quantity, reference.unit_grams)) is not None:
        kcal, protein = valeurs_pour(reference.kcal_100g, reference.protein_100g, grams)
        mark = "estime" if reference.averaged else "compris"
        return _line(said, mark=mark, source="ciqual", kcal=kcal, protein_g=float(protein))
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
    averaged = found.household is None and found.reference is not None and found.reference.averaged
    return _line(
        said, mark="estime" if averaged else "compris", source="dit", kcal=kcal, protein_g=float(protein)
    )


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
        quantity=RecapQuantity(value=float(grams), unit="g"),
        kcal=kcal,
        protein_g=float(protein),
    )


def _from_planned_dish(said: SaidLine, dish: PlannedDish) -> RecapLine:
    """Les valeurs de la part, figées à son dressage."""
    return _line(
        said,
        mark="compris",
        source="plat_prevu",
        quantity=RecapQuantity(value=1, unit="portion"),
        kcal=int(dish.kcal.quantize(_UNIT, ROUND_HALF_UP)),
        protein_g=float(dish.protein_g.quantize(_TENTH, ROUND_HALF_UP)),
        already_noted=dish.already_noted,
    )


async def recompose(
    finder: FoodFinder,
    person: UUID,
    lines: Sequence[RecapLine],
    target: MealTarget | None,
    corrections: Mapping[UUID, Correction],
    *,
    everything: bool,
    person_id: UUID | None,
) -> MealRecap:
    """Les lignes corrigées, ou toutes quand le repas a changé (`everything`), rapprochées de nouveau ; les
    autres telles quelles. Chaque ligne garde son identifiant : la personne corrige celle qu'elle a vue.
    `person_id` : celui du récapitulatif, qui le garde."""
    again = [line for line in lines if everything or line.id in corrections]
    redone: dict[UUID, RecapLine] = {}
    if again:
        said = [_said_again(line, corrections.get(line.id)) for line in again]
        eater = person_id or person
        planned = None if target is None else await finder.planned_dish(person, target, eater=eater)
        found = await finder.foods(person, [line.label for line in said])
        for before, line, food in zip(again, said, found, strict=True):
            # Le nom ne change pas : ce que l'estimation a dit de son emballage vaut encore.
            redone[before.id] = _without_model(reconcile(line, food, planned), before).model_copy(
                update={"id": before.id, "packaged": before.packaged}
            )
    return compose_recap(target, [redone.get(line.id, line) for line in lines], person_id=person_id)


def _said_again(line: RecapLine, correction: Correction | None) -> SaidLine:
    """La correction remplace les valeurs dites ; sans elle, une ligne `dit` les garde."""
    if correction is not None:
        return SaidLine(
            label=line.label,
            quantity=correction.quantity or line.quantity,
            kcal=correction.kcal,
            protein_g=correction.protein_g,
        )
    said = line.source == "dit"
    return SaidLine(
        label=line.label,
        quantity=line.quantity,
        kcal=line.kcal if said else None,
        protein_g=None if not said or line.protein_g is None else Decimal(str(line.protein_g)),
    )


def _without_model(line: RecapLine, before: RecapLine) -> RecapLine:
    """Ce qu'il faudrait estimer reprend la valeur d'avant, à l'échelle de la quantité dans la même unité ;
    sinon, ou au-delà de ce qu'une ligne peut porter, la ligne demande ses calories."""
    if line.mark != "estime":
        return line
    ratio = _ratio(before.quantity, line.quantity)
    kcal = line.kcal if line.kcal is not None else _scaled(before.kcal, ratio, _UNIT)
    protein = (
        Decimal(str(line.protein_g))
        if line.protein_g is not None
        else _scaled(before.protein_g, ratio, _TENTH)
    )
    if kcal is None or protein is None or kcal > MAX_KCAL or protein > MAX_PROTEIN_G:
        source = "dit" if line.source == "dit" else None
        return line.model_copy(update={"mark": "a_preciser", "source": source, "question": VALUES_QUESTION})
    return line.model_copy(update={"kcal": int(kcal), "protein_g": float(protein)})


def _ratio(before: RecapQuantity | None, after: RecapQuantity | None) -> Decimal | None:
    if before == after:
        return _UNIT
    if before is None or after is None or before.unit != after.unit:
        return None
    return Decimal(str(after.value)) / Decimal(str(before.value))


def _scaled(value: float | None, ratio: Decimal | None, step: Decimal) -> Decimal | None:
    if value is None or ratio is None:
        return None
    return (Decimal(str(value)) * ratio).quantize(step, ROUND_HALF_UP)
