"""Spec § 3.10, § 4 : la session lue en base, de bout en bout par l'application (HTTP, pool, RLS).

Base locale par défaut ; `POPOTE_TEST_DSN_API` et `POPOTE_TEST_DSN_ADMIN` les rejouent sur un autre serveur.
"""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from _client import NOM_DU_COOKIE, application_de_test, client_de, cookie
from _connexions import DSN_API, DSN_API_DISTANT
from _fabrique import Fabrique, jeton_et_empreinte
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from popote_api.infra.db import Base, Pool, cree_pool
from popote_api.schemas.base import Entree
from popote_api.security.session import DEFI_D_AUTHENTIFICATION, PersonneDeLaSession, RouteSansTransaction

pytestmark = pytest.mark.integration

URL = "/api/v1/essai/qui"
CINQ_MINUTES = timedelta(minutes=5)

routeur = APIRouter()


@routeur.get("/essai/qui")
async def qui(personne: PersonneDeLaSession) -> dict[str, Any]:
    await personne.curseur.execute(
        "select current_user as role, session_user as connexion, auth.uid() as uid, "
        "(select array_agg(id) from public.user_profile) as profils, "
        "(select array_agg(id) from public.household) as foyers"
    )
    ligne = await personne.curseur.fetchone()
    assert ligne is not None
    return {"personne": str(personne.id), **{k: _texte(v) for k, v in ligne.items()}}


class Corps(Entree):
    nombre: int


@routeur.post("/essai/ecrit")
async def ecrit(corps: Corps, personne: PersonneDeLaSession) -> dict[str, int]:
    return {"nombre": corps.nombre}


@routeur.get("/essai/absent")
async def absent(personne: PersonneDeLaSession) -> dict[str, int]:
    raise HTTPException(404)


def _texte(valeur: object) -> object:
    if isinstance(valeur, list):
        return sorted(str(v) for v in valeur)
    return str(valeur)


async def test_une_session_valide_donne_le_contexte_de_sa_personne(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    session = fabrique.session(personne.id)
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        reponse = await client.get(URL, headers=cookie(session))
    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["personne"] == str(personne.id)
    # La lecture de la session s'est faite sous `popote_api`, puis `authenticated` a été emprunté, dans la
    # même transaction : le rôle et l'identité sont ceux de la personne.
    assert (corps["role"], corps["connexion"], corps["uid"]) == (
        "authenticated",
        "popote_api",
        str(personne.id),
    )


async def test_deux_foyers_ne_voient_que_le_leur(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    moi = fabrique.personne(fabrique.foyer())
    autre = fabrique.personne(fabrique.foyer())
    sessions = {"moi": fabrique.session(moi.id), "autre": fabrique.session(autre.id)}
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        vus = {nom: (await client.get(URL, headers=cookie(s))).json() for nom, s in sessions.items()}
    assert vus["moi"]["profils"] == [str(moi.id)]
    assert vus["moi"]["foyers"] == [str(moi.foyer_id)]
    assert vus["autre"]["profils"] == [str(autre.id)]
    assert vus["autre"]["foyers"] == [str(autre.foyer_id)]


async def test_une_requete_n_emprunte_qu_une_connexion_au_pool(
    base: Base, pools: tuple[Pool, Pool], monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    api, _ = pools
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        avant = api.get_stats().get("requests_num", 0)
        await client.get(URL, headers=cookie(session))
        apres = api.get_stats().get("requests_num", 0)
    assert apres - avant == 1


async def test_une_route_sans_transaction_ne_tient_aucune_connexion_pendant_son_travail(
    base: Base, pools: tuple[Pool, Pool], monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    api, _ = pools
    en_usage_pendant_la_route: list[int] = []
    exterieur = APIRouter(route_class=RouteSansTransaction)

    @exterieur.get("/essai/exterieur")
    async def appelle(personne: PersonneDeLaSession) -> dict[str, str]:
        # Le temps d'un appel à un service extérieur : aucun des emplacements du pool n'est tenu.
        statistiques = api.get_stats()
        en_usage_pendant_la_route.append(statistiques["pool_size"] - statistiques["pool_available"])
        return {"personne": str(personne.id)}

    personne = fabrique.personne(fabrique.foyer())
    async with client_de(application_de_test(base, monkeypatch, exterieur)) as client:
        reponse = await client.get("/api/v1/essai/exterieur", headers=cookie(fabrique.session(personne.id)))
        sans_session = await client.get("/api/v1/essai/exterieur")
    assert (reponse.status_code, reponse.json()) == (200, {"personne": str(personne.id)})
    assert en_usage_pendant_la_route == [0]
    assert sans_session.status_code == 401


def _vue_il_y_a_une_heure() -> dict[str, Any]:
    return {"vue_il_y_a": timedelta(hours=1)}


@pytest.mark.parametrize(
    ("refus", "code"),
    [
        ({"echeance_dans": -timedelta(minutes=1)}, "pas_de_session"),
        ({"echeance_dans": -timedelta(days=1), "absolue_dans": -timedelta(seconds=1)}, "pas_de_session"),
        # Fermée (déconnexion, appareil fermé ailleurs, départ) : « Cet appareil a été déconnecté ».
        ({"revoquee": True}, "session_fermee"),
        ({"revoquee": True, "echeance_dans": -timedelta(minutes=1)}, "session_fermee"),
    ],
    ids=["echue", "au_bout_des_90_jours", "revoquee", "revoquee_puis_echue"],
)
async def test_une_session_refusee_rend_401(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, refus: dict[str, Any], code: str
) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id, **refus)
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        reponse = await client.get(URL, headers=cookie(session))
    assert reponse.status_code == 401
    assert reponse.headers["content-type"] == "application/problem+json"
    assert reponse.headers["www-authenticate"] == DEFI_D_AUTHENTIFICATION
    assert reponse.json()["code"] == code


async def test_un_jeton_inconnu_rend_401(base: Base, monkeypatch: pytest.MonkeyPatch) -> None:
    jeton, _ = jeton_et_empreinte()
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        reponse = await client.get(URL, headers={"Cookie": f"__Host-popote_session={jeton}"})
    assert reponse.status_code == 401
    assert reponse.json()["code"] == "pas_de_session"


@pytest.mark.parametrize(
    "bascule",
    [
        "update auth.users set banned_until = now() + interval '1 hour' where id = %s",
        "update auth.users set deleted_at = now() where id = %s",
    ],
    ids=["bannie", "supprimee"],
)
@pytest.mark.parametrize("revoquee", [False, True], ids=["ouverte", "fermee"])
async def test_une_personne_bannie_ou_supprimee_rend_401(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, bascule: str, revoquee: bool
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    session = fabrique.session(personne.id, revoquee=revoquee)
    fabrique.admin.execute(bascule, (personne.id,))  # type: ignore[call-overload]  # texte constant du test
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        reponse = await client.get(URL, headers=cookie(session))
    # Même fermée, la session d'un compte banni ou supprimé ne dit rien de plus que l'absence de session.
    assert (reponse.status_code, reponse.json()["code"]) == (401, "pas_de_session")


def derniere_activite(fabrique: Fabrique, session_id: object) -> object:
    ligne = fabrique.admin.execute(
        "select last_seen_at from public.login_session where id = %s", (session_id,)
    ).fetchone()
    assert ligne is not None
    return ligne[0]


async def test_last_seen_at_n_est_pas_reecrit_a_chaque_requete(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id, vue_il_y_a=CINQ_MINUTES * 2)
    ancienne = derniere_activite(fabrique, session.id)
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        await client.get(URL, headers=cookie(session))
        apres_la_premiere = derniere_activite(fabrique, session.id)
        await client.get(URL, headers=cookie(session))
        apres_la_seconde = derniere_activite(fabrique, session.id)
    assert apres_la_premiere != ancienne  # vue depuis plus de 5 minutes : repoussée
    assert apres_la_seconde == apres_la_premiere  # vue à l'instant : laissée telle quelle


async def test_une_route_qui_echoue_rend_son_erreur_et_l_activite_est_deja_ecrite(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    """L'activité s'écrit dans sa propre transaction, validée AVANT celle de la route (A2)."""
    from popote_api.errors import Probleme

    echec = APIRouter()

    @echec.get("/essai/echec")
    async def echoue(personne: PersonneDeLaSession) -> None:
        raise Probleme(409, "conflit", "Essai.")

    session = fabrique.session(fabrique.personne(fabrique.foyer()).id, vue_il_y_a=CINQ_MINUTES * 2)
    ancienne = derniere_activite(fabrique, session.id)
    async with client_de(application_de_test(base, monkeypatch, echec)) as client:
        reponse = await client.get("/api/v1/essai/echec", headers=cookie(session))
    assert reponse.status_code == 409
    assert derniere_activite(fabrique, session.id) != ancienne


async def test_la_connexion_est_rendue_au_pool_avant_que_la_reponse_parte(
    base: Base, pools: tuple[Pool, Pool], monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    api, _ = pools
    disponibles_pendant_l_envoi: list[int] = []
    flux = APIRouter()

    @flux.get("/essai/flux")
    async def envoie(personne: PersonneDeLaSession) -> StreamingResponse:
        async def corps() -> AsyncIterator[bytes]:
            # Le corps part après la route : la transaction doit être finie, sa connexion de retour au pool.
            disponibles_pendant_l_envoi.append(api.get_stats().get("pool_available", 0))
            yield b"ok"

        return StreamingResponse(corps())

    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    async with client_de(application_de_test(base, monkeypatch, flux)) as client:
        reponse = await client.get("/api/v1/essai/flux", headers=cookie(session))
    assert reponse.status_code == 200
    assert disponibles_pendant_l_envoi == [1]


@pytest.mark.skipif(DSN_API_DISTANT is not None, reason="les options de connexion passent mal un pooler")
async def test_les_delais_de_l_api_bornent_la_transaction_de_la_session(
    monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    # La connexion arrive sans borne (les options du client priment sur `alter role`) : seuls les `set local`
    # de `Base.session` peuvent poser les délais que la route lit ensuite.
    delais = APIRouter()

    @delais.get("/essai/delais")
    async def lit(personne: PersonneDeLaSession) -> dict[str, str]:
        await personne.curseur.execute(
            "select current_setting('statement_timeout') as s, current_setting('lock_timeout') as l"
        )
        ligne = await personne.curseur.fetchone()
        assert ligne is not None
        return {"statement_timeout": ligne["s"], "lock_timeout": ligne["l"]}

    pool = cree_pool(f"{DSN_API}?options=-c%20statement_timeout%3D0%20-c%20lock_timeout%3D0", 1)
    await pool.open(wait=False)
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    try:
        async with client_de(application_de_test(Base(pool, None), monkeypatch, delais)) as client:
            reponse = await client.get("/api/v1/essai/delais", headers=cookie(session))
    finally:
        await pool.close()
    assert reponse.json() == {"statement_timeout": "8s", "lock_timeout": "5s"}


async def test_la_limite_par_personne_compte_par_session_et_arrete_la_cent_vingt_et_unieme_lecture(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    autre = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    app = application_de_test(base, monkeypatch, routeur)
    async with client_de(app) as client:
        statuts = [(await client.get(URL, headers=cookie(session))).status_code for _ in range(121)]
        arretee = await client.get(URL, headers=cookie(session))
        intacte = await client.get(URL, headers=cookie(autre))
    assert statuts == [200] * 120 + [429]
    assert arretee.headers["retry-after"]
    assert intacte.status_code == 200


async def test_la_limite_par_personne_compte_toutes_les_sessions_de_la_meme_personne(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    premiere, seconde = fabrique.session(personne.id), fabrique.session(personne.id)
    app = application_de_test(base, monkeypatch, routeur)
    async with client_de(app) as client:
        for _ in range(120):
            await client.get(URL, headers=cookie(premiere))
        autre_session = await client.get(URL, headers=cookie(seconde))
    assert autre_session.status_code == 429


async def test_un_cookie_invente_n_ouvre_aucun_compteur_par_personne(
    base: Base, monkeypatch: pytest.MonkeyPatch
) -> None:
    jeton, _ = jeton_et_empreinte()
    app = application_de_test(base, monkeypatch, routeur)
    async with client_de(app) as client:
        reponse = await client.get(URL, headers={"Cookie": f"__Host-popote_session={jeton}"})
    assert reponse.status_code == 401
    assert app.state.debit.personne._fenetres == {}


async def test_une_fois_la_session_validee_les_refus_de_la_route_gardent_leur_statut(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    """Le `401` de la fermeture (405, 404 et 422 sans session) ne couvre pas une route qui a lu la session."""
    entetes = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))
    ecriture = entetes | {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        mauvais_type = await client.post("/api/v1/essai/ecrit", json={"nombre": "x"}, headers=ecriture)
        absent_ = await client.get("/api/v1/essai/absent", headers=entetes)
    assert (mauvais_type.status_code, mauvais_type.json()["code"]) == (422, "donnees_invalides")
    assert (absent_.status_code, absent_.json()["code"]) == (404, "introuvable")


async def test_un_refus_d_avant_la_session_garde_son_statut_quand_le_cookie_ouvre_une_session(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    """FastAPI lit le JSON et le routeur répond avant la dépendance : un `401` dirait à une personne
    connectée qu'elle ne l'est plus, et le front la déconnecterait."""
    entetes = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))
    ecriture = entetes | {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
    json_casse = ecriture | {"Content-Type": "application/json"}
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        casse = await client.post("/api/v1/essai/ecrit", content=b"{pas du json", headers=json_casse)
        inconnue = await client.get("/api/v1/essai/inconnue", headers=entetes)
        methode = await client.delete("/api/v1/essai/ecrit", headers=ecriture)
    assert (casse.status_code, casse.json()["code"]) == (422, "donnees_invalides")
    assert [erreur["pointer"] for erreur in casse.json()["errors"]] == [""]
    assert (inconnue.status_code, inconnue.json()["code"]) == (404, "introuvable")
    assert (methode.status_code, methode.headers["allow"]) == (405, "POST")


async def test_un_refus_d_avant_la_session_reste_un_401_sans_session_ouverte(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
) -> None:
    fermee = fabrique.session(fabrique.personne(fabrique.foyer()).id, revoquee=True)
    jeton_invente, _ = jeton_et_empreinte()
    origine = {
        "Origin": "http://localhost:5173",
        "X-Popote-Client": "web",
        "Content-Type": "application/json",
    }
    cookies = {
        "aucun": {},
        "invente": {"Cookie": f"{NOM_DU_COOKIE}={jeton_invente}"},
        "mal_forme": {"Cookie": f"{NOM_DU_COOKIE}=pas-un-jeton"},
        "fermee": cookie(fermee),
    }
    async with client_de(application_de_test(base, monkeypatch, routeur)) as client:
        statuts = {
            nom: (await client.post("/api/v1/essai/ecrit", content=b"{pas", headers=c | origine)).json()[
                "code"
            ]
            for nom, c in cookies.items()
        }
    assert statuts == dict.fromkeys(cookies, "pas_de_session")
