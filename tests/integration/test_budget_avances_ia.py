"""Une dépense en liquide ou une avance dite à Popote (0604, spec Budget § 9) : le récapitulatif essaie sans
rien écrire, la validation du bloc note avec l'identifiant du bloc.

Le budget du vecteur (Sam 691 €, Léa 372 €) commence en novembre ; on joue le vendredi 13 novembre, les deux
virements de novembre reçus. Données inventées.
"""

from typing import Any
from uuid import UUID

import pytest
from _budget_etat import VENDREDI_13
from _budget_foyers import Foyers, appelle_a, pose
from _budget_mois import LE_29_A_ZERO_HEURE, prepare
from _fabrique import Fabrique, Personne
from psycopg import errors
from psycopg.types.json import Jsonb
from test_budget_avances import (
    DECEMBRE,
    LE_30_NOVEMBRE,
    charge,
    ligne,
    note,
    novembre,
    operation,
    paye,
    prevus,
)

pytestmark = pytest.mark.integration

novembre = novembre
paye = paye

RECAPITULE = "select public.ia_recapitule_une_avance(%s)"
VALIDE = "select public.ia_valide_le_bloc(%s, %s, %s, %s, '2026-11-13', 'diner')"
TROIS_CHARGES = [
    {"label": "charge 2", "amount_cents": 6000},
    {"label": "Charge 3", "amount_cents": 3000},
    {"label": "CHARGE 4", "amount_cents": 1240},
]


def demande(genre: str = "avance", payer: str = "me", **champs: Any) -> dict[str, Any]:
    return {"genre": genre, "payer": payer, "incurred_on": "2026-11-13", "lines": TROIS_CHARGES} | champs


def recapitule(duo: Foyers, demande_: dict[str, Any], qui: UUID | None = None) -> dict[str, Any]:
    return appelle_a(qui or duo.sam, VENDREDI_13, RECAPITULE, Jsonb(demande_))


def avances_du_foyer(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select id, mode, state from public.budget_advance where household_id = %s order by created_at",
        (duo.a,),
    ).fetchall()


def bloc(duo: Foyers, fabrique: Fabrique, demande_: dict[str, Any]) -> tuple[UUID, UUID]:
    """Le fil de Sam et le bloc que l'outil y aurait posé : la charge est le récapitulatif du serveur."""
    recap = recapitule(duo, demande_)
    assert recap["status"] == "ok"
    return fabrique.fil_et_son_bloc(Personne(duo.sam, duo.a), demande_["genre"], recap)


def valide(duo: Foyers, fil: UUID, bloc_: UUID, action: str = "valider", version: int = 1) -> dict[str, Any]:
    return appelle_a(duo.sam, VENDREDI_13, VALIDE, fil, bloc_, version, action)


# ── le récapitulatif ────────────────────────────────────────────────────────────────────────────────────────


def test_trois_charges_avancees_se_recapitulent_sans_rien_noter(paye: Foyers) -> None:
    recap = recapitule(paye, demande())

    assert {cle: valeur for cle, valeur in recap.items() if cle not in {"payer", "demande"}} == {
        "status": "ok",
        "incurred_on": "2026-11-13",
        "lines": [
            {"label": "Charge 2", "amount_cents": 6000},
            {"label": "Charge 3", "amount_cents": 3000},
            {"label": "Charge 4", "amount_cents": 1240},
        ],
        "total_cents": 10240,
        "state": "confirmed",
        "deduct_month": DECEMBRE,
        "transfer_before_cents": 69100,
        "transfer_after_cents": 58860,
        "carried_cents": None,
    }
    assert recap["payer"]["is_me"] is True
    assert recap["demande"] == {
        "seat_id": str(paye.place_sam),
        "incurred_on": "2026-11-13",
        "lines": [ligne("fixed", charge(paye, f"charge-{rang}"), centimes)
                  for rang, centimes in ((2, 6000), (3, 3000), (4, 1240))],
    }  # fmt: skip
    assert avances_du_foyer(paye) == []
    assert prevus(paye, DECEMBRE) == [69100, 37200]


def test_une_depense_en_liquide_se_recapitule_sur_son_poste(paye: Foyers) -> None:
    recap = recapitule(paye, demande("depense", lines=[{"label": "courses", "amount_cents": 2000}]))

    assert (recap["status"], recap["lines"], recap["deduct_month"]) == (
        "ok",
        [{"label": "Courses", "amount_cents": 2000}],
        DECEMBRE,
    )
    assert (recap["transfer_before_cents"], recap["transfer_after_cents"]) == (69100, 67100)
    assert recap["demande"]["lines"] == [ligne("post", charge(paye, "courses"), 2000)]


def test_l_avance_de_l_autre_attend_sa_confirmation_sans_virement(paye: Foyers) -> None:
    recap = recapitule(paye, demande(payer="other"))

    assert (recap["status"], recap["state"], recap["payer"]["is_me"]) == ("ok", "pending_confirmation", False)
    assert (recap["deduct_month"], recap["transfer_before_cents"], recap["transfer_after_cents"]) == (
        None,
        None,
        None,
    )
    assert recap["demande"]["seat_id"] == str(paye.place_lea)
    assert recap["payer"]["first_name"] == recapitule(paye, demande(), qui=paye.lea)["payer"]["first_name"]


def test_une_avance_plus_grande_que_le_virement_dit_le_report(paye: Foyers) -> None:
    prepare(paye, DECEMBRE, LE_29_A_ZERO_HEURE)
    demande_ = demande(
        "depense", incurred_on="2026-11-30", lines=[{"label": "Courses", "amount_cents": 80000}]
    )

    recap = appelle_a(paye.sam, LE_30_NOVEMBRE, RECAPITULE, Jsonb(demande_))

    assert (recap["transfer_before_cents"], recap["transfer_after_cents"], recap["carried_cents"]) == (
        69100,
        0,
        10900,
    )


def test_une_charge_deja_passee_sur_le_joint_est_nommee_et_rien_ne_se_propose(paye: Foyers) -> None:
    operation(paye, charge(paye, "charge-3"), "fixed", -3000, "2026-11-10", "validated")

    assert recapitule(paye, demande()) == {
        "status": "deja_passee",
        "line": 2,
        "op_date": "2026-11-10",
        "label": "Charge 3",
    }


def test_une_charge_deja_avancee_ce_mois_ci_est_nommee(paye: Foyers) -> None:
    assert (
        note(paye, paye.lea, paye.place_lea, [ligne("fixed", charge(paye, "charge-4"), 1240)])["status"]
        == "ok"
    )

    assert recapitule(paye, demande()) == {"status": "deja_avancee", "line": 3, "label": "Charge 4"}


@pytest.mark.parametrize(
    ("demande_", "attendu"),
    [
        (demande(lines=[{"label": "Gaz", "amount_cents": 100}]), {"status": "charge_inconnue", "line": 1}),
        # Un poste n'est pas une charge fixe : « Courses » ne s'avance pas, il se dépense.
        (demande(lines=[{"label": "Courses", "amount_cents": 100}]),
         {"status": "charge_inconnue", "line": 1}),
        (demande("depense", lines=[{"label": "Charge 2", "amount_cents": 100}]),
         {"status": "charge_inconnue", "line": 1}),
        (demande(lines=[*TROIS_CHARGES[:2], {"label": "Charge 2", "amount_cents": 100}]),
         {"status": "charge_en_double", "line": 3}),
        (demande(incurred_on="2026-12-01"), {"status": "date_invalide"}),
    ],
)  # fmt: skip
def test_ce_que_le_budget_ne_connait_pas_est_refuse(
    paye: Foyers, demande_: dict[str, Any], attendu: dict[str, Any]
) -> None:
    assert recapitule(paye, demande_) == attendu
    assert avances_du_foyer(paye) == []


def test_une_charge_d_une_place_ne_s_avance_pas(paye: Foyers) -> None:
    pose(paye, scope="seat", owner_seat_id=paye.place_sam, label="Mutuelle", natural_key="mutuelle")

    assert recapitule(paye, demande(lines=[{"label": "Mutuelle", "amount_cents": 100}]))["status"] == (
        "charge_inconnue"
    )


@pytest.mark.parametrize(
    "demande_",
    [
        demande(genre="pret"),
        demande(payer=str(UUID(int=1))),
        demande(lines=[]),
        demande(lines=[{"label": "Charge 2", "amount_cents": 0}]),
        demande(lines=[{"label": "Charge 2", "amount_cents": "60"}]),
        demande("depense", lines=[{"label": "Courses", "amount_cents": 100}] * 2),
        demande(incurred_on=None),
    ],
)
def test_une_demande_mal_formee_leve(paye: Foyers, demande_: dict[str, Any]) -> None:
    with pytest.raises(errors.InvalidParameterValue, match="avance_mal_formee"):
        recapitule(paye, demande_)


def test_sans_budget_pose_rien_ne_se_recapitule(duo: Foyers) -> None:
    assert recapitule(duo, demande()) == {"status": "budget_non_pose"}


# ── la validation du bloc ───────────────────────────────────────────────────────────────────────────────────


def test_valider_note_l_avance_une_fois_avec_l_identifiant_du_bloc(paye: Foyers, fabrique: Fabrique) -> None:
    fil, bloc_ = bloc(paye, fabrique, demande())

    premier, rejeu = valide(paye, fil, bloc_), valide(paye, fil, bloc_)

    assert (premier["issue"], premier["replay"], rejeu["issue"], rejeu["replay"]) == (
        "valide",
        False,
        "valide",
        True,
    )
    resultat = premier["bloc"]["resultat"]
    assert (resultat["decision"], resultat["transfer_after_cents"], resultat["carried_cents"]) == (
        "valider",
        58860,
        None,
    )
    assert (resultat["avance"]["id"], resultat["avance"]["mode"], resultat["avance"]["total_cents"]) == (
        str(bloc_),
        "deduct",
        10240,
    )
    assert avances_du_foyer(paye) == [(bloc_, "deduct", "confirmed")]
    assert prevus(paye, DECEMBRE) == [58860, 37200]


def test_rembourser_note_l_avance_sans_toucher_au_virement(paye: Foyers, fabrique: Fabrique) -> None:
    fil, bloc_ = bloc(paye, fabrique, demande())

    rembourse = valide(paye, fil, bloc_, "rembourser")

    assert rembourse["issue"] == "valide"
    resultat = rembourse["bloc"]["resultat"]
    assert (resultat["decision"], resultat["avance"]["mode"], resultat["transfer_after_cents"]) == (
        "rembourser",
        "reimburse",
        None,
    )
    assert avances_du_foyer(paye) == [(bloc_, "reimburse", "confirmed")]
    assert prevus(paye, DECEMBRE) == [69100, 37200]
    assert valide(paye, fil, bloc_, "rembourser")["replay"] is True
    # « Valider » après « Me rembourser plutôt » n'est pas le même appel : le bloc est déjà traité.
    assert valide(paye, fil, bloc_)["issue"] == "bloc_deja_traite"


def test_une_charge_avancee_par_l_autre_depuis_le_bloc_le_laisse_a_abandonner(
    paye: Foyers, fabrique: Fabrique
) -> None:
    fil, bloc_ = bloc(paye, fabrique, demande())
    assert (
        note(paye, paye.lea, paye.place_lea, [ligne("fixed", charge(paye, "charge-3"), 3000)])["status"]
        == "ok"
    )

    refus = valide(paye, fil, bloc_)

    assert (refus["issue"], refus["motif"], refus["ligne"], refus["bloc"]["etat"]) == (
        "avance_refusee",
        "deja_avancee",
        2,
        "attente",
    )
    assert [mode for _, mode, _ in avances_du_foyer(paye)] == ["deduct"]
    assert valide(paye, fil, bloc_, "abandonner")["issue"] == "abandonne"


def test_rembourser_un_autre_genre_de_bloc_ne_fait_rien(paye: Foyers, fabrique: Fabrique) -> None:
    fil, bloc_ = fabrique.fil_et_son_bloc(Personne(paye.sam, paye.a), "charges", {"lines": []})

    refus = valide(paye, fil, bloc_, "rembourser")

    assert (refus["issue"], refus["bloc"]["etat"]) == ("action_hors_liste", "attente")
