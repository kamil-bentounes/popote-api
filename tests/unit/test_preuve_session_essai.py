"""Tests de ops/preuve_session_essai.py : l'étape de la preuve contre une fausse API et un faux banc."""

import hashlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import _charge
import preuve_session_essai as proof


@dataclass
class FakeBench:
    """The `Bench` gestures the step uses: one household, one session, then its deletion."""

    sessions: dict[bytes, UUID] = field(default_factory=dict)
    people: list[UUID] = field(default_factory=list)

    def add_household(self, first_names: list[str]) -> tuple[UUID, list[UUID]]:
        self.people = [uuid4() for _ in first_names]
        return uuid4(), self.people

    def open_session(self, person: UUID) -> _charge.Person:
        token = f"jeton-{person.hex}"
        self.sessions[hashlib.sha256(token.encode()).digest()] = person
        return _charge.Person(person, token)

    def end_sessions(self, person: UUID) -> None:
        self.sessions = {digest: owner for digest, owner in self.sessions.items() if owner != person}


@dataclass
class FakeApi:
    bench: FakeBench
    open_without_cookie: bool = False
    session_ignored: bool = False
    session_kept_after_deletion: bool = False
    answers_for_someone_else: bool = False
    unreachable: bool = False
    paths: list[str] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError("réseau coupé", request=request)
        self.paths.append(f"{request.url.host}{request.url.path}")
        cookie = request.headers.get("Cookie", "")
        token = cookie.removeprefix(f"{proof.SESSION_COOKIE}=") if cookie else None
        person = self.bench.sessions.get(hashlib.sha256(token.encode()).digest()) if token else None
        if person is None and token and self.session_kept_after_deletion:
            person = self.bench.people[0]
        if person is None or self.session_ignored:
            if self.open_without_cookie:
                return httpx.Response(200, json={"id": str(uuid4())})
            return httpx.Response(401, json={"code": "non_authentifie"})
        shown = uuid4() if self.answers_for_someone_else else person
        return httpx.Response(200, json={"id": str(shown)})


def run(api: FakeApi, monkeypatch: pytest.MonkeyPatch) -> tuple[bool, list[str]]:
    monkeypatch.setattr(proof, "cree_le_client", lambda: httpx.Client(transport=httpx.MockTransport(api)))
    said: list[str] = []
    held = proof.stages(api.bench, _charge.ESSAI, said.append)  # type: ignore[arg-type]
    return held, said


def test_a_session_opens_me_through_the_relay_and_its_deletion_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeApi(FakeBench())

    held, said = run(api, monkeypatch)

    assert held
    assert api.paths == ["essai.notre-popote.fr/api/v1/me"] * 3
    assert api.bench.sessions == {}
    assert not any("jeton-" in line for line in said)


@pytest.mark.parametrize(
    ("option", "expected"),
    [
        ("open_without_cookie", "sans cookie"),
        ("session_ignored", "avec la session de test"),
        ("answers_for_someone_else", "avec la session de test"),
        ("session_kept_after_deletion", "la session effacée"),
    ],
)
def test_each_deviation_is_a_discrepancy(option: str, expected: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = FakeApi(FakeBench(), **{option: True})

    with pytest.raises(_charge.Discrepancy, match=expected):
        run(api, monkeypatch)


def test_an_unreachable_api_is_a_refusal_that_names_only_the_error_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeApi(FakeBench(), unreachable=True)

    with pytest.raises(_charge.Refusal, match=r"^L'API ne répond pas \(ConnectError\)\.$"):
        run(api, monkeypatch)
