"""100 « Fait » à deux téléphones pendant que le plan se refait (plan Cuisiner S13).

Deux membres font leurs cartes aussi vite que le serveur répond, chacun sur son téléphone, sur un menu de
100 étapes ; le vrai `PlanWorker` refait le plan derrière eux, lancé par leurs lectures. Chaque « Fait » loin
de son heure prévue met un recalcul en file : la plupart arrivent trop tard et sont refusés, car un autre
« Fait » a déjà changé l'état. Un déclencheur posé le temps du cas relève chaque plan posé avec l'époque de
la session à cet instant : aucun plan n'est posé sur un état mort, ni deux fois sur le même. À mi-course, les
deux téléphones attendent qu'un recalcul soit posé : sans lui, la preuve serait vide. Données inventées ; un
foyer neuf.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from test_gestures_http import press
from test_kitchen_http import read_kitchen
from test_plan_current_http import household_of
from test_plan_worker import kitchen
from test_replan_pose import started_kitchen

from popote_api.infra.db import Base
from popote_api.infra.plan_worker import PlanWorker
from popote_api.security import debit

pytestmark = [pytest.mark.integration, pytest.mark.serie("pose un déclencheur sur cook_session")]

RECIPES = 4
STEPS_PER_RECIPE = 25
STEPS = RECIPES * STEPS_PER_RECIPE
PATIENCE_S = 120
RATE_LIMIT = 10_000
# Les refus d'un « Fait » que la course rend normaux : la carte a changé sous le doigt.
RACE_REFUSALS = {"plan_perime", "etape_deja_prise"}


@pytest.fixture
async def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    # Une cuisine entière en une minute : au-delà des limites de débit, testées à part.
    for policy in ("LECTURE", "ECRITURE", "LECTURE_PAR_ADRESSE", "ECRITURE_PAR_ADRESSE"):
        monkeypatch.setattr(debit, policy, replace(getattr(debit, policy), quota=RATE_LIMIT))
    app = application_de_test(base, monkeypatch)
    app.state.plan_worker = worker = PlanWorker(base)
    try:
        yield client_de(app)
    finally:
        await worker.close()


@dataclass
class Race:
    application: httpx.AsyncClient
    fabrique: Fabrique
    session: UUID
    done: int = 0
    replanned_halfway: bool = False

    async def cook(self, phone: dict[str, str]) -> None:
        """Fait la carte en cours jusqu'à la fin, comme l'écran : relit après un « Fait », prend la cuisine
        rendue avec un refus, et relit un peu plus tard quand rien n'est prêt pour lui."""
        current = await self.read(phone)
        while current["finished"] is None:
            card = current["current"]
            if card is None:
                await asyncio.sleep(0.02)
                current = await self.read(phone)
                continue
            if self.done >= STEPS // 2 and not self.replanned_halfway:
                await self.until_a_replan_is_posed(phone)
                self.replanned_halfway = True
            response = await press(self.application, phone, self.session, card["step_id"])
            if response.status_code == 200:
                self.done += 1
                current = await self.read(phone)
                continue
            assert response.status_code == 409, response.text
            assert response.json()["code"] in RACE_REFUSALS, response.text
            current = response.json()["kitchen"]

    async def read(self, phone: dict[str, str]) -> dict[str, Any]:
        response = await read_kitchen(self.application, phone, self.session)
        assert response.status_code == 200, response.text
        read: dict[str, Any] = response.json()
        return read

    async def until_a_replan_is_posed(self, phone: dict[str, str]) -> None:
        """La lecture lance le recalcul qui attend : on relit jusqu'à ce qu'il soit posé."""
        while not poses(self.fabrique):
            await self.read(phone)
            await asyncio.sleep(0.05)

    async def until_the_replans_are_over(self, phone: dict[str, str]) -> None:
        while self.fabrique.admin.execute(
            "select 1 from public.cook_job"
            " where session_id = %s and kind = 'replan' and state in ('queued', 'running')",
            (self.session,),
        ).fetchone():
            await self.read(phone)
            await asyncio.sleep(0.05)


def two_members_kitchen(fabrique: Fabrique) -> tuple[UUID, list[dict[str, str]]]:
    session = kitchen(fabrique, recipes=RECIPES, steps=STEPS_PER_RECIPE, cooks=0)
    household = household_of(fabrique, session)
    phones = []
    for rank in (1, 2):
        member = fabrique.personne(household).id
        fabrique.admin.execute(
            "insert into public.cook_session_cook (session_id, person_id, rank, present)"
            " values (%s, %s, %s, true)",
            (session, member, rank),
        )
        phones.append(cookie(fabrique.session(member)))
    return session, phones


@contextmanager
def audited_poses(fabrique: Fabrique, session: UUID) -> Iterator[None]:
    """Relève chaque plan posé sur `session` : son époque et celle de la session au même instant."""
    admin = fabrique.admin
    admin.execute(
        "create table public.test_posed_plan"
        " (rank bigint generated always as identity, plan_epoch bigint, session_epoch bigint)"
    )
    admin.execute(
        "create function public.test_audit_pose() returns trigger language plpgsql security definer"
        " set search_path = '' as $$ begin"
        " insert into public.test_posed_plan (plan_epoch, session_epoch)"
        " select p.inputs_epoch, new.inputs_epoch from public.cook_plan p where p.id = new.current_plan_id;"
        " return null; end $$"
    )
    admin.execute(
        "create trigger test_audit_pose after update of current_plan_id on public.cook_session"
        f" for each row when (new.id = '{session}') execute function public.test_audit_pose()"
    )
    try:
        yield
    finally:
        admin.execute("drop trigger test_audit_pose on public.cook_session")
        admin.execute("drop function public.test_audit_pose()")
        admin.execute("drop table public.test_posed_plan")


def poses(fabrique: Fabrique) -> list[tuple[int, int]]:
    rows = fabrique.admin.execute(
        "select plan_epoch, session_epoch from public.test_posed_plan order by rank"
    ).fetchall()
    return [(plan_epoch, session_epoch) for plan_epoch, session_epoch in rows]


async def test_100_dones_on_two_phones_never_pose_a_plan_on_a_dead_state(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    session, phones = two_members_kitchen(fabrique)
    await started_kitchen(application, fabrique, session)
    race = Race(application, fabrique, session)

    with audited_poses(fabrique, session):
        async with asyncio.timeout(PATIENCE_S):
            await asyncio.gather(*(race.cook(phone) for phone in phones))
            await race.until_the_replans_are_over(phones[0])
        posed = poses(fabrique)

    assert race.done == STEPS
    steps = fabrique.admin.execute(
        "select count(*) filter (where state = 'done'), count(*) from public.cook_step_state"
        " where session_id = %s",
        (session,),
    ).fetchone()
    assert steps == (STEPS, STEPS)
    assert posed, "aucun recalcul posé : la course ne prouve rien"
    assert [plan for plan, current in posed if plan != current] == []
    plan_epochs = [plan for plan, _ in posed]
    assert plan_epochs == sorted(set(plan_epochs))
    jobs = fabrique.admin.execute(
        "select state, count(*) from public.cook_job"
        " where session_id = %s and kind = 'replan' group by state",
        (session,),
    ).fetchall()
    assert {state for state, _ in jobs} <= {"done", "superseded"}, jobs
    assert dict(jobs).get("superseded", 0) > 0, "aucun recalcul devancé par un « Fait » : pas de course"
