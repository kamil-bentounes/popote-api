"""`POST /api/v1/recipe-drafts/{id}/adjustments` sur une recette lue ou écrite : « Dire ce qui ne va pas »
(spec Cuisiner § 8.4). Le lecteur et le correcteur sont simulés ; la base, la cuisine du foyer, la relecture,
le quota et le brouillon sont réels.

Recettes et aliments inventés.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _fabrique import Fabrique
from fastapi import FastAPI
from psycopg.types.json import Jsonb
from test_recipe_inventions_http import WRITE, Foods, Member, _kitchen, _member, foods

from popote_api.domain.recipes.reading import Failure, Written
from popote_api.ia.routeur import Declined, Unavailable, UnavailableReason
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

__all__ = ["foods"]  # la fixture, que pytest trouve dans ce module

REMARK = "Tu as coupé l'étape 1 en deux"
PASTED = "Le gratin de courgette de mon carnet, pour six personnes."
GRATIN = Written(
    "Gratin de courgette",
    6,
    True,
    ("600 g de courgette", "200 g de jambon", "1 pincée de sel"),
    (
        "Faire revenir la courgette 10 minutes.",
        "Ajouter le jambon et cuire 5 minutes.",
        "Enfourner 25 minutes à 180 °C.",
    ),
)
SEWN = Written(
    GRATIN.title,
    GRATIN.servings,
    True,
    GRATIN.lines,
    ("Faire revenir la courgette 10 minutes, puis le jambon 5 minutes.", "Enfourner 25 minutes à 180 °C."),
)


@dataclass
class FakeReader:
    async def read(
        self, text: str, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> Written:
        return GRATIN


@dataclass
class FakeFixer:
    """Le correcteur simulé : rend ses issues dans l'ordre et garde chaque demande ; `meanwhile` se passe
    pendant qu'il corrige."""

    outcomes: list[Written | Declined | Unavailable | Failure] = field(default_factory=list)
    asked: list[tuple[Written, str]] = field(default_factory=list)
    names: list[tuple[str, ...]] = field(default_factory=list)
    meanwhile: Callable[[], object] | None = None

    async def fix(
        self,
        recipe: Written,
        remark: str,
        *,
        household_id: UUID,
        person_id: UUID,
        member_names: tuple[str, ...],
    ) -> Written | Declined | Unavailable | Failure:
        self.asked.append((recipe, remark))
        self.names.append(member_names)
        if self.meanwhile is not None:
            self.meanwhile()
        return self.outcomes.pop(0)


@dataclass(frozen=True)
class Fixing:
    app: FastAPI
    client: httpx.AsyncClient
    fixer: FakeFixer


def _fixing(base: Base, monkeypatch: pytest.MonkeyPatch, **settings: object) -> Fixing:
    app = application_de_test(base, monkeypatch, **settings)
    fixer = FakeFixer()
    app.state.recipe_reader = FakeReader()
    app.state.recipe_fixer = fixer
    return Fixing(app, client_de(app), fixer)


@pytest.fixture
def fixing(base: Base, monkeypatch: pytest.MonkeyPatch) -> Fixing:
    return _fixing(base, monkeypatch)


async def _draft(fixing: Fixing, member: Member, draft: UUID) -> dict[str, Any]:
    response = await fixing.client.get(f"/api/v1/recipe-drafts/{draft}", headers=member.headers)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


async def _read(fixing: Fixing, member: Member, draft: UUID | None = None) -> tuple[UUID, dict[str, Any]]:
    """Un brouillon lu d'un texte collé, et ce que la personne en lit."""
    draft = draft or uuid4()
    response = await fixing.client.post(
        "/api/v1/recipe-readings",
        json={"id": str(draft), "kind": "text", "text": PASTED},
        headers=member.headers | WRITE,
    )
    assert response.status_code == 201, response.text
    return draft, await _draft(fixing, member, draft)


async def _adjust(
    fixing: Fixing,
    member: Member,
    draft: UUID,
    version: int,
    phrase: str = REMARK,
    adjustment: UUID | None = None,
) -> httpx.Response:
    return await fixing.client.post(
        f"/api/v1/recipe-drafts/{draft}/adjustments",
        json={"id": str(adjustment or uuid4()), "phrase": phrase},
        headers=member.headers | WRITE | {"If-Match": f'"v{version}"'},
    )


def _used(fabrique: Fabrique, member: Member) -> dict[str, int]:
    rows = fabrique.admin.execute(
        "select kind, sum(used)::int from public.cook_quota where household_id = %s group by kind",
        (member.household,),
    ).fetchall()
    return {row[0]: row[1] for row in rows}  # type: ignore[index]


async def test_a_remark_corrects_a_read_recipe_and_says_what_changed(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    fixing.fixer.outcomes = [SEWN]

    response = await _adjust(fixing, kitchen.member, draft, read["version"])

    assert response.status_code == 200, response.text
    fixed = await _draft(fixing, kitchen.member, draft)
    fried, ham, baked = read["steps"]
    assert response.json() == {
        "draft_id": str(draft),
        "version": read["version"] + 1,
        "to_buy": [],
        "allergy_notice": None,
        "changes": [
            {
                "part": "step",
                "change": "changed",
                "id": fixed["steps"][0]["id"],
                "before": fried["text"],
                "after": SEWN.steps[0],
            },
            {"part": "step", "change": "removed", "id": ham["id"], "before": ham["text"], "after": None},
        ],
    }
    assert response.headers["ETag"] == f'"v{read["version"] + 1}"'
    assert fixing.fixer.asked == [(GRATIN, REMARK)]
    assert fixed["ingredients"] == read["ingredients"]
    assert fixed["steps"][1] == baked
    assert (fixed["source"], fixed["servings"], fixed["version"]) == ("text", 6, read["version"] + 1)
    assert _used(fabrique, kitchen.member) == {"read": 2}


async def test_the_same_remark_again_returns_its_summary_without_fixing_again(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    adjustment = uuid4()
    fixing.fixer.outcomes = [SEWN]
    first = await _adjust(fixing, kitchen.member, draft, read["version"], adjustment=adjustment)

    again = await _adjust(fixing, kitchen.member, draft, read["version"], adjustment=adjustment)

    assert (first.status_code, again.status_code) == (200, 200), again.text
    assert again.json() == first.json()
    assert again.json()["changes"] != []
    assert again.headers["ETag"] == first.headers["ETag"]
    assert len(fixing.fixer.asked) == 1
    assert _used(fabrique, kitchen.member) == {"read": 2}


@pytest.mark.parametrize(
    ("outcome", "status", "code"),
    [
        (Declined("inventer"), 422, "remarque_refusee"),
        (Written(GRATIN.title, 6, True, (), ()), 422, "remarque_refusee"),
        (Failure.TOO_LARGE, 422, "recette_trop_grande"),
        (Unavailable("inventer", UnavailableReason.OUTAGE, None), 503, "assistant_indisponible"),
        (Unavailable("inventer", UnavailableReason.IMPOSSIBLE, None), 503, "pas_encore_possible"),
        (
            Unavailable("inventer", UnavailableReason.LIMIT, datetime.now(UTC) + timedelta(hours=1)),
            429,
            "limite_assistant",
        ),
    ],
    ids=["refusee", "illisible", "trop-grande", "panne", "pas-encore", "limite"],
)
async def test_a_remark_that_does_not_succeed_leaves_the_recipe_and_gives_the_reading_back(
    fixing: Fixing,
    fabrique: Fabrique,
    foods: Foods,
    outcome: Written | Declined | Unavailable | Failure,
    status: int,
    code: str,
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    fixing.fixer.outcomes = [outcome]

    response = await _adjust(fixing, kitchen.member, draft, read["version"])

    assert response.status_code == status, response.text
    assert response.json()["code"] == code
    assert await _draft(fixing, kitchen.member, draft) == read
    assert _used(fabrique, kitchen.member) == {"read": 1}


async def test_an_exhausted_month_of_readings_refuses_the_remark_before_fixing(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, foods: Foods
) -> None:
    fixing = _fixing(base, monkeypatch, cuisiner_lectures_par_mois=1)
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)

    response = await _adjust(fixing, kitchen.member, draft, read["version"])

    assert response.status_code == 429, response.text
    assert response.json()["code"] == "quota_cuisiner_epuise"
    assert fixing.fixer.asked == []


async def test_a_remark_on_a_version_already_changed_is_refused_before_fixing(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)

    response = await _adjust(fixing, kitchen.member, draft, read["version"] - 1)

    assert response.status_code == 412, response.text
    assert response.headers["ETag"] == f'"v{read["version"]}"'
    assert fixing.fixer.asked == []


async def test_a_change_of_the_draft_while_fixing_refuses_it_and_gives_the_reading_back(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    fixing.fixer.outcomes = [SEWN]
    fixing.fixer.meanwhile = lambda: fabrique.admin.execute(
        "update public.recipe_draft set version = version + 1 where id = %s", (draft,)
    )

    response = await _adjust(fixing, kitchen.member, draft, read["version"])

    assert response.status_code == 412, response.text
    assert response.headers["ETag"] == f'"v{read["version"] + 1}"'
    assert (await _draft(fixing, kitchen.member, draft))["steps"] == read["steps"]
    assert _used(fabrique, kitchen.member) == {"read": 1}


async def test_a_draft_with_nothing_written_yet_has_nothing_to_fix(
    fixing: Fixing, fabrique: Fabrique
) -> None:
    sam = _member(fabrique)
    draft = uuid4()
    fabrique.admin.execute(
        "insert into public.recipe_draft (id, household_id, person_id, state, source_kind)"
        " values (%s, %s, %s, 'ready', 'manual')",
        (draft, sam.household, sam.person),
    )

    response = await _adjust(fixing, sam, draft, 1)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "brouillon_vide"
    assert fixing.fixer.asked == []


async def test_a_text_with_several_recipes_is_fixed_only_once_they_are_chosen(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    zucchini, ham, salt = (line["id"] for line in read["ingredients"])
    fried, cooked, baked = (step["id"] for step in read["steps"])
    parts = [
        {"title": "La courgette", "ingredient_ids": [zucchini], "step_ids": [fried]},
        {"title": "Le gratin", "ingredient_ids": [ham, salt], "step_ids": [cooked, baked]},
    ]
    fabrique.admin.execute(
        "update public.recipe_draft set content = content || jsonb_build_object('parts', %s::jsonb)"
        " where id = %s",
        (Jsonb(parts), draft),
    )

    response = await _adjust(fixing, kitchen.member, draft, read["version"])

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "plusieurs_recettes"
    assert fixing.fixer.asked == []
    assert _used(fabrique, kitchen.member) == {"read": 1}


async def test_a_kept_recipe_is_not_fixed_by_its_draft(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    fabrique.admin.execute("update public.recipe_draft set state = 'kept' where id = %s", (draft,))

    response = await _adjust(fixing, kitchen.member, draft, read["version"])

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "brouillon_garde"
    assert fixing.fixer.asked == []


async def test_without_a_model_the_remark_is_refused(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    fixing.app.state.recipe_fixer = None

    response = await _adjust(fixing, kitchen.member, draft, read["version"])

    assert response.status_code == 503, response.text
    assert response.json()["code"] == "assistant_indisponible"
    assert _used(fabrique, kitchen.member) == {"read": 1}


async def test_a_draft_read_again_after_it_expired_does_not_replay_an_old_remark(
    fixing: Fixing, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, read = await _read(fixing, kitchen.member)
    adjustment = uuid4()
    fixing.fixer.outcomes = [SEWN, SEWN]
    assert (
        await _adjust(fixing, kitchen.member, draft, read["version"], adjustment=adjustment)
    ).status_code == 200
    fabrique.admin.execute(
        "update public.recipe_draft set expires_at = now() - interval '1 second' where id = %s", (draft,)
    )
    _, reopened = await _read(fixing, kitchen.member, draft)

    response = await _adjust(fixing, kitchen.member, draft, reopened["version"], adjustment=adjustment)

    assert response.status_code == 200, response.text
    assert response.json()["version"] == reopened["version"] + 1
    assert len(response.json()["changes"]) == 2
    assert len(fixing.fixer.asked) == 2
