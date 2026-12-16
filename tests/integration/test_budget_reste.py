"""Le reste du mois (C16a, D45, spec Budget § 10) : la question naît à la validation du point.

Sam 2 600 €, Léa 1 400 € : le reste se partage 65 / 35, chaque part à l'euro inférieur, l'écart au coussin.
Novembre : les charges fixes passées et 340 € de courses sur 400 : 60 € de reste, Sam 39 €, Léa 21 €.
Le point se valide le 1er décembre ; décembre est préparé depuis le 29 novembre :
« Le déduire » viserait janvier.
"""

from typing import Any
from uuid import UUID

import psycopg
import pytest
from _budget_etat import etat
from _budget_foyers import Foyers, appelle_a, comme
from _budget_mois import ouvre, prepare
from _budget_point import (
    DECEMBRE,
    JANVIER,
    LE_1ER_DECEMBRE_A_0_H,
    LE_1ER_DECEMBRE_A_12_H,
    NOVEMBRE,
    commence_avec_les_courses,
    euros,
    novembre_a_48_euros_de_plus,
    operation,
    un_mois_avec_un_reste,
)
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

VALIDE = "select public.budget_valide_le_point(%s, %s)"
RESTE = "select public.budget_reste_courant()"
LE_2_DECEMBRE = "2026-12-02 10:00:00+01"
LE_29_DECEMBRE = "2026-12-29 00:00:00+01"
LE_1ER_JANVIER_A_12_H = "2027-01-01 12:00:00+01"


def valide(duo: Foyers, mois: str = NOVEMBRE, instant: str = LE_1ER_DECEMBRE_A_12_H) -> dict[str, Any]:
    return appelle_a(duo.sam, instant, VALIDE, mois, 1)


def reste(duo: Foyers, personne: UUID | None = None, instant: str = LE_2_DECEMBRE) -> dict[str, Any]:
    return appelle_a(personne or duo.lea, instant, RESTE)


def lignes(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select status, array(select to_char(m, 'YYYY-MM') from unnest(months) as m), amount_cents, choice"
        " from public.budget_leftover where household_id = %s order by created_at",
        (duo.a,),
    ).fetchall()


def au_coussin(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select to_char(month, 'YYYY-MM'), delta_cents, ref = (select id from public.budget_leftover l"
        " where l.household_id = c.household_id) from public.budget_cushion c"
        " where household_id = %s and kind = 'leftover' order by created_at",
        (duo.a,),
    ).fetchall()


def parts(lu: dict[str, Any]) -> list[tuple[bool, int]]:
    return [(p["person"]["is_me"], p["amount"]["amount_cents"]) for p in lu["shares"]]


# ── La question naît à la validation ──────────────────────────────────────────────────────────────────


def test_un_reste_de_60_euros_devient_une_question_quand_le_point_est_valide(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    assert reste(duo, instant=LE_1ER_DECEMBRE_A_12_H) == {
        "status": "ok", "leftover": None, "rule": "ask",
        "rule_proposal": None, "rule_refusal": None, "untaken_to_cushion": None}  # fmt: skip

    assert valide(duo)["status"] == "ok"
    assert lignes(duo) == [("to_decide", ["2026-11"], 6000, None)]
    lu = reste(duo)
    assert lu["rule"] == "ask"
    question = lu["leftover"]
    assert (question["state"], question["months"], question["amount"], question["version"]) == (
        "to_decide", ["2026-11"], euros(6000), 1)  # fmt: skip
    assert parts(question) == [(False, 3900), (True, 2100)]
    assert (question["to_cushion"], question["deduct_month"]) == (euros(0), "2027-01")
    assert (question["choice"], question["proposer"], question["proposal_id"]) == (None, None, None)
    assert question["effective_month"] is None
    assert parts(reste(duo, duo.sam)["leftover"]) == [(True, 3900), (False, 2100)]


def test_l_euro_que_l_arrondi_ne_rend_pas_irait_au_coussin(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6100)
    valide(duo)
    question = reste(duo)["leftover"]
    assert (question["amount"], parts(question), question["to_cushion"]) == (
        euros(6100), [(False, 3900), (True, 2100)], euros(100))  # fmt: skip


def test_un_reste_dont_personne_ne_recoit_un_euro_va_au_coussin_sans_question(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 100)
    valide(duo)
    assert lignes(duo) == [("applied", ["2026-11"], 100, "cushion")]
    assert au_coussin(duo) == [("2026-11", 100, True)]
    assert reste(duo)["leftover"] is None


def test_un_mois_sans_reste_ne_pose_aucune_question(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    valide(duo)
    assert lignes(duo) == []


def test_valider_deux_fois_ne_compte_le_reste_qu_une_fois(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    valide(duo)
    assert valide(duo) == {"status": "ok", "replayed": True}
    assert lignes(duo) == [("to_decide", ["2026-11"], 6000, None)]


def test_les_chiffres_corriges_avant_la_validation_font_le_reste(duo: Foyers) -> None:
    courses = commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    operation(duo, -2000, "2026-11-28", genre="post", charge_id=courses)
    valide(duo)
    assert lignes(duo) == [("to_decide", ["2026-11"], 4000, None)]


# ── Un second point avant la réponse ──────────────────────────────────────────────────────────────────


def decembre_avec_un_reste(duo: Foyers, centimes: int) -> None:
    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    un_mois_avec_un_reste(duo, centimes, DECEMBRE)


def test_un_second_point_avant_la_reponse_s_ajoute_a_la_meme_question(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    valide(duo)
    decembre_avec_un_reste(duo, 100)
    assert valide(duo, DECEMBRE, LE_1ER_JANVIER_A_12_H)["status"] == "ok"
    assert lignes(duo) == [("to_decide", ["2026-11", "2026-12"], 6100, None)]
    assert au_coussin(duo) == []
    question = reste(duo, instant=LE_1ER_JANVIER_A_12_H)["leftover"]
    assert (question["months"], question["version"], question["deduct_month"]) == (
        ["2026-11", "2026-12"], 2, "2027-02")  # fmt: skip


def test_un_second_point_retire_la_proposition_ouverte(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    valide(duo)
    proposition = duo.admin.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'leftover', %s, 1, '[]') returning id",
        (duo.a, duo.place_lea),
    ).fetchone()
    assert proposition is not None
    duo.admin.execute(
        "update public.budget_leftover set status = 'proposed', proposal_id = %s where household_id = %s",
        (proposition[0], duo.a),
    )
    decembre_avec_un_reste(duo, 6000)
    valide(duo, DECEMBRE, LE_1ER_JANVIER_A_12_H)
    assert lignes(duo) == [("to_decide", ["2026-11", "2026-12"], 12000, None)]
    assert duo.admin.execute(
        "select state, answered_by_seat_id is null from public.budget_proposal where id = %s",
        (proposition[0],),
    ).fetchone() == ("withdrawn", True)
    assert reste(duo, instant=LE_1ER_JANVIER_A_12_H)["leftover"]["proposal_id"] is None


# ── Ce que le reste devient ailleurs ──────────────────────────────────────────────────────────────────


def test_le_reste_a_decider_est_mis_de_cote_et_le_point_le_dit(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    valide(duo)
    lu = etat(duo, duo.lea, LE_2_DECEMBRE)
    assert (lu["set_aside"]["leftover_to_decide"], lu["set_aside"]["total"]) == (euros(6000), euros(6000))
    assert (lu["leftover"]["state"], lu["leftover"]["amount"], lu["leftover"]["rule"]) == (
        "to_decide", euros(6000), "ask")  # fmt: skip
    assert [(p["person"]["is_me"], p["amount"]) for p in lu["leftover"]["shares"]] == [
        (False, euros(3900)), (True, euros(2100))]  # fmt: skip
    assert (lu["review"]["state"], lu["review"]["reason"], lu["review"]["month"]) == (
        "due",
        "leftover",
        "2026-11",
    )
    point = appelle_a(duo.lea, LE_2_DECEMBRE, "select public.budget_lit_le_point(%s)", NOVEMBRE)
    assert point["set_aside"] == euros(6000)


def test_sans_question_le_point_valide_est_fait(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 100)
    valide(duo)
    lu = etat(duo, duo.lea, LE_2_DECEMBRE)
    assert (lu["review"]["state"], lu["review"]["reason"]) == ("done", "review")
    assert (lu["leftover"]["state"], lu["set_aside"]["leftover_to_decide"]) == ("none", euros(0))


# ── Les gardes ────────────────────────────────────────────────────────────────────────────────────────


def test_un_reste_propose_ou_applique_ne_change_plus_de_montant(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    valide(duo)
    duo.admin.execute(
        "update public.budget_leftover set status = 'proposed' where household_id = %s", (duo.a,)
    )
    with pytest.raises(psycopg.errors.CheckViolation, match="reste_fige"):
        duo.admin.execute(
            "update public.budget_leftover set amount_cents = 7000 where household_id = %s", (duo.a,)
        )
    duo.admin.rollback()


def test_une_seule_question_ouverte_par_foyer(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    valide(duo)
    with pytest.raises(psycopg.errors.UniqueViolation):
        duo.admin.execute(
            "insert into public.budget_leftover (household_id, months, amount_cents) values (%s, %s, 100)",
            (duo.a, [DECEMBRE]),
        )
    duo.admin.rollback()


def test_un_autre_foyer_ne_lit_pas_le_reste(duo: Foyers, fabrique: Fabrique) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    valide(duo)
    ailleurs = fabrique.personne(fabrique.foyer()).id
    assert reste(duo, ailleurs) == {"status": "aucune_place"}
    with comme(duo.admin, ailleurs, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_leftover").fetchone() == (0,)
    with comme(duo.admin, duo.lea, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_leftover").fetchone() == (1,)
