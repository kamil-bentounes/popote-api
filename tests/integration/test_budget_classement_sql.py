"""Le classeur SQL (0210) rend ce que rend `domain/budget/classement.py` : mêmes mots, même étiquette.

La lecture classe dans sa transaction, en SQL ; le domaine Python reste la référence lisible. Ces tirages
comparent les deux sur des libellés quelconques (accents, ligatures, dates, références) et sur des foyers
tirés au hasard (règles, charges, virements attendus).
"""

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from hypothesis import example, given, settings
from hypothesis import strategies as st
from psycopg.types.json import Jsonb

from popote_api.domain.budget.classement import (
    MOTS_SANS_SENS,
    ChargeDuFoyer,
    Classement,
    Operation,
    Regle,
    VirementAttendu,
    classe,
    classe_le_perso,
    motif,
    normalise,
)
from popote_api.domain.budget.commercants import COMMERCANTS

pytestmark = pytest.mark.integration

REGLAGES = settings(max_examples=400, deadline=None)
CLASSE = "select private.budget_classe(%s, %s, %s, %s, %s)"
CLASSE_LE_PERSO = "select private.budget_classe_perso(%s, %s, %s, %s, %s, %s)"
# Des morceaux de libellés de banque : ce qui doit tomber (dates, références, longs nombres) et ce qui reste.
MORCEAUX = [
    "CB", "PRLV", "SEPA", "EDF", "Électricité", "CARREFOUR", "MARKET", "MC", "DONALD'S", "Burger", "EXPRESS",
    "VIR", "VIRT", "VIREMENT", "EMIS", "VERS", "Sam", "Léa", "œuvre", "ÆON", "12/11", "1/2/345", "2026-11-13",
    "13-11-2026", "0423", "x12345",
    "ab1c2d3", "ﬁn", "Ⅻ", "²", "straße", "loyer", "free", "kfc", "-", "/", "_", "AVRIL", "Février", "mai",
]  # fmt: skip
textes = st.text(st.characters(exclude_categories=("Cs",), exclude_characters="\x00"), max_size=140)
libelles = st.one_of(textes, st.lists(st.sampled_from(MORCEAUX), max_size=8).map(" ".join))
MOTS = [
    "edf", "electricite", "carrefour", "mc", "donald", "burger", "express", "sam", "lea", "loyer", "kfc",
    "vir",
]  # fmt: skip
_COURSES = ChargeDuFoyer(UUID(int=1), "Courses", "groceries", "post", 50000)
CENTIMES = [-6901, -6900, -6899, -1490, 0, 1490, 53200, 53201]


def _sans_null(valeur: Any) -> Any:
    return None if valeur is None else str(valeur)


@st.composite
def foyers(draw: st.DrawFn) -> tuple[list[Regle], list[ChargeDuFoyer], list[VirementAttendu]]:
    """Un foyer tiré : peu de mots et de montants, pour que règles, charges et virements se rencontrent."""
    charges = _charges(draw)
    places = draw(st.lists(st.uuids(), min_size=1, max_size=2))
    virements = [
        VirementAttendu(
            draw(st.sampled_from(places)),
            draw(st.sampled_from(["Sam", "Léa", "Lea", ""])),
            draw(st.sampled_from([53200, 1490])),
        )
        for _ in range(draw(st.integers(0, 3)))
    ]
    genres = ["post", "fixed", "transfer", "advance_refund", "not_shared", "other"]
    return _regles(draw, genres, charges, places), charges, virements


@st.composite
def persos(draw: st.DrawFn) -> tuple[list[Regle], list[ChargeDuFoyer]]:
    """Les règles et les charges « à moi » d'un titulaire : sans virement ni place."""
    charges = _charges(draw)
    return _regles(draw, ["post", "fixed", "unplanned", "other"], charges, []), charges


def _regles(
    draw: st.DrawFn, genres: list[str], charges: list[ChargeDuFoyer], places: list[UUID]
) -> list[Regle]:
    regles = []
    for _ in range(draw(st.integers(0, 4))):
        genre = draw(st.sampled_from(genres))
        connues = [c.id for c in charges] if genre in {"post", "fixed"} else places
        cible = draw(st.sampled_from([*connues, draw(st.uuids())]))
        regles.append(
            Regle(
                draw(st.uuids()),
                " ".join(draw(st.lists(st.sampled_from(MOTS), min_size=1, max_size=2))),
                genre,
                cible if genre in {"post", "fixed"} else None,
                cible if genre == "transfer" else None,
            )
        )
    return regles


def _charges(draw: st.DrawFn) -> list[ChargeDuFoyer]:
    return [
        ChargeDuFoyer(
            draw(st.uuids()),
            " ".join(draw(st.lists(st.sampled_from(MOTS), min_size=1, max_size=3))),
            draw(st.sampled_from([None, "", "groceries", "fast_food"])),
            draw(st.sampled_from(["fixed", "post"])),
            draw(st.sampled_from([6900, 1490, 6901])),
        )
        for _ in range(draw(st.integers(0, 4)))
    ]


@pytest.fixture(scope="module")
def admin() -> Iterator[psycopg.Connection[Any]]:
    with connecte(DSN_ADMIN) as connexion:
        connexion.autocommit = True
        yield connexion


def _en_json_regles(regles: list[Regle]) -> Jsonb:
    return Jsonb([
        {"id": str(r.id), "pattern": r.pattern, "target_kind": r.target_kind,
         "charge_id": _sans_null(r.charge_id), "seat_id": _sans_null(r.seat_id)}
        for r in regles
    ])  # fmt: skip


def _en_json_charges(charges: list[ChargeDuFoyer]) -> Jsonb:
    return Jsonb([{"id": str(c.id), "label": c.label, "code": c.code, "nature": c.nature,
                   "amount_cents": c.amount_cents} for c in charges])  # fmt: skip


def sql_classe(
    admin: psycopg.Connection[Any], operation: Operation, foyer: tuple[Any, Any, Any]
) -> Classement:
    regles, charges, virements = foyer
    ligne = admin.execute(
        CLASSE,
        (
            operation.label, operation.amount_cents, _en_json_regles(regles), _en_json_charges(charges),
            Jsonb([{"seat_id": str(v.seat_id), "seat_name": v.seat_name, "remaining_cents": v.remaining_cents}
                   for v in virements]),
        ),
    ).fetchone()  # fmt: skip
    return _classement(ligne)


def sql_classe_le_perso(
    admin: psycopg.Connection[Any], operation: Operation, perso: tuple[Any, Any], foyer: tuple[Any, Any, Any]
) -> Classement:
    ligne = admin.execute(
        CLASSE_LE_PERSO,
        (
            operation.label, operation.amount_cents, _en_json_regles(perso[0]), _en_json_charges(perso[1]),
            _en_json_regles(foyer[0]), _en_json_charges(foyer[1]),
        ),
    ).fetchone()  # fmt: skip
    return _classement(ligne)


def _classement(ligne: tuple[Any, ...] | None) -> Classement:
    assert ligne is not None
    rendu: dict[str, Any] = ligne[0]
    return Classement(
        rendu["kind"],
        UUID(rendu["ref"]) if rendu.get("ref") else None,
        rendu.get("estimated", False),
        UUID(rendu["rule_id"]) if rendu.get("rule_id") else None,
        rendu.get("question"),
    )


@REGLAGES
@given(libelles)
@example("CB CAFÉ ŒUF 12/11/26 réf AB12C34 0423 Ⅻ ﬁn straße 2026-11-13 1/2/345 ²")
@example("12345-12-12 7/8/9 1/123")
@example("VIR SEPA MME LEA VIREMENT AVRIL")
@example("VIR SEPA AVRIL")
@example("SALAIRE NOVEMBRE Décembre 2026")
@example("PRLV SEPA SOCIETE DES EAUX DE LA REGION PARISIENNE AVRIL CONTRAT")
def test_la_normalisation_et_le_motif_sql_sont_ceux_du_domaine(
    admin: psycopg.Connection[Any], libelle: str
) -> None:
    ligne = admin.execute("select private.budget_normalise(%s), private.budget_motif(%s)", (libelle, libelle))
    assert ligne.fetchone() == (normalise(libelle), motif(libelle))


def test_un_virement_ne_donne_jamais_d_enseigne_a_suggerer(admin: psycopg.Connection[Any]) -> None:
    lus = admin.execute(
        "select private.budget_code_d_enseigne(l) from unnest(%s::text[]) l",
        (["CB CARREFOUR 12/11", "VIR SEPA EMIS VERS M SAM COURSES CARREFOUR", "VIREMENT LEA ZARA"],),
    ).fetchall()
    assert lus == [("groceries",), (None,), (None,)]


def test_le_dictionnaire_et_les_mots_sans_sens_sont_ceux_du_domaine(admin: psycopg.Connection[Any]) -> None:
    enseignes = admin.execute("select code, enseigne from private.budget_enseignes()").fetchall()
    assert sorted(enseignes) == sorted((code, e) for code, liste in COMMERCANTS.items() for e in liste)
    mots = " ".join(sorted(MOTS_SANS_SENS)) + " sel"
    assert admin.execute("select private.budget_mots_utiles(%s)", (mots,)).fetchone() == (["sel"],)


@REGLAGES
@given(libelles, st.sampled_from(CENTIMES), foyers())
@example("VIR SEPA EMIS VERS M SAM COURSES CARREFOUR", -4520, ([], [_COURSES], []))
def test_le_classement_sql_est_celui_du_domaine(
    admin: psycopg.Connection[Any], libelle: str, centimes: int, foyer: tuple[Any, Any, Any]
) -> None:
    operation = Operation(libelle, centimes)
    assert sql_classe(admin, operation, foyer) == classe(operation, *foyer)


@REGLAGES
@given(st.lists(st.sampled_from(MOTS), max_size=6).map(" ".join), st.sampled_from(CENTIMES), foyers())
def test_le_classement_sql_est_celui_du_domaine_sur_des_libelles_qui_se_rencontrent(
    admin: psycopg.Connection[Any], libelle: str, centimes: int, foyer: tuple[Any, Any, Any]
) -> None:
    operation = Operation(libelle.upper(), centimes)
    assert sql_classe(admin, operation, foyer) == classe(operation, *foyer)


@REGLAGES
@given(
    st.lists(st.sampled_from([*MOTS, "zara", "leclerc", "virement"]), max_size=6).map(" ".join),
    st.sampled_from(CENTIMES),
    persos(),
    foyers(),
)
def test_le_classement_perso_sql_est_celui_du_domaine(
    admin: psycopg.Connection[Any],
    libelle: str,
    centimes: int,
    perso: tuple[Any, Any],
    foyer: tuple[Any, Any, Any],
) -> None:
    operation = Operation(libelle.upper(), centimes)
    attendu = classe_le_perso(operation, *perso, foyer[0], foyer[1])
    assert sql_classe_le_perso(admin, operation, perso, foyer) == attendu
