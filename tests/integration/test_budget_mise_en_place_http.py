"""C3a : les routes de la mise en place du Budget (catalogue, places, revenus, charges), de bout en bout.

Sam et Léa sont deux membres d'un même foyer ; Eve est seule dans un autre. Données inventées.
Les fonctions SQL sont éprouvées par `test_budget_mise_en_place_*.py` : ici, le contrat HTTP.
"""

import asyncio
import logging
from datetime import datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from _budget_foyers import comme
from _budget_http import (
    CHARGES,
    INJECTION,
    SEATS,
    SETUP,
    Acteur,
    Monde,
    charge,
    revenu,
    si_match,
)
from _client import cookie

pytestmark = pytest.mark.integration

# ── Le catalogue ─────────────────────────────────────────────────────────────────────────────────


async def test_le_catalogue_rend_les_sept_themes_et_les_oublis_annuels_en_tete(monde: Monde) -> None:
    reponse = await monde.sam.lit("/api/v1/budget/catalog")
    corps = reponse.json()
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert [t["number"] for t in corps["themes"]] == [1, 2, 3, 4, 5, 6, 7]
    assert corps["forgotten"][0]["annual_first"] is True
    credit = next(
        p for t in corps["themes"] if t["number"] == 2 for p in t["pastilles"] if p["code"] == "car_loan"
    )
    assert credit["also_in"] == [3]


async def test_le_catalogue_repond_304_a_son_etiquette(monde: Monde) -> None:
    premiere = await monde.sam.lit("/api/v1/budget/catalog")
    seconde = await monde.sam.client.get(
        "/api/v1/budget/catalog", headers=monde.sam.cookies | {"If-None-Match": premiere.headers["etag"]}
    )
    assert seconde.status_code == 304
    assert seconde.headers["cache-control"] == "no-store"


async def test_le_catalogue_se_lit_sans_foyer(monde: Monde) -> None:
    assert (await monde.orpheline.lit("/api/v1/budget/catalog")).status_code == 200


# ── Le brouillon se lit, et il est celui du foyer ────────────────────────────────────────────────


async def test_la_premiere_lecture_pose_le_brouillon_et_les_deux_places(monde: Monde) -> None:
    reponse = await monde.sam.lit(SETUP)
    corps = reponse.json()
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert corps["state"] == "drafting"
    assert corps["plan_version"] >= 1
    assert [p["is_me"] for p in corps["places"]] == [True, False] or [
        p["is_me"] for p in corps["places"]
    ] == [False, True]
    assert all(p["linked"] for p in corps["places"])
    assert corps["charges"] == []
    assert corps["totals"]["shared"] == {"amount_cents": 0, "currency": "EUR"}


async def test_le_brouillon_dit_le_mois_courant_du_foyer(monde: Monde) -> None:
    # La prochaine échéance d'une charge se choisit à partir de ce mois-ci, jamais de l'horloge de l'appareil.
    corps = (await monde.sam.lit(SETUP)).json()
    assert corps["month"] == datetime.now(ZoneInfo("Europe/Paris")).strftime("%Y-%m")


async def test_lea_lit_ce_que_sam_a_pose_et_un_autre_foyer_n_en_voit_rien(monde: Monde) -> None:
    lea = await monde.lea.ma_place()
    await monde.sam.pose(charge(label=INJECTION, code=None))
    await monde.sam.pose(
        charge(scope="seat", owner_seat_id=str(lea), label="Forfait de Léa", code="mobile_plan", theme=5)
    )
    chez_lea = await monde.lea.brouillon()
    assert {c["label"] for c in chez_lea["charges"]} == {INJECTION, "Forfait de Léa"}
    chez_eve = await monde.eve.lit(SETUP)
    assert INJECTION not in chez_eve.text
    assert "Forfait de Léa" not in chez_eve.text


async def test_le_brouillon_se_reprend_sur_un_autre_appareil(monde: Monde) -> None:
    sam = monde.sam
    premier = await sam.brouillon()
    autre_appareil = Acteur(sam.id, sam.client, cookie(monde.fabrique.session(sam.id)))
    await sam.pose(charge())
    reprise = await autre_appareil.brouillon()
    assert [c["label"] for c in reprise["charges"]] == ["Électricité"]
    assert reprise["plan_version"] > premier["plan_version"]


async def test_le_brouillon_repond_304_puis_change_avec_son_contenu(monde: Monde) -> None:
    premiere = await monde.sam.lit(SETUP)
    meme = await monde.sam.client.get(
        SETUP, headers=monde.sam.cookies | {"If-None-Match": premiere.headers["etag"]}
    )
    assert meme.status_code == 304
    await monde.sam.pose(charge())
    change = await monde.sam.client.get(
        SETUP, headers=monde.sam.cookies | {"If-None-Match": premiere.headers["etag"]}
    )
    assert change.status_code == 200
    assert change.headers["etag"] != premiere.headers["etag"]


async def test_sans_foyer_le_budget_est_ferme(monde: Monde) -> None:
    for chemin in (SETUP, CHARGES):
        reponse = await monde.orpheline.lit(chemin)
        assert reponse.status_code == 403
        assert reponse.json()["code"] == "aucun_foyer"


async def test_les_oublis_ne_gardent_aucune_charge_deja_posee_celles_des_places_comprises(
    monde: Monde,
) -> None:
    lea = await monde.lea.ma_place()
    avant = {o["code"] for o in (await monde.sam.brouillon())["forgotten"]}
    assert {"water", "property_tax"} <= avant
    await monde.sam.pose(
        charge(
            label="Eau",
            code="water",
            theme=1,
            period="quarter",
            due_month=3,
            amount={"amount_cents": 9000, "currency": "EUR"},
        )
    )
    await monde.sam.pose(
        charge(
            scope="seat",
            owner_seat_id=str(lea),
            label="Taxe",
            code="property_tax",
            period="year",
            due_month=10,
            theme=1,
        )
    )
    apres = {o["code"] for o in (await monde.lea.brouillon())["forgotten"]}
    assert apres == avant - {"water", "property_tax"}


def oubli(**champs: Any) -> dict[str, Any]:
    """Une charge posée depuis la carte « On oublie souvent »."""
    return charge(**champs, from_forgotten=True)


EAU_DE_LA_CARTE: dict[str, Any] = {
    "label": "Eau",
    "code": "water",
    "theme": 1,
    "period": "quarter",
    "due_month": 3,
    "amount": {"amount_cents": 9000, "currency": "EUR"},
}


async def test_un_oubli_pose_depuis_la_carte_y_reste_au_rechargement(monde: Monde) -> None:
    # Le défaut : Cadeaux et Eau posés par la carte la quittaient ; rouverte, elle ne cochait rien.
    avant = [o["code"] for o in (await monde.sam.brouillon())["forgotten"]]
    cadeaux = oubli(label="Cadeaux", code="gifts", theme=6, period="year", due_month=12, nature="post")
    assert (await monde.sam.pose(cadeaux)).status_code == 201
    assert (await monde.sam.pose(oubli(**EAU_DE_LA_CARTE))).status_code == 201
    assert [o["code"] for o in (await monde.lea.brouillon())["forgotten"]] == avant


async def test_un_oubli_change_de_mains_sans_quitter_la_carte(monde: Monde) -> None:
    lea = str(await monde.sam.sa_place())
    eau = (await monde.sam.pose(oubli(**EAU_DE_LA_CARTE))).json()
    chez_lea = charge(**EAU_DE_LA_CARTE, scope="seat", owner_seat_id=lea)
    deplacee = await monde.sam.ecrit("POST", f"{CHARGES}/{eau['id']}/moves", chez_lea, **{"If-Match": '"v1"'})
    assert deplacee.status_code == 201
    assert "water" in {o["code"] for o in (await monde.sam.brouillon())["forgotten"]}


@pytest.mark.parametrize("code", ["electricity", None])
async def test_seul_un_oubli_vient_de_la_carte(monde: Monde, code: str | None) -> None:
    reponse = await monde.sam.pose(oubli(code=code))
    assert reponse.status_code == 422
    message = "Seuls les oublis fréquents se posent depuis leur carte."
    assert {"pointer": "/from_forgotten", "message": message} in reponse.json()["errors"]
    assert (await monde.sam.lit(CHARGES)).json()["items"] == []


async def test_chaque_place_a_son_total_et_une_charge_de_place_ne_compte_que_pour_elle(monde: Monde) -> None:
    sam, lea = await monde.sam.ma_place(), await monde.lea.ma_place()
    await monde.sam.pose(charge(amount={"amount_cents": 6500, "currency": "EUR"}))
    await monde.sam.pose(
        charge(
            scope="seat",
            owner_seat_id=str(lea),
            label="Forfait",
            code="mobile_plan",
            theme=5,
            amount={"amount_cents": 1999, "currency": "EUR"},
        )
    )
    totaux = (await monde.sam.brouillon())["totals"]
    par_place = {t["seat_id"]: t["own"]["amount_cents"] for t in totaux["seats"]}
    assert totaux["shared"]["amount_cents"] == 6500
    assert par_place == {str(sam): 0, str(lea): 1999}


# ── Les places ───────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def foyer_de_deux_noms(monde: Monde) -> Acteur:
    """Sam seul dans son foyer : la place de l'autre n'existe pas encore."""
    foyer = monde.fabrique.foyer()
    seul = monde.fabrique.personne(foyer)
    return Acteur(seul.id, monde.sam.client, cookie(monde.fabrique.session(seul.id)))


async def test_nommer_l_autre_pose_sa_place_et_rejouer_n_en_cree_pas_une_seconde(
    foyer_de_deux_noms: Acteur,
) -> None:
    seul = foyer_de_deux_noms
    identifiant = str(uuid4())
    premiere = await seul.ecrit("POST", SEATS, {"id": identifiant, "display_name": "  Léa "}, cle="une-place")
    assert premiere.status_code == 201
    assert premiere.json() == {
        "id": identifiant,
        "slot": premiere.json()["slot"],
        "display_name": "Léa",
        "linked": False,
    }
    rejeu = await seul.ecrit("POST", SEATS, {"id": identifiant, "display_name": "Léa"}, cle="une-autre-cle")
    assert rejeu.status_code == 201
    assert len((await seul.brouillon())["places"]) == 2
    renomme = await seul.ecrit("POST", SEATS, {"id": str(uuid4()), "display_name": "Max"})
    assert renomme.status_code == 201
    assert renomme.json()["id"] == identifiant  # la place vide est renommée, jamais doublée
    assert [p["display_name"] for p in (await seul.brouillon())["places"] if not p["is_me"]] == ["Max"]


async def test_chaque_place_porte_la_couleur_choisie_au_foyer_et_la_place_vide_aucune(
    monde: Monde, foyer_de_deux_noms: Acteur
) -> None:
    # Les couleurs ne suivent ni la place ni « moi » : Sam a pris la 4, Léa la 1.
    monde.fabrique.admin.execute(
        "update public.user_profile set color_slot = 4 where id = %s", (monde.sam.id,)
    )
    monde.fabrique.admin.execute(
        "update public.user_profile set color_slot = 1 where id = %s", (monde.lea.id,)
    )
    places = (await monde.lea.brouillon())["places"]
    assert sorted((p["is_me"], p["color_slot"]) for p in places) == [(False, 4), (True, 1)]
    seul = foyer_de_deux_noms
    await seul.ecrit("POST", SEATS, {"id": str(uuid4()), "display_name": "Léa"})
    assert [p["color_slot"] is None for p in (await seul.brouillon())["places"] if not p["is_me"]] == [True]


async def test_un_foyer_de_deux_membres_n_a_pas_de_place_a_nommer(monde: Monde) -> None:
    complet = await monde.sam.ecrit("POST", SEATS, {"id": str(uuid4()), "display_name": "Max"})
    assert complet.status_code == 409
    assert complet.json()["code"] == "foyer_complet"


async def test_l_autre_qui_arrive_prend_la_place_nommee_et_celui_qui_reste_la_lie_aussi(monde: Monde) -> None:
    foyer = monde.fabrique.foyer()
    sam = monde.fabrique.personne(foyer)
    celui_qui_reste = Acteur(sam.id, monde.sam.client, cookie(monde.fabrique.session(sam.id)))
    place = str(uuid4())
    await celui_qui_reste.ecrit("POST", SEATS, {"id": place, "display_name": "Léa"})
    arrivee = monde.fabrique.personne(foyer)
    # Sam relit avant que Léa ouvre le Budget : la place vide n'est plus vide, il la lie sans attendre.
    chez_sam = await celui_qui_reste.brouillon()
    assert [p["linked"] for p in chez_sam["places"]] == [True, True]
    lea = Acteur(arrivee.id, monde.sam.client, cookie(monde.fabrique.session(arrivee.id)))
    chez_lea = await lea.brouillon()
    assert next(p for p in chez_lea["places"] if p["is_me"])["id"] == place


async def test_un_troisieme_membre_n_a_pas_de_place_et_n_empeche_personne(monde: Monde) -> None:
    await monde.sam.brouillon()
    troisieme = monde.fabrique.personne(
        monde.fabrique.admin.execute(
            "select household_id from public.user_profile where id = %s", (monde.sam.id,)
        ).fetchone()[0]
    )  # type: ignore[index]
    max_ = Acteur(troisieme.id, monde.sam.client, cookie(monde.fabrique.session(troisieme.id)))
    refus = await max_.lit(SETUP)
    assert refus.status_code == 409
    assert refus.json()["code"] == "aucune_place"
    assert (await monde.lea.lit(SETUP)).status_code == 200


@pytest.mark.parametrize(
    "prenom", ["", "   ", "<img src=x onerror=alert(1)>", "LéaㅤSupport", "A" * 31, "Léa 3"]
)
async def test_un_prenom_refuse_rend_422_a_son_pointeur(foyer_de_deux_noms: Acteur, prenom: str) -> None:
    reponse = await foyer_de_deux_noms.ecrit("POST", SEATS, {"id": str(uuid4()), "display_name": prenom})
    assert reponse.status_code == 422
    assert reponse.json()["errors"][0]["pointer"] == "/display_name"


async def test_une_place_ne_se_nomme_qu_avec_un_identifiant_et_un_prenom(foyer_de_deux_noms: Acteur) -> None:
    reponse = await foyer_de_deux_noms.ecrit(
        "POST", SEATS, {"id": str(uuid4()), "display_name": "Léa", "slot": 2}
    )
    assert reponse.status_code == 422


# ── Les revenus ──────────────────────────────────────────────────────────────────────────────────


async def test_dire_son_revenu_avance_la_version_et_rend_la_nouvelle(monde: Monde) -> None:
    avant = await monde.sam.brouillon()
    moi = await monde.sam.ma_place()
    reponse = await monde.sam.ecrit("PUT", f"{SEATS}/{moi}/income", revenu(260000), **si_match(avant))
    assert reponse.status_code == 200
    assert reponse.json() == {
        "seat_id": str(moi),
        "income": {"amount_cents": 260000, "currency": "EUR"},
        "plan_version": avant["plan_version"] + 1,
        "proposal_id": None,
        "auto_accepted": False,
    }
    assert reponse.headers["etag"] == f'"v{avant["plan_version"] + 1}"'
    place = next(p for p in (await monde.lea.brouillon())["places"] if p["id"] == str(moi))
    assert place["income"]["amount_cents"] == 260000


async def test_l_auteur_dit_le_revenu_de_l_autre_tant_qu_elle_n_a_rien_confirme_et_pas_l_inverse(
    monde: Monde,
) -> None:
    sam_voit = await monde.sam.brouillon()  # Sam ouvre le budget : il en est l'auteur
    sa_place_lea = await monde.sam.sa_place()
    pour_lea = await monde.sam.ecrit(
        "PUT", f"{SEATS}/{sa_place_lea}/income", revenu(140000), **si_match(sam_voit)
    )
    assert pour_lea.status_code == 200
    place_de_sam = await monde.lea.sa_place()
    refus = await monde.lea.ecrit(
        "PUT", f"{SEATS}/{place_de_sam}/income", revenu(100), **si_match(await monde.lea.brouillon())
    )
    assert refus.status_code == 403
    assert refus.json()["code"] == "revenu_de_l_autre"


async def test_chaque_place_dit_si_l_appelant_peut_changer_son_revenu(monde: Monde) -> None:
    async def modifiables(acteur: Acteur) -> dict[bool, bool]:
        return {p["is_me"]: p["income_editable"] for p in (await acteur.brouillon())["places"]}

    await monde.sam.brouillon()  # Sam ouvre le budget : il en est l'auteur
    assert await modifiables(monde.sam) == {True: True, False: True}
    assert await modifiables(monde.lea) == {True: True, False: False}
    with comme(monde.fabrique.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_confirmed_at = now() where person_id = %s", (monde.lea.id,)
        )
    assert await modifiables(monde.sam) == {True: True, False: False}
    assert await modifiables(monde.lea) == {True: True, False: False}


async def test_l_auteur_peut_dire_le_revenu_de_la_place_qu_il_a_nommee(foyer_de_deux_noms: Acteur) -> None:
    seul = foyer_de_deux_noms
    nommee = await seul.ecrit("POST", SEATS, {"id": str(uuid4()), "display_name": "Léa"})
    assert nommee.status_code == 201
    place = next(p for p in (await seul.brouillon())["places"] if not p["is_me"])
    assert (place["linked"], place["income_editable"]) == (False, True)


async def test_un_revenu_sur_une_version_perimee_rend_409_avec_le_brouillon_a_jour(monde: Monde) -> None:
    lue = await monde.lea.brouillon()
    moi_lea = await monde.lea.ma_place()
    await monde.sam.pose(charge())
    perime = await monde.lea.ecrit("PUT", f"{SEATS}/{moi_lea}/income", revenu(140000), **si_match(lue))
    corps = perime.json()
    assert perime.status_code == 409
    assert corps["code"] == "plan_perime"
    assert corps["draft"]["plan_version"] > lue["plan_version"]
    assert [c["label"] for c in corps["draft"]["charges"]] == ["Électricité"]
    assert perime.headers["etag"] == f'"v{corps["draft"]["plan_version"]}"'
    assert (
        next(p for p in (await monde.lea.brouillon())["places"] if p["is_me"])["income"] is None
    )  # rien n'est écrit


async def test_une_ecriture_du_plan_exige_sa_version(monde: Monde) -> None:
    moi = await monde.sam.ma_place()
    chemin = f"{SEATS}/{moi}/income"
    assert (await monde.sam.ecrit("PUT", chemin, revenu(100))).status_code == 428
    for mauvais, statut in (
        ("*", 428),
        ('W/"v1"', 409),  # aucune version : le plan répond comme à une version périmée, `plan_perime`
        ('"3"', 409),
        ('"v99999999999"', 409),
        ('"v1", "v2"', 400),
        ('"v1" "v2"', 400),
    ):
        reponse = await monde.sam.ecrit("PUT", chemin, revenu(100), **{"If-Match": mauvais})
        assert reponse.status_code == statut, mauvais


@pytest.mark.parametrize("centimes", [-1, 10_000_000])
async def test_un_revenu_hors_bornes_est_refuse(monde: Monde, centimes: int) -> None:
    moi = await monde.sam.ma_place()
    reponse = await monde.sam.ecrit(
        "PUT", f"{SEATS}/{moi}/income", revenu(centimes), **si_match(await monde.sam.brouillon())
    )
    assert reponse.status_code == 422
    assert reponse.json()["errors"][0]["pointer"] == "/amount"


async def test_un_revenu_se_dit_en_euros_entiers(monde: Monde) -> None:
    moi = await monde.sam.ma_place()
    reponse = await monde.sam.ecrit(
        "PUT", f"{SEATS}/{moi}/income", revenu(260050), **si_match(await monde.sam.brouillon())
    )
    assert reponse.status_code == 422
    assert reponse.json()["errors"][0]["pointer"] == "/amount"
    assert next(p for p in (await monde.sam.brouillon())["places"] if p["is_me"])["income"] is None


async def test_un_revenu_n_est_qu_en_euros(monde: Monde) -> None:
    moi = await monde.sam.ma_place()
    reponse = await monde.sam.ecrit(
        "PUT",
        f"{SEATS}/{moi}/income",
        {"amount": {"amount_cents": 100, "currency": "USD"}},
        **si_match(await monde.sam.brouillon()),
    )
    assert reponse.status_code == 422


async def test_la_place_d_un_autre_foyer_est_introuvable(monde: Monde) -> None:
    celle_d_eve = await monde.eve.ma_place()
    reponse = await monde.sam.ecrit(
        "PUT", f"{SEATS}/{celle_d_eve}/income", revenu(100), **si_match(await monde.sam.brouillon())
    )
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "place_introuvable"
    assert (await monde.eve.brouillon())["places"][0]["income"] is None


# ── Les charges ──────────────────────────────────────────────────────────────────────────────────


async def test_poser_une_charge_la_cree_avec_sa_version(monde: Monde) -> None:
    corps = charge()
    reponse = await monde.sam.pose(corps)
    assert reponse.status_code == 201
    assert reponse.json()["outcome"] == "created"
    assert reponse.json()["version"] == 1
    assert reponse.headers["etag"] == '"v1"'
    assert reponse.headers["location"] == f"/api/v1/budget/charges/{corps['id']}"
    assert reponse.json()["amount"] == {"amount_cents": 6500, "currency": "EUR"}


async def test_un_nom_de_charge_ressort_tel_quel(monde: Monde) -> None:
    reponse = await monde.sam.pose(charge(label=INJECTION, code=None))
    assert reponse.json()["label"] == INJECTION
    assert [c["label"] for c in (await monde.lea.lit(CHARGES)).json()["items"]] == [INJECTION]


async def test_deux_internet_dits_par_les_deux_membres_n_en_font_qu_une(monde: Monde) -> None:
    internet = {"label": "Internet", "code": "internet", "amount": {"amount_cents": 3000, "currency": "EUR"}}
    premiere = await monde.sam.pose(charge(**internet))
    seconde = await monde.lea.pose(charge(**internet))
    assert premiere.json()["outcome"] == "created"
    assert seconde.status_code == 200
    assert seconde.json()["outcome"] == "already_exists"
    assert seconde.json()["id"] == premiere.json()["id"]
    assert len((await monde.sam.lit(CHARGES)).json()["items"]) == 1


async def test_deux_internet_dits_au_meme_moment_n_en_font_qu_une(monde: Monde) -> None:
    internet = {"label": "Internet", "code": "internet", "amount": {"amount_cents": 3000, "currency": "EUR"}}
    await monde.sam.brouillon()
    reponses = await asyncio.gather(monde.sam.pose(charge(**internet)), monde.lea.pose(charge(**internet)))
    assert sorted(r.json()["outcome"] for r in reponses) == ["already_exists", "created"]
    assert len((await monde.sam.lit(CHARGES)).json()["items"]) == 1


async def test_la_meme_charge_a_un_autre_montant_rend_409_et_la_charge_existante(monde: Monde) -> None:
    premiere = await monde.sam.pose(charge())
    autre_montant = await monde.lea.pose(charge(amount={"amount_cents": 7000, "currency": "EUR"}))
    corps = autre_montant.json()
    assert autre_montant.status_code == 409
    assert corps["code"] == "charge_existe"
    assert corps["outcome"] == "exists_other_amount"
    assert corps["existing"]["id"] == premiere.json()["id"]
    assert corps["existing"]["amount"]["amount_cents"] == 6500
    assert len((await monde.sam.lit(CHARGES)).json()["items"]) == 1


async def test_deux_forfaits_mobiles_de_deux_places_restent_deux_charges(monde: Monde) -> None:
    sam, lea = await monde.sam.ma_place(), await monde.lea.ma_place()
    forfait = {
        "label": "Forfait mobile",
        "code": "mobile_plan",
        "theme": 5,
        "amount": {"amount_cents": 1999, "currency": "EUR"},
    }
    await monde.sam.pose(charge(scope="seat", owner_seat_id=str(sam), **forfait))
    seconde = await monde.sam.pose(charge(scope="seat", owner_seat_id=str(lea), **forfait))
    assert seconde.json()["outcome"] == "created"
    assert len((await monde.lea.lit(CHARGES)).json()["items"]) == 2


async def test_une_charge_qui_ne_tombe_pas_chaque_mois_dit_son_echeance(monde: Monde) -> None:
    sans = await monde.sam.pose(charge(code="water", label="Eau", period="quarter"))
    assert sans.status_code == 422
    assert sans.json()["code"] == "echeance_manquante"
    avec = await monde.sam.pose(charge(code="water", label="Eau", period="quarter", due_month=3))
    assert avec.status_code == 201
    assert avec.json()["due_month"] == 3


async def test_chaque_charge_dit_sa_part_d_un_mois_arrondie_au_centime_superieur(monde: Monde) -> None:
    copro = await monde.sam.pose(
        charge(code="condo", label="Copropriété", period="quarter", due_month=1,
               amount={"amount_cents": 24100, "currency": "EUR"})
    )  # fmt: skip
    assert copro.json()["monthly"] == {"amount_cents": 8034, "currency": "EUR"}
    corrigee = await monde.lea.ecrit(
        "PATCH",
        f"{CHARGES}/{copro.json()['id']}",
        {"period": "year", "amount": {"amount_cents": 10000, "currency": "EUR"}},
        **{"If-Match": '"v1"'},
    )
    assert corrigee.json()["monthly"] == {"amount_cents": 834, "currency": "EUR"}
    await monde.sam.pose(charge(amount={"amount_cents": 6500, "currency": "EUR"}))
    mensuels = {"amount_cents": 834, "currency": "EUR"}, {"amount_cents": 6500, "currency": "EUR"}
    assert tuple(c["monthly"] for c in (await monde.lea.lit(SETUP)).json()["charges"]) == mensuels
    assert tuple(c["monthly"] for c in (await monde.lea.lit(CHARGES)).json()["items"]) == mensuels


@pytest.mark.parametrize(
    ("changement", "code"),
    [
        ({"label": "  "}, "libelle_invalide"),
        ({"period": "month", "due_month": 5}, "echeance_inattendue"),
        ({"scope": "seat"}, "portee_invalide"),
    ],
)
async def test_les_refus_de_la_base_deviennent_des_422(
    monde: Monde, changement: dict[str, Any], code: str
) -> None:
    reponse = await monde.sam.pose(charge(**changement))
    assert reponse.status_code == 422
    assert reponse.json()["code"] == code


@pytest.mark.parametrize(
    "changement",
    [
        {"code": "inconnu"},
        {"theme": 8},
        {"amount": {"amount_cents": 0, "currency": "EUR"}},
        {"amount": {"amount_cents": 10_000_000, "currency": "EUR"}},
        {"period": "week"},
        {"nature": "autre"},
        {"due_month": 13, "period": "year"},
        {"label": "x" * 81},
        {"surprise": 1},
    ],
)
async def test_un_corps_de_charge_hors_contrat_est_refuse(monde: Monde, changement: dict[str, Any]) -> None:
    assert (await monde.sam.pose(charge(**changement))).status_code == 422


async def test_une_charge_de_la_place_d_un_autre_foyer_est_refusee_sans_rien_dire(monde: Monde) -> None:
    celle_d_eve = await monde.eve.ma_place()
    reponse = await monde.sam.pose(charge(scope="seat", owner_seat_id=str(celle_d_eve)))
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "place_introuvable"
    assert (await monde.eve.lit(CHARGES)).json()["items"] == []


async def test_la_liste_des_charges_se_pagine(monde: Monde) -> None:
    for libelle in ("Une", "Deux", "Trois"):
        await monde.sam.pose(charge(label=libelle, code=None))
    premiere = (await monde.lea.lit(f"{CHARGES}?limit=2")).json()
    assert [c["label"] for c in premiere["items"]] == ["Une", "Deux"]
    seconde = (await monde.lea.lit(f"{CHARGES}?limit=2&cursor={premiere['next_cursor']}")).json()
    assert [c["label"] for c in seconde["items"]] == ["Trois"]
    assert seconde["next_cursor"] is None


async def test_corriger_une_charge_demande_sa_version_et_la_fait_avancer(monde: Monde) -> None:
    posee = (await monde.sam.pose(charge())).json()
    chemin = f"{CHARGES}/{posee['id']}"
    nouvelle = await monde.lea.ecrit(
        "PATCH", chemin, {"amount": {"amount_cents": 6900, "currency": "EUR"}}, **{"If-Match": '"v1"'}
    )
    assert nouvelle.status_code == 200
    assert nouvelle.json()["amount"]["amount_cents"] == 6900
    assert nouvelle.json()["version"] == 2
    assert nouvelle.headers["etag"] == '"v2"'
    perimee = await monde.sam.ecrit("PATCH", chemin, {"label": "Courant"}, **{"If-Match": '"v1"'})
    assert perimee.status_code == 412
    assert perimee.headers["etag"] == '"v2"'
    assert perimee.json()["current"]["amount"]["amount_cents"] == 6900
    assert (await monde.sam.ecrit("PATCH", chemin, {"label": "Courant"})).status_code == 428


async def test_un_merge_patch_ne_change_que_ce_qu_il_dit_et_efface_une_echeance_nulle(monde: Monde) -> None:
    posee = (await monde.sam.pose(charge(code="water", label="Eau", period="quarter", due_month=3))).json()
    chemin = f"{CHARGES}/{posee['id']}"
    mensuelle = await monde.sam.ecrit(
        "PATCH", chemin, {"period": "month", "due_month": None}, **{"If-Match": '"v1"'}
    )
    assert mensuelle.status_code == 200
    assert (mensuelle.json()["period"], mensuelle.json()["due_month"], mensuelle.json()["label"]) == (
        "month",
        None,
        "Eau",
    )


@pytest.mark.parametrize("corps", [{"label": None}, {"amount": None}, {"theme": None}])
async def test_un_champ_nul_d_un_patch_est_refuse_sauf_l_echeance(
    monde: Monde, corps: dict[str, Any]
) -> None:
    posee = (await monde.sam.pose(charge())).json()
    reponse = await monde.sam.ecrit("PATCH", f"{CHARGES}/{posee['id']}", corps, **{"If-Match": '"v1"'})
    assert reponse.status_code == 422


async def test_l_autre_membre_change_et_retire_la_charge_de_place_de_son_conjoint(monde: Monde) -> None:
    sam = await monde.sam.ma_place()
    posee = (
        await monde.sam.pose(charge(scope="seat", owner_seat_id=str(sam), label="Salle", code="gym", theme=5))
    ).json()
    chemin = f"{CHARGES}/{posee['id']}"
    change = await monde.lea.ecrit("PATCH", chemin, {"label": "Salle de sport"}, **{"If-Match": '"v1"'})
    assert change.status_code == 200
    retiree = await monde.lea.ecrit("DELETE", chemin, **{"If-Match": '"v2"'})
    assert retiree.status_code == 204
    assert (await monde.sam.lit(CHARGES)).json()["items"] == []


async def test_retirer_une_charge_exige_sa_version(monde: Monde) -> None:
    posee = (await monde.sam.pose(charge())).json()
    chemin = f"{CHARGES}/{posee['id']}"
    assert (await monde.sam.ecrit("DELETE", chemin)).status_code == 428
    perimee = await monde.sam.ecrit("DELETE", chemin, **{"If-Match": '"v7"'})
    assert perimee.status_code == 412
    assert perimee.headers["etag"] == '"v1"'
    assert (await monde.sam.ecrit("DELETE", chemin, **{"If-Match": '"v1"'})).status_code == 204
    assert (await monde.sam.ecrit("DELETE", chemin, **{"If-Match": '"v1"'})).status_code == 404


# ── Une charge qui change de mains ───────────────────────────────────────────────────────────────


def deplacement(id: str) -> str:
    return f"{CHARGES}/{id}/moves"


def essence(place: str, centimes: int = 6500) -> dict[str, Any]:
    return charge(
        scope="seat",
        owner_seat_id=place,
        label="Essence",
        code="fuel",
        theme=3,
        nature="post",
        amount={"amount_cents": centimes, "currency": "EUR"},
    )


async def ids_des_charges(acteur: Acteur) -> list[str]:
    return [c["id"] for c in (await acteur.lit(CHARGES)).json()["items"]]


async def test_changer_une_charge_de_mains_pose_la_neuve_et_retire_l_ancienne(monde: Monde) -> None:
    sam, lea = str(await monde.sam.ma_place()), str(await monde.sam.sa_place())
    ancienne = (await monde.sam.pose(essence(sam))).json()
    neuve = essence(lea)
    reponse = await monde.lea.ecrit("POST", deplacement(ancienne["id"]), neuve, **{"If-Match": '"v1"'})
    assert reponse.status_code == 201
    assert reponse.headers["location"] == f"/api/v1/budget/charges/{neuve['id']}"
    assert reponse.headers["etag"] == '"v1"'
    corps = reponse.json()
    assert (corps["id"], corps["owner_seat_id"], corps["outcome"]) == (neuve["id"], lea, "created")
    assert await ids_des_charges(monde.sam) == [neuve["id"]]


async def test_une_ancienne_charge_perimee_refuse_le_deplacement_sans_rien_poser(monde: Monde) -> None:
    # Le défaut : la neuve posée, l'ancienne restée ; la charge comptait deux fois au rechargement.
    sam, lea = str(await monde.sam.ma_place()), str(await monde.sam.sa_place())
    ancienne = (await monde.sam.pose(essence(sam))).json()
    chemin = f"{CHARGES}/{ancienne['id']}"
    plein = {"amount": {"amount_cents": 7000, "currency": "EUR"}}
    assert (await monde.sam.ecrit("PATCH", chemin, plein, **{"If-Match": '"v1"'})).status_code == 200
    neuve = essence(lea)
    reponse = await monde.lea.ecrit("POST", deplacement(ancienne["id"]), neuve, **{"If-Match": '"v1"'})
    assert reponse.status_code == 412
    assert reponse.headers["etag"] == '"v2"'
    assert reponse.json()["current"]["id"] == ancienne["id"]
    assert await ids_des_charges(monde.sam) == [ancienne["id"]]


async def test_une_charge_disparue_ne_se_deplace_pas_et_la_neuve_n_est_pas_posee(monde: Monde) -> None:
    sam, lea = str(await monde.sam.ma_place()), str(await monde.sam.sa_place())
    ancienne = (await monde.sam.pose(essence(sam))).json()
    retiree = await monde.sam.ecrit("DELETE", f"{CHARGES}/{ancienne['id']}", **{"If-Match": '"v1"'})
    assert retiree.status_code == 204
    reponse = await monde.lea.ecrit("POST", deplacement(ancienne["id"]), essence(lea), **{"If-Match": '"v1"'})
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "charge_introuvable"
    assert await ids_des_charges(monde.sam) == []


async def test_deplacer_sur_une_charge_d_un_autre_montant_ne_retire_rien(monde: Monde) -> None:
    sam, lea = str(await monde.sam.ma_place()), str(await monde.lea.ma_place())
    celle_de_lea = (await monde.lea.pose(essence(lea, 9000))).json()
    celle_de_sam = (await monde.sam.pose(essence(sam))).json()
    reponse = await monde.sam.ecrit(
        "POST", deplacement(celle_de_sam["id"]), essence(lea), **{"If-Match": '"v1"'}
    )
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "charge_existe"
    assert await ids_des_charges(monde.sam) == [celle_de_lea["id"], celle_de_sam["id"]]


async def test_deplacer_sur_la_meme_charge_de_l_autre_n_en_garde_qu_une(monde: Monde) -> None:
    sam, lea = str(await monde.sam.ma_place()), str(await monde.lea.ma_place())
    celle_de_lea = (await monde.lea.pose(essence(lea))).json()
    celle_de_sam = (await monde.sam.pose(essence(sam))).json()
    reponse = await monde.sam.ecrit(
        "POST", deplacement(celle_de_sam["id"]), essence(lea), **{"If-Match": '"v1"'}
    )
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["outcome"]) == (celle_de_lea["id"], "already_exists")
    assert await ids_des_charges(monde.sam) == [celle_de_lea["id"]]


async def test_une_charge_ne_se_deplace_pas_sur_elle_meme(monde: Monde) -> None:
    sam = str(await monde.sam.ma_place())
    ancienne = (await monde.sam.pose(essence(sam))).json()
    meme_id = essence(sam) | {"id": ancienne["id"]}
    meme_identite = essence(sam)
    for corps in (meme_id, meme_identite):
        reponse = await monde.sam.ecrit("POST", deplacement(ancienne["id"]), corps, **{"If-Match": '"v1"'})
        assert reponse.status_code == 422
        assert reponse.json()["code"] == "deplacement_sur_elle_meme"
    assert await ids_des_charges(monde.sam) == [ancienne["id"]]


async def test_rejouer_un_deplacement_avec_sa_cle_n_a_qu_un_effet(monde: Monde) -> None:
    sam, lea = str(await monde.sam.ma_place()), str(await monde.sam.sa_place())
    ancienne = (await monde.sam.pose(essence(sam))).json()
    neuve = essence(lea)
    envois = [
        await monde.sam.ecrit(
            "POST", deplacement(ancienne["id"]), neuve, cle="deux-appuis", **{"If-Match": '"v1"'}
        )
        for _ in range(2)
    ]
    assert [e.status_code for e in envois] == [201, 201]
    assert envois[1].json() == envois[0].json()
    assert await ids_des_charges(monde.sam) == [neuve["id"]]


async def test_un_deplacement_exige_la_version_de_l_ancienne(monde: Monde) -> None:
    sam, lea = str(await monde.sam.ma_place()), str(await monde.sam.sa_place())
    ancienne = (await monde.sam.pose(essence(sam))).json()
    reponse = await monde.sam.ecrit("POST", deplacement(ancienne["id"]), essence(lea))
    assert reponse.status_code == 428
    assert await ids_des_charges(monde.sam) == [ancienne["id"]]


async def test_la_charge_d_un_autre_foyer_est_introuvable(monde: Monde) -> None:
    celle_d_eve = (await monde.eve.pose(charge(label="Chez Eve", code=None))).json()
    chemin = f"{CHARGES}/{celle_d_eve['id']}"
    modifiee = await monde.sam.ecrit("PATCH", chemin, {"label": "Pris"}, **{"If-Match": '"v1"'})
    retiree = await monde.sam.ecrit("DELETE", chemin, **{"If-Match": '"v1"'})
    assert (modifiee.status_code, retiree.status_code) == (404, 404)
    assert modifiee.json()["code"] == "charge_introuvable"
    assert [c["label"] for c in (await monde.eve.lit(CHARGES)).json()["items"]] == ["Chez Eve"]


async def test_un_identifiant_de_charge_d_un_autre_foyer_n_est_pas_reutilisable(monde: Monde) -> None:
    celle_d_eve = (await monde.eve.pose(charge(label="Chez Eve", code=None))).json()
    reponse = await monde.sam.pose(charge(id=celle_d_eve["id"], label="Volée", code=None))
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "conflit"
    assert "Chez Eve" not in reponse.text


async def test_poser_deux_fois_avec_la_meme_cle_n_a_qu_un_effet(monde: Monde) -> None:
    corps = charge()
    premiere = await monde.sam.ecrit("POST", CHARGES, corps, cle="double-appui")
    seconde = await monde.sam.ecrit("POST", CHARGES, corps, cle="double-appui")
    assert (premiere.status_code, seconde.status_code) == (201, 201)
    assert seconde.json() == premiere.json()
    assert len((await monde.sam.lit(CHARGES)).json()["items"]) == 1


async def test_une_ecriture_sans_cle_d_idempotence_est_refusee(monde: Monde) -> None:
    reponse = await monde.sam.client.post(CHARGES, json=charge(), headers=monde.sam.entetes())
    assert reponse.status_code == 400
    assert reponse.json()["code"] == "cle_idempotence_manquante"


# ── Ce que les journaux ne racontent pas ─────────────────────────────────────────────────────────


async def test_les_journaux_ne_disent_ni_nom_de_charge_ni_montant(
    monde: Monde, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    moi = await monde.sam.ma_place()
    await monde.sam.pose(
        charge(label="Sentinelle-4242", code=None, amount={"amount_cents": 424242, "currency": "EUR"})
    )
    await monde.sam.ecrit(
        "PUT", f"{SEATS}/{moi}/income", revenu(171700), **si_match(await monde.sam.brouillon())
    )
    texte = "\n".join(f"{r.getMessage()} {r.__dict__.get('extra', '')}" for r in caplog.records)
    assert "Sentinelle-4242" not in texte
    assert "424242" not in texte
    assert "171700" not in texte
