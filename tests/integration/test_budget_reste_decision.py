"""Le reste du mois décidé à deux (C16b, D45, spec Budget § 10) : proposer, répondre, retirer, appliquer.

Sam 2 600 €, Léa 1 400 € : le reste se partage 65 / 35, chaque part à l'euro inférieur, l'écart au coussin.
Novembre laisse 60 € (Sam 39 €, Léa 21 €) ; le point se valide le 1er décembre, décembre est préparé depuis le
29 novembre : « Le déduire » vise janvier (Sam 951 €, Léa 512 € sans le reste).
"""

from typing import Any
from uuid import UUID

import pytest
from _budget_etat import etat, sans_banque_pour_finir
from _budget_foyers import Foyers, appelle_a
from _budget_mois import ouvre, prepare, transferts
from _budget_point import (
    DECEMBRE,
    JANVIER,
    LE_1ER_DECEMBRE_A_0_H,
    LE_1ER_DECEMBRE_A_12_H,
    NOVEMBRE,
    commence_avec_les_courses,
    euros,
    un_mois_avec_un_reste,
)
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

PROPOSE = "select public.budget_propose_un_reste(%s, %s, %s, %s)"
REPOND = "select public.budget_repond_a_une_proposition(%s, %s)"
RETIRE = "select public.budget_retire_une_proposition(%s)"
PREND_ACTE = "select public.budget_prend_acte_du_refus(%s)"
RESTE = "select public.budget_reste_courant()"
LE_2_DECEMBRE = "2026-12-02 10:00:00+01"
LE_3_DECEMBRE = "2026-12-03 10:00:00+01"
LE_28_DECEMBRE = "2026-12-28 10:00:00+01"
LE_29_DECEMBRE = "2026-12-29 00:00:00+01"
LE_29_DECEMBRE_A_10_H = "2026-12-29 10:00:00+01"
LE_31_DECEMBRE = "2026-12-31 10:00:00+01"
LE_1ER_JANVIER_A_12_H = "2027-01-01 12:00:00+01"
LE_2_JANVIER = "2027-01-02 10:00:00+01"


def novembre_valide(duo: Foyers, centimes: int = 6000) -> dict[str, Any]:
    """Le point de novembre validé avec `centimes` de reste ; rend la question ouverte."""
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, centimes)
    assert (
        appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE)[
            "status"
        ]
        == "ok"
    )
    return question(duo)


def question(duo: Foyers, personne: UUID | None = None, instant: str = LE_2_DECEMBRE) -> dict[str, Any]:
    lu: dict[str, Any] = appelle_a(personne or duo.sam, instant, RESTE)["leftover"]
    return lu


def propose(
    duo: Foyers,
    reste: dict[str, Any],
    choix: str,
    *,
    toujours: bool = False,
    par: UUID | None = None,
    instant: str = LE_2_DECEMBRE,
) -> dict[str, Any]:
    return appelle_a(par or duo.sam, instant, PROPOSE, reste["id"], choix, toujours, reste["version"])


def repond(duo: Foyers, proposition: str, reponse: str, *, par: UUID | None = None,
           instant: str = LE_3_DECEMBRE) -> dict[str, Any]:  # fmt: skip
    return appelle_a(par or duo.lea, instant, REPOND, proposition, reponse)


def accepte(
    duo: Foyers, choix: str, *, toujours: bool = False, instant: str = LE_3_DECEMBRE
) -> dict[str, Any]:
    """Sam propose `choix` le 2 décembre, Léa accepte à `instant`."""
    proposee = propose(duo, question(duo), choix, toujours=toujours)
    assert proposee["status"] == "ok"
    assert repond(duo, proposee["proposal_id"], "accept", instant=instant) == {
        "status": "ok",
        "state": "accepted",
    }
    return proposee


def ligne(duo: Foyers) -> tuple[Any, ...]:
    """Le dernier reste du foyer : état, choix, mois d'effet, appliqué par la règle."""
    lu = duo.admin.execute(
        "select status, choice, to_char(effective_month, 'YYYY-MM'), by_rule, accepted_at is not null"
        " from public.budget_leftover where household_id = %s order by created_at desc limit 1",
        (duo.a,),
    ).fetchone()
    assert lu is not None
    return tuple(lu)


def au_coussin(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select to_char(month, 'YYYY-MM'), delta_cents from public.budget_cushion"
        " where household_id = %s and kind = 'leftover' order by created_at, delta_cents desc",
        (duo.a,),
    ).fetchall()


def parts_mises_de_cote(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select s.slot, p.share_cents, p.taken_cents from public.budget_leftover_share p"
        " join public.budget_seat s on s.id = p.seat_id where p.household_id = %s order by s.slot",
        (duo.a,),
    ).fetchall()


def deductions(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select s.slot, d.amount_cents, d.sign, d.leftover_id is not null"
        " from public.budget_transfer_deduction d join public.budget_seat s on s.id = d.seat_id"
        " where d.household_id = %s order by s.slot",
        (duo.a,),
    ).fetchall()


def proposition(duo: Foyers, identifiant: str) -> tuple[Any, ...]:
    lu = duo.admin.execute(
        "select kind, state, changes -> 0 ->> 'choice', (changes -> 0 ->> 'always')::boolean,"
        " to_char(effective_month, 'YYYY-MM') from public.budget_proposal where id = %s",
        (identifiant,),
    ).fetchone()
    assert lu is not None
    return tuple(lu)


def montants(duo: Foyers, mois: str) -> list[tuple[int, int, int]]:
    """Par place : part, ajustement, montant du virement."""
    return [(t[1], t[3], t[6]) for t in transferts(duo, mois)]


def regle(duo: Foyers) -> str | None:
    lu = duo.admin.execute(
        "select leftover_rule from public.budget_setting where household_id = %s", (duo.a,)
    ).fetchone()
    return None if lu is None else str(lu[0])


def decembre_avec_un_reste(duo: Foyers, centimes: int) -> dict[str, Any]:
    """Décembre ouvert, janvier préparé le 29, puis le point de décembre validé le 1er janvier."""
    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    un_mois_avec_un_reste(duo, centimes, DECEMBRE)
    return appelle_a(duo.lea, LE_1ER_JANVIER_A_12_H, "select public.budget_valide_le_point(%s, 1)", DECEMBRE)


# ── Proposer ──────────────────────────────────────────────────────────────────────────────────────────


def test_proposer_le_reprendre_ouvre_une_proposition_que_les_deux_lisent(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    proposee = propose(duo, reste, "take")
    assert (proposee["status"], proposee["version"]) == ("ok", 2)
    assert proposition(duo, proposee["proposal_id"]) == ("leftover", "open", "take", False, None)
    de_lea = question(duo, duo.lea)
    assert (de_lea["state"], de_lea["version"], de_lea["proposal_id"]) == (
        "proposed",
        2,
        proposee["proposal_id"],
    )
    assert (de_lea["choice"], de_lea["proposer"]["is_me"], question(duo)["proposer"]["is_me"]) == (
        None,
        False,
        True,
    )
    assert (de_lea["proposed_choice"], de_lea["proposed_always"]) == ("take", False)
    du_budget = etat(duo, duo.lea, LE_2_DECEMBRE)["leftover"]
    assert (du_budget["state"], du_budget["proposed_choice"], du_budget["proposed_always"]) == (
        "proposed", "take", False)  # fmt: skip


def test_proposer_sur_une_version_perimee_est_refuse(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    assert propose(duo, reste | {"version": 7}, "take") == {"status": "reste_perime", "version": 1}


def test_un_choix_inconnu_est_refuse(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    assert propose(duo, reste, "split") == {"status": "choix_invalide"}


def test_un_reste_d_un_autre_foyer_est_inconnu(duo: Foyers, fabrique: Fabrique) -> None:
    reste = novembre_valide(duo)
    ailleurs = fabrique.personne(fabrique.foyer()).id
    appelle_a(ailleurs, LE_2_DECEMBRE, "select public.budget_demarre()")
    assert appelle_a(ailleurs, LE_2_DECEMBRE, PROPOSE, reste["id"], "take", False, 1) == {
        "status": "reste_inconnu"
    }
    assert ligne(duo)[0] == "to_decide"


def test_reproposer_la_meme_chose_ne_change_rien(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    premiere = propose(duo, reste, "cushion")
    assert propose(duo, reste, "cushion") == premiere | {"replayed": True}
    assert ligne(duo)[0] == "proposed"


def test_l_auteur_change_sa_proposition_l_ancienne_est_retiree(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    premiere = propose(duo, reste, "cushion")
    seconde = propose(duo, question(duo), "deduct", toujours=True)
    assert (seconde["status"], seconde["version"]) == ("ok", 3)
    assert proposition(duo, premiere["proposal_id"])[1] == "withdrawn"
    assert proposition(duo, seconde["proposal_id"]) == ("leftover", "open", "deduct", True, None)
    de_lea = question(duo, duo.lea)
    assert (de_lea["proposed_choice"], de_lea["proposed_always"]) == ("deduct", True)


def test_l_autre_ne_propose_pas_par_dessus_une_proposition_ouverte(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    propose(duo, reste, "cushion")
    assert propose(duo, question(duo), "take", par=duo.lea) == {"status": "proposition_en_cours"}


def test_la_proposition_du_reste_et_une_proposition_de_budget_coexistent(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    duo.admin.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'plan', %s, 1, '[]')",
        (duo.a, duo.place_lea),
    )
    assert propose(duo, reste, "take")["status"] == "ok"


def test_un_reste_decide_ne_se_propose_plus(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    accepte(duo, "take")
    assert propose(duo, reste | {"version": question(duo)["version"]}, "cushion") == {
        "status": "reste_decide"
    }


# ── Répondre, retirer ─────────────────────────────────────────────────────────────────────────────────


def test_seul_l_autre_repond(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    proposee = propose(duo, reste, "take")
    assert repond(duo, proposee["proposal_id"], "accept", par=duo.sam) == {"status": "auteur_ne_repond_pas"}


def test_non_rend_la_question_et_l_auteur_lit_le_refus(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    proposee = propose(duo, reste, "take")
    assert repond(duo, proposee["proposal_id"], "refuse") == {"status": "ok", "state": "refused"}
    assert proposition(duo, proposee["proposal_id"])[1] == "refused"
    de_sam = question(duo, instant=LE_3_DECEMBRE)
    assert (de_sam["state"], de_sam["version"], de_sam["proposal_id"], de_sam["proposer"]) == (
        "to_decide", 3, None, None)  # fmt: skip
    assert (de_sam["proposed_choice"], de_sam["proposed_always"]) == (None, None)
    assert (de_sam["last_refusal"]["choice"], de_sam["last_refusal"]["by"]["is_me"]) == ("take", False)
    assert question(duo, duo.lea, LE_3_DECEMBRE)["last_refusal"]["by"]["is_me"] is True
    assert ligne(duo)[:2] == ("to_decide", None)
    assert repond(duo, proposee["proposal_id"], "refuse")["replayed"] is True


def test_le_non_se_lit_dans_la_bulle_de_l_auteur_puis_la_question_revient_pour_les_deux(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    proposee = propose(duo, reste, "take")
    repond(duo, proposee["proposal_id"], "refuse")
    bulle = etat(duo, duo.sam, LE_3_DECEMBRE)["bubble"]
    assert (bulle["situation"], bulle["proposal_id"]) == ("proposal_refused", proposee["proposal_id"])
    assert etat(duo, duo.lea, LE_3_DECEMBRE)["bubble"]["situation"] == "month_review"

    assert appelle_a(duo.sam, LE_3_DECEMBRE, PREND_ACTE, proposee["proposal_id"]) == {
        "status": "ok",
        "state": "refused",
    }
    bulle = etat(duo, duo.sam, LE_3_DECEMBRE)["bubble"]
    assert (bulle["situation"], bulle["month"]) == ("month_review", "2026-11")


def test_retirer_sa_proposition_rend_la_question(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    proposee = propose(duo, reste, "deduct")
    assert appelle_a(duo.lea, LE_3_DECEMBRE, RETIRE, proposee["proposal_id"]) == {
        "status": "seul_l_auteur_retire"
    }
    assert appelle_a(duo.sam, LE_3_DECEMBRE, RETIRE, proposee["proposal_id"]) == {
        "status": "ok", "state": "withdrawn"}  # fmt: skip
    de_sam = question(duo, instant=LE_3_DECEMBRE)
    assert (de_sam["state"], de_sam["proposal_id"], de_sam["last_refusal"]) == ("to_decide", None, None)
    assert proposition(duo, proposee["proposal_id"])[1] == "withdrawn"


# ── Ce que chaque réponse devient ─────────────────────────────────────────────────────────────────────


def test_le_reprendre_met_les_parts_de_cote_sans_changer_un_virement(duo: Foyers) -> None:
    novembre_valide(duo)
    avant = montants(duo, DECEMBRE)
    accepte(duo, "take")
    assert ligne(duo) == ("decided", "take", None, False, True)
    assert parts_mises_de_cote(duo) == [(1, 3900, 0), (2, 2100, 0)]
    assert (au_coussin(duo), deductions(duo), montants(duo, DECEMBRE)) == ([], [], avant)
    lu = etat(duo, duo.lea, LE_3_DECEMBRE)
    assert (lu["set_aside"]["to_take"], lu["set_aside"]["leftover_to_decide"], lu["set_aside"]["total"]) == (
        euros(6000), euros(0), euros(6000))  # fmt: skip
    assert (lu["leftover"]["state"], lu["leftover"]["choice"]) == ("decided", "take")
    assert (lu["review"]["state"], lu["review"]["reason"]) == ("done", "review")
    courante = question(duo, duo.lea, LE_3_DECEMBRE)
    assert (courante["state"], courante["choice"], courante["proposal_id"]) == ("decided", "take", None)
    assert (courante["proposed_choice"], courante["proposed_always"]) == (None, None)


def test_l_ecart_d_arrondi_va_au_coussin(duo: Foyers) -> None:
    novembre_valide(duo, 6100)
    accepte(duo, "take")
    assert parts_mises_de_cote(duo) == [(1, 3900, 0), (2, 2100, 0)]
    assert au_coussin(duo) == [("2026-11", 100)]
    assert etat(duo, duo.lea, LE_3_DECEMBRE)["set_aside"]["to_take"] == euros(6000)


@pytest.mark.parametrize("choix", ["take", "deduct", "cushion"])
def test_les_centimes_que_le_reste_a_l_euro_ne_rend_pas_vont_au_coussin(duo: Foyers, choix: str) -> None:
    reste = novembre_valide(duo, 6156)
    assert reste["amount"] == euros(6100)
    assert au_coussin(duo) == [("2026-11", 56)]
    rejoue = appelle_a(
        duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE
    )
    assert (rejoue["replayed"], au_coussin(duo)) == (True, [("2026-11", 56)])
    accepte(duo, choix)
    assert au_coussin(duo) == [("2026-11", 56), ("2026-11", 6100 if choix == "cushion" else 100)]


def test_un_reste_sous_l_euro_va_tout_entier_au_coussin_sans_question(duo: Foyers) -> None:
    assert novembre_valide(duo, 45) is None
    assert au_coussin(duo) == [("2026-11", 45)]


def test_le_garder_en_coussin_met_tout_le_reste_au_coussin(duo: Foyers) -> None:
    novembre_valide(duo)
    accepte(duo, "cushion")
    assert ligne(duo) == ("applied", "cushion", None, False, True)
    assert (au_coussin(duo), parts_mises_de_cote(duo), deductions(duo)) == ([("2026-11", 6000)], [], [])
    lu = etat(duo, duo.lea, LE_3_DECEMBRE)
    assert (lu["set_aside"]["total"], lu["leftover"]["state"]) == (euros(0), "none")
    assert question(duo, duo.lea, LE_3_DECEMBRE) is None


def test_le_deduire_baisse_janvier_et_reste_mis_de_cote_jusqu_au_1er(duo: Foyers) -> None:
    novembre_valide(duo, 6100)
    decembre = montants(duo, DECEMBRE)
    proposee = accepte(duo, "deduct")
    assert ligne(duo) == ("decided", "deduct", "2027-01", False, True)
    assert proposition(duo, proposee["proposal_id"])[4] == "2027-01"
    assert deductions(duo) == [(1, 3900, "deduct", True), (2, 2100, "deduct", True)]
    assert au_coussin(duo) == [("2026-11", 100)]
    assert montants(duo, DECEMBRE) == decembre
    assert etat(duo, duo.lea, LE_31_DECEMBRE)["set_aside"]["to_deduct"] == euros(6000)

    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert montants(duo, JANVIER) == [(95100, -3900, 91200), (51200, -2100, 49100)]
    assert etat(duo, duo.lea, LE_2_JANVIER)["set_aside"]["to_deduct"] == euros(0)


@pytest.mark.parametrize("choix", [None, "take", "deduct", "cushion"])
def test_sans_banque_le_reste_reste_sur_le_compte_et_pour_finir_ne_bouge_pas(
    duo: Foyers, choix: str | None
) -> None:
    # Le reste est sur le joint tant qu'on ne l'a ni repris ni fait servir à un virement : à décider, à
    # reprendre, à déduire ou au coussin, « Sur le compte » le porte et « Pour finir » ne change pas.
    commence_avec_les_courses(duo)
    un_mois_avec_un_reste(duo, 6000)
    solde, pour_finir = sans_banque_pour_finir(duo, LE_1ER_DECEMBRE_A_12_H)
    valide = appelle_a(
        duo.sam, LE_1ER_DECEMBRE_A_12_H, "select public.budget_valide_le_point(%s, 1)", NOVEMBRE
    )
    assert valide["status"] == "ok"
    if choix is not None:
        proposee = propose(
            duo, question(duo, instant=LE_1ER_DECEMBRE_A_12_H), choix, instant=LE_1ER_DECEMBRE_A_12_H
        )
        assert (
            repond(duo, proposee["proposal_id"], "accept", instant=LE_1ER_DECEMBRE_A_12_H)["state"]
            == "accepted"
        )
    assert sans_banque_pour_finir(duo, LE_1ER_DECEMBRE_A_12_H) == (solde + 6000, pour_finir)


def test_sans_banque_le_reste_deduit_est_sur_le_compte_jusqu_a_la_fin_du_mois_du_virement_baisse(
    duo: Foyers,
) -> None:
    novembre_valide(duo)
    accepte(duo, "deduct")
    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    fin_decembre, debut_janvier = (
        sans_banque_pour_finir(duo, LE_31_DECEMBRE),
        sans_banque_pour_finir(duo, LE_2_JANVIER),
    )

    # Les 60 € sont sur le joint, mis de côté en décembre, à dépenser en janvier où les virements ont baissé
    # d'autant : sans les lignes de la déduction, le solde perdrait 60 € et janvier aussi.
    duo.admin.execute("delete from public.budget_transfer_deduction where household_id = %s", (duo.a,))
    assert sans_banque_pour_finir(duo, LE_31_DECEMBRE) == (fin_decembre[0] - 6000, fin_decembre[1])
    assert sans_banque_pour_finir(duo, LE_2_JANVIER) == (debut_janvier[0] - 6000, debut_janvier[1] - 6000)


def test_le_deduire_accepte_apres_la_preparation_de_janvier_vise_fevrier(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    ouvre(duo, DECEMBRE, LE_1ER_DECEMBRE_A_0_H)
    proposee = propose(duo, reste, "deduct", instant=LE_28_DECEMBRE)
    assert question(duo, duo.lea, LE_28_DECEMBRE)["deduct_month"] == "2027-01"
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert (
        repond(duo, proposee["proposal_id"], "accept", instant=LE_29_DECEMBRE_A_10_H)["state"] == "accepted"
    )
    assert ligne(duo)[2] == "2027-02"
    assert proposition(duo, proposee["proposal_id"])[4] == "2027-02"
    assert [m[1] for m in montants(duo, JANVIER)] == [0, 0]


def test_un_deduire_dont_le_mois_a_commence_est_applique_au_point_suivant(duo: Foyers) -> None:
    novembre_valide(duo)
    accepte(duo, "deduct")
    assert decembre_avec_un_reste(duo, 100)["status"] == "ok"
    statuts = duo.admin.execute(
        "select status, choice from public.budget_leftover where household_id = %s order by created_at",
        (duo.a,),
    ).fetchall()
    assert statuts == [("applied", "deduct"), ("applied", "cushion")]


# ── « Toujours pareil » ───────────────────────────────────────────────────────────────────────────────


def test_toujours_pareil_accepte_devient_la_regle_et_s_applique_seule_au_point_suivant(duo: Foyers) -> None:
    novembre_valide(duo)
    assert regle(duo) is None
    accepte(duo, "cushion", toujours=True)
    assert regle(duo) == "cushion"
    assert appelle_a(duo.lea, LE_3_DECEMBRE, RESTE)["rule"] == "cushion"

    assert decembre_avec_un_reste(duo, 6000)["status"] == "ok"
    assert ligne(duo) == ("applied", "cushion", None, True, True)
    assert au_coussin(duo) == [("2026-11", 6000), ("2026-12", 6000)]
    assert question(duo, instant=LE_2_JANVIER) is None
    assert etat(duo, duo.lea, LE_2_JANVIER)["review"]["state"] == "done"


def test_la_regle_le_reprendre_met_les_parts_de_cote_sans_question(duo: Foyers) -> None:
    novembre_valide(duo)
    accepte(duo, "take", toujours=True)
    decembre_avec_un_reste(duo, 6000)
    assert ligne(duo) == ("decided", "take", None, True, True)
    assert parts_mises_de_cote(duo) == [(1, 3900, 0), (1, 3900, 0), (2, 2100, 0), (2, 2100, 0)]
    assert au_coussin(duo) == [("2026-12", 3900), ("2026-12", 2100)]
    assert etat(duo, duo.lea, LE_2_JANVIER)["set_aside"]["to_take"] == euros(6000)


def test_un_refus_ne_change_pas_la_regle(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    proposee = propose(duo, reste, "cushion", toujours=True)
    repond(duo, proposee["proposal_id"], "refuse")
    assert regle(duo) is None


def test_la_regle_laisse_la_question_ouverte_et_decide_le_mois_suivant_seul(duo: Foyers) -> None:
    reste = novembre_valide(duo)
    proposee = propose(duo, reste, "take")
    duo.admin.execute(
        "insert into public.budget_setting (household_id, leftover_rule) values (%s, 'cushion')", (duo.a,)
    )
    decembre_avec_un_reste(duo, 6000)
    ouverte = question(duo, instant=LE_2_JANVIER)
    assert (ouverte["state"], ouverte["months"], ouverte["proposal_id"]) == (
        "proposed", ["2026-11"], proposee["proposal_id"])  # fmt: skip
    assert au_coussin(duo) == [("2026-12", 6000)]


# ── L'export ──────────────────────────────────────────────────────────────────────────────────────────


def test_l_export_du_foyer_rend_les_parts_du_reste(duo: Foyers) -> None:
    novembre_valide(duo)
    accepte(duo, "take")
    export = appelle_a(duo.lea, LE_3_DECEMBRE, "select public.export_my_data()")
    assert sorted(p["share_cents"] for p in export["budget_leftover_shares"]) == [2100, 3900]
