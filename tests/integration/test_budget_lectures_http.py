# ruff: noqa: F811
"""`POST /internal/budget/readings` de bout en bout : la passe signée, la base et un faux Enable Banking."""

import asyncio
import json
import logging
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from datetime import time as heure
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from _banque_http import Banque, Espion, banque, cle, espion  # noqa: F401
from _budget_http import Monde, monde  # noqa: F401
from _client import client_de
from fastapi import FastAPI
from pydantic import SecretStr
from test_budget_lecture_http import Branchement, branche

from popote_api.api import internes_budget
from popote_api.infra.banque import BanqueIndisponible
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.infra.db import Base
from popote_api.security import lectures, signature
from popote_api.security.classement_modele import PASS_DURATION_S, LabelClassifier, ModelClassificationReport

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("la passe du matin lit tous les joints dus de la base, ceux des autres tests compris"),
]

ROUTE = "/internal/budget/readings"
SECRET = "i" * 32
PARIS = ZoneInfo("Europe/Paris")
# Huit jours plus tard, à 7 h 05 : aucune fermeture laissée par un autre test (`purge_at` à 7 jours) n'est
# encore due, et le faux, qui suit l'heure vraie, ne reçoit aucune date à venir (`date_from` : J-89).
MATIN = datetime.combine(datetime.now(PARIS).date() + timedelta(days=8), heure(7, 5), PARIS)
RIEN = {
    "read": 0,
    "failed": 0,
    "rate_limited": 0,
    "lost_access": 0,
    "closed": 0,
    "closure_failed": 0,
    "remaining": 0,
    "stale": 0,
    "cron_alive": True,
}


@pytest.fixture
def application(monde: Monde, banque: Banque) -> FastAPI:
    app: FastAPI = monde.sam.client._transport.app  # type: ignore[attr-defined]
    app.state.settings = app.state.settings.model_copy(update={"internal_secret": SecretStr(SECRET)})
    app.state.horloge = lambda: MATIN
    return app


@pytest.fixture
def fermetures(monde: Monde) -> Iterator[list[UUID]]:
    """Les fermetures du test : sans clé vers le foyer, le nettoyage ne les emporte pas."""
    identifiants: list[UUID] = []
    yield identifiants
    monde.fabrique.admin.execute("delete from public.budget_bank_closure where id = any(%s)", (identifiants,))


def signee(chemin: str = ROUTE) -> dict[str, str]:
    instant = int(time.time())
    return {signature.EN_TETE: signature.signe(SECRET.encode(), "POST", chemin.encode(), b"", instant)}


async def passe(application: FastAPI, en_tetes: dict[str, str] | None = None) -> httpx.Response:
    async with client_de(application) as client:
        return await client.post(ROUTE, headers=signee() if en_tetes is None else en_tetes)


async def connectee(monde: Monde, banque: Banque) -> Branchement:
    """Le joint de Sam, branché et déjà lu une fois : le tour du matin le lira."""
    branchement = await branche(monde, banque, monde.sam)
    monde.fabrique.admin.execute(
        "update public.budget_bank_connection set state = 'connected' where id = %s", (branchement.connexion,)
    )
    return branchement


def lectures_de(monde: Monde, branchement: Branchement) -> list[tuple[Any, ...]]:
    return monde.fabrique.admin.execute(
        "select kind, requested_by, with_psu, outcome, request_count from public.budget_bank_read"
        " where connection_id = %s",
        (branchement.connexion,),
    ).fetchall()


def requetes_sans_les_en_tetes(banque: Banque) -> int:
    return sum(len(instants) for instants in banque.faux.etat.lectures_sans_psu.values())


def etat_de(monde: Monde, branchement: Branchement) -> str:
    ligne = monde.fabrique.admin.execute(
        "select state from public.budget_bank_connection where id = %s", (branchement.connexion,)
    ).fetchone()
    assert ligne is not None
    return str(ligne[0])


def met_en_fermeture(monde: Monde, branchement: Branchement, fermetures: list[UUID], **plus: Any) -> UUID:
    """La session du branchement, échue, en file de fermeture ; `plus` en change le contexte ou l'heure."""
    ligne = monde.fabrique.admin.execute(
        "insert into public.budget_bank_closure (key_id, session_enc, aad, next_attempt_at, purge_at)"
        " select key_id, session_enc, %s, %s, %s from public.budget_bank_secret where connection_id = %s"
        " returning id",
        (
            plus.get("aad", f"budget_bank_secret|session|{branchement.connexion}"),
            plus.get("echeance", MATIN - timedelta(minutes=1)),
            MATIN + timedelta(days=7),
            branchement.connexion,
        ),
    ).fetchone()
    assert ligne is not None
    fermetures.append(ligne[0])
    return UUID(str(ligne[0]))


def fermeture(monde: Monde, identifiant: UUID) -> tuple[Any, ...]:
    ligne = monde.fabrique.admin.execute(
        "select attempts, done_at, next_attempt_at from public.budget_bank_closure where id = %s",
        (identifiant,),
    ).fetchone()
    assert ligne is not None
    return tuple(ligne)


async def test_une_passe_signee_lit_le_joint_sans_les_en_tetes_de_la_personne(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    branchement = await connectee(monde, banque)

    reponse = await passe(application)

    assert reponse.status_code == 200, reponse.text
    assert reponse.json() == RIEN | {"read": 1}
    # Une page et le solde, sans la personne : la lecture s'arrête là (D7), comptée par le faux sans `Psu-*`.
    assert lectures_de(monde, branchement) == [("morning", None, False, "partial", 2)]
    assert requetes_sans_les_en_tetes(banque) == 2
    # La première page du faux (sur trois) est rangée malgré la coupure.
    assert monde.fabrique.admin.execute("select count(*) from public.budget_operation").fetchone() == (9,)


async def test_rejouer_la_passe_ne_lit_rien_de_plus(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    branchement = await connectee(monde, banque)
    en_tetes = signee()

    premiere, seconde = await passe(application, en_tetes), await passe(application, en_tetes)

    assert (premiere.json()["read"], seconde.json()) == (1, RIEN)
    assert len(lectures_de(monde, branchement)) == 1
    assert requetes_sans_les_en_tetes(banque) == 2


async def test_deux_passes_simultanees_ne_lisent_qu_une_fois(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    branchement = await connectee(monde, banque)

    reponses = await asyncio.gather(passe(application), passe(application))

    assert sorted(r.json()["read"] for r in reponses) == [0, 1]
    assert len(lectures_de(monde, branchement)) == 1


@pytest.mark.parametrize(
    "en_tetes",
    [
        pytest.param(lambda: {}, id="sans-signature"),
        pytest.param(lambda: signee("/internal/push/dispatch"), id="autre-chemin"),
    ],
)
async def test_sans_signature_valide_404_et_rien_n_est_lu(
    monde: Monde, banque: Banque, application: FastAPI, en_tetes: Any
) -> None:
    branchement = await connectee(monde, banque)

    reponse = await passe(application, en_tetes())

    assert reponse.status_code == 404
    assert lectures_de(monde, branchement) == []


async def test_sans_banque_configuree_la_passe_est_indisponible(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    branchement = await connectee(monde, banque)
    application.state.banque_configuree = DispositifBancaire(banque.client, None, None)

    reponse = await passe(application)

    assert reponse.status_code == 503 and reponse.json()["code"] == "banque_indisponible"
    assert lectures_de(monde, branchement) == []


async def test_une_panne_compte_un_echec_et_le_consentement_reste_sans_lecture(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    branchement = await connectee(monde, banque)
    banque.faux.etat.en_panne = True

    reponse = await passe(application)

    # Branché il y a plus de 48 h à l'heure de la passe, sans lecture réussie : le consentement est figé.
    assert reponse.json() == RIEN | {"failed": 1, "stale": 1}
    assert etat_de(monde, branchement) == "unreachable"


async def test_une_session_expiree_compte_un_acces_perdu(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    branchement = await connectee(monde, banque)
    for session in banque.faux.etat.sessions.values():
        session.statut = "EXPIRED"

    reponse = await passe(application)

    assert reponse.json() == RIEN | {"lost_access": 1}
    assert etat_de(monde, branchement) == "expired"


async def test_une_limite_de_la_banque_compte_une_lecture_limitee(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    branchement = await connectee(monde, banque)
    for session in banque.faux.etat.sessions.values():
        for compte in session.comptes:
            banque.faux.etat.lectures_sans_psu[str(compte.uid)] = [time.time()] * 4

    reponse = await passe(application)

    assert reponse.json() == RIEN | {"rate_limited": 1, "stale": 1}
    assert lectures_de(monde, branchement)[0][3] == "rate_limited"


async def test_hors_du_temps_de_la_passe_rien_ne_commence_et_le_reste_est_compte(
    monde: Monde, banque: Banque, application: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    branchement = await connectee(monde, banque)
    monkeypatch.setattr(lectures, "DELAI_DU_TRAVAIL_S", 0.0)

    reponse = await passe(application)

    assert reponse.json() == RIEN | {"remaining": 1, "stale": 1}
    assert lectures_de(monde, branchement) == []
    assert requetes_sans_les_en_tetes(banque) == 0


@pytest.mark.parametrize(
    ("ouvert", "avec_un_classeur", "appels"),
    [(False, True, 0), (True, False, 0), (True, True, 1)],
    ids=["interrupteur fermé", "sans classeur", "ouvert"],
)
async def test_le_classement_par_un_modele_ne_part_que_ouvert_et_avant_la_limite_de_la_route(
    application: FastAPI, monkeypatch: pytest.MonkeyPatch, ouvert: bool, avec_un_classeur: bool, appels: int
) -> None:
    classeur = object()
    vus: list[tuple[object, datetime, float, float]] = []

    async def classe(
        base: Base, recu: LabelClassifier, maintenant: datetime, echeance: float
    ) -> ModelClassificationReport:
        vus.append((recu, maintenant, echeance, asyncio.get_running_loop().time()))
        return ModelClassificationReport()

    monkeypatch.setattr(internes_budget, "classify_with_model", classe)
    application.state.settings = application.state.settings.model_copy(
        update={"budget_classement_par_modele": ouvert}
    )
    application.state.classeur_des_libelles = classeur if avec_un_classeur else None
    debut = asyncio.get_running_loop().time()

    reponse = await passe(application)

    assert reponse.json() == RIEN
    assert len(vus) == appels
    for recu, maintenant, echeance, appel in vus:
        assert (recu, maintenant) == (classeur, MATIN)
        assert echeance <= min(debut + internes_budget.FIN_DU_CLASSEMENT_S, appel + PASS_DURATION_S)


async def test_un_reveil_qui_n_a_pas_appele_se_voit(
    monde: Monde, banque: Banque, application: FastAPI
) -> None:
    await connectee(monde, banque)
    # Du travail depuis 7 h, et aucune passe du réveil depuis : `pg_cron` est arrêté.
    application.state.horloge = lambda: MATIN.replace(hour=8, minute=30)

    reponse = await passe(application)

    assert reponse.json() == RIEN | {"read": 1, "cron_alive": False}


async def test_une_fermeture_due_est_fermee_chez_la_banque(
    monde: Monde, banque: Banque, application: FastAPI, fermetures: list[UUID]
) -> None:
    # Le branchement reste en `reading` : seule sa session, mise en file, est au travail.
    branchement = await branche(monde, banque, monde.sam)
    identifiant = met_en_fermeture(monde, branchement, fermetures)

    reponse = await passe(application)

    assert reponse.json() == RIEN | {"closed": 1}
    assert fermeture(monde, identifiant)[:2] == (1, MATIN)
    assert [s.statut for s in banque.faux.etat.sessions.values()] == ["CLOSED"]


async def test_une_fermeture_pas_encore_due_attend(
    monde: Monde, banque: Banque, application: FastAPI, fermetures: list[UUID]
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    identifiant = met_en_fermeture(monde, branchement, fermetures, echeance=MATIN + timedelta(minutes=1))

    reponse = await passe(application)

    assert reponse.json() == RIEN
    assert fermeture(monde, identifiant)[:2] == (0, None)


@pytest.mark.parametrize("panne", ["banque", "secret"])
async def test_une_fermeture_en_echec_est_reprise_une_heure_plus_tard(
    monde: Monde,
    banque: Banque,
    espion: Espion,
    application: FastAPI,
    fermetures: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    panne: str,
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    if panne == "banque":
        identifiant = met_en_fermeture(monde, branchement, fermetures)

        async def echoue(session_id: str) -> None:
            raise BanqueIndisponible("panne")

        monkeypatch.setattr(espion, "ferme", echoue)
    else:
        identifiant = met_en_fermeture(monde, branchement, fermetures, aad="budget_bank_secret|session|autre")

    reponse = await passe(application)

    assert reponse.json() == RIEN | {"closure_failed": 1}
    assert fermeture(monde, identifiant) == (1, None, MATIN + timedelta(hours=1))
    assert "CLOSED" not in [s.statut for s in banque.faux.etat.sessions.values()]


async def test_aucune_session_ni_operation_dans_le_journal(
    monde: Monde,
    banque: Banque,
    application: FastAPI,
    fermetures: list[UUID],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await connectee(monde, banque)
    fermee = await branche(monde, banque, monde.sam, usage="personal")
    met_en_fermeture(monde, fermee, fermetures)
    caplog.set_level(logging.DEBUG)

    reponse = await passe(application)

    assert reponse.json() == RIEN | {"read": 1, "closed": 1}
    sessions = list(banque.faux.etat.sessions.values())
    interdits = [
        "OPERATION ",
        "ITBD",
        "CLBD",
        "ref-",
        *(s.session_id for s in sessions),
        *(str(c.uid) for s in sessions for c in s.comptes),
        str(fermee.connexion),
    ]
    assert not [texte for texte in interdits if texte in caplog.text]


# ── La vérification des fermetures chez la banque (K9, `POST /internal/budget/closure-checks`) ──────────

VERIFIE = "/internal/budget/closure-checks"
RIEN_VERIFIE = {"closed": 0, "open": 0, "unverified": 0, "unchecked": 0}


async def verifie(application: FastAPI, fermetures: list[UUID]) -> httpx.Response:
    corps = json.dumps({"closures": [str(f) for f in fermetures]}).encode()
    en_tete = signature.signe(SECRET.encode(), "POST", VERIFIE.encode(), corps, int(time.time()))
    async with client_de(application) as client:
        return await client.post(
            VERIFIE, content=corps, headers={signature.EN_TETE: en_tete, "Content-Type": "application/json"}
        )


def statut_chez_la_banque(banque: Banque, statut: str) -> None:
    for session in banque.faux.etat.sessions.values():
        session.statut = statut


@pytest.mark.parametrize(
    ("statut", "attendu"),
    [("CLOSED", "closed"), ("REVOKED", "closed"), ("EXPIRED", "closed"), ("AUTHORIZED", "open")],
)
async def test_la_verification_lit_l_etat_de_la_session_chez_la_banque(
    monde: Monde, banque: Banque, application: FastAPI, fermetures: list[UUID], statut: str, attendu: str
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    identifiant = met_en_fermeture(monde, branchement, fermetures)
    statut_chez_la_banque(banque, statut)

    reponse = await verifie(application, [identifiant])

    assert reponse.status_code == 200, reponse.text
    assert reponse.json() == RIEN_VERIFIE | {attendu: 1}
    # Vérifier n'écrit rien : ni la file, ni la banque.
    assert fermeture(monde, identifiant)[:2] == (0, None)
    assert [s.statut for s in banque.faux.etat.sessions.values()] == [statut]


async def test_une_session_que_la_banque_ne_connait_plus_est_fermee(
    monde: Monde, banque: Banque, application: FastAPI, fermetures: list[UUID]
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    identifiant = met_en_fermeture(monde, branchement, fermetures)
    banque.faux.etat.sessions.clear()

    reponse = await verifie(application, [identifiant])

    assert reponse.json() == RIEN_VERIFIE | {"closed": 1}


@pytest.mark.parametrize("panne", ["banque", "delai", "secret", "inconnue"])
async def test_ce_qui_ne_se_verifie_pas_n_est_jamais_ferme(
    monde: Monde,
    banque: Banque,
    espion: Espion,
    application: FastAPI,
    fermetures: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    panne: str,
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    identifiant = met_en_fermeture(
        monde,
        branchement,
        fermetures,
        **({"aad": "budget_bank_secret|session|autre"} if panne == "secret" else {}),
    )
    statut_chez_la_banque(banque, "CLOSED")

    async def en_panne(session_id: str) -> None:
        raise BanqueIndisponible("panne")

    async def trop_lente(session_id: str) -> None:
        await asyncio.sleep(1)

    if panne == "banque":
        monkeypatch.setattr(espion, "session", en_panne)
    elif panne == "delai":
        monkeypatch.setattr(lectures, "DUREE_MAX_D_UNE_FERMETURE_S", 0.05)
        monkeypatch.setattr(espion, "session", trop_lente)

    reponse = await verifie(application, [uuid4() if panne == "inconnue" else identifiant])

    assert reponse.json() == RIEN_VERIFIE | {"unverified": 1}


async def test_hors_du_temps_le_reste_n_est_pas_verifie(
    monde: Monde,
    banque: Banque,
    application: FastAPI,
    fermetures: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    identifiants = [met_en_fermeture(monde, branchement, fermetures) for _ in range(2)]
    monkeypatch.setattr(lectures, "DELAI_DU_TRAVAIL_S", 0.0)

    reponse = await verifie(application, identifiants)

    assert reponse.json() == RIEN_VERIFIE | {"unchecked": 2}


@pytest.mark.parametrize("nombre", [0, 21])
async def test_la_liste_a_verifier_compte_de_1_a_20_fermetures(
    monde: Monde, banque: Banque, application: FastAPI, nombre: int
) -> None:
    reponse = await verifie(application, [uuid4() for _ in range(nombre)])

    assert reponse.status_code == 422


async def test_la_verification_exige_la_signature_et_la_banque(
    monde: Monde, banque: Banque, application: FastAPI, fermetures: list[UUID]
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    identifiant = met_en_fermeture(monde, branchement, fermetures)
    async with client_de(application) as client:
        sans_signature = await client.post(VERIFIE, json={"closures": [str(identifiant)]})
    application.state.banque_configuree = DispositifBancaire(banque.client, None, None)

    sans_banque = await verifie(application, [identifiant])

    assert sans_signature.status_code == 404
    assert sans_banque.status_code == 503 and sans_banque.json()["code"] == "banque_indisponible"


async def test_la_verification_ne_journalise_ni_session_ni_fermeture(
    monde: Monde,
    banque: Banque,
    espion: Espion,
    application: FastAPI,
    fermetures: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    branchement = await branche(monde, banque, monde.sam)
    identifiant = met_en_fermeture(monde, branchement, fermetures)

    async def en_panne(session_id: str) -> None:
        raise BanqueIndisponible("panne")

    monkeypatch.setattr(espion, "session", en_panne)
    caplog.set_level(logging.DEBUG)

    await verifie(application, [identifiant])

    secrets = [s.session_id for s in banque.faux.etat.sessions.values()]
    assert not [
        texte for texte in [*secrets, str(identifiant), str(branchement.connexion)] if texte in caplog.text
    ]
