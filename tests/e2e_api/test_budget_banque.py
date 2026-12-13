"""La preuve de bout en bout de la banque (K9) : l'application entière, la pile locale, un faux prestataire.

Chaque route a ses propres tests ; ceux-ci jouent Sam et Léa comme le front, avec la « Banque d'exemple » du
faux : un identifiant ou une version lus dans une réponse servent à l'appel suivant. La base ne reçoit en
direct que ce que la planification aurait écrit (le budget commencé ce mois-ci) ou ce que dix minutes
d'attente auraient fait (la pause d'« Actualiser » passée). L'horloge de l'application est figée au début
du test, près de celle de la base (l'accord donné à la banque vaut 15 minutes à l'horloge de la base) ;
seule la passe du soir la déplace.
"""

import asyncio
import calendar
import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as heure
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _banque_http import (
    ACCORDS,
    APPLICATION,
    BANQUE_D_EXEMPLE,
    CLE_DE_DEDOUBLONNAGE,
    CLE_DU_COFFRE,
    ORIGINE_DU_FRONT,
    RETOURS,
    Banque,
    Depart,
    accorde,
    cle,  # noqa: F401  # fixture reprise du module partagé
)
from _budget_foyers import Foyers, duo  # noqa: F401  # fixture reprise du module partagé
from _budget_http import ECRITURE, INJECTION, Acteur
from _budget_mois import ouvre, pose_et_accepte, prepare
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from faux_enable_banking import FauxEnableBanking
from pydantic import AnyHttpUrl, SecretStr

from popote_api.formats import PARIS
from popote_api.infra.banque_enable import EnableBanking
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.infra.db import Base
from popote_api.infra.jwt_banque import SignataireBanque
from popote_api.infra.secrets_banque import Coffre, SecretIllisible
from popote_api.security import signature

pytestmark = pytest.mark.integration

BANQUES = "/api/v1/budget/banks"
CONNEXIONS = "/api/v1/budget/bank-connections"
LECTURES = "/api/v1/budget/bank-readings"
OPERATIONS = "/api/v1/budget/operations"
VALIDATIONS = "/api/v1/budget/operation-validations"
REGLES = "/api/v1/budget/label-rules"
DEPART = "/api/v1/me/household-departure"
PASSE = "/internal/budget/readings"
SECRET_INTERNE = "i" * 32
JOINT, PERSONNEL, SECOND = "0189", "0912", "0246"  # les quatre derniers caractères des comptes du faux
PART_DE_SAM = 69100  # le vecteur du budget : Sam 691 €, Léa 372 €
SORTIE_DU_PERSO = "VIR PERMANENT VERS LE JOINT"
ACTUALISER_SIMULTANES = 25


@dataclass
class Preuve:
    app: FastAPI
    client: httpx.AsyncClient
    banque: Banque
    foyer: Foyers
    sam: Acteur
    lea: Acteur
    debut: datetime
    vus: list[str] = field(default_factory=list)  # les `code` et `state` des retours : jamais dans un journal

    @property
    def admin(self) -> Any:
        return self.foyer.admin

    async def bouton(self, chemin: str, corps: dict[str, Any] | None = None) -> None:
        """Un bouton de scénario du faux (panne, session échue)."""
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.banque.faux.app), base_url="http://faux"
        ) as brut:
            jeton = self.banque.client._signataire.jeton()
            reponse = await brut.post(chemin, json=corps, headers={"Authorization": f"Bearer {jeton}"})
            assert reponse.is_success, reponse.text

    async def part(self, acteur: Acteur, usage: str, **plus: Any) -> Depart:
        corps = {"id": str(uuid4()), "purpose": "new", "account_use": usage, "aspsp": BANQUE_D_EXEMPLE} | plus
        reponse = await acteur.ecrit("POST", ACCORDS, corps)
        assert reponse.status_code == 201, reponse.text
        return Depart(UUID(corps["id"]), reponse.json()["url"].rsplit("/", 1)[1])

    async def revient_sans_cookie(self, depart: Depart) -> None:
        """Le navigateur revient de la banque sans la session : la route ne la demande pas."""
        retour = await accorde(self.banque, depart)
        self.vus.extend(retour.values())
        reponse = await self.client.post(RETOURS, json=retour, headers=ECRITURE)
        assert reponse.json() == {"outcome": "received"}, reponse.text

    async def candidate(self, acteur: Acteur, usage: str) -> dict[str, Any]:
        [candidate] = [
            c
            for c in await self.connexions(acteur)
            if (c["state"], c["account_use"], c["owner"]["is_me"]) == ("choosing_account", usage, True)
        ]
        return candidate

    async def connexions(self, acteur: Acteur) -> list[dict[str, Any]]:
        reponse = await acteur.lit(CONNEXIONS)
        assert reponse.status_code == 200, reponse.text
        items: list[dict[str, Any]] = reponse.json()["items"]
        return items

    async def connexion(self, acteur: Acteur, identifiant: str) -> dict[str, Any]:
        return next(c for c in await self.connexions(acteur) if c["id"] == identifiant)

    async def choisit(
        self, acteur: Acteur, candidate: dict[str, Any], derniers: tuple[str, ...], confirmation: str
    ) -> httpx.Response:
        comptes = [c["id"] for c in candidate["accounts"] if c["last4"] in derniers]
        return await acteur.ecrit(
            "PUT",
            f"{CONNEXIONS}/{candidate['id']}/accounts",
            {"account_ids": comptes, "confirmation": confirmation},
            **{"If-Match": f'"v{candidate["version"]}"'},
        )

    async def branche(self, acteur: Acteur, usage: str, *derniers: str, **plus: Any) -> str:
        """Départ, accord, retour sans cookie, choix confirmé : l'identifiant du consentement."""
        await self.revient_sans_cookie(await self.part(acteur, usage, **plus))
        confirmation = "confirm_joint" if usage == "joint" else "confirm_personal"
        reponse = await self.choisit(acteur, await self.candidate(acteur, usage), derniers, confirmation)
        assert reponse.status_code == 200, reponse.text
        return str(reponse.json()["id"])

    async def actualise(self, acteur: Acteur, connexion: str) -> httpx.Response:
        return await acteur.ecrit("POST", LECTURES, {"id": str(uuid4()), "connection_id": connexion})

    async def lit(self, acteur: Acteur, connexion: str) -> dict[str, Any]:
        """« Actualiser » après la pause de dix minutes : celle que la lecture précédente impose."""
        self.admin.execute(
            "update public.budget_bank_read set started_at = started_at - interval '11 minutes',"
            " finished_at = finished_at - interval '11 minutes' where connection_id = %s",
            (connexion,),
        )
        reponse = await self.actualise(acteur, connexion)
        assert reponse.status_code == 201, reponse.text
        lue: dict[str, Any] = reponse.json()
        return lue

    async def operations(self, acteur: Acteur, requete: str = "") -> list[dict[str, Any]]:
        """Toutes les pages de `GET /budget/operations`."""
        lues: list[dict[str, Any]] = []
        curseur = None
        while True:
            suite = f"&cursor={curseur}" if curseur else ""
            reponse = await acteur.lit(f"{OPERATIONS}?limit=100{requete}{suite}")
            assert reponse.status_code == 200, reponse.text
            lues += reponse.json()["items"]
            curseur = reponse.json()["next_cursor"]
            if curseur is None:
                return lues

    async def passe_du_soir(self) -> dict[str, Any]:
        """Le réveil signé de `pg_cron` pendant que le conteneur dort : la route interne, sans cookie.

        Huit jours plus tard à 21 h 05 : aucune fermeture laissée par un autre banc (`purge_at` à 7 jours)
        n'est due, et les lectures du test sont loin derrière leur pause.
        """
        soir = datetime.combine(self.debut.date() + timedelta(days=8), heure(21, 5), PARIS)
        self.app.state.horloge = lambda: soir
        signe = signature.signe(SECRET_INTERNE.encode(), "POST", PASSE.encode(), b"", int(time.time()))
        reponse = await self.client.post(PASSE, headers={signature.EN_TETE: signe})
        assert reponse.status_code == 200, reponse.text
        bilan: dict[str, Any] = reponse.json()
        return bilan

    def lectures(self, connexion: str) -> list[tuple[Any, ...]]:
        return self.admin.execute(
            "select kind, outcome, with_psu from public.budget_bank_read where connection_id = %s"
            " order by started_at",
            (connexion,),
        ).fetchall()

    def secrets_restants(self, connexion: str) -> int:
        ligne = self.admin.execute(
            "select count(*) from public.budget_bank_secret where connection_id = %s", (connexion,)
        ).fetchone()
        assert ligne is not None
        return int(ligne[0])

    def sessions_en_fermeture(self) -> set[str]:
        """Les sessions de CE faux dans la file de fermeture (d'autres bancs écrivent dans la même base)."""
        lignes = self.admin.execute(
            "select session_enc, aad from public.budget_bank_closure where done_at is null"
        ).fetchall()
        sessions = set()
        for chiffre, contexte in lignes:
            try:
                sessions.add(self.banque.coffre.dechiffre(bytes(chiffre), contexte.encode()).decode())
            except SecretIllisible:
                continue
        return sessions & set(self.banque.faux.etat.sessions)

    def secrets(self) -> list[str]:
        """Ce qu'aucun journal ne doit porter : sessions, `uid`, IBAN (entier ou sans ses quatre derniers)."""
        sessions = self.banque.faux.etat.sessions.values()
        comptes = [c for s in sessions for c in s.comptes]
        return [
            *(s.session_id for s in sessions),
            *(str(c.uid) for c in comptes),
            *(c.iban for c in comptes),
            *(c.iban[:-4] for c in comptes),
            *self.vus,
        ]


def debut_du_mois_precedent(mois: date) -> date:
    return (mois - timedelta(days=1)).replace(day=1)


def jour_de_preparation(mois: date) -> date:
    """La veille du mois, au plus tard le 29 (`public.budget_jour_de_preparation`)."""
    precedent = debut_du_mois_precedent(mois)
    return precedent.replace(day=min(29, calendar.monthrange(precedent.year, precedent.month)[1]))


def a_paris(jour: date, heures: int, minutes: int = 0) -> str:
    return datetime.combine(jour, heure(heures, minutes), PARIS).isoformat()


@pytest.fixture
def preuve(
    duo: Foyers,  # noqa: F811
    base: Base,
    monkeypatch: pytest.MonkeyPatch,
    fabrique: Fabrique,
    cle: rsa.RSAPrivateKey,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> Iterator[Preuve]:
    """Le foyer de Sam et Léa, son budget commencé ce mois-ci, la banque du faux ; le journal relu après."""
    caplog.set_level(logging.DEBUG)
    debut = datetime.now(PARIS)
    mois = debut.date().replace(day=1)
    precedent = debut_du_mois_precedent(mois)
    pose_et_accepte(duo, a_paris(precedent.replace(day=15), 10), a_paris(precedent.replace(day=20), 10))
    assert prepare(duo, mois.isoformat(), a_paris(jour_de_preparation(mois), 0)) is not None
    assert ouvre(duo, mois.isoformat(), a_paris(mois, 0, 1)) is not None

    app = application_de_test(base, monkeypatch)
    app.state.horloge = lambda: debut
    faux = FauxEnableBanking(cle.public_key(), APPLICATION, avec_un_second_perso=True)
    pem = cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    client_banque = EnableBanking(
        SignataireBanque(pem, APPLICATION), transport=httpx.ASGITransport(app=faux.app)
    )
    coffre = Coffre(CLE_DU_COFFRE, 1)
    app.state.banque_configuree = DispositifBancaire(client_banque, coffre, CLE_DE_DEDOUBLONNAGE)
    app.state.settings = app.state.settings.model_copy(
        update={
            "public_base_url": AnyHttpUrl(ORIGINE_DU_FRONT),
            "internal_secret": SecretStr(SECRET_INTERNE),
        }
    )
    client = client_de(app)

    def acteur(personne: UUID) -> Acteur:
        return Acteur(personne, client, cookie(fabrique.session(personne)))

    preuve = Preuve(
        app, client, Banque(faux, client_banque, coffre), duo, acteur(duo.sam), acteur(duo.lea), debut
    )
    yield preuve
    # Au démontage, `caplog.text` ne rend que la phase en cours : on relit l'appel, attributs compris.
    journal = "\n".join(f"{r.getMessage()} {vars(r)!r}" for r in caplog.get_records("call"))
    assert journal
    for secret in preuve.secrets():
        assert secret not in journal


async def test_le_joint_de_sam_puis_de_lea_de_bout_en_bout(preuve: Preuve) -> None:
    sam, lea, faux = preuve.sam, preuve.lea, preuve.banque.faux
    aujourd_hui = preuve.debut.date()
    faux.ajoute_une_operation("joint", aujourd_hui, -4200, INJECTION)
    faux.ajoute_une_operation("joint", aujourd_hui - timedelta(days=89), -1500, "PREMIER JOUR LU")
    faux.ajoute_une_operation("joint", aujourd_hui - timedelta(days=90), -1600, "VEILLE JAMAIS LUE")

    # La liste, le départ, l'accord à la banque, le retour sans cookie : Sam retrouve la candidate connecté.
    banques = (await sam.lit(BANQUES)).json()["items"]
    assert BANQUE_D_EXEMPLE | {"group": None, "entities_count": 1} in banques
    depart = await preuve.part(sam, "joint")
    await preuve.revient_sans_cookie(depart)
    candidate = await preuve.candidate(sam, "joint")
    assert [(c["last4"], c["chosen"]) for c in candidate["accounts"]] == [
        (JOINT, False),
        (PERSONNEL, False),
        (SECOND, False),
    ]

    # Le joint se choisit avec sa confirmation, jamais celle d'un perso.
    refuse = await preuve.choisit(sam, candidate, (JOINT,), "confirm_personal")
    assert refuse.status_code == 422, refuse.text
    choisi = await preuve.choisit(sam, candidate, (JOINT,), "confirm_joint")
    assert choisi.status_code == 200, choisi.text
    joint = candidate["id"]
    assert [(c["last4"], c["chosen"]) for c in choisi.json()["accounts"]] == [(JOINT, True)]

    # La première lecture couvre 90 jours : 20 opérations posées du faux, la consigne et J-89 font 22, J-90
    # n'est pas lue. Ce qui précède le suivi n'apprend que des règles et s'efface : rien d'antérieur ne reste.
    premiere = await preuve.actualise(sam, joint)
    assert premiere.status_code == 201, premiere.text
    lue = premiere.json()
    assert (lue["outcome"], lue["new_operations"], lue["pending"], lue["pages"], lue["with_person"]) == (
        "ok", 22, 3, 3, True,
    )  # fmt: skip
    [(suivi, plus_ancienne, en_histoire)] = preuve.admin.execute(
        "select p.tracking_from, min(o.op_date), count(*) filter (where o.state = 'history')"
        "  from public.budget_plan p join public.budget_operation o using (household_id)"
        " where p.household_id = %s group by p.tracking_from",
        (preuve.foyer.a,),
    ).fetchall()
    assert plus_ancienne >= suivi and en_histoire == 0
    vues_par_sam = await preuve.operations(sam, "&scope=household")
    assert vues_par_sam and await preuve.operations(lea, "&scope=household") == vues_par_sam

    # Une opération qui contient une consigne reste une donnée : à ranger, sans étiquette ni règle.
    [consigne] = [o for o in vues_par_sam if o["bank_label"] == INJECTION]
    assert (consigne["status"], consigne["label"], consigne["amount"]["amount_cents"]) == (
        "to_sort",
        None,
        -4200,
    )
    assert (await sam.lit(REGLES)).json()["items"] == []

    # Panne, puis reprise.
    await preuve.bouton("/_test/panne", {"active": True})
    assert (await preuve.lit(sam, joint))["outcome"] == "unreachable"
    assert (await preuve.connexion(lea, joint))["state"] == "unreachable"
    await preuve.bouton("/_test/panne", {"active": False})
    assert (await preuve.lit(sam, joint))["outcome"] == "ok"
    assert (await preuve.connexion(lea, joint))["state"] == "connected"

    # La session échue chez la banque : l'accès s'arrête, son secret part ; Sam renouvelle sans rien perdre.
    await preuve.bouton("/_test/expire-la-session")
    assert (await preuve.lit(sam, joint))["outcome"] == "lost_access"
    assert (await preuve.connexion(sam, joint))["state"] == "expired"
    assert preuve.secrets_restants(joint) == 0
    relue = await preuve.actualise(sam, joint)
    assert (relue.status_code, relue.json()["code"]) == (409, "acces_arrete")
    [compte] = (await preuve.connexion(sam, joint))["accounts"]
    renouvele = await preuve.branche(sam, "joint", JOINT, purpose="renew", aspsp=None, supersedes=joint)
    assert (await preuve.connexion(sam, renouvele))["accounts"] == [compte]
    assert (await preuve.lit(sam, renouvele))["outcome"] == "ok"
    # L'accès remplacé reste listé, échu et vide : ses comptes sont passés au nouveau.
    assert sorted((c["state"], c["id"], c["accounts"]) for c in await preuve.connexions(lea)) == [
        ("connected", renouvele, [compte]),
        ("expired", joint, []),
    ]

    # Léa reprend le joint : le même compte, rien de lu en double ; l'accès de Sam tombe, sa session se ferme.
    sessions_de_sam = set(faux.etat.sessions)
    repris = await preuve.branche(lea, "joint", JOINT, purpose="take_over", aspsp=None, supersedes=renouvele)
    assert (await preuve.lit(lea, repris))["outcome"] == "ok"
    assert (await preuve.connexion(sam, repris))["accounts"] == [compte]
    assert preuve.secrets_restants(renouvele) == 0
    assert preuve.sessions_en_fermeture() & sessions_de_sam
    assert await preuve.operations(lea, "&scope=household") == vues_par_sam

    # La lecture du soir, conteneur endormi : le réveil signé lit le joint de Léa, sans elle.
    assert (await preuve.passe_du_soir())["read"] >= 1
    assert preuve.lectures(repris)[-1] == ("evening", "ok", False)


async def test_sam_quitte_le_foyer_et_ses_acces_tombent_aussitot(preuve: Preuve) -> None:
    sam, lea, faux = preuve.sam, preuve.lea, preuve.banque.faux
    joint = await preuve.branche(sam, "joint", JOINT)
    perso = await preuve.branche(sam, "personal", PERSONNEL)
    assert len(await preuve.connexions(lea)) == 2

    reponse = await sam.ecrit("POST", DEPART)
    assert reponse.status_code == 200, reponse.text

    # Dans la même transaction que le départ : plus d'accès, plus de secret, les deux sessions en fermeture.
    assert await preuve.connexions(lea) == []
    assert preuve.secrets_restants(joint) == preuve.secrets_restants(perso) == 0
    assert preuve.sessions_en_fermeture() == set(faux.etat.sessions)
    # Seule, Léa ne peut rien brancher : le budget attend un second membre.
    refus = await lea.ecrit(
        "POST",
        ACCORDS,
        {"id": str(uuid4()), "purpose": "new", "account_use": "joint", "aspsp": BANQUE_D_EXEMPLE},
    )
    assert (refus.status_code, refus.json()["code"]) == (409, "plan_en_pause")


async def test_le_perso_de_sam_se_lit_se_range_et_se_debranche(preuve: Preuve) -> None:
    sam, lea, faux = preuve.sam, preuve.lea, preuve.banque.faux
    premier = preuve.debut.date().replace(day=1)
    faux.ajoute_une_operation("joint", premier, PART_DE_SAM, "VIREMENT RECU")
    faux.ajoute_une_operation("personnel", premier, -PART_DE_SAM, SORTIE_DU_PERSO)

    joint = await preuve.branche(lea, "joint", JOINT)
    assert (await preuve.lit(lea, joint))["outcome"] == "ok"

    # Sam : un consentement, ses deux comptes perso ; le joint branché ne lui est pas proposé.
    await preuve.revient_sans_cookie(await preuve.part(sam, "personal"))
    candidate = await preuve.candidate(sam, "personal")
    assert [c["last4"] for c in candidate["accounts"]] == [PERSONNEL, SECOND]
    choisi = await preuve.choisit(sam, candidate, (PERSONNEL, SECOND), "confirm_personal")
    assert choisi.status_code == 200, choisi.text
    perso = candidate["id"]
    assert [c["last4"] for c in choisi.json()["accounts"]] == [PERSONNEL, SECOND]
    assert (await preuve.lit(sam, perso))["outcome"] == "ok"

    # Le virement perso → joint est reconnu : le crédit du joint est celui de Sam, son débit est proposé.
    [credit] = [
        o for o in await preuve.operations(lea, "&scope=household") if o["bank_label"] == "VIREMENT RECU"
    ]
    assert (credit["label"]["kind"], credit["label"]["seat_id"]) == ("transfer", str(preuve.foyer.place_sam))
    [debit] = [
        o for o in await preuve.operations(sam, "&scope=personal") if o["bank_label"] == SORTIE_DU_PERSO
    ]
    assert (debit["label"]["kind"], debit["estimated"], debit["status"]) == (
        "transfer_to_joint",
        True,
        "to_sort",
    )
    assert debit["owner"]["is_me"]

    # Léa le voit sans pouvoir le ranger ; Sam le valide.
    vu_par_lea = await preuve.operations(lea, "&scope=personal&owner=partner")
    assert debit["id"] in [o["id"] for o in vu_par_lea]
    lignes = {"operations": [{"id": debit["id"], "version": debit["version"]}]}
    par_lea = await lea.ecrit("POST", VALIDATIONS, lignes)
    assert [r["result"] for r in par_lea.json()["results"]] == ["forbidden"]
    par_sam = await sam.ecrit("POST", VALIDATIONS, lignes)
    assert [r["result"] for r in par_sam.json()["results"]] == ["validated"]

    # La lecture du soir lit les deux consentements, chacun sans la personne.
    await preuve.passe_du_soir()
    assert preuve.lectures(joint)[-1] == ("evening", "ok", False)
    assert preuve.lectures(perso)[-1] == ("evening", "ok", False)

    # Sam débranche son perso : ses opérations partent toutes, celles du joint restent.
    version = (await preuve.connexion(sam, perso))["version"]
    reponse = await sam.ecrit("DELETE", f"{CONNEXIONS}/{perso}", **{"If-Match": f'"v{version}"'})
    assert reponse.status_code == 204, reponse.text
    assert await preuve.operations(sam, "&scope=personal") == []
    assert await preuve.operations(lea, "&scope=personal&owner=partner") == []
    assert credit["id"] in [o["id"] for o in await preuve.operations(lea, "&scope=household")]
    assert preuve.secrets_restants(perso) == 0


@pytest.mark.parametrize("usage", ["joint", "personal"])
async def test_vingt_cinq_actualiser_simultanes_font_une_seule_lecture(preuve: Preuve, usage: str) -> None:
    derniers = (JOINT,) if usage == "joint" else (PERSONNEL, SECOND)
    connexion = await preuve.branche(preuve.sam, usage, *derniers)

    reponses = await asyncio.gather(
        *(preuve.actualise(preuve.sam, connexion) for _ in range(ACTUALISER_SIMULTANES))
    )

    statuts = [r.status_code for r in reponses]
    assert statuts.count(201) == 1, [r.text for r in reponses]
    refus = [(r.status_code, r.json()["code"]) for r in reponses if r.status_code != 201]
    # La session tient sa transaction toute la requête et la route en ouvre d'autres : avec cinq connexions
    # par instance, la plupart des autres attendent plus de deux secondes et reçoivent `503`. Aucune ne lit.
    assert set(refus) <= {(429, "lecture_en_pause"), (409, "lecture_en_cours"), (503, "base_indisponible")}
    assert {(429, "lecture_en_pause"), (409, "lecture_en_cours")} & set(refus)
    assert len(preuve.lectures(connexion)) == 1
