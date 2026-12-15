"""`noter_repas` contre la base réelle (plan 0.5 IA, I13a et I13c) : les lectures sous la RLS de la personne,
le bloc écrit par `ia_cree_le_bloc`, et rien d'écrit au repas avant la validation.

Le modèle est simulé ; le foyer d'Eve porte les mêmes noms avec d'autres valeurs. Données inventées.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique, Personne
from _tour_d_essai import open_turn
from langgraph.runtime import Runtime
from pydantic import BaseModel

from popote_api.ia import fil
from popote_api.ia.blocs import DatabaseBlocks, StaleTurnError
from popote_api.ia.graphes.etat import MealTarget, TurnContext
from popote_api.ia.graphes.noter_repas import build_meal_graph, meal_branch
from popote_api.ia.memoire import Memory
from popote_api.ia.mode_reduit import Reduced
from popote_api.ia.outils.ecrans import Viewer
from popote_api.ia.rapprochement import DatabaseFoodFinder, Found, HouseholdFood
from popote_api.ia.routeur import Outcome, Request, Served
from popote_api.ia.trace import Mode
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

YOGURT = "Yaourt de la ferme"
DISH = "Lasagnes bolognaise"
# Ce qu'une personne peut écrire au repas : aucune ligne ne doit bouger avant la validation.
MEAL_TABLES = ("meal_slot", "meal_extra", "meal_entry")


@dataclass(frozen=True)
class Homes:
    sam: Personne
    lea: Personne
    eve: Personne
    yogurt: UUID
    dish: UUID
    elsewhere_dish: UUID
    today: date


def _today(fabrique: Fabrique) -> date:
    row = fabrique.admin.execute("select public.aujourdhui()").fetchone()
    assert row is not None
    assert isinstance(row[0], date)
    return row[0]


def _food(fabrique: Fabrique, household: UUID, kcal: int) -> UUID:
    row = fabrique.admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite_g)"
        " values (%s, %s, %s, 4, 125) returning id",
        (household, YOGURT, kcal),
    ).fetchone()
    assert row is not None
    assert isinstance(row[0], UUID)
    return row[0]


def _portion(fabrique: Fabrique, household: UUID) -> UUID:
    row = fabrique.admin.execute(
        "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
        " expires_at) values (%s, %s, 400, 612.5, 31.25, 5, 60, 25, now() + interval '2 days') returning id",
        (household, DISH),
    ).fetchone()
    assert row is not None
    assert isinstance(row[0], UUID)
    return row[0]


@pytest.fixture
def homes(fabrique: Fabrique) -> Homes:
    home, elsewhere = fabrique.foyer(), fabrique.foyer()
    sam, lea, eve = fabrique.personne(home), fabrique.personne(home), fabrique.personne(elsewhere)
    yogurt = _food(fabrique, home, 60)
    _food(fabrique, elsewhere, 450)
    dish, elsewhere_dish = _portion(fabrique, home), _portion(fabrique, elsewhere)
    return Homes(sam, lea, eve, yogurt, dish, elsewhere_dish, _today(fabrique))


def _counts(fabrique: Fabrique, homes: Homes) -> dict[str, int]:
    """Les lignes des deux foyers du test : les autres bancs écrivent au repas en parallèle."""
    counts = {}
    for table in MEAL_TABLES:
        row = fabrique.admin.execute(
            f"select count(*) from public.{table} where household_id = any(%s)",  # noqa: S608
            ([homes.sam.foyer_id, homes.eve.foyer_id],),
        ).fetchone()
        assert row is not None
        counts[table] = row[0]
    return counts


def _context(person: Personne, thread: UUID, opened: fil.Turn | None, today: date) -> TurnContext:
    return TurnContext(
        thread=thread,
        turn=uuid4() if opened is None else opened.turn,
        person=person.id,
        household=person.foyer_id,
        viewer=Viewer(household=person.foyer_id, is_owner=False, other_member=None),
        member_names=("Sam", "Léa"),
        other_member_name="Léa",
        today=today,
        started_at=datetime.now(UTC),
        token=uuid4() if opened is None else opened.token,
        target=MealTarget(day=today, meal="lunch", portion_id=None),
    )


async def _turn(base: Base, person: Personne, today: date, demand: str = "J'ai mangé") -> TurnContext:
    thread = await fil.create_thread(base, household=person.foyer_id, person=person.id)
    opened = await open_turn(base, Memory.of(base), person.foyer_id, person.id, thread, uuid4(), demand)
    return _context(person, thread, opened, today)


def _blocks(fabrique: Fabrique, thread: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select etat, version, jour_bloc, charge, valide_possible from public.ia_bloc where fil_id = %s"
        " order by cree_le, id",
        (thread,),
    ).fetchall()


# --- Les lectures -------------------------------------------------------------------------------------------


async def test_un_aliment_se_lit_dans_le_foyer_de_la_personne_sinon_dans_la_reference(
    base: Base, homes: Homes
) -> None:
    finder = DatabaseFoodFinder(base)

    yogurt, banana, chips, unknown = await finder.foods(
        homes.sam.id, ["yaourt DE LA ferme", "bananes", "chips", "zzqxw"]
    )
    (elsewhere,) = await finder.foods(homes.eve.id, [YOGURT])

    assert yogurt == Found(household=HouseholdFood(homes.yogurt, Decimal(60), Decimal(4), Decimal(125)))
    assert banana.reference is not None and not banana.reference.averaged
    assert (banana.reference.unit_grams, banana.reference.kcal_100g < 100) == (Decimal(120), True)
    # Des chips sans marque : la moyenne des chips du référentiel, pas la plus courte (les chips de crevette).
    assert chips.reference is not None and chips.reference.averaged
    assert 500 < chips.reference.kcal_100g < 530
    assert unknown == Found()
    assert elsewhere.household is not None and elsewhere.household.kcal_100g == 450


async def test_le_plat_prevu_se_lit_avec_ce_qui_est_deja_note_et_jamais_chez_un_autre_foyer(
    base: Base, fabrique: Fabrique, homes: Homes
) -> None:
    finder = DatabaseFoodFinder(base)
    target = MealTarget(day=homes.today, meal="lunch", portion_id=homes.dish)
    fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, eaten_at)"
        " values (%s, %s, %s, 'dejeuner', 'mange', %s, now())",
        (homes.sam.foyer_id, homes.sam.id, homes.today, homes.dish),
    )

    sam = await finder.planned_dish(homes.sam.id, target, eater=homes.sam.id)
    lea = await finder.planned_dish(homes.lea.id, target, eater=homes.lea.id)
    lea_by_sam = await finder.planned_dish(homes.sam.id, target, eater=homes.lea.id)
    elsewhere = await finder.planned_dish(
        homes.sam.id, target.model_copy(update={"portion_id": homes.elsewhere_dish}), eater=homes.sam.id
    )

    assert sam is not None and (sam.label, sam.kcal, sam.already_noted) == (DISH, 612.5, True)
    assert lea is not None and not lea.already_noted
    assert lea_by_sam == lea
    assert elsewhere is None


# --- Le bloc ------------------------------------------------------------------------------------------------


@dataclass
class Router:
    """`repas_dit` seul : le yaourt du foyer se calcule sans estimation."""

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Any]:
        assert request.task == "repas_dit"
        line = {"label": YOGURT, "quantity": {"value": 2, "unit": "piece"}, "kcal": None, "protein_g": None}
        said = {"meal": None, "days_ago": None, "for_other": False, "lines": [line], "not_understood": []}
        return Served(_Structured(schema.model_validate_json(json.dumps(said))), "simule", Mode.NORMAL, 1)


async def _never_reduced(person: UUID, task: str, link: str) -> Reduced:
    raise AssertionError(f"{link} répond à son niveau : le mode réduit ne se lit pas")


@dataclass(frozen=True)
class _Structured:
    value: Any


async def test_le_recapitulatif_attend_dans_un_bloc_et_rien_ne_s_ecrit_au_repas(
    base: Base, fabrique: Fabrique, homes: Homes
) -> None:
    context = await _turn(base, homes.sam, homes.today)
    branch = meal_branch(
        build_meal_graph(Router(), DatabaseFoodFinder(base), DatabaseBlocks(base)), _never_reduced
    )
    before = _counts(fabrique, homes)

    update = await branch({"demand": "J'ai mangé deux yaourts"}, Runtime(context=context))

    assert _counts(fabrique, homes) == before
    ((state, version, day, content, can_validate),) = _blocks(fabrique, context.thread)
    assert (state, version, day, can_validate) == ("attente", 1, homes.today, True)
    assert update["pending_block"] == {"id": update["pending_block"]["id"], "version": 1}
    (line,) = content["lines"]
    assert (line["label"], line["source"], line["food_id"], line["kcal"]) == (
        YOGURT,
        "foyer",
        str(homes.yogurt),
        150,
    )
    assert line["quantity"] == {"value": 250.0, "unit": "g"}


async def test_un_nouveau_recapitulatif_remplace_celui_qui_attendait(
    base: Base, fabrique: Fabrique, homes: Homes
) -> None:
    context = await _turn(base, homes.sam, homes.today)
    blocks = DatabaseBlocks(base)
    branch = meal_branch(build_meal_graph(Router(), DatabaseFoodFinder(base), blocks), _never_reduced)

    await branch({"demand": "J'ai mangé deux yaourts"}, Runtime(context=context))
    await branch({"demand": "J'ai mangé deux yaourts"}, Runtime(context=context))

    assert [row[0] for row in _blocks(fabrique, context.thread)] == ["abandonne", "attente"]


async def test_un_jeton_perime_n_ecrit_aucun_bloc(base: Base, fabrique: Fabrique, homes: Homes) -> None:
    context = await _turn(base, homes.sam, homes.today)
    stale = _context(homes.sam, context.thread, None, homes.today)
    branch = meal_branch(
        build_meal_graph(Router(), DatabaseFoodFinder(base), DatabaseBlocks(base)), _never_reduced
    )

    with pytest.raises(StaleTurnError):
        await branch({"demand": "J'ai mangé deux yaourts"}, Runtime(context=stale))

    assert _blocks(fabrique, context.thread) == []


async def test_le_resultat_ne_se_lit_que_d_un_bloc_valide_de_la_personne(
    base: Base, fabrique: Fabrique, homes: Homes
) -> None:
    context = await _turn(base, homes.sam, homes.today)
    blocks = DatabaseBlocks(base)
    branch = meal_branch(build_meal_graph(Router(), DatabaseFoodFinder(base), blocks), _never_reduced)
    update = await branch({"demand": "J'ai mangé deux yaourts"}, Runtime(context=context))
    block = UUID(update["pending_block"]["id"])

    waiting = await blocks.result(context, block)
    fabrique.admin.execute(
        "update public.ia_bloc set etat = 'valide', resultat = '{\"status\": \"ok\"}' where id = %s", (block,)
    )
    validated = await blocks.result(context, block)
    other_thread = await blocks.result(_context(homes.sam, uuid4(), None, homes.today), block)
    lea = await blocks.result(_context(homes.lea, context.thread, None, homes.today), block)

    assert waiting is None
    assert validated == {"status": "ok"}
    assert (other_thread, lea) == (None, None)
