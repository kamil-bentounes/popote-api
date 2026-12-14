"""Le contexte du foyer d'un tour (plan 0.5 IA, I7b) : une lecture, `public.ia_lit_contexte()` (0320), à
chaque tour et sous la session de la personne ; aucun cache, qui survivrait à un changement de foyer.

La lecture rend la journée de la personne, les plats du frigo qui périment, les 10 faits les plus récents
qu'elle voit (0324, I11d), les allergies du foyer (0329, I17f), ses 20 habitudes les plus reprises (0582,
I5c) et les goûts du foyer (0620) ; on en garde une projection en liste blanche, sans identifiant, délimitée
comme donnée et tenue dans environ 700 jetons. Les allergies sont absolues : elles viennent en tête, hors de
ce budget, et font passer le tour en classe D5. Les goûts les suivent, hors du budget eux aussi, car le
régime végétarien est une règle ; ce ne sont pas des données de santé.
"""

from collections.abc import Mapping
from typing import Final, Literal, Self
from uuid import UUID

from popote_api.domain.allergens import Allergen
from popote_api.ia import faits
from popote_api.ia.charge import Projection, Provenance
from popote_api.ia.graphes.etat import HouseholdContext
from popote_api.ia.outils.lecture import Data, Day, fit
from popote_api.ia.outils.outil import Limits
from popote_api.infra.db import Base

CONTEXT_LIMITS: Final = Limits(rows=5, tokens=700)
ALLERGEN_NAMES: Final[Mapping[Allergen, str]] = {
    Allergen.PEANUT: "arachide",
    Allergen.TREE_NUT: "fruits à coque",
    Allergen.MILK: "lait",
    Allergen.EGG: "œuf",
    Allergen.GLUTEN: "gluten",
    Allergen.FISH: "poisson",
    Allergen.SHELLFISH: "crustacés",
    Allergen.SOY: "soja",
    Allergen.SESAME: "sésame",
    Allergen.MUSTARD: "moutarde",
    Allergen.CELERY: "céleri",
    Allergen.LUPIN: "lupin",
    Allergen.MOLLUSC: "mollusques",
    Allergen.SULPHITE: "sulfites",
}


class Allergies(Projection):
    """Ce que le foyer a dit ne jamais manger, sans dire qui."""

    provenance = Provenance.HOUSEHOLD

    allergies: tuple[str, ...]


class Tastes(Projection):
    """Les goûts que l'un des membres du foyer a réglés : végétarien refuse, plus protéiné préfère."""

    provenance = Provenance.HOUSEHOLD

    tastes: tuple[str, ...]

    @classmethod
    def of(cls, data: Data) -> Self | None:
        tastes = data["tastes"]
        named = (("végétarien", tastes["vegetarian"]), ("plus protéiné", tastes["more_protein"]))
        chosen = tuple(name for name, enabled in named if enabled)
        return cls(tastes=chosen) if chosen else None


class ExpiringDish(Projection):
    provenance = Provenance.HOUSEHOLD

    dish: str
    portions: int
    taken_out: bool
    days_left: int


class Expiring(Projection):
    """Les plats du frigo à manger aujourd'hui ou demain ; `total` compte ceux laissés de côté."""

    provenance = Provenance.HOUSEHOLD

    dishes: tuple[ExpiringDish, ...]
    total: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls(
            dishes=tuple(
                ExpiringDish(
                    dish=dish["dish"],
                    portions=dish["portions"],
                    taken_out=dish["taken_out"],
                    days_left=dish["days_left"],
                )
                for dish in data["expiring"][:rows]
            ),
            total=data["expiring_total"],
        )


class KnownFact(Projection):
    provenance = Provenance.HOUSEHOLD

    fact: str
    scope: Literal["moi", "foyer"]


class KnownFacts(Projection):
    """Ce que la personne ou le foyer a validé que Popote retienne, le libellé fait par le serveur ; `total`
    compte aussi ceux laissés de côté."""

    provenance = Provenance.HOUSEHOLD

    facts: tuple[KnownFact, ...]
    total: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls(
            facts=tuple(
                KnownFact(
                    fact=faits.label(fact["category"], fact["food"] or fact["value"]),
                    scope="moi" if fact["scope"] == "mine" else "foyer",
                )
                # La lecture rend 10 faits au plus, pour 5 lignes des autres listes.
                for fact in data["facts"][: rows * 2]
            ),
            total=data["facts_total"],
        )


class HabitItem(Projection):
    provenance = Provenance.MINE

    food: str
    quantity: int
    unit: str


class Habit(Projection):
    provenance = Provenance.MINE

    name: str
    items: tuple[HabitItem, ...]


class Habits(Projection):
    """Ce que la personne mange d'ordinaire, jamais l'autre membre ; `total` compte aussi celles laissées
    de côté."""

    provenance = Provenance.MINE

    habits: tuple[Habit, ...]
    total: int

    @classmethod
    def of(cls, data: Data, rows: int) -> Self:
        return cls(
            habits=tuple(
                Habit(
                    name=habit["name"],
                    items=tuple(
                        HabitItem(food=item["food"], quantity=item["quantity"], unit=item["unit"])
                        for item in habit["items"]
                    ),
                )
                # La lecture rend 20 habitudes au plus, pour 5 lignes des autres listes.
                for habit in data["habits"][: rows * 4]
            ),
            total=data["habits_total"],
        )


def household_context(data: Data) -> HouseholdContext:
    """La projection de `ia_lit_contexte()`, telle que le modèle la lit."""
    rest = fit(
        lambda rows: (
            Day.of(data["today"], rows),
            Expiring.of(data, rows),
            KnownFacts.of(data, rows),
            Habits.of(data, rows),
        ),
        CONTEXT_LIMITS,
    ).content
    tastes = Tastes.of(data)
    if tastes is not None:
        rest = f"{tastes.render()}\n{rest}"
    if not data["allergies"]:
        return HouseholdContext(rest, carries_health_data=False)
    # Un code inconnu lève : une allergie ne se tait jamais.
    allergies = Allergies(allergies=tuple(ALLERGEN_NAMES[Allergen(code)] for code in data["allergies"]))
    return HouseholdContext(f"{allergies.render()}\n{rest}", carries_health_data=True)


async def read_household_context(base: Base, person: UUID) -> HouseholdContext:
    async with base.personne(person) as cursor:
        await cursor.execute("select public.ia_lit_contexte() as result")
        row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("une lecture de l'assistant rend toujours une ligne")
    return household_context(row["result"])
