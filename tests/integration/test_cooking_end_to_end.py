"""La preuve de la voie Session (plan Cuisiner S14) : une cuisine entière, de bout en bout, par HTTP.

Sam et Léa cuisinent avec Noé, un prénom sans compte que Sam a ajouté : un gratin (préparer, puis 20 min au
four), une soupe (hacher, puis 10 min sur les plaques), une salade (deux étapes aux mains) et une vinaigrette,
faite par Noé. Le plan est calculé par le vrai `PlanWorker` ; à deux téléphones, on fait, annule, aide,
rallonge et sort ; Léa passe hors ligne, puis s'en va ; Sam met en pause, reprend, et arrête la session avant
que le gratin soit cuit.

Un second scénario, dans un autre foyer, prouve le chemin qui y mène : une session neuve de 10 parts,
« Propose-moi », « Autre menu », « Pas de soupe » lu par le modèle simulé, « Ça me va », la liste de courses
de la voie C, la dernière ligne cochée qui rend la session prête, puis le plan et « C'est parti ! ».

Hors de ce banc, chacun prouvé par le sien : le détail du menu (`test_menu_route`) et des courses
(`test_shopping_list_http`), l'ingrédient qui manque (S11c), le processus de calcul tué (`test_plan_worker`),
et ce qui se mesure sur l'essai (taille du plan, latence du push, k6). Le temps est celui de l'horloge
réelle : la file des pushs refuse une ligne déjà échue. Données inventées ; un foyer neuf par scénario.
"""

import asyncio
import base64
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _catalogue import CatalogueLock
from _client import application_de_test, client_de
from _dressage import Eater, Table
from _fabrique import Fabrique, Personne
from _plan import add_step, add_to_menu, ready_session
from test_menu_route import SimulatedReader
from test_plan_jobs_http import WRITE
from test_push_file import abonne

from popote_api.domain.gestures import read_sync_token, sign_sync_token
from popote_api.domain.menu_filters import FilterReading
from popote_api.infra.db import Base, Pool
from popote_api.infra.plan_worker import PlanWorker

pytestmark = pytest.mark.integration

KEY = bytes(range(32))
PATIENCE_S = 20
FIVE_MINUTES = timedelta(minutes=5)


@dataclass(frozen=True)
class Phone:
    client: httpx.AsyncClient
    session: UUID
    eater: Eater

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.client.get(self._url(path), params=params, headers=self.eater.headers)

    async def post(self, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        return await self.client.post(self._url(path), json=body, headers=self._write())

    async def put(self, path: str, body: dict[str, Any], version: int) -> httpx.Response:
        return await self.client.put(
            self._url(path), json=body, headers=self._write() | {"If-Match": f'"v{version}"'}
        )

    async def kitchen(self) -> dict[str, Any]:
        response = await self.get("kitchen")
        assert response.status_code == 200, response.text
        read: dict[str, Any] = response.json()
        return read

    async def gesture(self, body: dict[str, Any]) -> httpx.Response:
        return await self.post("gestures", body)

    async def open(self, servings: int) -> httpx.Response:
        return await self.client.post(
            "/api/v1/cooking-sessions",
            json={"id": str(self.session), "target_servings": servings},
            headers=self._write(),
        )

    async def shopping_list(self) -> dict[str, Any]:
        response = await self.client.get("/api/v1/shopping-list", headers=self.eater.headers)
        assert response.status_code == 200, response.text
        read: dict[str, Any] = response.json()
        return read

    async def take(self, line_key: str, grams: int, version: int) -> httpx.Response:
        return await self.client.put(
            f"/api/v1/shopping-lines/{line_key}/taken",
            json={"taken": [{"amount": grams, "unit": "g"}]},
            headers=self._write() | {"If-Match": f'"v{version}"'},
        )

    def _url(self, path: str) -> str:
        return f"/api/v1/cooking-sessions/{self.session}/{path}"

    def _write(self) -> dict[str, str]:
        return self.eater.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'}


@dataclass(frozen=True)
class Menu:
    gratin: UUID
    soup: UUID
    salad: UUID
    dressing: UUID

    def step(self, recipe: UUID, rank: int, suffix: str = "") -> str:
        return f"{recipe}:{rank}{suffix}"


@dataclass(frozen=True)
class Home:
    table: Table
    session: UUID
    menu: Menu
    sam: Phone
    lea: Phone

    @property
    def fabrique(self) -> Fabrique:
        return self.table.fabrique


@pytest.fixture
def reader(pools: tuple[Pool, Pool]) -> SimulatedReader:
    return SimulatedReader(pools[0])


@pytest.fixture
async def application(
    base: Base, monkeypatch: pytest.MonkeyPatch, reader: SimulatedReader
) -> AsyncIterator[httpx.AsyncClient]:
    application = application_de_test(base, monkeypatch, sync_token_key=base64.b64encode(KEY).decode())
    application.state.plan_worker = worker = PlanWorker(base)
    application.state.menu_filter_reader = reader
    try:
        yield client_de(application)
    finally:
        await worker.close()


@pytest.fixture
def home(application: httpx.AsyncClient, table: Table) -> Iterator[Home]:
    fabrique = table.fabrique
    gratin = table.kitchen.recipe("Gratin", household=table.household, servings=2)
    table.kitchen.ingredient(gratin, 1, "400 g de riz", food=table.rice, quantity=400, unit="g", grams=400)
    add_step(fabrique, gratin, 1, load_type="actif", duration_min=5)
    add_step(fabrique, gratin, 2, load_type="passif", duration_min=20, appliance_type="four")
    soup = table.kitchen.recipe("Soupe", household=table.household, servings=2)
    add_step(fabrique, soup, 1, load_type="actif", duration_min=4)
    add_step(fabrique, soup, 2, load_type="passif", duration_min=10, appliance_type="plaques")
    salad = table.kitchen.recipe("Salade", household=table.household, servings=2)
    add_step(fabrique, salad, 1, load_type="actif", duration_min=3)
    add_step(fabrique, salad, 2, load_type="actif", duration_min=2)
    dressing = table.kitchen.recipe("Vinaigrette", household=table.household, servings=2)
    add_step(fabrique, dressing, 1, load_type="actif", duration_min=2)
    session = ready_session(fabrique, table.household)
    for position, recipe in enumerate((gratin, soup, salad, dressing)):
        add_to_menu(fabrique, session, recipe, servings=2, position=position)
    fabrique.admin.execute(
        "insert into public.stock_item (household_id, label, food_id, quantity, unit, location)"
        " values (%s, 'Au placard', %s, 1000, 'g', 'placard')",
        (table.household, table.rice),
    )
    sam, lea = table.eater(), table.eater()
    for eater in (sam, lea):
        abonne(fabrique, Personne(eater.person, table.household))
    yield Home(
        table,
        session,
        Menu(gratin, soup, salad, dressing),
        Phone(application, session, sam),
        Phone(application, session, lea),
    )
    # Avant les aliments du banc, que `table` retire.
    fabrique.admin.execute("delete from public.recipe_ingredient where recipe_id = %s", (gratin,))


async def test_a_whole_cooking_from_the_crew_to_the_stop(home: Home) -> None:
    plan_version = await plan_the_cooking(home)
    cooks = await start_on_both_phones(home, plan_version)
    oven = await cook_together(home, cooks)
    oven = await go_offline(home, oven)
    await take_out_and_turn_off(home)
    await lea_leaves(home, cooks, plan_version)
    await pause_while_the_oven_runs(home, oven)
    await stop_before_the_gratin_is_cooked(home, oven)


def member(phone: Phone) -> dict[str, str]:
    return {"person_id": str(phone.eater.person)}


APPLIANCES = [
    {"code": "four", "places": 1, "available": True},
    {"code": "plaques", "places": 2, "available": True},
]


async def pose_crew(phone: Phone, cooks: list[dict[str, str]]) -> None:
    read = await phone.get("crew")
    assert read.status_code == 200, read.text
    posed = await phone.put("crew", {"cooks": cooks, "appliances": APPLIANCES}, read.json()["version"])
    assert posed.status_code == 200, posed.text


async def planned(phone: Phone) -> dict[str, Any]:
    """Le plan demandé, calculé par le travailleur, relu comme l'écran : le travail, puis le plan courant."""
    job = uuid4()
    asked = await phone.post("plans", {"job_id": str(job)})
    assert asked.status_code == 202, asked.text
    async with asyncio.timeout(PATIENCE_S):
        read = (await phone.get(f"plan-jobs/{job}")).json()
        while read["state"] in {"queued", "running"}:
            await asyncio.sleep(0.02)
            read = (await phone.get(f"plan-jobs/{job}")).json()
    assert read["state"] == "done", read
    current = await phone.get("plans/current")
    assert current.json()["version"] == read["plan_version"]
    plan: dict[str, Any] = current.json()
    return plan


async def plan_the_cooking(home: Home) -> str:
    """(3) Trois cuisiniers, le four et les plaques, puis le plan ; le même quand Léa se retire et que Sam la
    remet. Noé est le prénom que Sam a ajouté : Sam seul fait ses gestes."""
    sam, lea, menu = home.sam, home.lea, home.menu
    await pose_crew(sam, [member(sam), member(lea), {"name": "Noé"}])

    first = await planned(sam)

    assert first["plan"]["finish_min"] == 26  # le gratin : préparer, cuire, sortir
    assert {step["step_id"] for step in first["plan"]["steps"]} == {
        *(menu.step(recipe, rank) for recipe in (menu.gratin, menu.soup, menu.salad) for rank in (1, 2)),
        menu.step(menu.gratin, 2, ":exit"),
        menu.step(menu.soup, 2, ":exit"),
        menu.step(menu.dressing, 1),
    }
    await pose_crew(lea, [member(sam), {"name": "Noé"}])
    await pose_crew(sam, [member(sam), member(lea), {"name": "Noé"}])
    again = await planned(lea)
    assert again["version"] == first["version"]
    version: str = first["version"]
    return version


@dataclass(frozen=True)
class Cooks:
    sam: UUID
    lea: UUID
    noe: UUID


async def start_on_both_phones(home: Home, plan_version: str) -> Cooks:
    """(4) « C'est parti ! » sur les deux téléphones à la fois : un seul départ, la même réponse."""
    sam, lea, menu = home.sam, home.lea, home.menu

    started = await asyncio.gather(
        *(phone.post("starts", {"plan_version": plan_version}) for phone in (sam, lea))
    )

    assert [response.status_code for response in started] == [200, 200], [r.text for r in started]
    assert started[0].json() == started[1].json()
    assert started[0].json()["state"] == "cooking"
    seen_by_sam, seen_by_lea = await sam.kitchen(), await lea.kitchen()
    # Le travail est partagé : Noé prépare le gratin, Léa hache la soupe puis commence la salade, et Sam,
    # dont la salade attend Léa, fait d'abord la vinaigrette.
    assert seen_by_sam["current"]["step_id"] == menu.step(menu.dressing, 1)
    assert seen_by_lea["current"]["step_id"] == menu.step(menu.soup, 1)
    others = {cook["person_id"] or cook["display_name"]: cook["cook_id"] for cook in seen_by_sam["others"]}
    assert {cook["current"]["step_id"] for cook in seen_by_sam["others"]} == {
        menu.step(menu.soup, 1),
        menu.step(menu.gratin, 1),
    }
    sam_cook = next(
        cook["cook_id"] for cook in seen_by_lea["others"] if cook["person_id"] == str(sam.eater.person)
    )
    lea_cook = others[str(lea.eater.person)]
    assert [(todo["step_id"], todo["cook_id"]) for todo in seen_by_sam["others_todo"]] == [
        (menu.step(menu.salad, 1), lea_cook),
    ]
    return Cooks(UUID(sam_cook), UUID(lea_cook), UUID(others["Noé"]))


def outbox(home: Home, timer: str) -> set[tuple[UUID, str, int, str]]:
    """Les rappels d'un minuteur : destinataire, type, génération (« + 5 min » en ouvre une) et état."""
    rows = home.fabrique.admin.execute(
        "select person_id, kind, split_part(dedupe_key, ':', 3)::int, state"
        " from public.push_outbox where dedupe_key like %s",
        (f"timer:{timer}:%",),
    ).fetchall()
    return {(row[0], row[1], row[2], row[3]) for row in rows}


def ringing(generation: int, state: str, *phones: Phone) -> set[tuple[UUID, str, int, str]]:
    return {
        (phone.eater.person, kind, generation, state)
        for phone in phones
        for kind in ("cook_timer_rang", "cook_timer_forgotten")
    }


def timers(kitchen: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {timer["step_id"]: timer for timer in kitchen["timers"]}


async def cook_together(home: Home, cooks: Cooks) -> dict[str, Any]:
    """(5), (6) et (11) À deux téléphones : aider, une étape voulue par deux, « Fait », l'annuler, le
    refaire ; Noé, qui n'a pas de téléphone, prépare le gratin et prend la salade de Léa par celui de Sam. Le
    minuteur du four est sur les deux téléphones, et sonnera sur les deux. Rend ce minuteur."""
    sam, lea, menu = home.sam, home.lea, home.menu
    soup_chop, salad_first, gratin_prep = (
        menu.step(menu.soup, 1),
        menu.step(menu.salad, 1),
        menu.step(menu.gratin, 1),
    )
    baking, dressing = menu.step(menu.gratin, 2), menu.step(menu.dressing, 1)

    for_noe = {"cook_id": str(cooks.noe)}
    helped = await sam.post(f"steps/{salad_first}/claims", {"helped_cook_id": str(cooks.lea)} | for_noe)
    taken = await sam.post(f"steps/{salad_first}/claims", {"helped_cook_id": str(cooks.lea)})
    whisked = await sam.gesture({"key": str(uuid4()), "kind": "done", "target_id": dressing})

    assert helped.status_code == 200, helped.text
    assert taken.status_code == 409, taken.text
    assert taken.json()["code"] == "etape_deja_prise"
    assert whisked.status_code == 200, whisked.text
    seen_by_lea = await lea.kitchen()
    assert seen_by_lea["current"]["step_id"] == soup_chop
    assert seen_by_lea["ahead"] == []

    undone = uuid4()
    first = await sam.gesture({"key": str(undone), "kind": "done", "target_id": gratin_prep} | for_noe)
    assert first.status_code == 200, first.text
    dropped = timers(await lea.kitchen())[baking]
    cancelled = await sam.post("gesture-cancellations", {"key": str(undone)})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["step_id"] == gratin_prep
    assert timers(await lea.kitchen()) == {}
    assert outbox(home, dropped["id"]) == ringing(1, "dropped", sam, lea)

    again = await sam.gesture({"key": str(uuid4()), "kind": "done", "target_id": gratin_prep} | for_noe)
    mixed = await sam.gesture({"key": str(uuid4()), "kind": "done", "target_id": salad_first} | for_noe)

    assert again.status_code == 200, again.text
    assert mixed.status_code == 200, mixed.text
    oven = timers(await sam.kitchen())[baking]
    assert timers(await lea.kitchen())[baking] == oven
    assert outbox(home, oven["id"]) == ringing(1, "queued", sam, lea)
    return oven


def at(issued_at: datetime, elapsed_ms: int) -> str:
    return (issued_at + timedelta(milliseconds=elapsed_ms)).isoformat().replace("+00:00", "Z")


async def go_offline(home: Home, oven: dict[str, Any]) -> dict[str, Any]:
    """(7) Léa sans réseau : deux gestes en file, partis dans l'ordre à l'heure de l'appui, puis rejoués sans
    doublon ; un jeton forgé, une heure fournie par l'appareil, et son geste rejoué par Sam sont refusés. Rend
    le minuteur du four, rallongé."""
    sam, lea, menu = home.sam, home.lea, home.menu
    token = (await lea.kitchen())["sync_token"]
    issued_at = read_sync_token(token, (KEY,), session_id=home.session, person_id=lea.eater.person)
    queue = [
        {"kind": "done", "target_id": menu.step(menu.soup, 1), "elapsed_ms": 5},
        {"kind": "plus5", "target_id": oven["id"], "elapsed_ms": 10},
    ]
    bodies = [gesture | {"key": str(uuid4()), "sync_token": token} for gesture in queue]

    sent = [await lea.gesture(body) for body in bodies]
    replayed = [await lea.gesture(body) for body in bodies]

    assert [response.status_code for response in sent] == [200, 200], [r.text for r in sent]
    assert [response.json() for response in replayed] == [response.json() for response in sent]
    chop, extended = (response.json() for response in sent)
    assert chop["done_at"] == at(issued_at, 5)
    longer = timers(await sam.kitchen())[oven["step_id"]]
    assert datetime.fromisoformat(longer["ends_at"]) == datetime.fromisoformat(oven["ends_at"]) + FIVE_MINUTES
    assert extended["ends_at"] == longer["ends_at"]

    forged = sign_sync_token(
        bytes(32), session_id=home.session, person_id=lea.eater.person, issued_at=issued_at
    )
    refused = await lea.gesture({"key": str(uuid4()), "kind": "pause", "sync_token": forged, "elapsed_ms": 0})
    dated = await lea.gesture({"key": str(uuid4()), "kind": "pause", "at": at(issued_at, 0)})
    sam_token = (await sam.kitchen())["sync_token"]
    stolen = await sam.gesture(bodies[0] | {"sync_token": sam_token})

    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "jeton_de_synchro_invalide"
    assert dated.status_code == 422, dated.text
    assert [error["pointer"] for error in dated.json()["errors"]] == ["/pause/at"]
    assert stolen.status_code == 403, stolen.text
    assert stolen.json()["code"] == "geste_d_un_autre_compte"
    assert (await lea.kitchen())["session_state"] == "cooking"
    return longer


async def take_out_and_turn_off(home: Home) -> None:
    """(6) « Sorti » sur un téléphone arrête la soupe sur l'autre, qui rejoue son « Sorti » sans effet ; il
    éteint aussi les plaques. Sam finit la salade."""
    sam, lea, menu = home.sam, home.lea, home.menu
    simmering = timers(await lea.kitchen())[menu.step(menu.soup, 2)]

    out = await sam.gesture({"key": str(uuid4()), "kind": "out", "target_id": simmering["id"]})
    late = await lea.gesture({"key": str(uuid4()), "kind": "out", "target_id": simmering["id"]})

    assert out.status_code == 200, out.text
    assert (out.json()["outcome"], out.json()["step_id"]) == ("applied", menu.step(menu.soup, 2))
    assert late.json()["outcome"] == "already_done"
    assert menu.step(menu.soup, 2) not in timers(await lea.kitchen())
    assert outbox(home, simmering["id"]) == ringing(1, "dropped", sam, lea)

    plated = await sam.gesture({"key": str(uuid4()), "kind": "done", "target_id": menu.step(menu.salad, 2)})

    assert plated.status_code == 200, plated.text
    assert (await lea.kitchen())["progress"] == {"done": 7, "total": 9}


def waiting_replans(home: Home) -> int:
    row = home.fabrique.admin.execute(
        "select count(*) from public.cook_job"
        " where session_id = %s and kind = 'replan' and state in ('queued', 'running')",
        (home.session,),
    ).fetchone()
    assert row is not None
    return int(row[0])


async def replanned(home: Home) -> dict[str, Any]:
    """Le plan courant, une fois posé le recalcul en file : comme l'écran, on relit la cuisine, qui le lance
    (un recalcul qui trouve celui d'avant en cours attend la lecture suivante)."""
    async with asyncio.timeout(PATIENCE_S):
        while waiting_replans(home):
            await home.sam.kitchen()
            await asyncio.sleep(0.02)
    current = await home.sam.get("plans/current")
    assert current.status_code == 200, current.text
    plan: dict[str, Any] = current.json()
    return plan


def remaining(plan: dict[str, Any]) -> list[tuple[str, int | None, int, int]]:
    return [
        (step["step_id"], step["cook_ref"], step["start_min"], step["duration_min"])
        for step in plan["plan"]["steps"]
    ]


async def lea_leaves(home: Home, cooks: Cooks, plan_version: str) -> None:
    """(8) Léa s'en va : le plan est refait pour Sam et Noé, sans toucher au four qui tourne."""
    left = await home.sam.post(f"cooks/{cooks.lea}/departures")

    assert left.status_code == 200, left.text
    assert left.json() == {
        "cook_id": str(cooks.lea),
        "present": False,
        "outcome": "applied",
        "state": "cooking",
    }
    plan = await replanned(home)
    assert plan["version"] != plan_version
    assert [cook["person_id"] for cook in plan["plan"]["cooks"]] == [str(home.sam.eater.person), None]
    # Le four, intouché, tourne encore ses 20 + 5 minutes ; Sam sortira le gratin.
    assert remaining(plan) == [
        (home.menu.step(home.menu.gratin, 2), None, 0, 25),
        (home.menu.step(home.menu.gratin, 2, ":exit"), 1, 25, 1),
    ]


async def pause_while_the_oven_runs(home: Home, oven: dict[str, Any]) -> None:
    """(9) La pause arrête la session pour tous, pas le four : son minuteur tourne et sonnera ; la reprise
    remet en cuisine et refait le plan depuis l'heure qu'il est."""
    sam, lea = home.sam, home.lea
    before = (await sam.get("plans/current")).json()

    paused = await sam.gesture({"key": str(uuid4()), "kind": "pause"})

    assert paused.status_code == 200, paused.text
    during = await lea.kitchen()
    assert during["session_state"] == "paused"
    assert timers(during)[oven["step_id"]] == oven
    # Un départ ne touche aucun minuteur (critère 16) : les rappels du four sonnent encore chez Léa.
    assert outbox(home, oven["id"]) == ringing(1, "dropped", sam, lea) | ringing(2, "queued", sam, lea)

    resumed = await lea.post("resumptions")

    assert resumed.status_code == 200, resumed.text
    assert resumed.json() == {"state": "cooking", "finished": None}
    assert waiting_replans(home) == 1
    assert remaining(await replanned(home)) == remaining(before)


async def stop_before_the_gratin_is_cooked(home: Home, oven: dict[str, Any]) -> None:
    """(10) Arrêter avant la fin : le gratin, commencé et pas cuit, rend ce qu'il a pris au placard et son
    minuteur s'arrête ; la soupe, la salade et la vinaigrette, finies, vont au rangement."""
    sam, menu = home.sam, home.menu

    preview = await sam.get("stop-preview", not_cooked=str(menu.gratin))

    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "recipes": [{"recipe_id": str(menu.gratin), "started": True}],
        "pantry": {
            "items": [
                {
                    "food_id": str(home.table.rice),
                    "label": "Au placard",
                    "measure": "mass",
                    "before": 1000,
                    "after": 600,
                    "unit": None,
                    "volume": False,
                }
            ],
            "uncountable": 0,
        },
    }

    stopped = await sam.post("stops", {"cooked": {str(menu.gratin): False}})

    assert stopped.status_code == 200, stopped.text
    assert stopped.json() == {
        "state": "to_store",
        "finished": {"real_min": 0, "planned_min": 26, "delta_min": -26, "proposals": []},
    }
    after = await home.lea.kitchen()
    assert (after["session_state"], after["timers"]) == ("to_store", [])
    assert outbox(home, oven["id"]) == ringing(1, "dropped", sam, home.lea) | ringing(
        2, "dropped", sam, home.lea
    )
    dressed = home.fabrique.admin.execute(
        "select recipe_id, cooked from public.cook_dressing_recipe where session_id = %s", (home.session,)
    ).fetchall()
    assert set(dressed) == {
        (menu.gratin, False),
        (menu.soup, True),
        (menu.salad, True),
        (menu.dressing, True),
    }
    held = home.fabrique.admin.execute(
        "select quantity from public.stock_item where household_id = %s and food_id = %s",
        (home.table.household, home.table.rice),
    ).fetchone()
    assert held == (600,)


@dataclass(frozen=True)
class Market:
    """Un foyer neuf qui ne veut que ses recettes, et la session que Sam va ouvrir."""

    table: Table
    soups: tuple[UUID, ...]
    gratin: UUID
    salad: UUID
    sam: Phone
    lea: Phone


@pytest.fixture
def market(application: httpx.AsyncClient, table: Table) -> Iterator[Market]:
    """Deux soupes, un gratin de riz et une salade verte, de 4 parts chacun ; 300 g de riz au placard, à
    2,40 € le kilo. Le foyer a dit « Plus jamais » au catalogue : seules ses recettes peuvent sortir."""
    fabrique, kitchen = table.fabrique, table.kitchen
    catalogue = CatalogueLock(fabrique.admin, shared=True)
    catalogue.hold()
    # Une recette du catalogue qu'un test voisin supprime pendant l'insertion est sautée, au lieu de
    # rompre la clé étrangère.
    fabrique.admin.execute(
        "insert into public.recipe_preference (household_id, recipe_id, kind)"
        " select %s, r.id, 'never' from public.recipe r where r.owner_household_id is null for key share",
        (table.household,),
    )
    soups = tuple(
        kitchen.recipe(title, household=table.household, servings=4)
        for title in ("Velouté de poireaux", "Soupe à l'oignon")
    )
    kitchen.ingredient(soups[0], 1, "600 g de poireaux", food=kitchen.food("poireau"), quantity=600, unit="g")
    gratin = kitchen.recipe("Gratin de riz", household=table.household, servings=4)
    kitchen.ingredient(gratin, 1, "400 g de riz", food=table.rice, quantity=400, unit="g", grams=400)
    add_step(fabrique, gratin, 1, load_type="actif", duration_min=5)
    add_step(fabrique, gratin, 2, load_type="passif", duration_min=20, appliance_type="four")
    salad = kitchen.recipe("Salade verte", household=table.household, servings=4)
    add_step(fabrique, salad, 1, load_type="actif", duration_min=3)
    recipes = [*soups, gratin, salad]
    fabrique.admin.execute("update public.recipe set plannable = true where id = any(%s)", (recipes,))
    fabrique.admin.execute(
        "insert into public.stock_item (household_id, label, food_id, quantity, unit, location)"
        " values (%s, 'Au placard', %s, 300, 'g', 'placard')",
        (table.household, table.rice),
    )
    fabrique.admin.execute(
        "insert into public.household_price"
        " (household_id, label, food_id, unit, avg_price_eur, last_price_eur)"
        " values (%s, 'Riz', %s, 'kg', 2.4, 2.4)",
        (table.household, table.rice),
    )
    session = uuid4()
    sam, lea = table.eater(), table.eater()
    yield Market(
        table, soups, gratin, salad, Phone(application, session, sam), Phone(application, session, lea)
    )
    # Avant les aliments du banc, que `table` retire.
    fabrique.admin.execute("delete from public.recipe_ingredient where recipe_id = any(%s)", (recipes,))
    catalogue.release()


async def proposed(phone: Phone, demand: dict[str, Any]) -> dict[str, Any]:
    response = await phone.post("menu-proposals", demand)
    assert response.status_code == 200, response.text
    menu: dict[str, Any] = response.json()
    return menu


async def test_a_new_session_goes_from_the_menu_through_the_shopping_to_the_start(
    market: Market, reader: SimulatedReader
) -> None:
    """(1) et (2) : Sam ouvre une session de 10 parts ; Popote propose, Léa demande un autre menu, Sam dit
    « Pas de soupe » et valide. La liste ne demande que le riz qui manque au placard ; Léa le coche, et la
    session est prête. (3) et (4) en bref : le plan de ce menu, puis « C'est parti ! »."""
    sam, lea, gratin, salad = market.sam, market.lea, market.gratin, market.salad

    opened = await sam.open(10)

    assert opened.status_code == 201, opened.text
    assert opened.json()["state"] == "menu"
    first = await proposed(sam, {"mode": "propose"})
    other = await proposed(lea, {"mode": "another", "rank": first["rank"]})
    reader.reading = FilterReading(dish_types=("soup",), foods=(), appliance=None, max_minutes=None)
    no_soup = await proposed(sam, {"mode": "propose", "phrase": "Pas de soupe"})

    assert other["menu_hash"] != first["menu_hash"]
    offered = {item["recipe_id"] for menu in (first, other) for item in menu["menu"]}
    assert {str(soup) for soup in market.soups} & offered
    servings = {UUID(item["recipe_id"]): item["servings"] for item in no_soup["menu"]}
    assert servings.keys() == {gratin, salad}
    assert sum(servings.values()) == 10

    confirmed = await sam.post("menu-confirmations", {"key": str(uuid4()), "menu_hash": no_soup["menu_hash"]})

    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["state"] == "shopping"
    shopping = await lea.shopping_list()
    [aisle] = shopping["aisles"]
    [line] = aisle["lines"]
    rice, needed = f"food:{market.table.rice}", 100 * servings[gratin]  # 400 g pour 4 parts
    assert (line["line_key"], line["to_buy"], line["at_home"], line["needs"], line["for"]) == (
        rice,
        [{"amount": needed - 300, "unit": "g"}],
        [{"amount": 300, "unit": "g"}],
        [{"session_id": str(sam.session), "amount": needed, "unit": "g"}],
        {"recipes": [{"recipe_id": str(gratin), "title": "Gratin de riz"}], "manual": False},
    )
    assert shopping["estimate_cents"] == round(0.24 * (needed - 300))  # à 2,40 € le kilo

    taken = await lea.take(rice, needed - 300, line["version"])

    assert taken.status_code == 200, taken.text
    assert taken.json()["ready_sessions"] == [str(sam.session)]
    await pose_crew(sam, [member(sam), member(lea)])
    plan = await planned(sam)
    assert {step["step_id"] for step in plan["plan"]["steps"]} == {
        f"{gratin}:1",
        f"{gratin}:2",
        f"{gratin}:2:exit",
        f"{salad}:1",
    }
    started = await lea.post("starts", {"plan_version": plan["version"]})
    assert started.status_code == 200, started.text
    assert started.json()["state"] == "cooking"
