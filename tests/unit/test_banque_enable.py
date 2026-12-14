"""Le client d'Enable Banking sur un transport simulé : requêtes, lecture, erreurs, garde-fous."""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from popote_api.infra import banque_enable
from popote_api.infra.banque import (
    AccesPerdu,
    BanqueDeLaListe,
    BanqueError,
    BanqueIndisponible,
    CodeRefuse,
    ConfigurationRefusee,
    EnTetesPsu,
    EnTetesPsuRefuses,
    LimiteDeLecture,
    ReponseInattendue,
)
from popote_api.infra.banque_enable import TABLE_DES_ERREURS, EnableBanking
from popote_api.infra.jwt_banque import SignataireBanque

APPLICATION = "00000000-0000-4000-8000-000000000001"
CONTRAT = Path(__file__).parent.parent / "fixtures" / "banque" / "enablebanking-api-1.0.0-0e1a1bdd.yaml"
TEXTE_DU_PRESTATAIRE = "Ceci est un texte du prestataire à ne jamais journaliser"
UID = "11111111-2222-4333-8444-555555555555"
SESSION = "99999999-8888-4777-8666-555555555555"
BANQUE = BanqueDeLaListe("Caisse test", "FR", "Groupe test", 15_552_000, ("Psu-Ip-Address", "Psu-User-Agent"))
PSU = EnTetesPsu(ip_address="203.0.113.7", user_agent="Mozilla/5.0 (X11)")

Reponse = httpx.Response
Gestionnaire = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(scope="module")
def signataire() -> SignataireBanque:
    cle = rsa.generate_private_key(65537, 3072)
    pem = cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return SignataireBanque(pem, APPLICATION)


class Client:
    """Un client branché sur un gestionnaire, qui garde les requêtes vues et les attentes demandées."""

    def __init__(self, signataire: SignataireBanque, gestionnaire: Gestionnaire) -> None:
        self.requetes: list[httpx.Request] = []
        self.attentes: list[float] = []

        def transport(requete: httpx.Request) -> httpx.Response:
            self.requetes.append(requete)
            return gestionnaire(requete)

        async def dort(secondes: float) -> None:
            self.attentes.append(secondes)

        self.banque = EnableBanking(signataire, transport=httpx.MockTransport(transport), dort=dort)


@pytest.fixture
def client(signataire: SignataireBanque) -> Callable[[Gestionnaire], Client]:
    return lambda gestionnaire: Client(signataire, gestionnaire)


def _json(corps: Any, statut: int = 200) -> httpx.Response:
    return Reponse(statut, json=corps)


ACCES = {"valid_until": "2027-01-01T12:00:00+00:00"}
ASPSP = {"name": "Caisse test", "country": "FR"}
IBAN = "FR76" + "3000600001" + "1234567890189"
COMPTE = {
    "uid": UID,
    "account_id": {"iban": IBAN},
    "cash_account_type": "CACC",
    "currency": "EUR",
    "identification_hash": "hash-1",
    "name": "Nom du titulaire à ne pas garder",
}


async def test_banques_lit_la_liste_et_signe_chaque_appel(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(
        lambda r: _json(
            {
                "aspsps": [
                    {
                        "name": "Caisse test",
                        "country": "FR",
                        "maximum_consent_validity": 15_552_000,
                        "required_psu_headers": ["Psu-Ip-Address", "Psu-User-Agent"],
                        "group": {"name": "Groupe test"},
                        "logo": "https://exemple.invalide/logo.png",
                    }
                ]
            }
        )
    )
    banques = await c.banque.banques("FR")
    assert banques == (BANQUE,)
    requete = c.requetes[0]
    assert (requete.method, requete.url.host, requete.url.path) == ("GET", "api.enablebanking.com", "/aspsps")
    assert requete.url.params["country"] == "FR"
    assert requete.headers["authorization"].startswith("Bearer ey")
    assert requete.headers["accept-encoding"] == "identity"
    assert requete.headers["user-agent"] == "popote"
    assert not [nom for nom in requete.headers if nom.lower().startswith("psu-")]


async def test_demarre_envoie_la_demande_d_acces_en_lecture(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(
        lambda r: _json({"url": "https://auth.enablebanking.com/ouvre?x=1", "authorization_id": "aut-1"})
    )
    depart = await c.banque.demarre(
        BANQUE,
        datetime(2027, 1, 1, 12, 0, tzinfo=UTC),
        "https://popote.example/retour",
        "etat-1",
        avec_soldes=False,
    )
    assert (depart.url, depart.authorization_id) == ("https://auth.enablebanking.com/ouvre?x=1", "aut-1")
    corps = json.loads(c.requetes[0].content)
    assert corps == {
        "access": {
            "valid_until": "2027-01-01T12:00:00+00:00",
            "balances": False,
            "transactions": True,
            "transactions_extended_history": False,
        },
        "aspsp": {"name": "Caisse test", "country": "FR"},
        "state": "etat-1",
        "redirect_url": "https://popote.example/retour",
        "psu_type": "personal",
    }


async def test_demarre_refuse_une_date_sans_decalage(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: _json({}))
    with pytest.raises(ValueError, match="décalage"):
        await c.banque.demarre(BANQUE, datetime(2027, 1, 1), "https://p.example/r", "e", avec_soldes=True)
    assert c.requetes == []


@pytest.mark.parametrize(
    "adresse",
    [
        "http://auth.enablebanking.com/x",
        "https://auth.exemple.invalide/x",
        "https://evilenablebanking.com/x",
        "https://enablebanking.com.exemple.invalide/x",
        "https://utilisateur:secret@auth.enablebanking.com/x",
        "https://auth.enablebanking.com:8443/x",
        "https://auth.enablebanking.com/x\nHost: autre",
        "https://exemple.invalide\\.enablebanking.com/x",
        "https://exemple.invalide .enablebanking.com/x",
        "https://exemple.invalide;.enablebanking.com/x",
        "https://exemple.invalide%2f.enablebanking.com/x",
        "https://.enablebanking.com/x",
        "https://auth.enablebanking.com/x%0d%0a",
        "javascript:alert(1)",
        "//auth.enablebanking.com/x",
        "",
    ],
)
async def test_demarre_refuse_une_adresse_hors_de_l_hote_du_prestataire(
    client: Callable[[Gestionnaire], Client], adresse: str
) -> None:
    c = client(lambda r: _json({"url": adresse, "authorization_id": "aut-1"}))
    with pytest.raises(ReponseInattendue):
        await c.banque.demarre(
            BANQUE, datetime(2027, 1, 1, tzinfo=UTC), "https://p.example/r", "e", avec_soldes=True
        )


async def test_echange_garde_les_quatre_derniers_chiffres_et_jamais_l_iban(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(
        lambda r: _json(
            {
                "session_id": SESSION,
                "aspsp": ASPSP,
                "accounts": [COMPTE],
                "access": {"valid_until": "2027-01-01T12:00:00+00:00"},
                "psu_type": "personal",
            }
        )
    )
    session = await c.banque.echange("code-1")
    assert json.loads(c.requetes[0].content) == {"code": "code-1"}
    assert session.session_id == SESSION
    assert session.valid_until == datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    assert (session.aspsp_name, session.aspsp_country) == ("Caisse test", "FR")
    (compte,) = session.comptes
    assert (compte.uid, compte.last4, compte.kind, compte.currency) == (UID, "0189", "CACC", "EUR")
    assert IBAN not in repr(session)
    assert "titulaire" not in repr(session)


async def test_un_compte_hors_euro_ou_sans_uid_n_est_jamais_offert(
    client: Callable[[Gestionnaire], Client],
) -> None:
    autre = {**COMPTE, "currency": "USD"}
    sans_uid = {k: v for k, v in COMPTE.items() if k != "uid"}
    c = client(
        lambda r: _json(
            {"session_id": SESSION, "aspsp": ASPSP, "accounts": [autre, sans_uid, COMPTE], "access": ACCES}
        )
    )
    session = await c.banque.echange("code-1")
    assert [compte.uid for compte in session.comptes] == [None, None, UID]


async def test_un_uid_de_forme_etrange_n_est_jamais_offert(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(
        lambda r: _json(
            {
                "session_id": SESSION,
                "aspsp": ASPSP,
                "accounts": [{**COMPTE, "uid": "../x?y=1"}],
                "access": ACCES,
            }
        )
    )
    assert (await c.banque.echange("code-1")).comptes[0].uid is None


async def test_session_lit_l_etat_et_les_comptes_couverts(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(
        lambda r: _json(
            {
                "status": "AUTHORIZED",
                "accounts_data": [{"uid": UID, "identification_hash": "hash-1", "iban": "FR76..."}],
                "access": {"valid_until": "2027-01-01T12:00:00+00:00"},
            }
        )
    )
    detail = await c.banque.session(SESSION)
    assert (detail.status, detail.comptes[0].uid) == ("AUTHORIZED", UID)
    assert c.requetes[0].url.path == f"/sessions/{SESSION}"


async def test_un_statut_de_session_inconnu_est_refuse(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: _json({"status": "INVENTE", "accounts_data": []}))
    with pytest.raises(ReponseInattendue):
        await c.banque.session(SESSION)


@pytest.mark.parametrize("identifiant", ["../sessions", "a/b", "a?b=1", "", "a b", "é", "x" * 129])
async def test_un_identifiant_hors_forme_n_atteint_jamais_le_reseau(
    client: Callable[[Gestionnaire], Client], identifiant: str
) -> None:
    c = client(lambda r: _json({}))
    for appel in (
        c.banque.session(identifiant),
        c.banque.soldes(identifiant, None),
        c.banque.operations(identifiant, date(2026, 1, 1), None, None),
        c.banque.ferme(identifiant),
    ):
        with pytest.raises(ValueError, match="hors forme"):
            await appel
    assert c.requetes == []


def _solde(type_: str, montant: Any, devise: str = "EUR") -> dict[str, Any]:
    return {"balance_type": type_, "balance_amount": {"currency": devise, "amount": montant}}


async def test_soldes_en_centimes_entiers(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(
        lambda r: _json(
            {"balances": [_solde("CLBD", "1234.56"), _solde("ITAV", "-0.05"), _solde("XPCD", "7")]}
        )
    )
    soldes = await c.banque.soldes(UID, None)
    assert [(s.kind, s.amount_cents) for s in soldes] == [("CLBD", 123_456), ("ITAV", -5), ("XPCD", 700)]
    assert c.requetes[0].url.path == f"/accounts/{UID}/balances"


@pytest.mark.parametrize(
    "montant", ["12,50", "1e3", "NaN", "Infinity", " 12", "12.", "+12", "0.001", "", 12.5]
)
async def test_un_montant_hors_forme_ou_a_plus_de_deux_decimales_est_refuse(
    client: Callable[[Gestionnaire], Client], montant: Any
) -> None:
    c = client(lambda r: _json({"balances": [_solde("CLBD", montant)]}))
    with pytest.raises(ReponseInattendue):
        await c.banque.soldes(UID, None)


async def test_un_solde_hors_euro_est_ecarte_sans_perdre_les_autres(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"balances": [_solde("OTHR", "1.00", "USD"), _solde("CLBD", "2.00")]}))
    assert [(s.kind, s.amount_cents) for s in await c.banque.soldes(UID, None)] == [("CLBD", 200)]


def _operation(montant: str, sens: str = "DBIT", statut: str = "BOOK", **autres: Any) -> dict[str, Any]:
    return {
        "status": statut,
        "credit_debit_indicator": sens,
        "transaction_amount": {"currency": "EUR", "amount": montant},
        "booking_date": "2026-11-20",
        "remittance_information": ["CARTE CARREFOUR", "PARIS 15"],
        "entry_reference": "ref-1",
        "creditor": {"name": "Nom de tiers à ne pas garder"},
        **autres,
    }


async def test_operations_signees_triees_et_en_attente_comptees_a_part(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(
        lambda r: _json(
            {
                "transactions": [
                    _operation("12.50"),
                    _operation(
                        "100.00", "CRDT", entry_reference="ref-2", booking_date=None, value_date="2026-11-19"
                    ),
                    _operation("3.00", statut="PDNG"),
                    _operation("4.00", statut="CNCL"),
                ],
                "continuation_key": "suite-1",
            }
        )
    )
    page = await c.banque.operations(UID, date(2026, 11, 1), None, PSU)
    assert [(o.amount_cents, o.date, o.label, o.entry_reference) for o in page.operations] == [
        (-1250, date(2026, 11, 20), "CARTE CARREFOUR PARIS 15", "ref-1"),
        (10_000, date(2026, 11, 19), "CARTE CARREFOUR PARIS 15", "ref-2"),
    ]
    assert (page.pending, page.continuation_key) == (1, "suite-1")
    requete = c.requetes[0]
    assert requete.url.path == f"/accounts/{UID}/transactions"
    assert requete.url.params["date_from"] == "2026-11-01"
    assert "continuation_key" not in requete.url.params
    assert "Nom de tiers" not in repr(page)


async def test_operations_reprend_a_la_cle_de_suite_et_une_cle_vide_clot_la_pagination(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"transactions": [], "continuation_key": ""}))
    page = await c.banque.operations(UID, date(2026, 11, 1), "suite-1", None)
    assert c.requetes[0].url.params["continuation_key"] == "suite-1"
    assert page.continuation_key is None


async def test_une_operation_sans_aucune_date_garde_une_date_nulle(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"transactions": [_operation("1.00", booking_date=None)]}))
    assert (await c.banque.operations(UID, date(2026, 11, 1), None, None)).operations[0].date is None


async def test_le_libelle_est_nettoye_et_borne(client: Callable[[Gestionnaire], Client]) -> None:
    sale = ["A\x00B\x1b[31m\u0085C", "x" * 400]
    c = client(lambda r: _json({"transactions": [_operation("1.00", remittance_information=sale)]}))
    libelle = (await c.banque.operations(UID, date(2026, 11, 1), None, None)).operations[0].label
    assert len(libelle) == 140
    assert libelle.startswith("A B [31m C")
    assert not any(ord(car) < 32 or 127 <= ord(car) < 160 for car in libelle)


async def test_un_sens_d_operation_inconnu_est_refuse(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: _json({"transactions": [_operation("1.00", "AUTRE")]}))
    with pytest.raises(ReponseInattendue):
        await c.banque.operations(UID, date(2026, 11, 1), None, None)


async def test_les_en_tetes_de_presence_partent_tous_ensemble_et_sans_geolocalisation(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"balances": []}))
    complet = EnTetesPsu(
        "203.0.113.7", "Mozilla/5.0", "https://popote.example/", "*/*", "utf-8", "gzip", "fr-FR"
    )
    await c.banque.soldes(UID, complet)
    await c.banque.soldes(UID, None)
    avec, sans = c.requetes
    vus = {nom.lower(): valeur for nom, valeur in avec.headers.items() if nom.lower().startswith("psu-")}
    assert vus == {
        "psu-ip-address": "203.0.113.7",
        "psu-user-agent": "Mozilla/5.0",
        "psu-referer": "https://popote.example/",
        "psu-accept": "*/*",
        "psu-accept-charset": "utf-8",
        "psu-accept-encoding": "gzip",
        "psu-accept-language": "fr-FR",
    }
    assert "psu-geo-location" not in vus
    assert not [nom for nom in sans.headers if nom.lower().startswith("psu-")]


@pytest.mark.parametrize("valeur", ["", "x\r\nPsu-Ip-Address: 1.1.1.1", "é", "x" * 513, "a\x00b"])
async def test_un_en_tete_de_presence_non_transmissible_est_refuse_avant_l_envoi(
    client: Callable[[Gestionnaire], Client], valeur: str
) -> None:
    c = client(lambda r: _json({"balances": []}))
    with pytest.raises(EnTetesPsuRefuses):
        await c.banque.soldes(UID, EnTetesPsu(ip_address="203.0.113.7", user_agent=valeur))
    assert c.requetes == []


async def test_ferme_envoie_un_delete_et_tient_pour_fait_une_session_deja_perdue(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"error": "CLOSED_SESSION", "message": "x"}, 404))
    await c.banque.ferme(SESSION)
    assert (c.requetes[0].method, c.requetes[0].url.path) == ("DELETE", f"/sessions/{SESSION}")
    assert len(c.requetes) == 1


async def test_ferme_ne_tait_pas_une_vraie_panne(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: Reponse(503))
    with pytest.raises(BanqueIndisponible):
        await c.banque.ferme(SESSION)
    assert len(c.requetes) == 1


# --- reprises et échéances ---


async def test_une_lecture_est_reprise_deux_fois_puis_leve(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: Reponse(503, text=TEXTE_DU_PRESTATAIRE))
    with pytest.raises(BanqueIndisponible):
        await c.banque.soldes(UID, None)
    assert len(c.requetes) == 3
    assert len(c.attentes) == 2


async def test_une_lecture_reprise_aboutit_au_deuxieme_essai(
    client: Callable[[Gestionnaire], Client],
) -> None:
    reponses = iter([Reponse(502), _json({"balances": [_solde("CLBD", "1.00")]})])
    c = client(lambda r: next(reponses))
    assert (await c.banque.soldes(UID, None))[0].amount_cents == 100
    assert len(c.requetes) == 2


async def test_une_coupure_de_reseau_en_lecture_est_reprise(client: Callable[[Gestionnaire], Client]) -> None:
    appels = [0]

    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        appels[0] += 1
        if appels[0] == 1:
            raise httpx.ConnectError("coupure")
        return _json({"balances": []})

    c = client(gestionnaire)
    assert await c.banque.soldes(UID, None) == ()
    assert appels[0] == 2


@pytest.mark.parametrize(
    "appel",
    [
        lambda b: b.echange("code-1"),
        lambda b: b.demarre(
            BANQUE, datetime(2027, 1, 1, tzinfo=UTC), "https://p.example/r", "e", avec_soldes=True
        ),
        lambda b: b.ferme(SESSION),
    ],
)
async def test_une_ecriture_n_est_jamais_reprise(
    client: Callable[[Gestionnaire], Client], appel: Callable[[Any], Any]
) -> None:
    c = client(lambda r: Reponse(503))
    with pytest.raises(BanqueIndisponible):
        await appel(c.banque)
    assert len(c.requetes) == 1
    assert c.attentes == []


async def test_une_ecriture_coupee_par_le_reseau_n_est_pas_rejouee(
    client: Callable[[Gestionnaire], Client],
) -> None:
    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("coupure")

    c = client(gestionnaire)
    with pytest.raises(BanqueIndisponible):
        await c.banque.echange("code-1")
    assert len(c.requetes) == 1


async def test_un_refus_de_limite_n_est_jamais_repris(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: _json({"error": "ASPSP_RATE_LIMIT_EXCEEDED", "message": "x"}, 429))
    with pytest.raises(LimiteDeLecture) as erreur:
        await c.banque.soldes(UID, None)
    assert len(c.requetes) == 1
    assert erreur.value.attente_s == 6 * 3600


async def test_un_prestataire_qui_ne_repond_pas_est_coupe_a_l_echeance_totale(
    signataire: SignataireBanque, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(banque_enable, "DELAI_TOTAL_S", 0.05)

    async def lent(requete: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return _json({})

    banque = EnableBanking(signataire, transport=httpx.MockTransport(lent))
    with pytest.raises(BanqueIndisponible, match="trop lent"):
        await banque.soldes(UID, None)


# --- garde-fous sur la réponse ---


async def test_une_redirection_n_est_jamais_suivie(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: Reponse(302, headers={"location": "https://exemple.invalide/vole"}))
    with pytest.raises(ReponseInattendue) as erreur:
        await c.banque.soldes(UID, None)
    assert erreur.value.status == 302
    assert len(c.requetes) == 1


async def test_une_reponse_de_plus_d_un_mio_est_coupee(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: Reponse(200, content=b" " * int(1.5 * 1024 * 1024)))
    with pytest.raises(ReponseInattendue, match="trop grosse"):
        await c.banque.soldes(UID, None)


async def test_une_reponse_juste_sous_la_borne_passe(client: Callable[[Gestionnaire], Client]) -> None:
    corps = json.dumps({"balances": []}).encode()
    c = client(lambda r: Reponse(200, content=corps + b" " * (1024 * 1024 - len(corps))))
    assert await c.banque.soldes(UID, None) == ()


async def test_la_liste_des_banques_a_sa_propre_borne(client: Callable[[Gestionnaire], Client]) -> None:
    # Toute la liste du bac à sable dépasse déjà 1 Mio (relevé du 14/12) : celle d'un pays n'a pas la borne
    # d'une réponse de compte, mais la sienne, lue une fois par jour (`banque_liste`).
    corps = json.dumps({"aspsps": []}).encode()
    sous_la_borne = corps + b" " * (banque_enable.OCTETS_MAX_LISTE_DE_BANQUES - len(corps))
    c = client(lambda r: Reponse(200, content=sous_la_borne))
    assert await c.banque.banques("FR") == ()
    c = client(lambda r: Reponse(200, content=sous_la_borne + b" "))
    with pytest.raises(ReponseInattendue, match="trop grosse"):
        await c.banque.banques("FR")


@pytest.mark.parametrize("corps", [b"", b"pas du json", b"[", b"[" * 100_000, b'"texte"', b"null"])
async def test_un_succes_sans_corps_utilisable_est_refuse(
    client: Callable[[Gestionnaire], Client], corps: bytes
) -> None:
    c = client(lambda r: Reponse(200, content=corps))
    with pytest.raises(ReponseInattendue):
        await c.banque.soldes(UID, None)


async def test_un_statut_204_sans_corps_n_est_pas_un_succes_de_lecture(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: Reponse(204))
    with pytest.raises(ReponseInattendue):
        await c.banque.soldes(UID, None)


def test_le_client_http_ne_lit_ni_proxy_ni_redirection(
    signataire: SignataireBanque, monkeypatch: pytest.MonkeyPatch
) -> None:
    vus: dict[str, Any] = {}
    vrai = httpx.AsyncClient

    class Espion(vrai):  # type: ignore[misc, valid-type]
        def __init__(self, **options: Any) -> None:
            vus.update(options)
            super().__init__(**options)

    monkeypatch.setattr(banque_enable.httpx, "AsyncClient", Espion)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalide:3128")
    banque = EnableBanking(signataire, transport=httpx.MockTransport(lambda r: _json({"balances": []})))
    asyncio.run(banque.soldes(UID, None))
    assert vus["trust_env"] is False
    assert vus["follow_redirects"] is False
    assert vus["base_url"] == "https://api.enablebanking.com"


# --- erreurs ---


def _codes_du_contrat() -> list[str]:
    contrat = yaml.safe_load(CONTRAT.read_text())
    return list(contrat["components"]["schemas"]["ErrorCode"]["enum"])


def test_chaque_code_d_erreur_du_contrat_a_sa_classe() -> None:
    assert set(TABLE_DES_ERREURS) == set(_codes_du_contrat())
    assert len(_codes_du_contrat()) == 43


@pytest.mark.parametrize("code", _codes_du_contrat())
async def test_le_code_decide_de_l_erreur_et_son_texte_n_est_jamais_repris(
    client: Callable[[Gestionnaire], Client], caplog: pytest.LogCaptureFixture, code: str
) -> None:
    c = client(lambda r: _json({"error": code, "message": TEXTE_DU_PRESTATAIRE}, 400))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(BanqueError) as erreur:
        await c.banque.soldes(UID, None)
    assert type(erreur.value) is TABLE_DES_ERREURS[code]
    assert erreur.value.code == code
    assert erreur.value.status == 400
    assert TEXTE_DU_PRESTATAIRE not in str(erreur.value) + repr(erreur.value) + caplog.text


async def test_un_acces_non_autorise_sans_session_dit_une_faute_de_reglage(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"error": "UNAUTHORIZED_ACCESS", "message": "x"}, 401))
    with pytest.raises(ConfigurationRefusee):
        await c.banque.banques("FR")
    with pytest.raises(AccesPerdu):
        await c.banque.soldes(UID, None)


async def test_un_401_sans_code_n_est_pas_une_session_echue(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: Reponse(401, text="<html>Unauthorized</html>"))
    with pytest.raises(ReponseInattendue):
        await c.banque.soldes(UID, None)


async def test_un_code_inconnu_ou_de_forme_etrange_est_inattendu(
    client: Callable[[Gestionnaire], Client],
) -> None:
    for code in ("NOUVEAU_CODE", "x" * 100, "minuscule", ["EXPIRED_SESSION"], 7):
        c = client(lambda r, code=code: _json({"error": code, "message": TEXTE_DU_PRESTATAIRE}, 400))
        with pytest.raises(ReponseInattendue):
            await c.banque.soldes(UID, None)


async def test_un_429_sans_code_vaut_une_limite_de_lecture(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: Reponse(429))
    with pytest.raises(LimiteDeLecture):
        await c.banque.soldes(UID, None)


async def test_le_code_du_retour_refuse_dit_de_recommencer_l_accord(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"error": "WRONG_AUTHORIZATION_CODE", "message": "x"}, 422))
    with pytest.raises(CodeRefuse):
        await c.banque.echange("code-1")
    assert len(c.requetes) == 1


def test_la_representation_ne_montre_rien(signataire: SignataireBanque) -> None:
    assert repr(EnableBanking(signataire)) == "EnableBanking(...)"


# --- constats des revues ---


async def test_une_depense_ne_devient_jamais_un_credit(client: Callable[[Gestionnaire], Client]) -> None:
    for sens in ("DBIT", "CRDT"):
        c = client(lambda r, sens=sens: _json({"transactions": [_operation("-12.00", sens)]}))
        with pytest.raises(ReponseInattendue, match="négatif"):
            await c.banque.operations(UID, date(2026, 11, 1), None, None)


@pytest.mark.parametrize(
    "montant",
    [
        "9" * 14,
        "1" * 30 + ".01",
        "12.3400000000000000000000000000000001",
        "1" * 5000,
        "\u0663.\u0665",
        "1" * 14,
    ],
)
async def test_un_montant_trop_grand_ou_trop_precis_ou_non_ascii_est_refuse(
    client: Callable[[Gestionnaire], Client], montant: str
) -> None:
    c = client(lambda r: _json({"balances": [_solde("CLBD", montant)]}))
    with pytest.raises(ReponseInattendue):
        await c.banque.soldes(UID, None)


async def test_un_solde_negatif_reste_signe(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: _json({"balances": [_solde("CLBD", "-1234567890123.99")]}))
    assert (await c.banque.soldes(UID, None))[0].amount_cents == -123_456_789_012_399


async def test_une_reponse_compressee_n_est_jamais_lue(client: Callable[[Gestionnaire], Client]) -> None:
    import gzip

    corps = gzip.compress(b'{"balances": []}')
    c = client(lambda r: Reponse(200, content=corps, headers={"content-encoding": "gzip"}))
    with pytest.raises(ReponseInattendue, match="compressée"):
        await c.banque.soldes(UID, None)


@pytest.mark.parametrize(
    "code", ["UNAUTHORIZED_ACCESS", "ASPSP_ACCOUNT_NOT_ACCESSIBLE", "WRONG_SESSION_STATUS"]
)
async def test_ferme_ne_tient_pas_pour_faite_une_fermeture_refusee(
    client: Callable[[Gestionnaire], Client], code: str
) -> None:
    c = client(lambda r: _json({"error": code, "message": "x"}, 401))
    with pytest.raises(AccesPerdu):
        await c.banque.ferme(SESSION)


@pytest.mark.parametrize("statut", [500, 503, 408])
@pytest.mark.parametrize(
    "code", ["ASPSP_RATE_LIMIT_EXCEEDED", "EXPIRED_SESSION", "ASPSP_PSU_ACTION_REQUIRED", "ASPSP_ERROR"]
)
async def test_un_refus_nomme_par_la_banque_n_est_jamais_rejoue_meme_en_5xx(
    client: Callable[[Gestionnaire], Client], code: str, statut: int
) -> None:
    c = client(lambda r: _json({"error": code, "message": "x"}, statut))
    with pytest.raises(BanqueError):
        await c.banque.soldes(UID, None)
    assert len(c.requetes) == 1


async def test_les_operations_non_rangees_sont_comptees_a_part(
    client: Callable[[Gestionnaire], Client],
) -> None:
    usd = _operation("5.00")
    usd["transaction_amount"]["currency"] = "USD"
    c = client(
        lambda r: _json(
            {
                "transactions": [
                    _operation("1.00"),
                    _operation("2.00", statut="PDNG"),
                    _operation("3.00", statut="HOLD"),
                    _operation("4.00", statut="CNCL"),
                    _operation("4.00", statut="RJCT"),
                    _operation("4.00", statut="OTHR"),
                    usd,
                ]
            }
        )
    )
    page = await c.banque.operations(UID, date(2026, 11, 1), None, None)
    assert (len(page.operations), page.pending, page.ecartees) == (1, 2, 4)


@pytest.mark.parametrize("statut", ["FOO", "book", ""])
async def test_un_statut_d_operation_hors_enumeration_est_refuse(
    client: Callable[[Gestionnaire], Client], statut: str
) -> None:
    c = client(lambda r: _json({"transactions": [_operation("1.00", statut=statut)]}))
    with pytest.raises(ReponseInattendue):
        await c.banque.operations(UID, date(2026, 11, 1), None, None)


@pytest.mark.parametrize("fin", ["2027-01-01T12:00:00", "2027-01-01", "demain", ""])
async def test_une_fin_de_consentement_illisible_ou_sans_fuseau_est_refusee(
    client: Callable[[Gestionnaire], Client], fin: str
) -> None:
    c = client(
        lambda r: _json(
            {"session_id": SESSION, "aspsp": ASPSP, "accounts": [], "access": {"valid_until": fin}}
        )
    )
    with pytest.raises(ReponseInattendue):
        await c.banque.echange("code-1")


async def test_une_fin_de_consentement_absente_est_refusee(client: Callable[[Gestionnaire], Client]) -> None:
    c = client(lambda r: _json({"status": "AUTHORIZED", "accounts_data": []}))
    with pytest.raises(ReponseInattendue):
        await c.banque.session(SESSION)


async def test_une_date_de_comptabilisation_illisible_est_refusee(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(lambda r: _json({"transactions": [_operation("1.00", booking_date="garbage")]}))
    with pytest.raises(ReponseInattendue):
        await c.banque.operations(UID, date(2026, 11, 1), None, None)


@pytest.mark.parametrize("valeur", [" Mozilla", "Mozilla "])
async def test_un_en_tete_de_presence_avec_espace_en_bord_est_refuse(
    client: Callable[[Gestionnaire], Client], valeur: str
) -> None:
    c = client(lambda r: _json({"balances": []}))
    with pytest.raises(EnTetesPsuRefuses):
        await c.banque.soldes(UID, EnTetesPsu(ip_address="203.0.113.7", user_agent=valeur))
    assert c.requetes == []


async def test_le_libelle_perd_les_caracteres_directionnels_et_les_separateurs_de_ligne(
    client: Callable[[Gestionnaire], Client],
) -> None:
    c = client(
        lambda r: _json(
            {"transactions": [_operation("1.00", remittance_information=["A\u202eB\u200bC\u2028D"])]}
        )
    )
    assert (await c.banque.operations(UID, date(2026, 11, 1), None, None)).operations[0].label == "A B C D"


async def test_des_chaines_du_prestataire_hors_forme_sont_refusees(
    client: Callable[[Gestionnaire], Client],
) -> None:
    for corps in (
        {"session_id": "a/b", "aspsp": ASPSP, "accounts": [], "access": ACCES},
        {
            "session_id": SESSION,
            "aspsp": ASPSP,
            "accounts": [{**COMPTE, "currency": "<svg>"}],
            "access": ACCES,
        },
        {
            "session_id": SESSION,
            "aspsp": ASPSP,
            "accounts": [{**COMPTE, "identification_hash": "x" * 300}],
            "access": ACCES,
        },
    ):
        c = client(lambda r, corps=corps: _json(corps))
        with pytest.raises(ReponseInattendue):
            await c.banque.echange("code-1")


@pytest.mark.parametrize(
    "aspsp",
    [
        None,
        {"name": "Caisse test"},
        {"name": "Caisse test", "country": "fr"},
        {"name": "x" * 300, "country": "FR"},
    ],
)
async def test_une_session_sans_banque_lisible_est_refusee(
    client: Callable[[Gestionnaire], Client], aspsp: dict[str, str] | None
) -> None:
    corps: dict[str, Any] = {"session_id": SESSION, "accounts": [], "access": ACCES}
    if aspsp is not None:
        corps["aspsp"] = aspsp
    c = client(lambda r: _json(corps))
    with pytest.raises(ReponseInattendue):
        await c.banque.echange("code-1")


async def test_les_quatre_derniers_caracteres_sont_alphanumeriques_ascii(
    client: Callable[[Gestionnaire], Client],
) -> None:
    compte = {**COMPTE, "account_id": {"iban": "FR76 <svg> \u0663 ab-12"}}
    c = client(
        lambda r: _json({"session_id": SESSION, "aspsp": ASPSP, "accounts": [compte], "access": ACCES})
    )
    assert (await c.banque.echange("code-1")).comptes[0].last4 == "ab12"
