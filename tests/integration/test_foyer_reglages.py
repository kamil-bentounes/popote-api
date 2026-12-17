"""Le nom du foyer et la couleur de chacun (R6) : `GET /household` étendu, `PATCH /household` et
`PUT /household/members/{member_id}/color`, de bout en bout. Sam et Léa ont un foyer ; Eve, un autre.

Le nom se vérifie avant la base (`domain/household_name.py`) ; le domaine `public.nom_de_foyer` reste le
filet, et un test aligne les deux règles sur chaque caractère. Noms et données inventés.
"""

import asyncio
import dataclasses
import json
import unicodedata
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _objectifs import Foyer, deux_membres, quitte_le_foyer
from fastapi import FastAPI

from popote_api.domain.household_name import MAX_LENGTH, household_name
from popote_api.infra.db import Base
from popote_api.infra.mails import BoiteDeTest
from popote_api.infra.mails_textes import enveloppe_de_l_invitation

pytestmark = pytest.mark.integration

FOYER = "/api/v1/household"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
MERGE_PATCH = {"Content-Type": "application/merge-patch+json"}
HAMECON = "<b>Hameçon</b>"


def couleur_de(membre: UUID) -> str:
    return f"/api/v1/household/members/{membre}/color"


@pytest.fixture
def app(base: Base, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    return application_de_test(
        base,
        monkeypatch,
        identity_pepper="p" * 32,
        public_base_url="http://localhost:5173",
        mail_provider="local",
    )


@pytest.fixture
def application(app: FastAPI) -> httpx.AsyncClient:
    return client_de(app)


@pytest.fixture
def foyer(fabrique: Fabrique) -> Foyer:
    return deux_membres(fabrique)


async def lit(application: httpx.AsyncClient, fabrique: Fabrique, personne: UUID) -> httpx.Response:
    return await application.get(FOYER, headers=cookie(fabrique.session(personne)))


async def renomme(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    personne: UUID,
    corps: Any,
    *,
    version: int | None = 1,
    cle: UUID | None = None,
) -> httpx.Response:
    entetes = (
        cookie(fabrique.session(personne))
        | ECRITURE
        | MERGE_PATCH
        | {"Idempotency-Key": f'"{cle or uuid4()}"'}
    )
    if version is not None:
        entetes["If-Match"] = f'"v{version}"'
    # `json.dumps` échappe en ASCII : un substitut isolé part comme le ferait un navigateur, en `\ud800`.
    return await application.patch(FOYER, content=json.dumps(corps), headers=entetes)


async def colore(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    personne: UUID,
    membre: UUID,
    couleur: int,
    cle: UUID | None = None,
    lue: int | None = None,
) -> httpx.Response:
    corps = {"color_slot": couleur} if lue is None else {"color_slot": couleur, "expected_color_slot": lue}
    return await application.put(
        couleur_de(membre),
        json=corps,
        headers=cookie(fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'},
    )


def nom_en_base(fabrique: Fabrique, personne: UUID) -> tuple[Any, ...]:
    ligne = fabrique.admin.execute(
        "select h.custom_name::text, h.name_version, h.name from public.household h"
        " join public.user_profile p on p.household_id = h.id where p.id = %s",
        (personne,),
    ).fetchone()
    assert ligne is not None
    return ligne


def couleurs_en_base(fabrique: Fabrique, foyer: Foyer) -> dict[UUID, int]:
    lignes = fabrique.admin.execute(
        "select id, color_slot from public.user_profile where id in (%s, %s)", (foyer.sam, foyer.lea)
    ).fetchall()
    return {identifiant: couleur for identifiant, couleur in lignes}


def grille(couleurs: dict[UUID, int]) -> list[dict[str, Any]]:
    return [{"member_id": str(membre), "color_slot": couleurs[membre]} for membre in sorted(couleurs)]


# ── Lecture ─────────────────────────────────────────────────────────────────────────────────────────────


async def test_le_foyer_rend_son_nom_sa_version_et_la_couleur_de_chacun(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    corps = (await lit(application, fabrique, foyer.lea)).json()

    assert (corps["custom_name"], corps["name_version"]) == (None, 1)
    assert [(m["id"], m["color_slot"]) for m in corps["members"]] == [
        (str(foyer.sam), 1),
        (str(foyer.lea), 2),
    ]


async def test_l_etiquette_change_avec_le_nom_et_avec_une_couleur(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    avant = (await lit(application, fabrique, foyer.sam)).headers["etag"]
    assert (await renomme(application, fabrique, foyer.sam, {"custom_name": "La cabane"})).status_code == 200
    renomme_ = (await lit(application, fabrique, foyer.sam)).headers["etag"]
    assert (await colore(application, fabrique, foyer.lea, foyer.lea, 4)).status_code == 200
    recolore = (await lit(application, fabrique, foyer.sam)).headers["etag"]

    assert len({avant, renomme_, recolore}) == 3


# ── Renommer ────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("nom", ["A", "a" * MAX_LENGTH, "La cantine \U0001f469\u200d\U0001f373"])
async def test_un_nom_d_un_a_quarante_caracteres_est_pris_et_suivi_par_name(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, nom: str
) -> None:
    reponse = await renomme(application, fabrique, foyer.lea, {"custom_name": nom})

    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["custom_name"], corps["name_version"]) == (nom, 2)
    assert corps["patch"]["cards"] == {"household": {"state": "two"}}
    assert corps["patch"]["server_now"]
    assert nom_en_base(fabrique, foyer.sam) == (nom, 2, nom)
    lu = (await lit(application, fabrique, foyer.sam)).json()
    assert (lu["custom_name"], lu["name"], lu["name_version"]) == (nom, nom, 2)


async def test_le_nom_est_rendu_en_nfc_sans_blancs_autour_et_le_html_tel_quel(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    assert (await renomme(application, fabrique, foyer.sam, {"custom_name": "  Cafe\u0301  "})).json()[
        "custom_name"
    ] == "Café"
    reponse = await renomme(application, fabrique, foyer.sam, {"custom_name": HAMECON}, version=2)

    assert reponse.json()["custom_name"] == HAMECON
    assert (await lit(application, fabrique, foyer.lea)).json()["custom_name"] == HAMECON


@pytest.mark.parametrize(
    "nom",
    [
        "",
        "   ",
        "a" * (MAX_LENGTH + 1),
        "Chez\u202enous",
        "Chez\tnous",
        "Marc\u200d",
        "voir https://piege.example",
        # Ni l'un ni l'autre ne s'écrit dans un `text` : refusés avant la base, pas en 500.
        "Chez\x00nous",
        "Chez\ud800nous",
    ],
)
async def test_un_nom_refuse_est_422_avec_son_pointeur_et_rien_n_est_ecrit(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, nom: str
) -> None:
    reponse = await renomme(application, fabrique, foyer.sam, {"custom_name": nom})

    assert (reponse.status_code, reponse.json()["code"]) == (422, "nom_de_foyer_invalide")
    assert [erreur["pointer"] for erreur in reponse.json()["errors"]] == ["/custom_name"]
    assert nom_en_base(fabrique, foyer.sam)[:2] == (None, 1)


async def test_un_nom_qui_n_est_pas_du_texte_ou_un_corps_sans_nom_est_422(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    for corps in ({"custom_name": 12}, {}, {"custom_name": "Chez nous", "name": "Autre"}):
        reponse = await renomme(application, fabrique, foyer.sam, corps)
        assert reponse.status_code == 422, corps
    assert nom_en_base(fabrique, foyer.sam)[:2] == (None, 1)


async def test_null_efface_le_nom_et_change_la_version(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    await renomme(application, fabrique, foyer.sam, {"custom_name": "La cabane"})

    reponse = await renomme(application, fabrique, foyer.lea, {"custom_name": None}, version=2)

    assert reponse.status_code == 200
    assert (reponse.json()["custom_name"], reponse.json()["name_version"]) == (None, 3)
    lu = (await lit(application, fabrique, foyer.sam)).json()
    assert (lu["custom_name"], lu["name"]) == (None, "Mon foyer")
    # Le nom effacé est oublié (0932) : l'ancienne appli lit son nom par défaut.
    assert nom_en_base(fabrique, foyer.sam) == (None, 3, "Mon foyer")


async def test_une_version_perimee_est_412_avec_le_nom_courant_et_rien_n_est_ecrit(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    await renomme(application, fabrique, foyer.lea, {"custom_name": "La cabane"})

    reponse = await renomme(application, fabrique, foyer.sam, {"custom_name": "Le refuge"}, version=1)

    assert (reponse.status_code, reponse.json()["code"]) == (412, "precondition_echouee")
    assert reponse.json()["current"] == {"custom_name": "La cabane", "name_version": 2}
    assert nom_en_base(fabrique, foyer.sam)[:2] == ("La cabane", 2)


async def test_deux_renommages_simultanes_un_seul_passe_l_autre_est_412(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    reponses = await asyncio.gather(
        renomme(application, fabrique, foyer.sam, {"custom_name": "Chez Sam"}),
        renomme(application, fabrique, foyer.lea, {"custom_name": "Chez Léa"}),
    )

    statuts = sorted(reponse.status_code for reponse in reponses)
    assert statuts == [200, 412]
    gagnant = next(reponse for reponse in reponses if reponse.status_code == 200).json()["custom_name"]
    assert nom_en_base(fabrique, foyer.sam)[:2] == (gagnant, 2)


async def test_sans_if_match_c_est_428_et_une_etiquette_mal_formee_400(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    sans = await renomme(application, fabrique, foyer.sam, {"custom_name": "La cabane"}, version=None)
    assert (sans.status_code, sans.json()["code"]) == (428, "precondition_requise")

    entetes = (
        cookie(fabrique.session(foyer.sam)) | ECRITURE | MERGE_PATCH | {"Idempotency-Key": f'"{uuid4()}"'}
    )
    pas_une_version = await application.patch(
        FOYER, json={"custom_name": "La cabane"}, headers=entetes | {"If-Match": '"1"'}
    )
    assert (pas_une_version.status_code, pas_une_version.json()["code"]) == (412, "precondition_echouee")
    mal_formee = await application.patch(
        FOYER, json={"custom_name": "La cabane"}, headers=entetes | {"If-Match": '"v1", "v2"'}
    )
    assert (mal_formee.status_code, mal_formee.json()["code"]) == (400, "requete_mal_formee")
    assert nom_en_base(fabrique, foyer.sam)[:2] == (None, 1)


async def test_la_meme_cle_rend_la_meme_reponse_sans_renommer_deux_fois(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    cle = uuid4()
    premier = await renomme(application, fabrique, foyer.sam, {"custom_name": "La cabane"}, cle=cle)
    rejeu = await renomme(application, fabrique, foyer.sam, {"custom_name": "La cabane"}, cle=cle)

    assert (premier.status_code, rejeu.status_code) == (200, 200)
    assert rejeu.json() == premier.json()
    assert nom_en_base(fabrique, foyer.sam)[:2] == ("La cabane", 2)


async def test_le_foyer_d_eve_seule_est_alone_et_son_nom_ne_touche_pas_au_notre(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    eve = fabrique.personne(fabrique.foyer()).id

    reponse = await renomme(application, fabrique, eve, {"custom_name": "Chez Eve"})

    assert reponse.json()["patch"]["cards"]["household"] == {"state": "alone"}
    assert nom_en_base(fabrique, eve)[:2] == ("Chez Eve", 2)
    assert nom_en_base(fabrique, foyer.sam)[:2] == (None, 1)


async def test_lea_partie_ne_renomme_ni_ne_colore_plus(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    session_de_lea = fabrique.session(foyer.lea)
    quitte_le_foyer(foyer.lea)
    entetes = cookie(session_de_lea) | ECRITURE

    renommage = await application.patch(
        FOYER,
        json={"custom_name": "La cabane"},
        headers=entetes | MERGE_PATCH | {"Idempotency-Key": f'"{uuid4()}"', "If-Match": '"v1"'},
    )
    coloriage = await application.put(
        couleur_de(foyer.sam), json={"color_slot": 5}, headers=entetes | {"Idempotency-Key": f'"{uuid4()}"'}
    )

    assert [(r.status_code, r.json()["code"]) for r in (renommage, coloriage)] == [(403, "aucun_foyer")] * 2
    assert nom_en_base(fabrique, foyer.sam)[:2] == (None, 1)


# ── Couleurs ────────────────────────────────────────────────────────────────────────────────────────────


async def test_chacun_change_la_couleur_de_l_autre_et_recoit_la_grille(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    par_sam = await colore(application, fabrique, foyer.sam, foyer.lea, 5)
    par_lea = await colore(application, fabrique, foyer.lea, foyer.sam, 3)

    assert (par_sam.status_code, par_lea.status_code) == (200, 200)
    assert par_sam.json()["colors"] == grille({foyer.sam: 1, foyer.lea: 5})
    assert par_lea.json()["colors"] == grille({foyer.sam: 3, foyer.lea: 5})
    assert par_lea.json()["patch"]["cards"]["household"] == {"state": "two"}
    assert couleurs_en_base(fabrique, foyer) == {foyer.sam: 3, foyer.lea: 5}


async def test_une_couleur_prise_est_409_avec_la_grille_et_rien_n_est_ecrit(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    reponse = await colore(application, fabrique, foyer.sam, foyer.sam, 2)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "couleur_prise")
    assert reponse.json()["colors"] == grille({foyer.sam: 1, foyer.lea: 2})
    assert couleurs_en_base(fabrique, foyer) == {foyer.sam: 1, foyer.lea: 2}


async def test_reprendre_sa_couleur_rend_la_meme_grille(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    reponse = await colore(application, fabrique, foyer.lea, foyer.lea, 2)

    assert reponse.status_code == 200
    assert reponse.json()["colors"] == grille({foyer.sam: 1, foyer.lea: 2})


async def test_une_couleur_changee_depuis_la_lecture_est_409_avec_la_grille_et_rien_n_est_ecrit(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    """Sam et Léa ont lu Léa en 2 ; Léa se met en 4, puis Sam la met en 5 : Sam relit au lieu d'écraser."""
    assert (await colore(application, fabrique, foyer.lea, foyer.lea, 4, lue=2)).status_code == 200

    reponse = await colore(application, fabrique, foyer.sam, foyer.lea, 5, lue=2)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "couleur_changee")
    assert reponse.json()["colors"] == grille({foyer.sam: 1, foyer.lea: 4})
    assert couleurs_en_base(fabrique, foyer) == {foyer.sam: 1, foyer.lea: 4}


async def test_la_couleur_deja_posee_passe_meme_lue_avant(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    """Un rejeu sans sa clé, ou les deux qui choisissent la même : le résultat est celui demandé."""
    assert (await colore(application, fabrique, foyer.lea, foyer.lea, 4, lue=2)).status_code == 200

    reponse = await colore(application, fabrique, foyer.sam, foyer.lea, 4, lue=2)

    assert reponse.status_code == 200
    assert reponse.json()["colors"] == grille({foyer.sam: 1, foyer.lea: 4})


@pytest.mark.parametrize("couleur", [0, 7])
async def test_une_couleur_hors_des_six_est_422(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, couleur: int
) -> None:
    reponse = await colore(application, fabrique, foyer.sam, foyer.sam, couleur)

    assert reponse.status_code == 422
    assert couleurs_en_base(fabrique, foyer) == {foyer.sam: 1, foyer.lea: 2}


@pytest.mark.parametrize("lue", [0, 7])
async def test_une_couleur_lue_hors_des_six_est_422(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, lue: int
) -> None:
    reponse = await colore(application, fabrique, foyer.sam, foyer.sam, 4, lue=lue)

    assert reponse.status_code == 422
    assert couleurs_en_base(fabrique, foyer) == {foyer.sam: 1, foyer.lea: 2}


async def test_seul_l_autre_n_existe_pas_et_celui_d_un_autre_foyer_non_plus(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    eve = fabrique.personne(fabrique.foyer()).id

    for personne, membre in ((eve, uuid4()), (eve, foyer.sam), (foyer.sam, eve)):
        reponse = await colore(application, fabrique, personne, membre, 4)
        assert (reponse.status_code, reponse.json()["code"]) == (404, "membre_introuvable")
        assert reponse.json()["detail"] == "Cette personne n'est pas dans ton foyer."
    assert couleurs_en_base(fabrique, foyer) == {foyer.sam: 1, foyer.lea: 2}


async def test_la_meme_cle_de_couleur_rend_la_meme_reponse(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    cle = uuid4()
    premier = await colore(application, fabrique, foyer.sam, foyer.sam, 6, cle)
    fabrique.admin.execute("update public.user_profile set color_slot = 4 where id = %s", (foyer.sam,))
    rejeu = await colore(application, fabrique, foyer.sam, foyer.sam, 6, cle)

    assert rejeu.json() == premier.json()
    assert couleurs_en_base(fabrique, foyer)[foyer.sam] == 4


async def test_la_couleur_que_lea_donne_a_sam_se_voit_dans_son_ecran_d_aujourd_hui(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    await colore(application, fabrique, foyer.lea, foyer.sam, 6)

    ecran = await application.get("/api/v1/me/today", headers=cookie(fabrique.session(foyer.sam)))

    assert ecran.json()["person"]["color_slot"] == 6


# ── Le nom du foyer n'entre dans aucun mail (E-A4) ──────────────────────────────────────────────────────


@pytest.fixture
def compteurs_des_invitations(fabrique: Fabrique) -> Iterator[None]:
    supprime = "delete from public.login_throttle where scope = 'mail_global'"
    fabrique.admin.execute(supprime)
    yield
    fabrique.admin.execute(supprime)


@pytest.mark.usefixtures("compteurs_des_invitations")
async def test_l_invitation_d_un_foyer_nomme_ne_porte_pas_son_nom(
    app: FastAPI, application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    hote = fabrique.personne(fabrique.foyer()).id
    assert (await renomme(application, fabrique, hote, {"custom_name": HAMECON})).status_code == 200

    reponse = await application.post(
        "/api/v1/me/invitations",
        json={"first_name": "Léa", "email": f"invite-{uuid4().hex[:10]}@invites.test"},
        headers=cookie(fabrique.session(hote)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
    )

    assert reponse.status_code == 201
    boite = app.state.mails
    assert isinstance(boite, BoiteDeTest)
    [message] = boite.invitations
    enveloppe = enveloppe_de_l_invitation(message, app.state.settings.origines, "http://localhost:5173")
    for partie in (enveloppe.objet, enveloppe.texte, enveloppe.html or "", str(dataclasses.astuple(message))):
        assert "Hameçon" not in partie


# ── La règle du nom, en Python et en base ───────────────────────────────────────────────────────────────


def test_la_regle_du_nom_est_celle_du_domaine_sur_chaque_caractere(fabrique: Fabrique) -> None:
    # Chaque point de code du plan de base, entre deux lettres ; la base reçoit ce que Python aurait gardé
    # avant de juger (NFC, sans blancs autour) : les deux disent oui ou non ensemble.
    ecrits = [f"A{chr(point)}b" for point in range(0x10000) if not 0xD800 <= point <= 0xDFFF and point != 0]
    ecrits += [
        "www.piege",
        "Voir HTTPS:x",
        "ftp://x",
        "a" * MAX_LENGTH,
        "a" * (MAX_LENGTH + 1),
        "e\u0301" * 40,
        # Le liant U+200D : admis entre deux emojis seulement.
        "A\U0001f469\u200d\U0001f373b",
        "\U0001f3f3\ufe0f\u200d\U0001f308",
        "\U0001f9d1\U0001f3fd\u200d\U0001f373",
        "\U0001f43b\u200d\u2744\ufe0f",
        "\U0001f372\u200d",
        "\u200d\U0001f372",
        "A\u200d\U0001f372",
        "\U0001f372\u200dA",
        "\U0001f372\u200d\u200d\U0001f372",
    ]
    candidats = [unicodedata.normalize("NFC", ecrit).strip() for ecrit in ecrits]
    lignes = fabrique.admin.execute(
        "select pg_input_is_valid(candidat, 'public.nom_de_foyer') from unnest(%s::text[]) as candidat",
        (candidats,),
    ).fetchall()

    ecarts = [
        (ecrit, admis_en_base)
        for ecrit, (admis_en_base,) in zip(ecrits, lignes, strict=True)
        if (household_name(ecrit) is not None) != admis_en_base
    ]
    assert ecarts == []
