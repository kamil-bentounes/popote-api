"""Les gestes sur un virement par l'API : « C'est fait », « Pas encore fait », « Lui rappeler »."""

from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_http import Acteur, Monde
from test_budget_etat_http import ETAT, budget_pose_et_accepte

pytestmark = pytest.mark.integration

TRANSFERS = "/api/v1/budget/transfers"


async def virements_prepares(monde: Monde) -> dict[str, UUID]:
    """Le premier mois de virements est préparé : l'identifiant du virement de Sam et celui de Léa."""
    await budget_pose_et_accepte(monde)
    admin = monde.fabrique.admin
    foyer, debut = admin.execute(
        "select household_id, transfers_from from public.budget_plan where household_id ="
        " (select household_id from public.user_profile where id = %s)",
        (monde.sam.id,),
    ).fetchone()  # type: ignore[misc]
    avant = debut - timedelta(days=2)
    with admin.transaction():
        admin.execute(
            "select private.budget_prepare_les_virements(%s, %s, %s::timestamptz)",
            (foyer, debut, f"{avant.isoformat()} 12:00:00+01"),
        )
    lignes = admin.execute(
        "select p.id, t.id from public.budget_transfer t join public.user_profile p on p.id = any("
        " select person_id from public.budget_seat where id = t.seat_id) where t.household_id = %s",
        (foyer,),
    ).fetchall()
    assert len(lignes) == 2
    return {str(personne): virement for personne, virement in lignes}


async def version_de(monde: Monde, virement: UUID) -> int:
    ligne = monde.fabrique.admin.execute(
        "select version from public.budget_transfer where id = %s", (virement,)
    )
    return int(ligne.fetchone()[0])  # type: ignore[index]


async def test_annoncer_puis_retirer_son_virement(monde: Monde) -> None:
    ids = await virements_prepares(monde)
    de_sam = ids[str(monde.sam.id)]
    version = await version_de(monde, de_sam)
    reponse = await monde.sam.ecrit(
        "POST", f"{TRANSFERS}/{de_sam}/declarations", {"transfer_version": version}
    )
    assert reponse.status_code == 201
    corps: dict[str, Any] = reponse.json()
    assert corps["outcome"] == "done"
    assert (corps["transfer"]["id"], corps["transfer"]["state"]) == (str(de_sam), "announced")
    assert corps["transfer"]["announced_at"] is not None

    rejeu = await monde.sam.ecrit("POST", f"{TRANSFERS}/{de_sam}/declarations", {"transfer_version": version})
    assert (rejeu.status_code, rejeu.json()["outcome"]) == (200, "already_done")

    retire = await monde.sam.ecrit(
        "POST", f"{TRANSFERS}/{de_sam}/retractions", {"transfer_version": version + 1}
    )
    assert (retire.status_code, retire.json()["transfer"]["announced_at"]) == (201, None)
    assert retire.json()["transfer"]["state"] != "announced"


async def test_l_etat_du_budget_dit_le_virement_annonce(monde: Monde) -> None:
    ids = await virements_prepares(monde)
    de_sam = ids[str(monde.sam.id)]
    await monde.sam.ecrit(
        "POST", f"{TRANSFERS}/{de_sam}/declarations", {"transfer_version": await version_de(monde, de_sam)}
    )
    etat = (await monde.lea.lit("/api/v1/me/budget")).json()
    de_lui = [v for v in etat["next_transfers"] + etat["transfers"] if v["id"] == str(de_sam)]
    assert de_lui
    assert all(v["state"] == "announced" and v["person"]["is_me"] is False for v in de_lui)


async def test_une_version_perimee_ou_le_virement_de_l_autre_sont_refuses(monde: Monde) -> None:
    ids = await virements_prepares(monde)
    de_sam, de_lea = ids[str(monde.sam.id)], ids[str(monde.lea.id)]
    perime = await monde.sam.ecrit(
        "POST",
        f"{TRANSFERS}/{de_sam}/declarations",
        {"transfer_version": await version_de(monde, de_sam) + 5},
    )
    assert (perime.status_code, perime.json()["code"]) == (409, "virement_perime")
    de_l_autre = await monde.sam.ecrit(
        "POST", f"{TRANSFERS}/{de_lea}/declarations", {"transfer_version": await version_de(monde, de_lea)}
    )
    assert (de_l_autre.status_code, de_l_autre.json()["code"]) == (404, "virement_introuvable")
    autre_foyer = await monde.eve.ecrit("POST", f"{TRANSFERS}/{de_sam}/declarations", {"transfer_version": 1})
    assert (autre_foyer.status_code, autre_foyer.json()["code"]) == (404, "virement_introuvable")


async def test_le_corps_est_ferme(monde: Monde) -> None:
    ids = await virements_prepares(monde)
    de_sam = ids[str(monde.sam.id)]
    for corps in (
        {},
        {"transfer_version": 0},
        {"transfer_version": "x"},
        {"transfer_version": 1, "extra": 1},
    ):
        reponse = await monde.sam.ecrit("POST", f"{TRANSFERS}/{de_sam}/declarations", corps)
        assert reponse.status_code == 422


async def test_lui_rappeler_une_fois_par_jour_avec_retry_after(monde: Monde) -> None:
    ids = await virements_prepares(monde)
    de_lea = ids[str(monde.lea.id)]
    premier = await monde.sam.ecrit("POST", f"{TRANSFERS}/{de_lea}/reminders")
    assert premier.status_code == 201
    assert date.fromisoformat(premier.json()["reminded_on"])
    assert "amount" not in premier.text
    deuxieme = await monde.sam.ecrit("POST", f"{TRANSFERS}/{de_lea}/reminders")
    assert (deuxieme.status_code, deuxieme.json()["code"]) == (429, "rappel_deja_envoye")
    assert 1 <= int(deuxieme.headers["retry-after"]) <= 86400


async def test_on_ne_se_rappelle_pas_son_propre_virement(monde: Monde) -> None:
    ids = await virements_prepares(monde)
    soi = await monde.sam.ecrit("POST", f"{TRANSFERS}/{ids[str(monde.sam.id)]}/reminders")
    assert (soi.status_code, soi.json()["code"]) == (403, "rappel_de_soi")
    inconnu = await monde.sam.ecrit("POST", f"{TRANSFERS}/{uuid4()}/reminders")
    assert (inconnu.status_code, inconnu.json()["code"]) == (404, "virement_introuvable")


async def test_c_est_le_tien_se_repond_depuis_l_etat_du_budget(monde: Monde) -> None:
    """Deux virements du même montant, un crédit que rien ne départage : B1 donne le crédit et la place."""
    ids = await virements_prepares(monde)
    admin = monde.fabrique.admin
    (foyer, debut, de_sam, de_lea) = admin.execute(
        "select t.household_id, t.month, t.amount_cents,"
        " (select l.amount_cents from public.budget_transfer l where l.id = %s)"
        " from public.budget_transfer t where t.id = %s",
        (ids[str(monde.lea.id)], ids[str(monde.sam.id)]),
    ).fetchone()  # type: ignore[misc]
    with admin.transaction():
        admin.execute("select private.budget_autorise('reception', true)")
        admin.execute(
            "update public.budget_transfer set received_cents = %s where id = %s",
            (de_sam - de_lea, ids[str(monde.sam.id)]),
        )
    credit = admin.execute(
        "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key, state)"
        " values (%s, %s, %s, 'VIREMENT RECU', %s, 'to_tell') returning id",
        (foyer, debut, de_lea, uuid4().bytes * 2),
    ).fetchone()[0]  # type: ignore[index]
    admin.execute("select private.budget_apres_une_lecture(%s, null, %s::uuid[])", (foyer, [credit]))

    async def le_mien(acteur: Acteur) -> dict[str, Any]:
        etat = (await acteur.lit(ETAT)).json()
        [mien] = [v for v in etat["transfers"] + etat["next_transfers"] if v["id"] in map(str, ids.values())
                  and v["person"]["is_me"]]  # fmt: skip
        return mien  # type: ignore[no-any-return]

    a_dire = await le_mien(monde.sam)
    assert (a_dire["state"], a_dire["seat_id"]) == ("tied", str(await monde.sam.ma_place()))
    [a_departager] = a_dire["tied_credits"]
    assert a_departager == {"operation_id": str(credit), "date": debut.isoformat(), "my_answer": None}
    attribution = f"/api/v1/budget/operations/{a_departager['operation_id']}/transfer-attributions"

    assert (await monde.sam.ecrit("POST", attribution, {"seat_id": None})).json()["outcome"] == "waiting"
    assert (await le_mien(monde.sam))["tied_credits"][0]["my_answer"] == "not_mine"
    de_lea_lu = await le_mien(monde.lea)
    assert de_lea_lu["tied_credits"][0]["my_answer"] is None

    reponse = await monde.lea.ecrit("POST", attribution, {"seat_id": de_lea_lu["seat_id"]})
    assert reponse.json()["outcome"] == "attributed"
    recu = await le_mien(monde.lea)
    assert (recu["state"], recu["tied_credits"]) == ("received", [])
