"""Le faux Enable Banking : ses règles, ses réponses face au contrat publié, et le client contre lui."""

import base64
import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import schemathesis
import yaml
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from faux_enable_banking import FauxEnableBanking
from hypothesis import HealthCheck, given, settings
from schemathesis import checks

from popote_api.infra.banque import (
    AccesPerdu,
    BanqueIndisponible,
    CodeRefuse,
    ConfigurationRefusee,
    EnTetesPsu,
    LimiteDeLecture,
    ReponseInattendue,
)
from popote_api.infra.banque_enable import EnableBanking
from popote_api.infra.jwt_banque import SignataireBanque

APPLICATION = "00000000-0000-4000-8000-000000000001"
CONTRAT = Path(__file__).parent.parent / "fixtures" / "banque" / "enablebanking-api-1.0.0-0e1a1bdd.yaml"
RETOUR = "https://popote.example/retour"
PSU = EnTetesPsu(ip_address="203.0.113.7", user_agent="Mozilla/5.0")
CONTROLES = [
    checks.response_schema_conformance,
    checks.content_type_conformance,
    checks.status_code_conformance,
]


class Horloge:
    def __init__(self) -> None:
        self.maintenant = datetime.now(UTC).timestamp()

    def __call__(self) -> float:
        return self.maintenant

    def avance(self, **duree: float) -> None:
        self.maintenant += timedelta(**duree).total_seconds()


@pytest.fixture(scope="module")
def cle() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(65537, 3072)


@pytest.fixture(scope="module")
def pem(cle: rsa.RSAPrivateKey) -> bytes:
    return cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


@pytest.fixture
def signataire(pem: bytes, horloge: "Horloge") -> SignataireBanque:
    return SignataireBanque(pem, APPLICATION, horloge=horloge)


@pytest.fixture(scope="module")
def contrat() -> Any:
    return schemathesis.openapi.from_dict(yaml.safe_load(CONTRAT.read_text()))


@pytest.fixture
def horloge() -> Horloge:
    return Horloge()


@pytest.fixture
def faux(cle: rsa.RSAPrivateKey, horloge: Horloge) -> FauxEnableBanking:
    return FauxEnableBanking(cle.public_key(), APPLICATION, horloge=horloge)


@pytest.fixture
def banque(faux: FauxEnableBanking, signataire: SignataireBanque) -> EnableBanking:
    return EnableBanking(signataire, transport=httpx.ASGITransport(app=faux.app))


@pytest.fixture
def brut(faux: FauxEnableBanking, signataire: SignataireBanque) -> Callable[..., Any]:
    """Un client HTTP direct, signé comme il faut, pour voir les réponses telles que le contrat les décrit."""

    def appelle(methode: str, chemin: str, **options: Any) -> Any:
        en_tetes = {"Authorization": f"Bearer {signataire.jeton()}"} | options.pop("headers", {})
        transport = httpx.ASGITransport(app=faux.app)

        async def envoie() -> httpx.Response:
            async with httpx.AsyncClient(transport=transport, base_url="http://faux") as client:
                return await client.request(methode, chemin, headers=en_tetes, **options)

        return envoie()

    return appelle


async def _accord(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], **options: Any
) -> Any:
    banques = await banque.banques("FR")
    depart = await banque.demarre(
        banques[0], datetime.now(UTC) + timedelta(days=90), RETOUR, "etat-1", avec_soldes=True
    )
    reponse = await brut("POST", f"/_test/accord/{depart.authorization_id}")
    return reponse.json()["code"], depart


async def _session(banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]) -> Any:
    code, _ = await _accord(banque, faux, brut)
    return await banque.echange(code)


# --- le jeton ---


async def test_sans_jeton_le_faux_refuse(faux: FauxEnableBanking) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=faux.app), base_url="http://faux") as c:
        reponse = await c.get("/aspsps")
    assert (reponse.status_code, reponse.json()["error"]) == (401, "AUTHORIZATION_NOT_PROVIDED")


def _jeton(cle: rsa.RSAPrivateKey, en_tete: dict[str, Any], corps: dict[str, Any]) -> str:
    def b64(donnees: Any) -> str:
        return base64.urlsafe_b64encode(json.dumps(donnees).encode()).rstrip(b"=").decode()

    signe = f"{b64(en_tete)}.{b64(corps)}"
    signature = cle.sign(signe.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{signe}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode()}"


@pytest.mark.parametrize(
    "variante",
    [
        {"kid": "autre"},
        {"alg": "HS256"},
        {"iss": "ailleurs"},
        {"aud": "api.tilisy.com"},
        {"vie": 86_401},
        {"vie": -10},
        {"signataire": "inconnu"},
    ],
)
async def test_un_jeton_hors_regles_est_refuse(
    faux: FauxEnableBanking, cle: rsa.RSAPrivateKey, horloge: Horloge, variante: dict[str, Any]
) -> None:
    maintenant = int(horloge())
    en_tete = {"typ": "JWT", "alg": variante.get("alg", "RS256"), "kid": variante.get("kid", APPLICATION)}
    corps = {
        "iss": variante.get("iss", "enablebanking.com"),
        "aud": variante.get("aud", "api.enablebanking.com"),
        "iat": maintenant - 10,
        "exp": maintenant - 10 + variante.get("vie", 300),
    }
    signataire = rsa.generate_private_key(65537, 2048) if "signataire" in variante else cle
    jeton = _jeton(signataire, en_tete, corps)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=faux.app), base_url="http://faux") as c:
        reponse = await c.get("/aspsps", headers={"Authorization": f"Bearer {jeton}"})
    assert (reponse.status_code, reponse.json()["error"]) == (401, "UNAUTHORIZED_ACCESS")


async def test_un_jeton_valide_passe(
    faux: FauxEnableBanking, cle: rsa.RSAPrivateKey, horloge: Horloge
) -> None:
    maintenant = int(horloge())
    jeton = _jeton(
        cle,
        {"typ": "JWT", "alg": "RS256", "kid": APPLICATION},
        {
            "iss": "enablebanking.com",
            "aud": "api.enablebanking.com",
            "iat": maintenant,
            "exp": maintenant + 86_400,
        },
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=faux.app), base_url="http://faux") as c:
        assert (await c.get("/aspsps", headers={"Authorization": f"Bearer {jeton}"})).status_code == 200


# --- le parcours, par le client réel ---


async def test_parcours_nominal_par_le_client(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    banques = await banque.banques("FR")
    assert len(banques) == 16
    assert len({b.group for b in banques if b.group}) == 1
    assert sum(1 for b in banques if b.group is None) == 1
    assert {b.maximum_consent_validity_s for b in banques} == {15_552_000}
    assert {b.required_psu_headers for b in banques} == {("Psu-Ip-Address", "Psu-User-Agent")}

    session = await _session(banque, faux, brut)
    assert [c.last4 for c in session.comptes] == ["0189", "0912"]
    assert all(c.uid for c in session.comptes)
    detail = await banque.session(session.session_id)
    assert detail.status == "AUTHORIZED"
    assert {c.uid for c in detail.comptes} == {c.uid for c in session.comptes}

    uid = session.comptes[0].uid
    soldes = await banque.soldes(uid, PSU)
    assert [s.kind for s in soldes] == ["CLBD", "ITAV"]
    assert all(s.amount_cents > 0 for s in soldes)

    lues, en_attente, cle = [], 0, None
    pages = 0
    while True:
        page = await banque.operations(uid, date(2020, 1, 1), cle, PSU)
        pages += 1
        lues += page.operations
        en_attente += page.pending
        cle = page.continuation_key
        if not cle:
            break
    assert pages == 3
    assert len(lues) + en_attente == 23
    assert en_attente == 3
    assert len({o.entry_reference for o in lues}) == len(lues)
    assert any(o.amount_cents > 0 for o in lues) and any(o.amount_cents < 0 for o in lues)
    assert all(o.date for o in lues)

    await banque.ferme(session.session_id)
    with pytest.raises(AccesPerdu):
        await banque.soldes(uid, PSU)


async def test_un_compte_bloque_est_decrit_mais_jamais_lisible(
    faux: FauxEnableBanking, signataire: SignataireBanque, brut: Callable[..., Any]
) -> None:
    faux.avec_un_compte_bloque = True
    banque = EnableBanking(signataire, transport=httpx.ASGITransport(app=faux.app))
    session = await _session(banque, faux, brut)
    assert [c.uid is None for c in session.comptes] == [False, False, True]
    assert len((await banque.session(session.session_id)).comptes) == 2


async def test_un_second_compte_perso_est_propose_et_lisible(
    faux: FauxEnableBanking, signataire: SignataireBanque, brut: Callable[..., Any]
) -> None:
    faux.avec_un_second_perso = True
    banque = EnableBanking(signataire, transport=httpx.ASGITransport(app=faux.app))
    session = await _session(banque, faux, brut)
    assert [c.last4 for c in session.comptes] == ["0189", "0912", "0246"]
    assert len((await banque.session(session.session_id)).comptes) == 3
    assert await banque.soldes(session.comptes[2].uid, PSU)


async def test_une_operation_ajoutee_se_lit_a_sa_date_sur_son_seul_compte(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], horloge: Horloge
) -> None:
    session = await _session(banque, faux, brut)
    jour = datetime.fromtimestamp(horloge(), UTC).date() - timedelta(days=30)
    faux.ajoute_une_operation("personnel", jour, -69100, "VIREMENT VERS LE JOINT")

    async def libelles(uid: str, depart: date) -> list[tuple[Any, ...]]:
        lues, cle = [], None
        while True:
            page = await banque.operations(uid, depart, cle, PSU)
            lues += [(o.status, o.date, o.amount_cents, o.label, o.entry_reference) for o in page.operations]
            if not (cle := page.continuation_key):
                return lues

    perso, joint = session.comptes[1].uid, session.comptes[0].uid
    lues = await libelles(perso, jour)
    assert [o[:4] for o in lues if o[3] == "VIREMENT VERS LE JOINT"] == [
        ("BOOK", jour, -69100, "VIREMENT VERS LE JOINT")
    ]
    assert len({o[4] for o in lues}) == len(lues)
    assert lues[-1][1] == jour
    assert all(o[3] != "VIREMENT VERS LE JOINT" for o in await libelles(joint, jour))
    assert all(o[3] != "VIREMENT VERS LE JOINT" for o in await libelles(perso, jour + timedelta(days=1)))


async def test_les_types_de_solde_suivent_le_scenario(
    faux: FauxEnableBanking, signataire: SignataireBanque, brut: Callable[..., Any]
) -> None:
    faux.types_de_solde = ("ITBD", "CLBD", "ITAV")
    banque = EnableBanking(signataire, transport=httpx.ASGITransport(app=faux.app))
    session = await _session(banque, faux, brut)
    assert [s.kind for s in await banque.soldes(session.comptes[1].uid, PSU)] == ["ITBD", "CLBD", "ITAV"]


# --- l'accord ---


async def test_un_code_ne_sert_qu_une_fois(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    code, _ = await _accord(banque, faux, brut)
    await banque.echange(code)
    with pytest.raises(CodeRefuse) as erreur:
        await banque.echange(code)
    # Le statut relevé au bac à sable le 14/12 (docs/preuves-banque.md, N2).
    assert (erreur.value.status, erreur.value.code) == (422, "ALREADY_AUTHORIZED")


async def test_un_code_perime_apres_dix_minutes(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], horloge: Horloge
) -> None:
    code, _ = await _accord(banque, faux, brut)
    horloge.avance(minutes=10, seconds=1)
    with pytest.raises(CodeRefuse) as erreur:
        await banque.echange(code)
    assert erreur.value.code == "EXPIRED_AUTHORIZATION_CODE"


async def test_un_code_inconnu_est_refuse(banque: EnableBanking) -> None:
    with pytest.raises(CodeRefuse) as erreur:
        await banque.echange("code-invente")
    assert erreur.value.code == "WRONG_AUTHORIZATION_CODE"


async def test_une_adresse_de_retour_hors_liste_blanche_est_refusee(banque: EnableBanking) -> None:
    banques = await banque.banques("FR")
    with pytest.raises(ConfigurationRefusee) as erreur:
        await banque.demarre(
            banques[0],
            datetime.now(UTC) + timedelta(days=1),
            "https://ailleurs.example/",
            "e",
            avec_soldes=True,
        )
    assert erreur.value.code == "REDIRECT_URI_NOT_ALLOWED"


async def test_la_fin_du_consentement_est_plafonnee_a_cent_quatre_vingts_jours(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], horloge: Horloge
) -> None:
    banques = await banque.banques("FR")
    depart = await banque.demarre(
        banques[0], datetime.now(UTC) + timedelta(days=400), RETOUR, "etat-1", avec_soldes=False
    )
    code = (await brut("POST", f"/_test/accord/{depart.authorization_id}")).json()["code"]
    session = await banque.echange(code)
    assert session.valid_until is not None
    assert session.valid_until <= datetime.fromtimestamp(horloge(), UTC) + timedelta(seconds=15_552_000)


async def test_le_bouton_de_refus_renvoie_sans_code(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    await brut("POST", "/_test/refuse-l-accord")
    banques = await banque.banques("FR")
    depart = await banque.demarre(
        banques[0], datetime.now(UTC) + timedelta(days=1), RETOUR, "etat-1", avec_soldes=True
    )
    retour = (await brut("POST", f"/_test/accord/{depart.authorization_id}")).json()
    assert "code" not in retour
    assert retour["redirect_url"] == f"{RETOUR}?error=access_denied&state=etat-1"
    suivant = (await brut("POST", f"/_test/accord/{depart.authorization_id}")).json()
    assert "code" in suivant


async def test_le_bouton_d_accord_ignore_une_autorisation_inconnue(brut: Callable[..., Any]) -> None:
    assert (await brut("POST", "/_test/accord/inconnue")).status_code == 404


# --- les lectures ---


async def test_en_tetes_de_presence_tout_ou_rien(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    session = await _session(banque, faux, brut)
    uid = session.comptes[0].uid
    reponse = await brut("GET", f"/accounts/{uid}/balances", headers={"Psu-Ip-Address": "203.0.113.7"})
    assert (reponse.status_code, reponse.json()["error"]) == (422, "PSU_HEADER_NOT_PROVIDED")
    reponse = await brut(
        "GET",
        f"/accounts/{uid}/balances",
        headers={"Psu-Ip-Address": "203.0.113.7", "Psu-User-Agent": "x", "Psu-Geo-Location": "ici"},
    )
    assert (reponse.status_code, reponse.json()["error"]) == (422, "PSU_HEADER_INVALID")


async def test_quatre_lectures_par_jour_sans_presence_puis_le_refus(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], horloge: Horloge
) -> None:
    session = await _session(banque, faux, brut)
    uid = session.comptes[0].uid
    for _ in range(4):
        await banque.soldes(uid, None)
    with pytest.raises(LimiteDeLecture) as erreur:
        await banque.operations(uid, date(2020, 1, 1), None, None)
    assert erreur.value.attente_s == 6 * 3600
    await banque.soldes(uid, PSU)
    await banque.soldes(session.comptes[1].uid, None)
    horloge.avance(hours=24, seconds=1)
    await banque.soldes(uid, None)


async def test_un_en_tete_de_presence_seul_est_refuse_par_la_banque(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    session = await _session(banque, faux, brut)
    reponse = await brut(
        "GET", f"/accounts/{session.comptes[0].uid}/transactions", headers={"Psu-User-Agent": "x"}
    )
    assert (reponse.status_code, reponse.json()["error"]) == (422, "PSU_HEADER_NOT_PROVIDED")


async def test_une_cle_de_suite_ne_vaut_que_pour_son_compte_et_sa_session(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    session = await _session(banque, faux, brut)
    premier, second = (c.uid for c in session.comptes)
    cle = (await banque.operations(premier, date(2020, 1, 1), None, PSU)).continuation_key
    assert cle
    with pytest.raises(ReponseInattendue) as erreur:
        await banque.operations(second, date(2020, 1, 1), cle, PSU)
    assert erreur.value.code == "WRONG_CONTINUATION_KEY"
    with pytest.raises(ReponseInattendue):
        await banque.operations(premier, date(2020, 1, 1), "invente", PSU)


async def test_les_dates_de_lecture_sont_controlees(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], horloge: Horloge
) -> None:
    session = await _session(banque, faux, brut)
    uid = session.comptes[0].uid
    demain = (datetime.fromtimestamp(horloge(), UTC) + timedelta(days=2)).date().isoformat()
    for parametres, code in [
        ({"date_from": demain}, "DATE_FROM_IN_FUTURE"),
        ({"date_to": "2026-01-01"}, "DATE_TO_WITHOUT_DATE_FROM"),
        ({"date_from": "2026-02-01", "date_to": "2026-01-01"}, "WRONG_DATE_INTERVAL"),
        ({"date_from": "hier"}, "WRONG_DATE_INTERVAL"),
    ]:
        reponse = await brut("GET", f"/accounts/{uid}/transactions", params=parametres, headers=_psu())
        assert (reponse.status_code, reponse.json()["error"]) == (422, code)


def _psu() -> dict[str, str]:
    return {"Psu-Ip-Address": "203.0.113.7", "Psu-User-Agent": "x"}


async def test_date_from_filtre_les_operations(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], horloge: Horloge
) -> None:
    session = await _session(banque, faux, brut)
    depart = (datetime.fromtimestamp(horloge(), UTC) - timedelta(days=4)).date()
    page = await banque.operations(session.comptes[0].uid, depart, None, PSU)
    assert page.continuation_key is None
    assert len(page.operations) + page.pending == 5
    assert all(o.date is None or o.date >= depart for o in page.operations)


async def test_une_operation_sans_date_de_pose_garde_sa_date_de_valeur(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    session = await _session(banque, faux, brut)
    reponse = await brut(
        "GET",
        f"/accounts/{session.comptes[0].uid}/transactions",
        params={"date_from": "2020-01-01"},
        headers=_psu(),
    )
    operations = reponse.json()["transactions"]
    assert any("booking_date" not in o for o in operations)
    assert all("entry_reference" not in o for o in operations if o["status"] == "PDNG")


# --- les boutons de scénario ---


async def test_le_bouton_de_panne_rend_la_banque_indisponible_puis_la_rend(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    await brut("POST", "/_test/panne")
    with pytest.raises(BanqueIndisponible) as erreur:
        await banque.banques("FR")
    assert erreur.value.code == "ASPSP_ERROR"
    await brut("POST", "/_test/panne", json={"active": False})
    assert len(await banque.banques("FR")) == 16


async def test_le_bouton_d_expiration_perd_l_acces_et_le_dit(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any]
) -> None:
    session = await _session(banque, faux, brut)
    await brut("POST", "/_test/expire-la-session")
    assert (await banque.session(session.session_id)).status == "EXPIRED"
    with pytest.raises(AccesPerdu) as erreur:
        await banque.soldes(session.comptes[0].uid, PSU)
    assert erreur.value.code == "EXPIRED_SESSION"


async def test_une_session_expire_d_elle_meme_a_la_fin_du_consentement(
    banque: EnableBanking, faux: FauxEnableBanking, brut: Callable[..., Any], horloge: Horloge
) -> None:
    session = await _session(banque, faux, brut)
    horloge.avance(days=181)
    with pytest.raises(AccesPerdu):
        await banque.soldes(session.comptes[0].uid, PSU)


async def test_une_session_ou_un_compte_inconnu_est_refuse(banque: EnableBanking) -> None:
    inconnu = "12345678-1234-4234-8234-123456789012"
    with pytest.raises(AccesPerdu) as erreur:
        await banque.session(inconnu)
    assert erreur.value.code == "SESSION_DOES_NOT_EXIST"
    with pytest.raises(AccesPerdu) as erreur:
        await banque.soldes(inconnu, PSU)
    assert erreur.value.code == "ACCOUNT_DOES_NOT_EXIST"


# --- le contrat publié ---


async def _valide(contrat: Any, reponse: httpx.Response, methode: str, gabarit: str) -> None:
    motif = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", gabarit)
    trouve = re.fullmatch(motif, reponse.request.url.path)
    assert trouve, (gabarit, reponse.request.url.path)
    contrat[gabarit][methode].Case(path_parameters=trouve.groupdict()).validate_response(
        reponse, checks=CONTROLES
    )


async def test_les_reponses_du_faux_valident_le_contrat_publie(
    faux: FauxEnableBanking, contrat: Any, brut: Callable[..., Any]
) -> None:
    banques = await brut("GET", "/aspsps", params={"country": "FR"})
    await _valide(contrat, banques, "GET", "/aspsps")
    corps = {
        "access": {"valid_until": "2027-01-01T00:00:00Z", "balances": True, "transactions": True},
        "aspsp": {"name": banques.json()["aspsps"][0]["name"], "country": "FR"},
        "state": "etat-1",
        "redirect_url": RETOUR,
        "psu_type": "personal",
    }
    depart = await brut("POST", "/auth", json=corps)
    await _valide(contrat, depart, "POST", "/auth")
    code = (await brut("POST", f"/_test/accord/{depart.json()['authorization_id']}")).json()["code"]
    ouverte = await brut("POST", "/sessions", json={"code": code})
    await _valide(contrat, ouverte, "POST", "/sessions")
    identifiant = ouverte.json()["session_id"]
    uid = ouverte.json()["accounts"][0]["uid"]
    detail = await brut("GET", f"/sessions/{identifiant}")
    await _valide(contrat, detail, "GET", "/sessions/{session_id}")
    soldes = await brut("GET", f"/accounts/{uid}/balances", headers=_psu())
    await _valide(contrat, soldes, "GET", "/accounts/{account_id}/balances")
    cle = None
    for _ in range(3):
        page = await brut(
            "GET",
            f"/accounts/{uid}/transactions",
            params={"date_from": "2020-01-01"} | ({"continuation_key": cle} if cle else {}),
            headers=_psu(),
        )
        await _valide(contrat, page, "GET", "/accounts/{account_id}/transactions")
        cle = page.json().get("continuation_key")
    fermee = await brut("DELETE", f"/sessions/{identifiant}")
    await _valide(contrat, fermee, "DELETE", "/sessions/{session_id}")


async def test_les_erreurs_du_faux_valident_le_contrat_publie(
    faux: FauxEnableBanking, contrat: Any, brut: Callable[..., Any], signataire: SignataireBanque
) -> None:
    reponses = [
        (await brut("GET", "/aspsps", params={"country": "france"}), "GET", "/aspsps"),
        (await brut("POST", "/auth", content=b"pas du json"), "POST", "/auth"),
        (await brut("POST", "/sessions", json={"code": "faux"}), "POST", "/sessions"),
        (
            await brut("GET", "/sessions/12345678-1234-4234-8234-123456789012"),
            "GET",
            "/sessions/{session_id}",
        ),
        (
            await brut("GET", "/accounts/12345678-1234-4234-8234-123456789012/balances"),
            "GET",
            "/accounts/{account_id}/balances",
        ),
    ]
    await brut("POST", "/_test/panne")
    reponses.append((await brut("GET", "/aspsps"), "GET", "/aspsps"))
    for reponse, methode, gabarit in reponses:
        assert reponse.status_code >= 400
        await _valide(contrat, reponse, methode, gabarit)


OPERATIONS_DU_FAUX = [
    ("/aspsps", "GET"),
    ("/auth", "POST"),
    ("/sessions", "POST"),
    ("/sessions/{session_id}", "GET"),
    ("/sessions/{session_id}", "DELETE"),
    ("/accounts/{account_id}/balances", "GET"),
    ("/accounts/{account_id}/transactions", "GET"),
]


@pytest.mark.parametrize(("gabarit", "methode"), OPERATIONS_DU_FAUX)
def test_le_faux_tient_le_contrat_sous_des_entrees_quelconques(
    faux: FauxEnableBanking, signataire: SignataireBanque, contrat: Any, gabarit: str, methode: str
) -> None:
    operation = contrat[gabarit][methode]

    @settings(
        max_examples=40,
        database=None,
        deadline=None,
        suppress_health_check=list(HealthCheck),
    )
    @given(cas=operation.as_strategy())
    def appelle(cas: Any) -> None:
        cas.headers = {**(cas.headers or {}), "Authorization": f"Bearer {signataire.jeton()}"}
        reponse = cas.call(app=faux.app)
        assert reponse.status_code != 500
        cas.validate_response(reponse, checks=CONTROLES)

    appelle()
