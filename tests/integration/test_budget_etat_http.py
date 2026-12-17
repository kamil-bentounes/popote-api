"""`GET /me/budget` : l'état du Budget en une lecture. Sam et Léa ont un foyer ; Eve, un autre."""

import json
import re
from typing import Any

import pytest
from _budget_http import CHARGES, Acteur, Monde, charge, revenu, si_match
from _client import cookie
from _fabrique import Personne
from test_accepte_invitation_base import Acceptation
from test_budget_propositions_http import ACCORD, PARTAGE, SEATS, VALIDATIONS

pytestmark = pytest.mark.integration

ETAT = "/api/v1/me/budget"
TODAY = "/api/v1/me/today"
CODE = re.compile(r"^[a-z][a-z_]*$")
JOUR_OU_MOIS = re.compile(r"^\d{4}-\d{2}(-\d{2})?")
PRENOM = re.compile(r"^personne-[0-9a-f]{6}$")
UUID = re.compile(r"^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$")
DONNEES = {"Sam", "Léa", "Électricité", "Loyer"}


async def budget_pose_et_accepte(monde: Monde) -> None:
    for place, montant in ((await monde.sam.ma_place(), 260000), (await monde.sam.sa_place(), 140000)):
        corps = revenu(montant)
        reponse = await monde.sam.ecrit(
            "PUT", f"{SEATS}/{place}/income", corps, **si_match(await monde.sam.brouillon())
        )
        assert reponse.status_code == 200
    for libelle, montant in (("Loyer", 90000), ("Électricité", 16240)):
        corps = charge(label=libelle, code=None, amount={"amount_cents": montant, "currency": "EUR"})
        assert (await monde.sam.pose(corps)).status_code == 201
    partage = await monde.sam.ecrit(
        "PUT", PARTAGE, {"rule": "income"}, **si_match(await monde.sam.brouillon())
    )
    assert partage.status_code == 200
    version = (await monde.sam.brouillon())["plan_version"]
    assert (await monde.sam.ecrit("POST", VALIDATIONS, {"plan_version": version})).status_code == 201
    assert (await monde.lea.ecrit("POST", ACCORD, {"plan_version": version})).status_code == 201


def _est(motif: set[str] | re.Pattern[str], chaine: str) -> bool:
    return chaine in motif if isinstance(motif, set) else motif.match(chaine) is not None


def chaines(valeur: Any) -> list[str]:
    if isinstance(valeur, str):
        return [valeur]
    if isinstance(valeur, dict):
        return [c for v in valeur.values() for c in chaines(v)]
    if isinstance(valeur, list):
        return [c for v in valeur for c in chaines(v)]
    return []


async def test_un_budget_pas_commence_se_lit_sans_bulle(monde: Monde) -> None:
    reponse = await monde.sam.lit(ETAT)
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    corps = reponse.json()
    assert (corps["setup"]["state"], corps["bubble"], corps["to_finish"], corps["tile"]) == (
        "not_posed", None, None, {"state": "not_set"})  # fmt: skip


async def test_un_budget_pose_se_lit_des_deux_cotes_la_personne_d_abord(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    sam, lea = (await monde.sam.lit(ETAT)).json(), (await monde.lea.lit(ETAT)).json()
    assert sam["setup"]["state"] == lea["setup"]["state"] == "posed"
    assert (sam["my_share"]["state"], lea["my_share"]["state"]) == ("accepted", "accepted")
    assert [t["person"]["is_me"] for t in sam["next_transfers"]] == [True, False]
    assert [t["person"]["is_me"] for t in lea["next_transfers"]] == [True, False]
    assert lea["partner"]["joined"] is True


async def test_aucune_chaine_n_est_un_texte_redige(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    corps = (await monde.sam.lit(ETAT)).json()
    connues = (DONNEES, CODE, JOUR_OU_MOIS, UUID, PRENOM)
    inattendues = [c for c in chaines(corps) if c != "EUR" and not any(_est(motif, c) for motif in connues)]
    assert inattendues == [], inattendues
    assert "highlight" not in json.dumps(corps)


async def test_la_lecture_se_fait_en_une_requete_conditionnelle(monde: Monde) -> None:
    premiere = await monde.sam.lit(ETAT)
    etiquette = premiere.headers["etag"]
    assert etiquette.startswith('"')
    suite = await monde.sam.client.get(ETAT, headers=monde.sam.cookies | {"If-None-Match": etiquette})
    assert (suite.status_code, suite.content) == (304, b"")
    assert suite.headers["etag"] == etiquette


async def test_sans_foyer_la_lecture_est_refusee(monde: Monde) -> None:
    reponse = await monde.orpheline.lit(ETAT)
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_les_ecritures_d_un_budget_pose_disent_si_une_proposition_attend(monde: Monde) -> None:
    await budget_pose_et_accepte(monde)
    place = await monde.lea.ma_place()
    ecrit = await monde.lea.ecrit(
        "PUT", f"{SEATS}/{place}/income", revenu(0), **si_match(await monde.lea.brouillon())
    )
    assert ecrit.status_code == 200
    assert ecrit.json()["auto_accepted"] is False and ecrit.json()["proposal_id"] is not None
    sam = (await monde.sam.lit(ETAT)).json()
    assert sam["pending_for_me"]["proposal"]["id"] == ecrit.json()["proposal_id"]
    assert sam["bubble"]["situation"] == "plan_change_to_answer"
    pose = await monde.lea.ecrit(
        "POST", CHARGES, charge(label="Eau", code=None, scope="seat", owner_seat_id=str(place))
    )
    assert pose.status_code == 201
    assert (pose.json()["auto_accepted"], pose.json()["proposal_id"]) == (False, None)


async def test_au_retour_d_un_membre_le_budget_en_pause_se_lit_a_reposer_des_deux_cotes(monde: Monde) -> None:
    """§ 11.5 : le membre revenu lit « à reposer » dès sa première lecture, sans attendre que l'autre ouvre
    la mise en place, seule à lier les places jusqu'ici."""
    await budget_pose_et_accepte(monde)
    admin = monde.fabrique.admin
    ligne = admin.execute(
        "select household_id from public.user_profile where id = %s", (monde.sam.id,)
    ).fetchone()
    assert ligne is not None
    admin.execute("select private.budget_apres_un_depart(%s)", (monde.lea.id,))
    admin.execute("delete from public.user_profile where id = %s", (monde.lea.id,))
    assert (await monde.sam.lit(ETAT)).json()["setup"]["state"] == "paused"
    revenue = monde.fabrique.personne(ligne[0]).id
    lea = Acteur(revenue, monde.sam.client, cookie(monde.fabrique.session(revenue)))

    elle, lui = (await lea.lit(ETAT)).json(), (await monde.sam.lit(ETAT)).json()

    assert elle["setup"]["state"] == lui["setup"]["state"] == "drafting"
    assert elle["tile"] == lui["tile"] == {"state": "not_set"}


async def test_un_membre_revenu_par_une_invitation_trouve_la_tuile_d_aujourd_hui_a_reposer(
    monde: Monde,
) -> None:
    """§ 11.5 (verif-banc T3-36) : la tuile d'« Aujourd'hui » ne lie personne ; c'est l'acceptation de
    l'invitation qui lie le membre revenu à sa place, avant que l'un ou l'autre n'ouvre le Budget."""
    await budget_pose_et_accepte(monde)
    admin = monde.fabrique.admin
    ligne = admin.execute(
        "select household_id from public.user_profile where id = %s", (monde.sam.id,)
    ).fetchone()
    assert ligne is not None
    admin.execute("select private.budget_apres_un_depart(%s)", (monde.lea.id,))
    admin.execute("delete from public.user_profile where id = %s", (monde.lea.id,))
    compte = monde.fabrique.compte()
    courriel = admin.execute("select email from auth.users where id = %s", (compte,)).fetchone()
    assert courriel is not None
    invitation = Acceptation(monde.fabrique, Personne(monde.sam.id, ligne[0]), invited_email=courriel[0])
    assert invitation.accepte(compte)[0] == "acceptee"
    lea = Acteur(compte, monde.sam.client, cookie(monde.fabrique.session(compte)))

    elle, lui = (await lea.lit(TODAY)).json(), (await monde.sam.lit(TODAY)).json()

    assert elle["worlds"]["budget"] == lui["worlds"]["budget"] == {"state": "not_set"}
