"""`/api/v1/household/kitchen` de bout en bout (G8a, R5) : lire la cuisine, régler un appareil, le complément.

Données inventées.
"""

import asyncio
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _course import attend_un_verrou
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que, seme_foyer

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

Admin = psycopg.Connection[tuple[object, ...]]

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CUISINE = "/api/v1/household/kitchen"
COMPLEMENT = f"{CUISINE}/supplement"


def appareil(code: str) -> str:
    return f"{CUISINE}/appliances/{code}"


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def catalogue(fabrique: Fabrique) -> dict[str, int]:
    lignes = fabrique.admin.execute("select code, default_capacity from public.appliance_catalog").fetchall()
    assert lignes, "le catalogue des appareils est vide : lancer `npm run seed`"
    return {str(code): int(str(capacite)) for code, capacite in lignes}


@pytest.fixture
def sam(fabrique: Fabrique, catalogue: dict[str, int]) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique, sam: Personne) -> Personne:
    return fabrique.personne(sam.foyer_id)


def produit(admin: Admin, foyer: UUID, label: str, *, protein_100g: int = 12) -> UUID:
    ligne = admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
        " values (%s, %s, 95, %s, 'pot', 125) returning id",
        (foyer, label, protein_100g),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def cle() -> dict[str, str]:
    return {"Idempotency-Key": f'"{uuid4()}"'}


def version(numero: int) -> dict[str, str]:
    return {"If-Match": f'"v{numero}"'}


async def lis(client: httpx.AsyncClient, session: SessionDeTest) -> httpx.Response:
    return await client.get(CUISINE, headers=cookie(session))


async def ecris(
    client: httpx.AsyncClient,
    session: SessionDeTest,
    chemin: str,
    corps: object,
    entetes: dict[str, str],
    idempotence: dict[str, str] | None = None,
) -> httpx.Response:
    return await client.put(
        chemin,
        json=corps,
        headers=cookie(session) | ECRITURE | (cle() if idempotence is None else idempotence) | entetes,
    )


def possedes(cuisine: dict[str, Any]) -> list[str]:
    return [a["code"] for a in cuisine["appliances"] if a["owned"]]


async def test_la_cuisine_non_reglee_rend_tout_le_catalogue_a_la_version_zero(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, catalogue: dict[str, int]
) -> None:
    session = fabrique.session(sam.id)
    reponse = await lis(client, session)
    assert reponse.status_code == 200
    assert reponse.headers["etag"] == '"v0"'
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.json() == {
        "version": 0,
        "configured": False,
        "appliances": [
            {"code": code, "owned": True, "capacity": capacite, "default_capacity": capacite}
            for code, capacite in sorted(catalogue.items())
        ],
        "supplement": None,
    }
    deja_vue = await client.get(CUISINE, headers=cookie(session) | {"If-None-Match": '"v0"'})
    assert deja_vue.status_code == 304


async def test_eteindre_un_appareil_rend_la_cuisine_a_jour_et_sa_carte(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, catalogue: dict[str, int]
) -> None:
    session = fabrique.session(sam.id)
    reponse = await ecris(client, session, appareil("four"), {"owned": False}, version(0))
    assert reponse.status_code == 200
    assert reponse.headers["etag"] == '"v1"'
    corps = reponse.json()
    assert (corps["version"], corps["configured"]) == (1, True)
    allumes = sorted(code for code in catalogue if code != "four")
    assert possedes(corps) == allumes
    assert {"code": "four", "owned": False, "capacity": None, "default_capacity": catalogue["four"]} in corps[
        "appliances"
    ]
    assert corps["patch"]["cards"] == {"kitchen": {"state": "set", "appliances": allumes, "supplement": None}}
    assert datetime.fromisoformat(corps["patch"]["server_now"]).tzinfo is not None
    lue = (await lis(client, session)).json()
    assert lue == {k: v for k, v in corps.items() if k != "patch"}


async def test_la_capacite_se_regle_et_un_appareil_rallume_reprend_la_sienne(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, catalogue: dict[str, int]
) -> None:
    session = fabrique.session(sam.id)
    plaque = (
        await ecris(client, session, appareil("plaques"), {"owned": True, "capacity": 3}, version(0))
    ).json()
    assert next(a for a in plaque["appliances"] if a["code"] == "plaques")["capacity"] == 3
    await ecris(client, session, appareil("four"), {"owned": False}, version(1))
    rallume = (await ecris(client, session, appareil("four"), {"owned": True}, version(2))).json()
    assert next(a for a in rallume["appliances"] if a["code"] == "four")["capacity"] == catalogue["four"]
    # Allumé sans capacité : il garde la sienne ; rien ne change, la version non plus.
    inchange = await ecris(client, session, appareil("plaques"), {"owned": True}, version(3))
    assert inchange.status_code == 200
    assert inchange.headers["etag"] == '"v3"'
    assert next(a for a in inchange.json()["appliances"] if a["code"] == "plaques")["capacity"] == 3


async def test_les_recettes_et_le_plan_d_une_session_lisent_les_appareils_reglees(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, catalogue: dict[str, int]
) -> None:
    """Critère 11 : « Cuisiner » et « Semaine et Frigo » lisent `private.appareils_du_foyer`."""
    session = fabrique.session(sam.id)
    await ecris(client, session, appareil("four"), {"owned": False}, version(0))
    await ecris(client, session, appareil("plaques"), {"owned": True, "capacity": 2}, version(1))
    lignes = fabrique.admin.execute(
        "select appliance_code, capacity from private.appareils_du_foyer(%s)", (sam.foyer_id,)
    ).fetchall()
    attendu = {code: capacite for code, capacite in catalogue.items() if code != "four"} | {"plaques": 2}
    assert {str(code): int(str(capacite)) for code, capacite in lignes} == attendu


async def test_deux_navigateurs_le_second_recoit_la_cuisine_a_jour_et_reessaie(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    chez_sam, chez_lea = fabrique.session(sam.id), fabrique.session(lea.id)
    lue_par_lea = await lis(client, chez_lea)
    assert lue_par_lea.headers["etag"] == '"v0"'
    assert (await ecris(client, chez_sam, appareil("four"), {"owned": False}, version(0))).status_code == 200
    refus = await ecris(client, chez_lea, appareil("plaques"), {"owned": True, "capacity": 3}, version(0))
    assert refus.status_code == 412
    assert refus.json()["code"] == "precondition_echouee"
    assert refus.headers["etag"] == '"v1"'
    assert refus.json()["current"] == (await lis(client, chez_lea)).json()
    assert "four" not in possedes(refus.json()["current"])
    reessai = await ecris(client, chez_lea, appareil("plaques"), {"owned": True, "capacity": 3}, version(1))
    assert reessai.status_code == 200
    finale = (await lis(client, chez_sam)).json()
    assert finale["version"] == 2
    assert "four" not in possedes(finale)
    assert next(a for a in finale["appliances"] if a["code"] == "plaques")["capacity"] == 3


async def test_deux_ecritures_simultanees_sur_la_meme_version_une_seule_passe(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    chez_sam, chez_lea = fabrique.session(sam.id), fabrique.session(lea.id)
    reponses = await asyncio.gather(
        ecris(client, chez_sam, appareil("four"), {"owned": False}, version(0)),
        ecris(client, chez_lea, appareil("plaques"), {"owned": False}, version(0)),
    )
    assert sorted(r.status_code for r in reponses) == [200, 412]
    assert (await lis(client, chez_sam)).json()["version"] == 1


async def test_le_rejeu_rend_la_meme_reponse_sans_refaire_l_effet(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    meme_cle = cle()
    premier = await ecris(client, session, appareil("four"), {"owned": False}, version(0), meme_cle)
    await ecris(client, session, appareil("four"), {"owned": True}, version(1))
    rejeu = await ecris(client, session, appareil("four"), {"owned": False}, version(0), meme_cle)
    assert rejeu.status_code == 200
    assert rejeu.json() == premier.json()
    lue = (await lis(client, session)).json()
    assert (lue["version"], "four" in possedes(lue)) == (2, True)


async def test_une_ecriture_exige_sa_cle_et_sa_version(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    for chemin, corps in ((appareil("four"), {"owned": False}), (COMPLEMENT, {"food_id": None})):
        sans_cle = await ecris(client, session, chemin, corps, version(0), {})
        assert (sans_cle.status_code, sans_cle.json()["code"]) == (400, "cle_idempotence_manquante")
        sans_version = await ecris(client, session, chemin, corps, {})
        assert (sans_version.status_code, sans_version.json()["code"]) == (428, "precondition_requise")
        etoile = await ecris(client, session, chemin, corps, {"If-Match": "*"})
        assert (etoile.status_code, etoile.json()["code"]) == (428, "precondition_requise")
        for autre_que_la_version in ('"*"', 'W/"v0"', '"0"'):
            refus = await ecris(client, session, chemin, corps, {"If-Match": autre_que_la_version})
            assert (refus.status_code, refus.json()["code"]) == (412, "precondition_echouee")
    assert (await lis(client, session)).json()["version"] == 0


async def test_un_appareil_hors_catalogue_est_introuvable(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    # L'appareil passe avant la version : une version périmée ne masque pas le chemin faux.
    reponse = await ecris(client, session, appareil("grille-pain"), {"owned": False}, version(7))
    assert (reponse.status_code, reponse.json()["code"]) == (404, "appareil_inconnu")


@pytest.mark.parametrize("code", ["%00", "four%0A", "FOUR", "a" * 65])
async def test_un_code_d_appareil_mal_forme_est_refuse_avant_la_base(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, code: str
) -> None:
    session = fabrique.session(sam.id)
    # Un octet nul n'atteindrait même pas la base : psycopg le refuse, sans code SQL, en `500`.
    reponse = await ecris(client, session, appareil(code), {"owned": False}, version(0))
    assert reponse.status_code == 422
    assert {"name": "code", "in": "path"} in [e.get("parameter") for e in reponse.json()["errors"]]
    assert (await lis(client, session)).json()["version"] == 0


@pytest.mark.parametrize(
    ("corps", "pointeur"),
    [
        ({"owned": True, "capacity": 0}, "/capacity"),
        ({"owned": True, "capacity": 9}, "/capacity"),
        ({"owned": True, "capacity": 2.5}, "/capacity"),
        ({"owned": True, "capacity": "3"}, "/capacity"),
        ({"owned": False, "capacity": 3}, "/capacity"),
        ({"owned": "oui"}, "/owned"),
        ({"capacity": 3}, "/owned"),
        ({"owned": True, "couleur": "rouge"}, "/couleur"),
    ],
)
async def test_un_reglage_d_appareil_mal_forme_est_refuse(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, corps: dict[str, Any], pointeur: str
) -> None:
    session = fabrique.session(sam.id)
    reponse = await ecris(client, session, appareil("four"), corps, version(0))
    assert reponse.status_code == 422
    assert pointeur in [e.get("pointer") for e in reponse.json()["errors"]]
    assert (await lis(client, session)).json()["version"] == 0


async def test_les_capacites_un_et_huit_sont_acceptees(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    assert (
        await ecris(client, session, appareil("four"), {"owned": True, "capacity": 1}, version(0))
    ).is_success
    assert (
        await ecris(client, session, appareil("four"), {"owned": True, "capacity": 8}, version(1))
    ).is_success


async def test_le_complement_se_choisit_puis_se_retire(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    skyr = produit(fabrique.admin, sam.foyer_id, "<b>Skyr</b>")
    choisi = await ecris(client, session, COMPLEMENT, {"food_id": str(skyr)}, version(0))
    assert choisi.status_code == 200
    assert choisi.headers["etag"] == '"v1"'
    attendu = {"food_id": str(skyr), "name": "<b>Skyr</b>", "protein_100g": 12}
    assert choisi.json()["supplement"] == attendu
    assert choisi.json()["patch"]["cards"]["kitchen"]["supplement"] == {"name": "<b>Skyr</b>"}
    assert (await lis(client, session)).json()["supplement"] == attendu
    retire = await ecris(client, session, COMPLEMENT, {"food_id": None}, version(1))
    assert retire.status_code == 200
    assert retire.json()["supplement"] is None
    assert retire.json()["patch"]["cards"]["kitchen"]["supplement"] is None


async def test_un_produit_sans_proteines_n_est_pas_un_complement(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    eau = produit(fabrique.admin, sam.foyer_id, "Eau", protein_100g=0)
    reponse = await ecris(client, session, COMPLEMENT, {"food_id": str(eau)}, version(0))
    assert reponse.status_code == 422
    assert reponse.json()["code"] == "complement_sans_proteines"
    assert (await lis(client, session)).json()["configured"] is False


async def test_le_produit_d_un_autre_foyer_est_introuvable(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    ailleurs = produit(fabrique.admin, fabrique.foyer(), "Skyr d'ailleurs")
    reponse = await ecris(client, session, COMPLEMENT, {"food_id": str(ailleurs)}, version(0))
    assert (reponse.status_code, reponse.json()["code"]) == (404, "produit_introuvable")
    inconnu = await ecris(client, session, COMPLEMENT, {"food_id": str(uuid4())}, version(0))
    assert inconnu.json() | {"instance": None} == reponse.json() | {"instance": None}


@pytest.mark.parametrize("corps", [{}, {"food_id": "skyr"}, {"food_id": None, "name": "Skyr"}])
async def test_un_choix_de_complement_mal_forme_est_refuse(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, corps: dict[str, Any]
) -> None:
    session = fabrique.session(sam.id)
    reponse = await ecris(client, session, COMPLEMENT, corps, version(0))
    assert reponse.status_code == 422


async def test_renommer_le_complement_change_l_etag_de_la_cuisine(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    await ecris(client, session, COMPLEMENT, {"food_id": str(skyr)}, version(0))
    fabrique.admin.execute("update public.aliment set label = 'Skyr nature' where id = %s", (skyr,))
    relue = await client.get(CUISINE, headers=cookie(session) | {"If-None-Match": '"v1"'})
    assert relue.status_code == 200
    assert relue.json()["supplement"]["name"] == "Skyr nature"


async def test_une_personne_sans_foyer_n_a_pas_de_cuisine(
    client: httpx.AsyncClient, fabrique: Fabrique, catalogue: dict[str, int]
) -> None:
    session = fabrique.session(fabrique.compte())
    for reponse in (
        await lis(client, session),
        await ecris(client, session, appareil("four"), {"owned": False}, version(0)),
        await ecris(client, session, COMPLEMENT, {"food_id": None}, version(0)),
    ):
        assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_un_depart_pendant_le_reglage_rend_aucun_foyer(
    client: httpx.AsyncClient, fabrique: Fabrique, catalogue: dict[str, int]
) -> None:
    """La route a vu le profil ; la fonction attend le verrou que tient le départ, puis ne le voit plus."""
    graine = seme_foyer(fabrique, a_deux=True)
    session = fabrique.session(graine.a.id)
    with connecte(DSN_API) as depart:
        en_tant_que(depart, graine.a.id)
        depart.execute("select public.quitte_le_foyer()")
        ecriture = asyncio.create_task(ecris(client, session, appareil("four"), {"owned": False}, version(0)))
        try:
            await attend_un_verrou(fabrique.admin, "regle_un_appareil", depart.info.backend_pid)
        except BaseException:
            depart.rollback()
            await asyncio.gather(ecriture, return_exceptions=True)
            raise
        depart.commit()
    reponse = await ecriture
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
    restantes = fabrique.admin.execute(
        "select count(*) from public.household_kitchen where household_id = %s", (graine.foyer_id,)
    ).fetchone()
    assert restantes == (0,)
