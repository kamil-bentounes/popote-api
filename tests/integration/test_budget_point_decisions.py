"""Les décisions du point et sa validation (C9b, spec Budget § 10) : verser plus, ou prendre sur le coussin.

Novembre a coûté 48 € de plus (1 510,40 € dépensés sur 1 462,40 € prévus) ; le point se lit le 1er décembre,
et la clôture de novembre met 0,60 € d'arrondi au coussin.
« Verser plus » : 32 € pour Sam, 17 € pour Léa, sur janvier (décembre est préparé depuis le 29 novembre).
"""

import asyncio
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from _budget_etat import recoit
from _budget_foyers import Foyers, appelle_a
from _budget_mois import admin_a, prepare, transferts
from _budget_point import (
    JANVIER,
    LE_1ER_DECEMBRE_A_7_H,
    LE_1ER_DECEMBRE_A_12_H,
    NOVEMBRE,
    banque,
    commence_avec_les_courses,
    coussin,
    euros,
    lecture,
    les_virements_arrivent,
    lit,
    novembre_a_48_euros_de_plus,
    operation,
    passe_les_charges_fixes,
)
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

DECIDE = "select public.budget_decide_le_manque(%s, %s, %s)"
VALIDE = "select public.budget_valide_le_point(%s, %s)"
REPOND = "select public.budget_repond_a_une_proposition(%s, %s)"
RETIRE = "select public.budget_retire_une_proposition(%s)"
LE_2_DECEMBRE = "2026-12-02 10:00:00+01"
LE_29_DECEMBRE = "2026-12-29 00:00:00+01"
LE_1ER_FEVRIER = "2027-02-01 00:00:00+01"
ARRONDI_DE_NOVEMBRE = 60
# Les parts de chaque mois, à l'euro supérieur, moins ses lignes (le même plan d'un mois à l'autre).
ARRONDI_DES_PARTS = 60


def decide(duo: Foyers, choix: str, version: int = 1, personne: UUID | None = None) -> dict[str, Any]:
    return appelle_a(personne or duo.sam, LE_1ER_DECEMBRE_A_12_H, DECIDE, NOVEMBRE, choix, version)


def valide(
    duo: Foyers, version: int, personne: UUID | None = None, instant: str = LE_1ER_DECEMBRE_A_12_H
) -> dict[str, Any]:
    return appelle_a(personne or duo.sam, instant, VALIDE, NOVEMBRE, version)


def repond(duo: Foyers, proposition: str, reponse: str, personne: UUID | None = None) -> dict[str, Any]:
    return appelle_a(personne or duo.lea, LE_2_DECEMBRE, REPOND, proposition, reponse)


def proposition(duo: Foyers, identifiant: str) -> tuple[Any, ...]:
    ligne = duo.admin.execute(
        "select kind, state, changes, to_char(effective_month, 'YYYY-MM') from public.budget_proposal"
        " where id = %s",
        (identifiant,),
    ).fetchone()
    assert ligne is not None
    return tuple(ligne)


def tires(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select to_char(month, 'YYYY-MM'), delta_cents from public.budget_cushion"
        " where household_id = %s and kind = 'drawn' order by created_at",
        (duo.a,),
    ).fetchall()


def ajustements(duo: Foyers, mois: str) -> list[int]:
    """L'ajustement du virement de chaque place (Sam puis Léa)."""
    return [ligne[3] for ligne in transferts(duo, mois)]


def arrondi_de_janvier_clos(duo: Foyers) -> int:
    """Janvier clos le 1er février : l'écart d'arrondi qu'il met au coussin."""
    with admin_a(duo, LE_1ER_FEVRIER) as curseur:
        curseur.execute("select private.budget_clot_le_mois(%s, %s, %s)", (duo.a, JANVIER, LE_1ER_FEVRIER))
    ligne = duo.admin.execute(
        "select delta_cents from public.budget_cushion"
        " where household_id = %s and month = %s and kind = 'rounding'",
        (duo.a, JANVIER),
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])


# ── Le virement qui manque ────────────────────────────────────────────────────────────────────────────


def test_le_point_attend_le_virement_qui_manque_pour_decider_et_valider(duo: Foyers) -> None:
    courses = commence_avec_les_courses(duo)
    passe_les_charges_fixes(duo)
    operation(duo, -44800, "2026-11-07", genre="post", charge_id=courses)
    recoit(duo, 1, "2026-11-02")

    assert decide(duo, "pay_more") == {"status": "virement_manquant"}
    assert valide(duo, 1) == {"status": "virement_manquant"}
    assert tires(duo) == []

    recoit(duo, 2, "2026-11-04")
    assert decide(duo, "pay_more")["version"] == 2
    assert valide(duo, 2) == {"status": "ok", "replayed": False}


# ── « Verser plus » ───────────────────────────────────────────────────────────────────────────────────


def test_verser_plus_propose_les_parts_a_l_autre_et_rien_ne_bouge_sans_son_accord(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    decision = decide(duo, "pay_more")
    assert (decision["status"], decision["version"]) == ("ok", 2)
    assert proposition(duo, decision["proposal_id"]) == (
        "review",
        "open",
        [{"type": "shortfall", "month": "2026-11", "amount_cents": 4800,
          "shares": [{"seat_id": str(duo.place_sam), "amount_cents": 3200},
                     {"seat_id": str(duo.place_lea), "amount_cents": 1700}]}],
        None,
    )  # fmt: skip
    lue = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H, duo.lea)["decision"]
    assert (lue["choice"], lue["amount"], lue["decided_by"]["is_me"], lue["proposal_state"]) == (
        "pay_more", euros(4800), False, "open")  # fmt: skip
    assert lue["effective_month"] is None

    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [0, 0]


def test_accepte_la_hausse_vise_le_premier_virement_pas_prepare(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    decembre = transferts(duo, "2026-12-01")
    identifiant = decide(duo, "pay_more")["proposal_id"]
    assert repond(duo, identifiant, "accept") == {"status": "ok", "state": "accepted"}
    assert proposition(duo, identifiant)[1:] == ("accepted", proposition(duo, identifiant)[2], "2027-01")
    assert lit(duo, NOVEMBRE, LE_29_DECEMBRE)["decision"]["effective_month"] == "2027-01"

    assert transferts(duo, "2026-12-01") == decembre
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [3200, 1700]


def test_dire_non_a_la_hausse_rend_la_question(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    identifiant = decide(duo, "pay_more")["proposal_id"]
    assert repond(duo, identifiant, "refuse") == {"status": "ok", "state": "refused"}
    point = lit(duo, NOVEMBRE, LE_2_DECEMBRE)
    assert (point["decision"], point["version"]) == (None, 3)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [0, 0]


def test_l_auteur_retire_sa_hausse_et_la_question_revient(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    identifiant = decide(duo, "pay_more")["proposal_id"]
    assert appelle_a(duo.lea, LE_2_DECEMBRE, RETIRE, identifiant)["status"] == "seul_l_auteur_retire"
    assert appelle_a(duo.sam, LE_2_DECEMBRE, RETIRE, identifiant) == {"status": "ok", "state": "withdrawn"}
    assert lit(duo, NOVEMBRE, LE_2_DECEMBRE)["decision"] is None


def test_verser_plus_attend_la_fin_d_une_autre_proposition(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    duo.admin.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'plan', %s, 1, '[]')",
        (duo.a, duo.place_lea),
    )
    assert decide(duo, "pay_more") == {"status": "proposition_en_cours"}
    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)["decision"] is None


def test_redire_verser_plus_ne_rouvre_rien(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    premiere = decide(duo, "pay_more")
    assert decide(duo, "pay_more", 1, duo.lea) == {
        "status": "ok", "version": 2, "proposal_id": premiere["proposal_id"]}  # fmt: skip
    assert duo.admin.execute(
        "select count(*) from public.budget_proposal where household_id = %s", (duo.a,)
    ).fetchone() == (1,)


# ── « Prendre sur le coussin » ────────────────────────────────────────────────────────────────────────


def test_prendre_sur_le_coussin_se_decide_sans_proposition_et_se_tire_a_la_validation(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 5000)
    assert decide(duo, "cover_from_cushion") == {"status": "ok", "version": 2, "proposal_id": None}
    assert tires(duo) == []
    assert duo.admin.execute(
        "select count(*) from public.budget_proposal where household_id = %s", (duo.a,)
    ).fetchone() == (0,)

    assert valide(duo, 2, duo.lea) == {"status": "ok", "replayed": False}
    assert tires(duo) == [("2026-11", -4800)]
    point = lit(duo, NOVEMBRE, LE_2_DECEMBRE, duo.lea)
    assert (point["state"], point["cushion"]["amount_cents"], point["validated_by"]["is_me"]) == (
        "done", 200 + ARRONDI_DE_NOVEMBRE, True)  # fmt: skip
    assert point["decision"]["choice"] == "cover_from_cushion"


def test_le_coussin_perd_le_manque_au_centime_pas_a_l_euro(duo: Foyers) -> None:
    courses = novembre_a_48_euros_de_plus(duo)
    operation(duo, -51, "2026-11-28", genre="post", charge_id=courses)
    coussin(duo, 5000)
    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)["shortfall"] == euros(4900)
    decide(duo, "cover_from_cushion")

    assert valide(duo, 2) == {"status": "ok", "replayed": False}
    assert tires(duo) == [("2026-11", -4851)]
    assert lit(duo, NOVEMBRE, LE_2_DECEMBRE)["cushion"] == euros(5000 + ARRONDI_DE_NOVEMBRE - 4851)


@pytest.mark.parametrize("dans_le_coussin", [0, 4799 - ARRONDI_DE_NOVEMBRE])
def test_le_coussin_qui_ne_couvre_pas_est_refuse(duo: Foyers, dans_le_coussin: int) -> None:
    novembre_a_48_euros_de_plus(duo)
    if dans_le_coussin:
        coussin(duo, dans_le_coussin)
    assert decide(duo, "cover_from_cushion") == {"status": "coussin_insuffisant"}


def test_choisir_le_coussin_retire_la_hausse_proposee(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 4800)
    de_sam = decide(duo, "pay_more")["proposal_id"]
    assert decide(duo, "cover_from_cushion", 2, duo.lea)["status"] == "ok"
    assert proposition(duo, de_sam)[1] == "refused"
    de_lea = decide(duo, "pay_more", 3, duo.lea)["proposal_id"]
    assert decide(duo, "cover_from_cushion", 4, duo.lea)["status"] == "ok"
    assert proposition(duo, de_lea)[1] == "withdrawn"


def test_une_hausse_acceptee_se_change_tant_que_janvier_n_est_pas_prepare(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 4800)
    repond(duo, decide(duo, "pay_more")["proposal_id"], "accept")
    assert decide(duo, "cover_from_cushion", 2)["status"] == "ok"
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [0, 0]


def test_une_hausse_acceptee_ne_change_plus_une_fois_janvier_prepare(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 4800)
    repond(duo, decide(duo, "pay_more")["proposal_id"], "accept")
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert decide(duo, "cover_from_cushion", 2) == {"status": "decision_engagee"}
    assert ajustements(duo, JANVIER) == [3200, 1700]


def test_ce_que_la_hausse_verse_de_plus_que_le_manque_au_centime_entre_au_coussin_quand_son_mois_se_clot(
    duo: Foyers,
) -> None:
    courses = novembre_a_48_euros_de_plus(duo)
    operation(duo, -51, "2026-11-28", genre="post", charge_id=courses)
    repond(duo, decide(duo, "pay_more")["proposal_id"], "accept")
    assert valide(duo, 2) == {"status": "ok", "replayed": False}
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [3200, 1800]
    # 50 € versés pour 48,51 € de manque : 1,49 € vont au coussin, avec l'arrondi des parts du mois.
    assert arrondi_de_janvier_clos(duo) == ARRONDI_DES_PARTS + 149


def test_une_hausse_pas_encore_validee_met_au_coussin_ce_qu_elle_verse_de_plus_que_le_manque_affiche(
    duo: Foyers,
) -> None:
    novembre_a_48_euros_de_plus(duo)
    repond(duo, decide(duo, "pay_more")["proposal_id"], "accept")
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert arrondi_de_janvier_clos(duo) == ARRONDI_DES_PARTS + 3200 + 1700 - 4800


def test_une_hausse_refusee_apres_la_validation_ne_met_rien_de_plus_au_coussin(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    identifiant = decide(duo, "pay_more")["proposal_id"]
    valide(duo, 2)
    repond(duo, identifiant, "refuse")
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert arrondi_de_janvier_clos(duo) == ARRONDI_DES_PARTS


# ── Les gardes ────────────────────────────────────────────────────────────────────────────────────────


def test_une_version_perimee_est_refusee_et_le_meme_choix_ne_change_rien(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 4800)
    assert decide(duo, "cover_from_cushion")["version"] == 2
    assert decide(duo, "cover_from_cushion") == {"status": "ok", "version": 2, "proposal_id": None}
    assert decide(duo, "pay_more") == {"status": "point_perime", "version": 2}
    assert valide(duo, 1) == {"status": "point_perime", "version": 2}


def test_sans_manque_il_n_y_a_rien_a_decider(duo: Foyers) -> None:
    commence_avec_les_courses(duo)
    les_virements_arrivent(duo)
    passe_les_charges_fixes(duo)
    assert decide(duo, "pay_more") == {"status": "pas_de_manque"}
    assert decide(duo, "cover_from_cushion") == {"status": "pas_de_manque"}


def test_un_choix_inconnu_est_refuse(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    assert decide(duo, "pay_less") == {"status": "choix_invalide"}


def test_decider_ouvre_le_point_que_le_calendrier_n_a_pas_encore_ouvert(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 4800)
    assert duo.admin.execute(
        "select count(*) from public.budget_review where household_id = %s", (duo.a,)
    ).fetchone() == (0,)
    decide(duo, "cover_from_cushion")
    ouvert = duo.admin.execute(
        "select r.opened_at is not null, m.closed_at is not null from public.budget_review r"
        " join public.budget_month m on m.household_id = r.household_id and m.month = r.month"
        " where r.household_id = %s",
        (duo.a,),
    ).fetchone()
    assert ouvert == (True, True)


def test_le_point_pas_encore_du_ou_d_un_autre_foyer_ne_se_decide_pas(duo: Foyers, fabrique: Fabrique) -> None:
    novembre_a_48_euros_de_plus(duo)
    joint = banque(duo)
    lecture(duo, joint, "2026-11-30 21:00:00+01")
    assert appelle_a(duo.sam, LE_1ER_DECEMBRE_A_7_H, DECIDE, NOVEMBRE, "pay_more", 1) == {
        "status": "point_pas_encore_du"
    }
    assert appelle_a(duo.sam, LE_1ER_DECEMBRE_A_7_H, VALIDE, NOVEMBRE, 1) == {"status": "point_pas_encore_du"}
    ailleurs = fabrique.personne(fabrique.foyer()).id
    assert decide(duo, "pay_more", 1, ailleurs) == {"status": "aucune_place"}
    assert valide(duo, 1, ailleurs) == {"status": "aucune_place"}
    assert duo.admin.execute(
        "select count(*) from public.budget_review where household_id = %s", (duo.a,)
    ).fetchone() == (0,)


# ── Valider ───────────────────────────────────────────────────────────────────────────────────────────


def test_valider_sans_decision_fige_de_quand_datent_les_chiffres(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    joint = banque(duo)
    lecture(duo, joint, "2026-12-01 06:10:00+01")
    assert valide(duo, 1) == {"status": "ok", "replayed": False}
    lecture(duo, joint, "2026-12-02 06:10:00+01")
    point = lit(duo, NOVEMBRE, LE_2_DECEMBRE)
    assert (point["state"], point["decision"]) == ("done", None)
    assert datetime.fromisoformat(point["figures_read_at"]) == datetime.fromisoformat(
        "2026-12-01 06:10:00+01"
    )
    assert valide(duo, 1) == {"status": "ok", "replayed": True}
    assert decide(duo, "pay_more", 2) == {"status": "point_valide"}


def test_une_decision_prise_sur_d_autres_chiffres_se_redemande(duo: Foyers) -> None:
    courses = novembre_a_48_euros_de_plus(duo)
    coussin(duo, 6000)
    decide(duo, "cover_from_cushion")
    operation(duo, -1000, "2026-11-28", genre="post", charge_id=courses)
    assert valide(duo, 2) == {"status": "decision_perimee"}
    assert tires(duo) == []
    assert decide(duo, "cover_from_cushion", 2)["version"] == 3
    assert valide(duo, 3)["status"] == "ok"
    assert tires(duo) == [("2026-11", -5800)]


def test_un_manque_disparu_fait_tomber_la_decision_a_la_validation(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    identifiant = decide(duo, "pay_more")["proposal_id"]
    duo.admin.execute(
        "update public.budget_operation set amount_cents = -10000"
        " where household_id = %s and op_date = '2026-11-21'",
        (duo.a,),
    )
    assert valide(duo, 2) == {"status": "ok", "replayed": False}
    assert proposition(duo, identifiant)[1] == "withdrawn"
    point = lit(duo, NOVEMBRE, LE_2_DECEMBRE)
    assert (point["state"], point["decision"]) == ("done", None)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [0, 0]


def test_une_hausse_deja_demandee_se_valide_meme_si_le_manque_a_change(duo: Foyers) -> None:
    courses = novembre_a_48_euros_de_plus(duo)
    repond(duo, decide(duo, "pay_more")["proposal_id"], "accept")
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    operation(duo, -1000, "2026-11-28", genre="post", charge_id=courses)
    assert valide(duo, 2, instant=LE_29_DECEMBRE) == {"status": "ok", "replayed": False}
    decision = lit(duo, NOVEMBRE, LE_29_DECEMBRE)["decision"]
    assert (decision["choice"], decision["amount"], decision["proposal_state"]) == (
        "pay_more", euros(4800), "accepted")  # fmt: skip
    assert ajustements(duo, JANVIER) == [3200, 1700]


def test_le_coussin_entame_depuis_la_decision_refuse_la_validation(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 4800)
    decide(duo, "cover_from_cushion")
    with admin_a(duo, LE_1ER_DECEMBRE_A_12_H) as curseur:
        curseur.execute(
            "insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)"
            " values (%s, %s, 'drawn', -100, gen_random_uuid())",
            (duo.a, NOVEMBRE),
        )
    assert valide(duo, 2) == {"status": "coussin_insuffisant"}
    assert lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)["state"] == "due"


def test_le_point_se_valide_sans_attendre_l_accord_sur_la_hausse(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    identifiant = decide(duo, "pay_more")["proposal_id"]
    assert valide(duo, 2)["status"] == "ok"
    assert appelle_a(duo.sam, LE_2_DECEMBRE, RETIRE, identifiant) == {"status": "point_valide"}
    assert repond(duo, identifiant, "accept") == {"status": "ok", "state": "accepted"}
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [3200, 1700]


def test_dire_non_apres_la_validation_sans_coussin_qui_couvre_garde_la_decision_sans_rien_changer(
    duo: Foyers,
) -> None:
    novembre_a_48_euros_de_plus(duo)
    identifiant = decide(duo, "pay_more")["proposal_id"]
    valide(duo, 2)
    assert repond(duo, identifiant, "refuse") == {"status": "ok", "state": "refused"}
    decision = lit(duo, NOVEMBRE, LE_2_DECEMBRE)["decision"]
    assert (decision["choice"], decision["proposal_state"]) == ("pay_more", "refused")
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [0, 0]


def test_dire_non_apres_la_validation_prend_le_manque_sur_le_coussin_qui_le_couvre(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 4800)
    identifiant = decide(duo, "pay_more")["proposal_id"]
    valide(duo, 2)
    assert repond(duo, identifiant, "refuse") == {"status": "ok", "state": "refused"}
    assert proposition(duo, identifiant)[1] == "refused"
    point = lit(duo, NOVEMBRE, LE_2_DECEMBRE)
    assert (point["decision"]["choice"], point["decision"]["amount"], point["decision"]["decided_by"]) == (
        "cover_from_cushion", euros(4800), None)  # fmt: skip
    assert point["cushion"] == euros(ARRONDI_DE_NOVEMBRE)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ajustements(duo, JANVIER) == [0, 0]


def test_deux_validations_en_meme_temps_ne_tirent_le_coussin_qu_une_fois(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    coussin(duo, 9600)
    decide(duo, "cover_from_cushion")

    async def deux() -> list[dict[str, Any]]:
        return list(await asyncio.gather(
            *(asyncio.to_thread(appelle_a, personne, LE_1ER_DECEMBRE_A_12_H, VALIDE, NOVEMBRE, 2)
              for personne in (duo.sam, duo.lea))))  # fmt: skip

    resultats = asyncio.run(deux())
    assert sorted(r["replayed"] for r in resultats) == [False, True]
    assert tires(duo) == [("2026-11", -4800)]
