"""Les routes des objectifs (R2) : `GET /me/goals`, `GET /me/goals/preview`,
`GET /household/members/{member_id}/goals` et `POST /me/goal-changes`, de bout en bout. Sam et Léa ont un
foyer ; Eve, un autre.

Une route lit l'horloge de la base, qu'une connexion de personne ne règle pas : les objectifs se posent à des
instants joués loin d'aujourd'hui (2020 pour le courant, 2099 pour celui en attente), et les jours attendus se
lisent sur l'horloge vraie. Une date d'effet périmée (l'aperçu d'avant minuit) s'obtient en envoyant un autre
jour que celui de la base ; l'appui qui attend le verrou par-delà minuit est éprouvé en SQL
(`test_objectifs_dates.py`).
"""

from datetime import date, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _commun import reglages
from _fabrique import Fabrique
from _objectifs import Foyer, a_paris, deux_membres, mange, quitte_le_foyer, regle
from _routes import routes_de_l_api

from popote_api.formats import aujourdhui_a_paris
from popote_api.infra.db import Base
from popote_api.main import create_app

pytestmark = pytest.mark.integration

MES_OBJECTIFS = "/api/v1/me/goals"
APERCU = "/api/v1/me/goals/preview"
CHANGEMENTS = "/api/v1/me/goal-changes"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}

AUTREFOIS = date(2020, 1, 10)
PLUS_TARD = date(2099, 1, 10)
BORNES = {
    "energy_kcal": {"min": 1200, "max": 4000, "step": 50},
    "protein_g": {"min": 40, "max": 250, "step": 5},
}


def objectifs_de(membre: UUID) -> str:
    return f"/api/v1/household/members/{membre}/goals"


def courant(personne: UUID, energie: int, proteines: int) -> None:
    """Le premier objectif de la personne, en vigueur depuis 2020 : il vaut aujourd'hui."""
    assert regle(personne, a_paris(AUTREFOIS, 12), energie, proteines, AUTREFOIS) == ("ok", AUTREFOIS)


def en_attente(personne: UUID, energie: int, proteines: int) -> None:
    """Un changement enregistré en 2099 : il vaut le lendemain, encore à venir aujourd'hui."""
    effet = PLUS_TARD + timedelta(days=1)
    assert regle(personne, a_paris(PLUS_TARD, 12), energie, proteines, effet) == ("ok", effet)


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def foyer(fabrique: Fabrique) -> Foyer:
    return deux_membres(fabrique)


@pytest.fixture
def eve(fabrique: Fabrique) -> UUID:
    return fabrique.personne(fabrique.foyer()).id


async def lit(
    application: httpx.AsyncClient, fabrique: Fabrique, personne: UUID, url: str, **entetes: str
) -> httpx.Response:
    return await application.get(url, headers=cookie(fabrique.session(personne)) | entetes)


async def change(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    personne: UUID,
    corps: dict[str, object],
    cle: str | None = None,
) -> httpx.Response:
    """Un appui sur « Enregistrer », d'un appareil neuf (une session neuve) ; une clé neuve sauf si donnée."""
    entetes = cookie(fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'}
    return await application.post(CHANGEMENTS, json=corps, headers=entetes)


def changement(
    energie: int, proteines: int, effet: date, identifiant: UUID | None = None
) -> dict[str, object]:
    return {
        "id": str(identifiant or uuid4()),
        "energy_kcal": energie,
        "protein_g": proteines,
        "effective_from": effet.isoformat(),
    }


def carte(energie: int | None, proteines: int | None, en_attente_depuis: date | None) -> dict[str, object]:
    """La carte « Objectifs » de l'écran des réglages : les dernières valeurs, celles en attente comprises."""
    return {
        "state": "to_set" if energie is None else "set",
        "energy_kcal": energie,
        "protein_g": proteines,
        "pending": None if en_attente_depuis is None else {"effective_from": en_attente_depuis.isoformat()},
    }


def sans_l_heure(patch: dict[str, object]) -> dict[str, object]:
    """Le correctif sans `server_now`, après avoir vérifié qu'elle est un instant."""
    heure = patch.pop("server_now")
    assert isinstance(heure, str)
    assert datetime.fromisoformat(heure).tzinfo is not None
    return patch


# ── GET /me/goals ───────────────────────────────────────────────────────────────────────────────────────


async def test_sans_objectif_le_premier_vaudra_des_aujourdhui(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    reponse = await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)

    assert reponse.status_code == 200
    corps = reponse.json()
    assert isinstance(corps.pop("version"), str)
    assert corps == {
        "bounds": BORNES,
        "current": None,
        "pending": None,
        "latest": None,
        "per_meal": None,
        "first_time": True,
        "effective_from_next": aujourdhui_a_paris().isoformat(),
    }


async def test_un_objectif_en_vigueur_est_le_dernier_et_donne_la_part_d_un_repas(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    courant(foyer.sam, 2200, 160)

    corps = (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json()

    en_vigueur = {"energy_kcal": 2200, "protein_g": 160, "effective_from": AUTREFOIS.isoformat()}
    assert (corps["current"], corps["pending"], corps["latest"]) == (en_vigueur, None, en_vigueur)
    assert corps["per_meal"] == {"energy_kcal": 770, "protein_g": 56}
    assert corps["first_time"] is False
    assert corps["effective_from_next"] == (aujourdhui_a_paris() + timedelta(days=1)).isoformat()


async def test_un_changement_en_attente_est_le_dernier_et_donne_la_part_d_un_repas(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    courant(foyer.sam, 2200, 160)
    en_attente(foyer.sam, 2400, 165)

    corps = (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json()

    a_venir = {"energy_kcal": 2400, "protein_g": 165, "effective_from": "2099-01-11"}
    assert corps["current"] == {"energy_kcal": 2200, "protein_g": 160, "effective_from": "2020-01-10"}
    assert (corps["pending"], corps["latest"]) == (a_venir, a_venir)
    assert corps["per_meal"] == {"energy_kcal": 840, "protein_g": 58}


async def test_on_ne_lit_que_les_siens(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, eve: UUID
) -> None:
    courant(foyer.sam, 2200, 160)
    courant(foyer.lea, 1850, 115)
    en_attente(foyer.lea, 1750, 105)
    courant(eve, 3150, 235)

    for lectrice, attendu in ((foyer.lea, (1850, 1750)), (eve, (3150, None))):
        reponse = await lit(application, fabrique, lectrice, MES_OBJECTIFS)
        corps = reponse.json()
        assert corps["current"]["energy_kcal"] == attendu[0]
        assert (corps["pending"] or {}).get("energy_kcal") == attendu[1]
        assert str(foyer.sam) not in reponse.text


async def test_mes_objectifs_portent_un_etag_fort_et_rendent_304_jusqu_au_changement(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    courant(foyer.sam, 2200, 160)
    premiere = await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)
    etag = premiere.headers["ETag"]
    assert etag.startswith('"')
    assert premiere.headers["Cache-Control"] == "no-store"

    inchangee = await lit(application, fabrique, foyer.sam, MES_OBJECTIFS, **{"If-None-Match": etag})
    assert (inchangee.status_code, inchangee.content, inchangee.headers["ETag"]) == (304, b"", etag)

    en_attente(foyer.sam, 2400, 165)
    changee = await lit(application, fabrique, foyer.sam, MES_OBJECTIFS, **{"If-None-Match": etag})
    assert changee.status_code == 200
    assert changee.headers["ETag"] != etag
    assert changee.json()["version"] != premiere.json()["version"]


# ── GET /me/goals/preview ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("energie", "proteines", "part"),
    [(2200, 160, {"energy_kcal": 770, "protein_g": 56}), (2400, 160, {"energy_kcal": 840, "protein_g": 56})],
)
async def test_l_apercu_donne_la_part_d_un_repas_sans_rien_ecrire(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    foyer: Foyer,
    energie: int,
    proteines: int,
    part: dict[str, int],
) -> None:
    url = f"{APERCU}?energy_kcal={energie}&protein_g={proteines}"
    reponse = await lit(application, fabrique, foyer.sam, url)

    assert (reponse.status_code, reponse.json()) == (200, {"per_meal": part})
    assert (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json()["first_time"] is True


@pytest.mark.parametrize(
    ("energie", "proteines", "en_cause"),
    [
        (1150, 160, "energy_kcal"),
        (4050, 160, "energy_kcal"),
        (1225, 160, "energy_kcal"),
        (2200, 255, "protein_g"),
        (2200, 37, "protein_g"),
        (2200, 163, "protein_g"),
        (1150, 255, "energy_kcal"),
    ],
)
async def test_un_apercu_hors_bornes_rend_les_bornes(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    foyer: Foyer,
    energie: int,
    proteines: int,
    en_cause: str,
) -> None:
    url = f"{APERCU}?energy_kcal={energie}&protein_g={proteines}"
    reponse = await lit(application, fabrique, foyer.sam, url)

    assert reponse.status_code == 422
    corps = reponse.json()
    assert corps["code"] == "objectif_hors_bornes"
    assert {cle: corps[cle] for cle in ("min", "max", "step")} == BORNES[en_cause]
    assert [erreur["parameter"] for erreur in corps["errors"]] == [{"name": en_cause, "in": "query"}]


# ── GET /household/members/{member_id}/goals ────────────────────────────────────────────────────────────


async def test_sam_lit_les_objectifs_de_lea_et_ses_jauges_du_jour(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    courant(foyer.lea, 1800, 90)
    en_attente(foyer.lea, 1900, 95)
    aujourdhui = aujourdhui_a_paris()
    mange(fabrique, foyer.lea, aujourdhui, "500", "20")

    reponse = await lit(application, fabrique, foyer.sam, objectifs_de(foyer.lea))

    assert reponse.status_code == 200
    assert reponse.json() == {
        "current": {"energy_kcal": 1800, "protein_g": 90, "effective_from": "2020-01-10"},
        "pending": {"energy_kcal": 1900, "protein_g": 95, "effective_from": "2099-01-11"},
        "today": {
            "day": aujourdhui.isoformat(),
            "energy": {"value": 500, "goal": 1800},
            "protein": {"value": 20, "goal": 90},
        },
    }


async def test_lea_sans_objectif_se_lit_sans_objectif_et_non_introuvable(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    reponse = await lit(application, fabrique, foyer.sam, objectifs_de(foyer.lea))

    assert reponse.status_code == 200
    assert reponse.json() == {
        "current": None,
        "pending": None,
        "today": {
            "day": aujourdhui_a_paris().isoformat(),
            "energy": {"value": 0, "goal": None},
            "protein": {"value": 0, "goal": None},
        },
    }


async def test_ni_soi_meme_ni_un_autre_foyer_ni_un_inconnu_ne_se_lisent_comme_l_autre(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, eve: UUID
) -> None:
    courant(foyer.sam, 2200, 160)
    courant(eve, 3150, 235)

    for membre in (foyer.sam, eve, uuid4()):
        reponse = await lit(application, fabrique, foyer.sam, objectifs_de(membre))
        assert reponse.status_code == 404
        assert reponse.json()["code"] == "membre_introuvable"


async def test_lea_partie_n_est_plus_visible_et_ne_lit_plus_les_siens(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    courant(foyer.lea, 1800, 90)
    session_de_lea = cookie(fabrique.session(foyer.lea))
    quitte_le_foyer(foyer.lea)

    vue_par_sam = await lit(application, fabrique, foyer.sam, objectifs_de(foyer.lea))
    assert (vue_par_sam.status_code, vue_par_sam.json()["code"]) == (404, "membre_introuvable")
    for url in (MES_OBJECTIFS, objectifs_de(foyer.sam), f"{APERCU}?energy_kcal=2200&protein_g=160"):
        reponse = await application.get(url, headers=session_de_lea)
        assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_les_objectifs_de_l_autre_portent_un_etag_fort_et_rendent_304(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    courant(foyer.lea, 1800, 90)
    url = objectifs_de(foyer.lea)
    etag = (await lit(application, fabrique, foyer.sam, url)).headers["ETag"]

    inchangee = await lit(application, fabrique, foyer.sam, url, **{"If-None-Match": etag})
    assert (inchangee.status_code, inchangee.content) == (304, b"")

    mange(fabrique, foyer.lea, aujourdhui_a_paris(), "500", "20")
    changee = await lit(application, fabrique, foyer.sam, url, **{"If-None-Match": etag})
    assert changee.status_code == 200


# ── POST /me/goal-changes ───────────────────────────────────────────────────────────────────────────────


async def test_le_premier_objectif_vaut_des_aujourdhui(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    aujourdhui = aujourdhui_a_paris()

    reponse = await change(application, fabrique, foyer.sam, changement(2200, 160, aujourdhui))

    assert (reponse.status_code, reponse.headers["Location"]) == (201, MES_OBJECTIFS)
    corps = reponse.json()
    assert sans_l_heure(corps["patch"]) == {"cards": {"goals": carte(2200, 160, None)}}
    assert (corps["outcome"], corps["effective_from"]) == ("done", aujourdhui.isoformat())
    lus = (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json()
    en_vigueur = {"energy_kcal": 2200, "protein_g": 160, "effective_from": aujourdhui.isoformat()}
    assert (lus["current"], lus["pending"], lus["first_time"]) == (en_vigueur, None, False)


async def test_un_changement_vaut_des_demain_et_le_dernier_du_jour_l_emporte(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    courant(foyer.sam, 2200, 160)
    demain = aujourdhui_a_paris() + timedelta(days=1)

    premier = await change(application, fabrique, foyer.sam, changement(2400, 165, demain))
    second = await change(application, fabrique, foyer.sam, changement(2300, 150, demain))

    assert (premier.status_code, second.status_code) == (201, 201)
    assert sans_l_heure(premier.json()["patch"])["cards"]["goals"] == carte(2400, 165, demain)
    assert sans_l_heure(second.json()["patch"])["cards"]["goals"] == carte(2300, 150, demain)
    lus = (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json()
    a_venir = {"energy_kcal": 2300, "protein_g": 150, "effective_from": demain.isoformat()}
    # « Comme avant » remet `latest` : le dernier enregistré, pas le premier du jour.
    assert (lus["pending"], lus["latest"]) == (a_venir, a_venir)
    assert lus["current"] == {"energy_kcal": 2200, "protein_g": 160, "effective_from": AUTREFOIS.isoformat()}


async def test_un_double_appui_n_ecrit_qu_une_fois(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    corps, cle = changement(2200, 160, aujourdhui_a_paris()), str(uuid4())

    premier = await change(application, fabrique, foyer.sam, corps, cle)
    rejoue = await change(application, fabrique, foyer.sam, corps, cle)

    # Le rejeu rend la réponse gardée (`201`) : la route n'a pas tourné une seconde fois, elle rendrait `200`.
    assert (rejoue.status_code, rejoue.content) == (201, premier.content)
    lignes = fabrique.admin.execute(
        "select count(*) from public.nutrition_target where user_profile_id = %s", (foyer.sam,)
    ).fetchone()
    assert lignes == (1,)


async def test_le_meme_changement_d_un_autre_appareil_est_deja_fait(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    demain = aujourdhui_a_paris() + timedelta(days=1)
    courant(foyer.sam, 2200, 160)
    corps = changement(2400, 165, demain)

    premier = await change(application, fabrique, foyer.sam, corps)
    second = await change(application, fabrique, foyer.sam, corps)

    assert (premier.status_code, second.status_code) == (201, 200)
    assert "Location" not in second.headers
    deja = second.json()
    assert (deja["outcome"], deja["effective_from"]) == ("already_done", demain.isoformat())
    assert sans_l_heure(deja["patch"])["cards"]["goals"] == carte(2400, 165, demain)


@pytest.mark.parametrize("deja_un_objectif", [False, True])
async def test_une_date_d_effet_perimee_rend_409_avec_la_bonne_et_l_etat_a_jour(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, deja_un_objectif: bool
) -> None:
    """L'aperçu vu avant minuit : la personne confirme la date que la base calcule maintenant."""
    aujourdhui = aujourdhui_a_paris()
    if deja_un_objectif:
        courant(foyer.sam, 2200, 160)
    attendue = aujourdhui + timedelta(days=1) if deja_un_objectif else aujourdhui
    perimee = aujourdhui if deja_un_objectif else aujourdhui + timedelta(days=1)
    avant = (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json()

    reponse = await change(application, fabrique, foyer.sam, changement(2400, 165, perimee))

    assert reponse.status_code == 409
    corps = reponse.json()
    assert (corps["code"], corps["effective_from"]) == ("date_d_effet_changee", attendue.isoformat())
    etat = carte(2200, 160, None) if deja_un_objectif else carte(None, None, None)
    assert sans_l_heure(corps["settings"]) == {"cards": {"goals": etat}}
    assert (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json() == avant


async def test_un_identifiant_deja_pris_rend_409_sans_rien_dire_de_l_autre(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, eve: UUID
) -> None:
    aujourdhui = aujourdhui_a_paris()
    identifiant = uuid4()
    assert (
        await change(application, fabrique, foyer.sam, changement(2200, 160, aujourdhui, identifiant))
    ).is_success

    autre_contenu = await change(
        application, fabrique, foyer.sam, changement(2250, 160, aujourdhui, identifiant)
    )
    chez_eve = await change(application, fabrique, eve, changement(2200, 160, aujourdhui, identifiant))

    assert autre_contenu.status_code == 409
    assert autre_contenu.json()["code"] == "identifiant_deja_utilise"
    assert sans_l_heure(autre_contenu.json()["settings"])["cards"]["goals"] == carte(2200, 160, None)
    assert chez_eve.status_code == 409
    assert chez_eve.json()["code"] == "identifiant_deja_utilise"
    assert sans_l_heure(chez_eve.json()["settings"])["cards"]["goals"] == carte(None, None, None)
    assert (await lit(application, fabrique, eve, MES_OBJECTIFS)).json()["first_time"] is True


@pytest.mark.parametrize(
    ("energie", "proteines", "en_cause"),
    [
        (1150, 160, "energy_kcal"),
        (2200, 255, "protein_g"),
        (2200, 163, "protein_g"),
        (1150, 255, "energy_kcal"),
    ],
)
async def test_un_objectif_hors_bornes_rend_422_avant_toute_ecriture(
    application: httpx.AsyncClient,
    fabrique: Fabrique,
    foyer: Foyer,
    energie: int,
    proteines: int,
    en_cause: str,
) -> None:
    aujourdhui, cle = aujourdhui_a_paris(), str(uuid4())

    refuse = await change(application, fabrique, foyer.sam, changement(energie, proteines, aujourdhui), cle)

    assert refuse.status_code == 422
    corps = refuse.json()
    assert corps["code"] == "objectif_hors_bornes"
    assert {borne: corps[borne] for borne in ("min", "max", "step")} == BORNES[en_cause]
    assert [erreur["pointer"] for erreur in corps["errors"]] == [f"/{en_cause}"]
    # Ni l'objectif ni la réponse ne sont gardés : la même clé sert à l'envoi corrigé.
    corrige = await change(application, fabrique, foyer.sam, changement(2200, 160, aujourdhui), cle)
    assert corrige.status_code == 201


async def test_un_changement_sans_cle_d_idempotence_est_refuse(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    reponse = await application.post(
        CHANGEMENTS,
        json=changement(2200, 160, aujourdhui_a_paris()),
        headers=cookie(fabrique.session(foyer.sam)) | ECRITURE,
    )

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert (await lit(application, fabrique, foyer.sam, MES_OBJECTIFS)).json()["first_time"] is True


async def test_lea_partie_ne_regle_plus_d_objectif(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer
) -> None:
    session_de_lea = cookie(fabrique.session(foyer.lea))
    quitte_le_foyer(foyer.lea)

    reponse = await application.post(
        CHANGEMENTS,
        json=changement(2200, 160, aujourdhui_a_paris()),
        headers=session_de_lea | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
    )

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


# ── Lecture seule, session ──────────────────────────────────────────────────────────────────────────────


def test_les_objectifs_ne_se_servent_qu_en_lecture() -> None:
    routes = {
        (methode, route.path)
        for route in routes_de_l_api(create_app(reglages("local")))
        if "/goals" in route.path
        for methode in route.methods or []
    }
    assert routes == {
        ("GET", MES_OBJECTIFS),
        ("GET", APERCU),
        ("GET", "/api/v1/household/members/{member_id}/goals"),
    }


@pytest.mark.parametrize("methode", ["POST", "PUT", "PATCH", "DELETE"])
async def test_une_ecriture_sur_les_objectifs_de_l_autre_ne_trouve_aucune_route(
    application: httpx.AsyncClient, fabrique: Fabrique, foyer: Foyer, methode: str
) -> None:
    """Aucune route n'écrit les objectifs de l'autre : Sam, connecté, reçoit `405` et la méthode servie."""
    courant(foyer.lea, 1800, 90)
    session_de_sam = cookie(fabrique.session(foyer.sam))
    avant = (await application.get(objectifs_de(foyer.lea), headers=session_de_sam)).json()

    reponse = await application.request(
        methode,
        objectifs_de(foyer.lea),
        json={"energy_kcal": 1200, "protein_g": 40},
        headers=session_de_sam | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
    )

    assert (reponse.status_code, reponse.headers.get("Allow")) == (405, "GET")
    assert (await application.get(objectifs_de(foyer.lea), headers=session_de_sam)).json() == avant


@pytest.mark.parametrize(
    "url",
    [MES_OBJECTIFS, f"{APERCU}?energy_kcal=2200&protein_g=160", objectifs_de(uuid4())],
    # Des noms fixes : pytest-xdist refuse une collecte qui diffère d'un processus à l'autre.
    ids=["mes-objectifs", "apercu", "objectifs-d-un-membre"],
)
async def test_sans_session_c_est_401(application: httpx.AsyncClient, url: str) -> None:
    assert (await application.get(url)).status_code == 401


async def test_un_changement_sans_session_c_est_401(application: httpx.AsyncClient) -> None:
    reponse = await application.post(
        CHANGEMENTS,
        json=changement(2200, 160, aujourdhui_a_paris()),
        headers=ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
    )

    assert reponse.status_code == 401
