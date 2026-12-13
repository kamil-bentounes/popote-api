"""Le p95 de `GET /api/v1/cooking-sessions/{id}/kitchen` (plan Cuisiner S8) : deux téléphones, 31 étapes.

Chaque téléphone relit sa cuisine toutes les 3 s pendant toute la cuisson : la lecture est la plus fréquente
de la voie. Mesurée de bout en bout dans l'application (session, base, réponse), sans `If-None-Match` : le
pire cas, une cuisine qui vient de changer. La borne est celle du plan (100 ms).
"""

import statistics
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from test_kitchen_cards import launched, step, timer
from test_kitchen_http import read_kitchen
from test_plan_current_http import household_of

from popote_api.infra.db import Base

pytestmark = [pytest.mark.integration, pytest.mark.perf, pytest.mark.serie("mesure une durée")]

STEPS = 31
BAKING = 10
WARM_UP = 10
READS = 200
P95_LIMIT_MS = 100


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def two_phones_halfway(fabrique: Fabrique) -> tuple[UUID, list[dict[str, str]]]:
    """Deux membres à mi-cuisson : 31 étapes en deux chaînes coupées de cuissons, les 9 premières faites, le
    four qui tourne pour la 10e."""
    session = launched(fabrique)
    household = household_of(fabrique, session)
    phones = []
    for rank in (1, 2):
        member = fabrique.personne(household).id
        fabrique.admin.execute(
            "update public.cook_session_cook set person_id = %s, display_name = null"
            " where session_id = %s and rank = %s",
            (member, session, rank),
        )
        phones.append(cookie(fabrique.session(member)))
    for rank in range(1, STEPS + 1):
        baking = rank % 5 == 0
        step(
            fabrique,
            session,
            f"s{rank}",
            rank,
            None if baking else 1 + rank % 2,
            nature="alone" if baking else "hands",
            appliance="four" if baking else None,
            depends_on=(f"s{rank - 2}",) if rank > 2 else (),
            state="done" if rank < BAKING else "todo",
        )
    timer(fabrique, session, f"s{BAKING}", datetime.now(UTC) + timedelta(minutes=30))
    return session, phones


async def test_two_phones_read_a_31_step_kitchen_within_100_ms_at_the_95th_percentile(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    session, phones = two_phones_halfway(fabrique)
    for read in range(WARM_UP):
        assert (await read_kitchen(application, phones[read % 2], session)).status_code == 200

    durations_ms = []
    for read in range(READS):
        began = time.perf_counter()
        response = await read_kitchen(application, phones[read % 2], session)
        durations_ms.append((time.perf_counter() - began) * 1000)
        assert response.status_code == 200, response.text

    kitchens = [(await read_kitchen(application, phone, session)).json() for phone in phones]
    # le premier attend le four, le second a sa carte
    assert [(kitchen["current"] or {}).get("step_id") for kitchen in kitchens] == [None, "s11"]
    assert [kitchen["waiting_for"] != [] for kitchen in kitchens] == [True, False]
    assert [len(kitchen["timers"]) for kitchen in kitchens] == [1, 1]
    p95 = statistics.quantiles(durations_ms, n=20)[18]
    assert p95 <= P95_LIMIT_MS, f"p95 {p95:.1f} ms sur {READS} lectures"
