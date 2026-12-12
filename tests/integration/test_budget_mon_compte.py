"""« Mon compte » (0217) : la lecture par thème du perso d'une place, lisible des deux membres, rien du joint.

Le banc est celui de `_budget_perso`. Sam a, en plus, une assurance à l'année qui tombe ce mois-ci et
une mutuelle au trimestre qui n'y tombe pas.
"""

from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_foyers import pose
from _budget_perso import Perso, corrige, lis, valide

pytestmark = pytest.mark.integration

MON_COMPTE = "select public.budget_mon_compte(%s, %s)"


def montant(centimes: int) -> dict[str, Any]:
    return {"amount_cents": centimes, "currency": "EUR"}


def theme(numero: int, prevu: int, depense: int) -> dict[str, Any]:
    return {
        "theme": numero, "planned": montant(prevu), "spent": montant(depense),
        "remaining": montant(max(prevu - depense, 0)), "over_by": montant(max(depense - prevu, 0)),
    }  # fmt: skip


def mon_compte(p: Perso, qui: UUID, place: UUID | None, mois: date | None = None) -> Any:
    p.scene.moi(qui)
    return p.scene.appel(MON_COMPTE, place, mois)


def charges_de_sam(p: Perso) -> tuple[UUID, UUID]:
    """L'assurance tombe le mois du banc (240 € l'an, 20 € par mois) ; la mutuelle, le mois d'après."""
    f, a_sam = p.scene.f, {"scope": "seat", "owner_seat_id": p.scene.f.place_sam}
    assurance = pose(
        f, label="Assurance moto", amount_cents=24000, period="year", due_month=p.mois.month, theme=6,
        natural_key="assurance", **a_sam,
    )  # fmt: skip
    mutuelle = pose(
        f, label="Mutuelle", amount_cents=9000, period="quarter", due_month=p.mois.month % 12 + 1, theme=5,
        natural_key="mutuelle", **a_sam,
    )  # fmt: skip
    return assurance, mutuelle


def nomme(p: Perso) -> None:
    for qui, prenom in ((p.scene.f.sam, "Sam"), (p.scene.f.lea, "Léa")):
        p.scene.cx.execute("reset role")
        p.scene.cx.execute("update public.user_profile set display_name = %s where id = %s", (prenom, qui))


def test_mon_compte_dit_par_theme_le_prevu_le_depense_le_reste_et_le_depasse(perso: Perso) -> None:
    f = perso.scene.f
    nomme(perso)
    assurance, _ = charges_de_sam(perso)
    _salle, resto, brasserie, zara, _pharmacie, avoir = lis(
        perso, perso.sam,
        (perso.jour(1), -2990, "PRLV GYMNASE CLUB"), (perso.jour(1), -3200, "BRASSERIE DU PORT"),
        (perso.jour(1), -4000, "LE COMPTOIR 12"), (perso.jour(1), -4000, "ZARA 1234"),
        (perso.jour(1), -1800, "PHARMACIE DU CENTRE"), (perso.jour(1), 1500, "AVOIR ZARA"),
    )  # fmt: skip
    assert corrige(perso, f.sam, brasserie, "post", perso.restos)["status"] == "ok"
    assert corrige(perso, f.sam, avoir, "unplanned", None)["status"] == "ok"
    assert valide(perso, f.sam, resto, brasserie, zara, avoir) == ["validated"] * 4
    # Ce que Léa range sur son perso n'est jamais à Sam.
    (chez_lea,) = lis(perso, perso.lea, (perso.jour(1), -2500, "BRASSERIE DU PORT"))
    assert valide(perso, f.lea, chez_lea) == ["validated"]

    compte = mon_compte(perso, f.sam, f.place_sam)

    assert compte["status"] == "ok"
    assert (compte["month"], compte["owner"], compte["can_manage"]) == (
        perso.mois.isoformat()[:7], {"first_name": "Sam", "is_me": True}, True,
    )  # fmt: skip
    # Restos : 60 € prévus, 72 € validés ; la salle, vue mais pas validée, n'est pas encore dépensée.
    assert compte["themes"] == [theme(2, 2990, 0), theme(4, 6000, 7200), theme(5, 3000, 0), theme(6, 2000, 0)]
    # Attendue : l'assurance annuelle de ce mois ; ni la salle (déjà vue), ni la mutuelle (le mois prochain).
    assert compte["expected_fixed"] == [
        {"charge_id": str(assurance), "name": "Assurance moto", "amount": montant(24000), "period": "year"}
    ]
    # « Pas prévu » : les validées sans charge, l'avoir en moins ; la pharmacie, pas validée, attend.
    assert compte["unplanned"] == {"total": montant(2500), "count": 2}


def test_l_autre_lit_mon_compte_sans_pouvoir_le_gerer(perso: Perso) -> None:
    f = perso.scene.f
    nomme(perso)
    (zara,) = lis(perso, perso.sam, (perso.jour(1), -4000, "ZARA 1234"))
    assert valide(perso, f.sam, zara) == ["validated"]

    de_sam, par_lea = mon_compte(perso, f.sam, f.place_sam), mon_compte(perso, f.lea, f.place_sam)

    assert (par_lea["owner"], par_lea["can_manage"]) == ({"first_name": "Sam", "is_me": False}, False)
    assert {k: v for k, v in par_lea.items() if k not in ("owner", "can_manage")} == {
        k: v for k, v in de_sam.items() if k not in ("owner", "can_manage")
    }


def test_une_place_d_ailleurs_ou_inconnue_ne_se_lit_pas(perso: Perso) -> None:
    f = perso.scene.f
    assert mon_compte(perso, f.eve, f.place_sam) == {"status": "place_inconnue"}
    assert mon_compte(perso, f.sam, f.place_eve) == {"status": "place_inconnue"}
    assert mon_compte(perso, f.sam, uuid4()) == {"status": "place_inconnue"}
    assert mon_compte(perso, f.sam, None) == {"status": "place_inconnue"}


def test_le_joint_ne_change_rien_a_mon_compte(perso: Perso) -> None:
    f = perso.scene.f
    (zara,) = lis(perso, perso.sam, (perso.jour(1), -4000, "ZARA 1234"))
    assert valide(perso, f.sam, zara) == ["validated"]
    avant = mon_compte(perso, f.sam, f.place_sam)

    perso.scene.cx.execute("reset role")
    pose(f, label="Box internet", amount_cents=3999, theme=2, natural_key="box")
    du_joint = lis(
        perso, perso.joint, (perso.jour(1), -4520, "CB CARREFOUR"), (perso.jour(1), -6900, "PRLV EDF")
    )
    assert valide(perso, f.sam, *du_joint) == ["validated"] * 2

    assert mon_compte(perso, f.sam, f.place_sam) == avant


def test_une_charge_dite_par_l_autre_pour_ma_place_monte_mon_prevu(perso: Perso) -> None:
    f = perso.scene.f
    perso.scene.moi(f.lea)
    pose_ = perso.scene.appel(
        "select public.budget_pose_une_charge(%s, 'seat', %s, 'Cinéma', null, 4::smallint, 1500, 'month',"
        " null, 'post')",
        uuid4(), f.place_sam,
    )  # fmt: skip
    assert pose_["status"] == "ok", pose_
    assert theme(4, 7500, 0) in mon_compte(perso, f.sam, f.place_sam)["themes"]


def test_un_mois_passe_se_lit_par_la_date_des_operations(perso: Perso) -> None:
    f = perso.scene.f
    (zara,) = lis(perso, perso.sam, (perso.jour(1), -4000, "ZARA 1234"))
    assert valide(perso, f.sam, zara) == ["validated"]
    suivant = (perso.mois + timedelta(days=32)).replace(day=1)
    plus_tard = perso.instant + timedelta(days=33)
    perso.scene.cx.execute("select set_config('popote.maintenant', %s, true)", (plus_tard.isoformat(),))
    perso.scene.cx.execute("reset role")
    perso.scene.cx.execute(
        "insert into public.budget_operation (household_id, scope, owner_person_id, op_date, amount_cents,"
        " label, dedupe_key, state, label_kind, counted_month, validated_at, validated_by)"
        " values (%s, 'personal', %s, %s, -2500, 'FNAC', %s, 'validated', 'unplanned', %s, now(), %s)",
        (f.a, f.sam, suivant + timedelta(days=2), uuid4().bytes * 2, suivant, f.sam),
    )

    passe = mon_compte(perso, f.sam, f.place_sam, perso.mois)
    assert (passe["month"], passe["unplanned"]) == (
        perso.mois.isoformat()[:7], {"total": montant(4000), "count": 1},
    )  # fmt: skip
    courant = mon_compte(perso, f.sam, f.place_sam)
    assert (courant["month"], courant["unplanned"]) == (
        suivant.isoformat()[:7], {"total": montant(2500), "count": 1},
    )  # fmt: skip


def test_chaque_compte_perso_dit_sa_lecture_et_son_accord(perso: Perso) -> None:
    f = perso.scene.f
    lis(perso, perso.sam, (perso.jour(1), -4000, "ZARA 1234"))
    ligne = perso.scene.un(
        "select last_ok_read_at from public.budget_bank_connection where id = %s", perso.sam[0]
    )
    assert ligne is not None
    lue_le: datetime = ligne[0]

    (compte,) = mon_compte(perso, f.sam, f.place_sam)["accounts"]
    assert [compte[k] for k in ("id", "bank_name", "last4", "consent_state", "read_state")] == [
        str(perso.sam[1]), "Caisse d'exemple 01", "0002", "connected", "fresh",
    ]  # fmt: skip
    assert datetime.fromisoformat(compte["last_ok_read_at"]) == lue_le
    assert mon_compte(perso, f.sam, f.place_lea)["accounts"][0]["read_state"] == "none"

    perso.scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)", ((lue_le + timedelta(hours=25)).isoformat(),)
    )
    assert mon_compte(perso, f.lea, f.place_sam)["accounts"][0]["read_state"] == "stale"
    perso.scene.cx.execute("reset role")
    perso.scene.cx.execute(
        "update public.budget_bank_connection set state = 'revoked', revoked_at = now() where id = %s",
        (perso.sam[0],),
    )
    assert mon_compte(perso, f.sam, f.place_sam)["accounts"] == []
