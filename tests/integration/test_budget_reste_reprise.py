"""Le reste du mois après l'accord (C16c, D45, spec Budget § 8, § 10) : reprendre sa part, la règle à deux.

Novembre laisse 60 € (Sam 39 €, Léa 21 €), le point se valide le 1er décembre, « Le reprendre » est accepté le
3 décembre : chaque part attend sur le joint qu'un débit étiqueté « Reprise du reste » la reprenne, au montant
exact ; au point suivant (décembre, validé le 1er janvier), ce qui n'est pas repris va au coussin, et le reste
le dit. Changer la règle du reste est une proposition que l'autre accepte ; elle vaut au point suivant.
"""

from typing import Any
from uuid import UUID

import pytest
from _budget_etat import etat, sans_banque_pour_finir
from _budget_foyers import Foyers, appelle_a, change_l_etat
from _budget_mois import ouvre, prepare
from _budget_point import (
    DECEMBRE,
    JANVIER,
    LE_1ER_DECEMBRE_A_0_H,
    LE_1ER_DECEMBRE_A_12_H,
    NOVEMBRE,
    commence_avec_les_courses,
    euros,
    operation,
    un_mois_avec_un_reste,
)
from _fabrique import Fabrique
from psycopg import errors

pytestmark = pytest.mark.integration

PROPOSE = "select public.budget_propose_un_reste(%s, %s, %s, %s)"
PROPOSE_LA_REGLE = "select public.budget_propose_la_regle_du_reste(%s)"
REPOND = "select public.budget_repond_a_une_proposition(%s, %s)"
RETIRE = "select public.budget_retire_une_proposition(%s)"
RESTE = "select public.budget_reste_courant()"
ETIQUETTE = "select public.budget_etiquette_une_operation(%s, %s, %s, %s, %s)"
CHOIX = "select public.budget_choix_d_etiquette(%s)"
VALIDE = "select public.budget_valide_les_operations(%s::jsonb)"
LIT_LE_POINT = "select public.budget_lit_le_point(%s)"
DECIDE_LE_MANQUE = "select public.budget_decide_le_manque(%s, %s, %s)"
VALIDE_LE_POINT = "select public.budget_valide_le_point(%s, %s)"
LE_2_DECEMBRE = "2026-12-02 10:00:00+01"
LE_3_DECEMBRE = "2026-12-03 10:00:00+01"
LE_4_DECEMBRE = "2026-12-04 10:00:00+01"
LE_29_DECEMBRE = "2026-12-29 00:00:00+01"
LE_1ER_JANVIER_A_10_H = "2027-01-01 10:00:00+01"
LE_1ER_JANVIER_A_12_H = "2027-01-01 12:00:00+01"
LE_2_JANVIER = "2027-01-02 10:00:00+01"


def novembre_repris(duo: Foyers, centimes: int = 6000, *, accepte_le: str = LE_3_DECEMBRE) -> dict[str, Any]:
    """Le point de novembre validé, Sam propose « Le reprendre », Léa accepte ; rend le reste lu."""
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, centimes)
    point = appelle_a(
        duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE
    )
    assert point["status"] == "ok"
    reste = appelle_a(duo.sam, LE_2_DECEMBRE, RESTE)["leftover"]
    proposee = appelle_a(duo.sam, LE_2_DECEMBRE, PROPOSE, reste["id"], "take", False, reste["version"])
    assert appelle_a(duo.lea, accepte_le, REPOND, proposee["proposal_id"], "accept")["state"] == "accepted"
    lu: dict[str, Any] = appelle_a(duo.sam, accepte_le, RESTE)["leftover"]
    return lu


def debit(duo: Foyers, centimes: int, le: str = "2026-12-04") -> UUID:
    """Un débit du joint, à dire."""
    return operation(duo, -centimes, le, etat="to_tell")


def etiquette(duo: Foyers, op: UUID, genre: str = "leftover_take", *, par: UUID | None = None,
              instant: str = LE_4_DECEMBRE) -> dict[str, Any]:  # fmt: skip
    version = duo.admin.execute("select version from public.budget_operation where id = %s", (op,)).fetchone()
    assert version is not None
    return appelle_a(par or duo.sam, instant, ETIQUETTE, op, genre, None, False, version[0])


def parts(duo: Foyers) -> list[tuple[Any, ...]]:
    """Par place : part, repris, jour de la reprise, débit qui l'a reprise."""
    return duo.admin.execute(
        "select s.slot, p.share_cents, p.taken_cents, p.taken_on::text, p.taken_operation_id"
        " from public.budget_leftover_share p join public.budget_seat s on s.id = p.seat_id"
        " where p.household_id = %s order by p.leftover_id, s.slot",
        (duo.a,),
    ).fetchall()


def au_coussin(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select to_char(month, 'YYYY-MM'), delta_cents from public.budget_cushion"
        " where household_id = %s and kind = 'leftover' order by created_at, delta_cents desc",
        (duo.a,),
    ).fetchall()


def statuts(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select status, choice from public.budget_leftover where household_id = %s order by created_at",
        (duo.a,),
    ).fetchall()


def decembre(duo: Foyers, centimes: int) -> None:
    """Décembre ouvert, janvier préparé le 29, et un reste de `centimes` (un manque s'il est négatif)."""
    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    un_mois_avec_un_reste(duo, centimes, DECEMBRE)


def decembre_valide(duo: Foyers, centimes: int = 100, instant: str = LE_1ER_JANVIER_A_12_H) -> None:
    """`decembre`, puis le point de décembre validé par Léa."""
    decembre(duo, centimes)
    point = appelle_a(duo.lea, instant, VALIDE_LE_POINT, DECEMBRE, 1)
    assert point["status"] == "ok"


def coussin_du_foyer(duo: Foyers) -> int:
    lu = duo.admin.execute(
        "select coalesce(sum(delta_cents), 0) from public.budget_cushion where household_id = %s", (duo.a,)
    ).fetchone()
    assert lu is not None
    return int(lu[0])


def regle(duo: Foyers) -> str | None:
    lu = duo.admin.execute(
        "select leftover_rule from public.budget_setting where household_id = %s", (duo.a,)
    ).fetchone()
    return None if lu is None else str(lu[0])


def proposition(duo: Foyers, identifiant: str) -> tuple[Any, ...]:
    lu = duo.admin.execute(
        "select kind, state, changes, effective_month from public.budget_proposal where id = %s",
        (identifiant,),
    ).fetchone()
    assert lu is not None
    return tuple(lu)


# ── Reprendre sa part ─────────────────────────────────────────────────────────────────────────────────


def test_la_reprise_n_est_proposee_que_pour_un_debit_au_montant_d_une_part(duo: Foyers) -> None:
    novembre_repris(duo)
    trente_neuf, quarante, credit = debit(duo, 3900), debit(duo, 4000), operation(duo, 3900, "2026-12-04")
    genres = [c["kind"] for c in appelle_a(duo.lea, LE_4_DECEMBRE, CHOIX, trente_neuf)["choices"]]
    assert genres.count("leftover_take") == 1
    assert genres.index("leftover_take") == genres.index("advance_refund") + 1
    for autre in (quarante, credit):
        assert "leftover_take" not in [
            c["kind"] for c in appelle_a(duo.lea, LE_4_DECEMBRE, CHOIX, autre)["choices"]
        ]
    assert etiquette(duo, quarante)["status"] == "etiquette_hors_liste"


def test_un_debit_etiquete_au_montant_exact_reprend_la_part(duo: Foyers) -> None:
    novembre_repris(duo)
    op = debit(duo, 3900)
    assert etiquette(duo, op)["status"] == "ok"
    assert parts(duo) == [(1, 3900, 3900, "2026-12-04", op), (2, 2100, 0, None, None)]
    lu = etat(duo, duo.lea, LE_4_DECEMBRE)
    assert (lu["set_aside"]["to_take"], lu["set_aside"]["total"]) == (euros(2100), euros(2100))
    partages = appelle_a(duo.lea, LE_4_DECEMBRE, RESTE)["leftover"]["shares"]
    assert [(p["amount"], p["taken"]) for p in partages] == [
        (euros(3900), euros(3900)),
        (euros(2100), euros(0)),
    ]


def test_sans_banque_une_part_reprise_quitte_le_compte_sans_changer_pour_finir(duo: Foyers) -> None:
    novembre_repris(duo)
    solde, pour_finir = sans_banque_pour_finir(duo, LE_4_DECEMBRE)
    assert etiquette(duo, debit(duo, 3900))["status"] == "ok"
    assert sans_banque_pour_finir(duo, LE_4_DECEMBRE) == (solde - 3900, pour_finir)


def test_le_montant_decide_quelle_part_est_reprise_pas_qui_etiquette(duo: Foyers) -> None:
    novembre_repris(duo)
    assert etiquette(duo, debit(duo, 2100), par=duo.sam)["status"] == "ok"
    assert [(p[0], p[2]) for p in parts(duo)] == [(1, 0), (2, 2100)]


def test_a_parts_egales_la_part_de_qui_etiquette_est_reprise_d_abord(duo: Foyers) -> None:
    novembre_repris(duo)
    parts_egales = duo.admin.execute(
        "delete from public.budget_leftover_share where household_id = %s returning leftover_id, seat_id",
        (duo.a,),
    ).fetchall()
    for reste, place in parts_egales:
        duo.admin.execute(
            "insert into public.budget_leftover_share (leftover_id, household_id, seat_id, share_cents)"
            " values (%s, %s, %s, 3000)",
            (reste, duo.a, place),
        )
    assert etiquette(duo, debit(duo, 3000), par=duo.lea)["status"] == "ok"
    assert [(p[0], p[2]) for p in parts(duo)] == [(1, 0), (2, 3000)]
    assert etiquette(duo, debit(duo, 3000), par=duo.lea)["status"] == "ok"
    assert [(p[0], p[2]) for p in parts(duo)] == [(1, 3000), (2, 3000)]


def test_une_part_deja_reprise_ne_l_est_pas_deux_fois(duo: Foyers) -> None:
    novembre_repris(duo)
    assert etiquette(duo, debit(duo, 3900))["status"] == "ok"
    second = debit(duo, 3900)
    with pytest.raises(errors.CheckViolation, match="part_deja_reprise"):
        etiquette(duo, second)
    assert duo.admin.execute(
        "select label_kind from public.budget_operation where id = %s", (second,)
    ).fetchone() == (None,)


def test_corriger_l_etiquette_rend_la_part_a_reprendre(duo: Foyers) -> None:
    novembre_repris(duo)
    op = debit(duo, 3900)
    etiquette(duo, op)
    assert etiquette(duo, op, "other")["status"] == "ok"
    assert parts(duo) == [(1, 3900, 0, None, None), (2, 2100, 0, None, None)]
    assert etat(duo, duo.lea, LE_4_DECEMBRE)["set_aside"]["to_take"] == euros(6000)


def test_la_reprise_se_valide_meme_apres_le_point_suivant(duo: Foyers) -> None:
    novembre_repris(duo)
    op = debit(duo, 3900)
    etiquette(duo, op)
    decembre_valide(duo)
    version = duo.admin.execute("select version from public.budget_operation where id = %s", (op,)).fetchone()
    assert version is not None
    valide = appelle_a(duo.sam, LE_2_JANVIER, VALIDE, f'[{{"id": "{op}", "version": {version[0]}}}]')
    assert valide["results"][0]["result"] == "validated"


def test_une_reprise_sans_reste_a_reprendre_n_est_pas_proposee(duo: Foyers) -> None:
    novembre_repris(duo)
    op = debit(duo, 3900)
    etiquette(duo, op)
    valide = appelle_a(duo.sam, LE_4_DECEMBRE, VALIDE, f'[{{"id": "{op}", "version": 2}}]')
    assert valide["results"][0]["result"] == "validated"
    plus_tard = debit(duo, 3900, "2026-12-20")
    assert "leftover_take" not in [
        c["kind"] for c in appelle_a(duo.sam, LE_4_DECEMBRE, CHOIX, plus_tard)["choices"]
    ]


def test_le_debit_efface_garde_la_part_reprise(duo: Foyers) -> None:
    novembre_repris(duo)
    op = debit(duo, 3900)
    etiquette(duo, op)
    duo.admin.execute("delete from public.budget_operation where id = %s", (op,))
    assert parts(duo)[0] == (1, 3900, 3900, "2026-12-04", None)


def test_une_reprise_ne_change_ni_de_montant_ni_de_moitie(duo: Foyers) -> None:
    novembre_repris(duo)
    for colonnes in ("taken_cents = 100, taken_on = '2026-12-04'", "taken_on = '2026-12-04'"):
        with pytest.raises(errors.CheckViolation):
            duo.admin.execute(
                f"update public.budget_leftover_share set {colonnes} where household_id = %s",  # noqa: S608
                (duo.a,),
            )


# ── Au point suivant ──────────────────────────────────────────────────────────────────────────────────


def test_au_point_suivant_la_part_non_reprise_va_au_coussin_et_le_reste_le_dit(duo: Foyers) -> None:
    novembre_repris(duo)
    etiquette(duo, debit(duo, 3900))
    decembre_valide(duo)
    assert statuts(duo) == [("applied", "take"), ("applied", "cushion")]
    assert au_coussin(duo) == [("2026-12", 2100), ("2026-12", 100)]
    lu = appelle_a(duo.sam, LE_2_JANVIER, RESTE)
    assert lu["leftover"] is None
    dit = lu["untaken_to_cushion"]
    assert dit["month"] == "2026-12"
    assert [(p["slot"], p["person"]["is_me"], p["amount"]) for p in dit["shares"]] == [
        (2, False, euros(2100))
    ]
    assert etat(duo, duo.lea, LE_2_JANVIER)["set_aside"]["to_take"] == euros(0)


def test_tout_repris_rien_ne_va_au_coussin(duo: Foyers) -> None:
    novembre_repris(duo)
    etiquette(duo, debit(duo, 3900))
    etiquette(duo, debit(duo, 2100))
    decembre_valide(duo)
    assert au_coussin(duo) == [("2026-12", 100)]
    assert appelle_a(duo.sam, LE_2_JANVIER, RESTE)["untaken_to_cushion"] is None


def test_un_reprendre_decide_apres_la_fin_du_mois_attend_le_point_d_apres(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE)
    reste = appelle_a(duo.sam, LE_2_DECEMBRE, RESTE)["leftover"]
    proposee = appelle_a(duo.sam, LE_2_DECEMBRE, PROPOSE, reste["id"], "take", False, reste["version"])
    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert (
        appelle_a(duo.lea, LE_1ER_JANVIER_A_10_H, REPOND, proposee["proposal_id"], "accept")["state"]
        == "accepted"
    )
    un_mois_avec_un_reste(duo, 100, DECEMBRE)
    appelle_a(duo.lea, LE_1ER_JANVIER_A_12_H, "select public.budget_valide_le_point(%s, 1)", DECEMBRE)
    assert statuts(duo)[0] == ("decided", "take")
    assert etat(duo, duo.lea, LE_2_JANVIER)["set_aside"]["to_take"] == euros(6000)


def test_corriger_une_reprise_apres_le_point_suivant_verse_la_part_au_coussin(duo: Foyers) -> None:
    novembre_repris(duo)
    op = debit(duo, 3900)
    etiquette(duo, op)
    decembre_valide(duo)
    assert etiquette(duo, op, "other", instant=LE_2_JANVIER)["status"] == "ok"
    assert au_coussin(duo) == [("2026-12", 2100), ("2026-12", 100), ("2027-01", 3900)]
    assert parts(duo)[0] == (1, 3900, 0, None, None)
    assert etiquette(duo, op, instant=LE_2_JANVIER)["status"] == "etiquette_hors_liste"


def test_au_point_suivant_le_coussin_compte_deja_la_part_non_reprise_et_couvre_le_manque(duo: Foyers) -> None:
    novembre_repris(duo)
    etiquette(duo, debit(duo, 3900))
    decembre(duo, -2000)
    avant = coussin_du_foyer(duo)
    assert avant < 2000 <= avant + 2100
    point = appelle_a(duo.lea, LE_1ER_JANVIER_A_12_H, LIT_LE_POINT, DECEMBRE)
    assert (point["cushion"], point["untaken_to_cushion"], point["set_aside"]) == (
        euros(avant + 2100), euros(2100), euros(0))  # fmt: skip
    assert point["choices"]["cover_from_cushion"] is True

    decide = appelle_a(duo.lea, LE_1ER_JANVIER_A_12_H, DECIDE_LE_MANQUE, DECEMBRE, "cover_from_cushion", 1)
    assert decide["status"] == "ok"
    assert appelle_a(duo.lea, LE_1ER_JANVIER_A_12_H, VALIDE_LE_POINT, DECEMBRE, 2)["status"] == "ok"
    assert duo.admin.execute(
        "select kind, delta_cents from public.budget_cushion where household_id = %s and month = %s"
        " and kind in ('leftover', 'drawn') order by created_at, delta_cents desc",
        (duo.a, DECEMBRE),
    ).fetchall() == [("leftover", 2100), ("drawn", -2000)]
    point = appelle_a(duo.lea, LE_2_JANVIER, LIT_LE_POINT, DECEMBRE)
    assert (point["cushion"], point["untaken_to_cushion"]) == (euros(coussin_du_foyer(duo)), euros(2100))


def test_un_reprendre_accepte_apres_la_fin_du_mois_ne_compte_pas_au_coussin_du_point(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, VALIDE_LE_POINT, NOVEMBRE, 1)
    reste = appelle_a(duo.sam, LE_2_DECEMBRE, RESTE)["leftover"]
    proposee = appelle_a(duo.sam, LE_2_DECEMBRE, PROPOSE, reste["id"], "take", False, reste["version"])
    decembre(duo, -2000)
    appelle_a(duo.lea, LE_1ER_JANVIER_A_10_H, REPOND, proposee["proposal_id"], "accept")
    point = appelle_a(duo.lea, LE_1ER_JANVIER_A_12_H, LIT_LE_POINT, DECEMBRE)
    assert (point["cushion"], point["untaken_to_cushion"], point["set_aside"]) == (
        euros(coussin_du_foyer(duo)), euros(0), euros(6000))  # fmt: skip


# ── Changer la règle ──────────────────────────────────────────────────────────────────────────────────


def propose_la_regle(
    duo: Foyers, valeur: str, *, par: UUID | None = None, instant: str = LE_3_DECEMBRE
) -> dict[str, Any]:
    return appelle_a(par or duo.sam, instant, PROPOSE_LA_REGLE, valeur)


def test_changer_la_regle_est_une_proposition_que_l_autre_lit(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    proposee = propose_la_regle(duo, "cushion")
    assert (proposee["status"], proposee["replayed"]) == ("ok", False)
    kind, state, changes, effet = proposition(duo, proposee["proposal_id"])
    assert (kind, state, effet) == ("leftover_rule", "open", None)
    assert changes == [{"type": "leftover_rule", "before": "ask", "after": "cushion"}]
    assert regle(duo) is None
    de_lea = appelle_a(duo.lea, LE_3_DECEMBRE, RESTE)
    assert de_lea["rule"] == "ask"
    assert (de_lea["rule_proposal"]["id"], de_lea["rule_proposal"]["rule"]) == (
        proposee["proposal_id"],
        "cushion",
    )
    assert de_lea["rule_proposal"]["proposer"]["is_me"] is False
    assert appelle_a(duo.sam, LE_3_DECEMBRE, RESTE)["rule_proposal"]["proposer"]["is_me"] is True
    assert etat(duo, duo.lea, LE_3_DECEMBRE)["pending_for_me"]["proposal"]["kind"] == "leftover_rule"


def test_l_autre_accepte_la_regle(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    proposee = propose_la_regle(duo, "deduct")
    assert appelle_a(duo.sam, LE_3_DECEMBRE, REPOND, proposee["proposal_id"], "accept") == {
        "status": "auteur_ne_repond_pas"}  # fmt: skip
    assert appelle_a(duo.lea, LE_3_DECEMBRE, REPOND, proposee["proposal_id"], "accept") == {
        "status": "ok", "state": "accepted"}  # fmt: skip
    assert regle(duo) == "deduct"
    assert proposition(duo, proposee["proposal_id"])[1] == "accepted"
    lu = appelle_a(duo.sam, LE_3_DECEMBRE, RESTE)
    assert (lu["rule"], lu["rule_proposal"]) == ("deduct", None)


def test_un_refus_ou_un_retrait_laisse_la_regle(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    refusee = propose_la_regle(duo, "take")
    assert appelle_a(duo.lea, LE_3_DECEMBRE, REPOND, refusee["proposal_id"], "refuse")["state"] == "refused"
    retiree = propose_la_regle(duo, "take")
    assert appelle_a(duo.sam, LE_3_DECEMBRE, RETIRE, retiree["proposal_id"])["state"] == "withdrawn"
    assert regle(duo) is None
    assert appelle_a(duo.sam, LE_3_DECEMBRE, RESTE)["rule_proposal"] is None


def test_reproposer_la_meme_regle_ne_change_rien_et_l_auteur_peut_changer_d_avis(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    premiere = propose_la_regle(duo, "take")
    assert propose_la_regle(duo, "take") == premiere | {"replayed": True}
    seconde = propose_la_regle(duo, "cushion")
    assert seconde["replayed"] is False
    assert proposition(duo, premiere["proposal_id"])[1] == "withdrawn"
    assert proposition(duo, seconde["proposal_id"])[1] == "open"


def test_la_regle_en_place_ne_se_propose_pas(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    assert propose_la_regle(duo, "ask") == {"status": "regle_inchangee"}
    duo.admin.execute(
        "insert into public.budget_setting (household_id, leftover_rule) values (%s, 'cushion')", (duo.a,)
    )
    assert propose_la_regle(duo, "cushion") == {"status": "regle_inchangee"}
    assert propose_la_regle(duo, "ask")["status"] == "ok"


def test_une_proposition_du_reste_ouverte_fait_attendre_la_regle(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE)
    reste = appelle_a(duo.sam, LE_2_DECEMBRE, RESTE)["leftover"]
    appelle_a(duo.sam, LE_2_DECEMBRE, PROPOSE, reste["id"], "take", False, reste["version"])
    assert propose_la_regle(duo, "cushion") == {"status": "proposition_en_cours"}
    assert propose_la_regle(duo, "cushion", par=duo.lea) == {"status": "proposition_en_cours"}


def test_une_regle_ouverte_fait_attendre_la_proposition_de_l_autre(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    propose_la_regle(duo, "cushion")
    assert propose_la_regle(duo, "take", par=duo.lea) == {"status": "proposition_en_cours"}


def test_la_regle_acceptee_vaut_au_point_suivant_sans_toucher_la_question_ouverte(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE)
    proposee = propose_la_regle(duo, "cushion")
    appelle_a(duo.lea, LE_3_DECEMBRE, REPOND, proposee["proposal_id"], "accept")
    assert appelle_a(duo.sam, LE_3_DECEMBRE, RESTE)["leftover"]["state"] == "to_decide"
    decembre_valide(duo, 6000)
    assert statuts(duo) == [("to_decide", None), ("applied", "cushion")]
    assert au_coussin(duo) == [("2026-12", 6000)]


def test_une_regle_inconnue_est_refusee(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    assert propose_la_regle(duo, "split") == {"status": "regle_invalide"}
    assert propose_la_regle(duo, None) == {"status": "regle_invalide"}  # type: ignore[arg-type]


def test_la_regle_attend_que_le_budget_reprenne(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    change_l_etat(duo, "paused")
    assert propose_la_regle(duo, "cushion") == {"status": "plan_non_pose"}


def test_sans_place_la_regle_ne_se_propose_pas(duo: Foyers, fabrique: Fabrique) -> None:
    commence_avec_les_courses(duo)
    ailleurs = fabrique.personne(fabrique.foyer()).id
    assert propose_la_regle(duo, "cushion", par=ailleurs) == {"status": "aucune_place"}
