"""La preuve de bout en bout du Budget (C14) : d'octobre à janvier, Sam et Léa, la pile locale, le faux.

La banque seule a la sienne (`test_budget_banque.py`, K9). Celle-ci joue le cœur et le scénario du 14/11 :
poser, accepter, virer, ranger, une avance, un compte perso, le point du mois, le reste partagé, puis le
départ de Sam.
Les dates sont fixes, quel que soit le jour de la CI : une seule horloge jouée règle l'application, le
faux prestataire, le signataire de ses jetons et `public.maintenant()` dans chaque transaction des routes.
Les sessions de connexion restent à l'heure vraie (`now()`), comme leurs cookies. La base ne reçoit en
direct que ce que `pg_cron` aurait fait (préparer, ouvrir le mois) et ce que le bloc de conversation écrit
(l'avance) ; tout le reste passe par les routes, comme le front.
"""

import json
import logging
import re
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as heure
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _banque_http import (
    APPLICATION,
    CLE_DE_DEDOUBLONNAGE,
    CLE_DU_COFFRE,
    ORIGINE_DU_FRONT,
    Banque,
    cle,  # noqa: F401  # fixture reprise du module partagé
)
from _budget_foyers import Foyers, appelle_a, comme
from _budget_http import INJECTION, Acteur, charge, revenu, si_match
from _budget_mois import ouvre, prepare, transferts
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from faux_enable_banking import FauxEnableBanking
from psycopg.types.json import Jsonb
from pydantic import AnyHttpUrl, SecretStr
from test_budget_banque import CONNEXIONS, JOINT, PERSONNEL, SECOND, SORTIE_DU_PERSO, Preuve
from test_push_conditions import abonne

from popote_api.formats import PARIS
from popote_api.infra import db
from popote_api.infra.banque_enable import EnableBanking
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.infra.db import Base, Pool
from popote_api.infra.jwt_banque import SignataireBanque
from popote_api.infra.secrets_banque import Coffre
from popote_api.push.garde_texte import forme_le_texte
from popote_api.push.types import DEFINITIONS, TypeDePush
from popote_api.security import signature

pytestmark = pytest.mark.integration

ETAT = "/api/v1/me/budget"
SETUP = "/api/v1/budget/setup"
SEATS = "/api/v1/budget/seats"
CHARGES = "/api/v1/budget/charges"
PARTAGE = "/api/v1/budget/share"
VALIDATION_DU_PLAN = "/api/v1/budget/plan-validations"
ACCORD = "/api/v1/budget/acceptances"
VIREMENTS = "/api/v1/budget/transfers"
OPERATIONS = "/api/v1/budget/operations"
VALIDATIONS = "/api/v1/budget/operation-validations"
POINTS = "/api/v1/budget/reviews"
RESTE = "/api/v1/budget/leftovers"
PROPOSITION = "/api/v1/budget/proposals/current"
PROPOSITIONS = "/api/v1/budget/proposals"
DEPART = "/api/v1/me/household-departure"
PASSE = "/internal/budget/readings"
SECRET_INTERNE = "i" * 32
NOTE_UNE_AVANCE = "select public.budget_note_une_avance(%s, %s, %s, %s, %s)"
LIT_CHARGES = "select public.budget_lit_charges()"
LIT_AVANCES = "select public.budget_lit_avances()"
# Les lectures de l'agent (C12), qu'un autre foyer appelle sans rien en tirer.
LECTURES_DE_L_AGENT = (
    "select public.budget_lit_etat()",
    "select public.budget_lit_postes('2026-11-01')",
    "select public.budget_lit_operations('2026-11-01', null, 50)",
    "select public.budget_lit_virements()",
    LIT_AVANCES,
    LIT_CHARGES,
)
# Les passes horaires de `pg_cron` (C11) ; chacune rend le nombre de notifications mises en file.
A_PREPARER = "select private.budget_rappel_virement_a_preparer(%s)"
EN_RETARD = "select private.budget_rappel_virement_en_retard(%s)"
L_AUTRE_A_VIRE = "select private.budget_rappel_l_autre_a_vire(%s)"
ACCES_BANQUE = "select private.budget_rappel_acces_banque(%s)"
POINT_DU_MOIS = "select private.budget_rappel_point_du_mois(%s)"
# Accordé 76 jours le 21 octobre : l'accès au joint finit le 5 janvier, « à renouveler » dès le 29 décembre.
VALIDITE_DE_L_ACCES_S = 76 * 86_400

# Le vecteur de la spec : 8 charges à deux, 1 062,40 € par mois ; Sam 2 600 €, Léa 1 400 € : 691 € et 372 €.
CHARGES_DU_VECTEUR = (
    ("Loyer", 60000, "month"),
    ("Électricité", 12100, "month"),
    ("Assurance habitation", 2640, "month"),
    ("Internet", 3000, "month"),
    ("Téléphone", 2500, "month"),
    ("Eau", 6000, "month"),
    ("Mutuelle", 12000, "month"),
    ("Copropriété", 24000, "quarter"),
)
CHARGE_DE_SAM = ("Abonnement de Sam", 1500)
PART_DE_SAM, PART_DE_LEA = 69100, 37200
AVANCE_DE_SAM = (("Eau", 7240), ("Internet", 3000))  # 102,40 € : décembre à 588,60 €
BURGER = 1290
DEBITS_DU_5 = (
    ("PRLV SEPA LOYER NOVEMBRE", 60000),
    ("PRLV MUTUELLE SANTE", 12000),
    ("PRLV ASSURANCE HABITATION", 2640),
    ("PRLV TELEPHONE MOBILE", 2500),
    ("PRLV EDF CLIENTS PARTICULIERS", 2860),
    (INJECTION, 2000),
)


@dataclass
class Horloge:
    """L'heure jouée, la même pour tous ; elle n'avance que quand le scénario la déplace."""

    instant: datetime

    def __call__(self) -> datetime:
        return self.instant

    def secondes(self) -> float:
        return self.instant.timestamp()

    def va(self, jour: date, heures: int, minutes: int = 0) -> str:
        self.instant = datetime.combine(jour, heure(heures, minutes), PARIS)
        return self.instant.isoformat()


@dataclass
class Coeur:
    app: FastAPI
    horloge: Horloge
    banque: Banque
    fabrique: Fabrique
    sam: Acteur
    lea: Acteur
    eve: Acteur
    foyer: UUID
    tuiles: list[tuple[str, str]] = field(default_factory=list)

    @property
    def admin(self) -> psycopg.Connection[tuple[Any, ...]]:
        return self.fabrique.admin

    async def etat(self, acteur: Acteur) -> dict[str, Any]:
        reponse = await acteur.lit(ETAT)
        assert reponse.status_code == 200, reponse.text
        corps: dict[str, Any] = reponse.json()
        return corps

    async def tuile(self, acteur: Acteur) -> str:
        """L'état de la tuile, noté au passage : le tour des tuiles se relit à la fin."""
        etat: str = (await self.etat(acteur))["tile"]["state"]
        self.tuiles.append((self.qui(acteur), etat))
        return etat

    async def lecture_planifiee(self, jour: date, heures: int, minutes: int) -> None:
        """Le réveil signé de `pg_cron` (7 h 05, 21 h 05) : la route interne lit les comptes et les classe."""
        self.horloge.va(jour, heures, minutes)
        signe = signature.signe(SECRET_INTERNE.encode(), "POST", PASSE.encode(), b"", int(time.time()))
        reponse = await self.sam.client.post(PASSE, headers={signature.EN_TETE: signe})
        assert reponse.status_code == 200, reponse.text
        assert reponse.json()["failed"] == 0, reponse.text

    async def branche(self, preuve: Preuve, acteur: Acteur, usage: str, *derniers: str) -> str:
        """Le branchement de `Preuve`, daté de l'heure jouée : `created_at`, d'où part le suivi d'un perso,
        vaut `now()`, que l'horloge jouée n'atteint pas ; `budget_garde_la_connexion` se contourne."""
        connexion = await preuve.branche(acteur, usage, *derniers)
        with self.admin.transaction():
            self.admin.execute("set local session_replication_role = replica")
            self.admin.execute(
                "update public.budget_bank_connection set created_at = %s where id = %s",
                (self.horloge.instant, connexion),
            )
        return connexion

    def reveil(self, passe: str, jour: date, heures: int, minutes: int = 0) -> int:
        """Une passe horaire de `pg_cron`, à l'heure jouée : le nombre de notifications mises en file."""
        instant = self.horloge.va(jour, heures, minutes)
        with comme(self.admin, None, garde=True) as curseur:
            ligne = curseur.execute(passe, (instant,)).fetchone()
        assert ligne is not None
        return int(ligne[0])

    def notifications(self) -> dict[str, set[str]]:
        """Par type, qui l'a reçue ; chaque ligne de `push_outbox` est relue en clair, sans aucun montant."""
        recues: dict[str, set[str]] = {}
        lignes = self.admin.execute(
            "select id, kind, person_id, dedupe_key from public.push_outbox where person_id = any(%s)",
            ([self.sam.id, self.lea.id],),
        ).fetchall()
        for identifiant, kind, personne, dedoublonnage in lignes:
            parametres = self.admin.execute("select public.push_parametres(%s)", (identifiant,)).fetchone()
            assert parametres is not None
            texte = forme_le_texte(DEFINITIONS[TypeDePush(kind)].texte, parametres[0] or {})
            lu = f"{texte} {json.dumps(parametres[0])} {dedoublonnage}"
            assert "€" not in lu and not MONTANT.search(lu), (kind, lu)
            recues.setdefault(kind, set()).add({self.sam.id: "Sam", self.lea.id: "Léa"}[personne])
        return recues

    @staticmethod
    def virements(etat: dict[str, Any], liste: str = "transfers") -> list[tuple[str, str | None]]:
        return [(v["state"], v["announced_source"]) for v in etat[liste]]

    def avances(self) -> list[tuple[str, int]]:
        """Les avances du foyer, en base : aucune route ne les liste hors du mois où elles comptent."""
        lignes = self.admin.execute(
            "select state, total_cents from public.budget_advance where household_id = %s", (self.foyer,)
        ).fetchall()
        return [(etat, int(centimes)) for etat, centimes in lignes]

    async def charges(self, acteur: Acteur) -> list[dict[str, Any]]:
        reponse = await acteur.lit(CHARGES)
        assert reponse.status_code == 200, reponse.text
        items: list[dict[str, Any]] = reponse.json()["items"]
        return items

    def qui(self, acteur: Acteur) -> str:
        return {self.sam.id: "Sam", self.lea.id: "Léa", self.eve.id: "Eve"}[acteur.id]

    async def brouillon(self, acteur: Acteur) -> dict[str, Any]:
        reponse = await acteur.lit(SETUP)
        assert reponse.status_code == 200, reponse.text
        corps: dict[str, Any] = reponse.json()
        return corps

    def foyers(self, place_sam: UUID, place_lea: UUID) -> Foyers:
        """La forme qu'attendent les aides de `pg_cron` (`prepare`, `ouvre`)."""
        return Foyers(
            self.admin, self.foyer, self.sam.id, self.lea.id, self.foyer, self.sam.id, place_sam, place_lea,
            place_sam,
        )  # fmt: skip


def sans_le_perso(etat: dict[str, Any]) -> dict[str, Any]:
    """B1 sans le bloc des comptes perso : ce que lit le tableau de bord du foyer."""
    return {bloc: valeur for bloc, valeur in etat.items() if bloc != "personal"}


def lit_comme(personne: UUID, horloge: Horloge, lecture: str) -> dict[str, Any]:
    """Une lecture de l'agent (C12), dans la session de la personne, à l'heure jouée."""
    return appelle_a(personne, horloge.instant.isoformat(), lecture)


def heure_jouee(horloge: Horloge) -> Any:
    """`_transaction` de `infra/db.py`, qui pose `popote.maintenant` à l'heure jouée en tête."""
    reelle = db._transaction

    @asynccontextmanager
    async def jouee(pool: Pool | None, absente: db.BaseError) -> AsyncIterator[db.Curseur]:
        async with reelle(pool, absente) as curseur:
            await curseur.execute(
                "select set_config('popote.maintenant', %s, true)", (horloge.instant.isoformat(),)
            )
            yield curseur

    return jouee


@pytest.fixture
def coeur(
    base: Base,
    monkeypatch: pytest.MonkeyPatch,
    fabrique: Fabrique,
    cle: rsa.RSAPrivateKey,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> Iterator[Coeur]:
    caplog.set_level(logging.DEBUG)
    horloge = Horloge(datetime(2026, 10, 15, 10, tzinfo=PARIS))
    monkeypatch.setattr(db, "_transaction", heure_jouee(horloge))
    app = application_de_test(base, monkeypatch)
    app.state.horloge = horloge
    faux = FauxEnableBanking(
        cle.public_key(), APPLICATION, horloge=horloge.secondes, operations_generees=0,
        validite_max_s=VALIDITE_DE_L_ACCES_S, avec_un_second_perso=True,
    )  # fmt: skip
    pem = cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    client_banque = EnableBanking(
        SignataireBanque(pem, APPLICATION, horloge.secondes), transport=httpx.ASGITransport(app=faux.app)
    )
    coffre = Coffre(CLE_DU_COFFRE, 1)
    app.state.banque_configuree = DispositifBancaire(client_banque, coffre, CLE_DE_DEDOUBLONNAGE)
    app.state.settings = app.state.settings.model_copy(
        update={"public_base_url": AnyHttpUrl(ORIGINE_DU_FRONT), "internal_secret": SecretStr(SECRET_INTERNE)}
    )
    client = client_de(app)
    foyer, autre = fabrique.foyer(), fabrique.foyer()

    def acteur(personne: Personne, prenom: str) -> Acteur:
        abonne(fabrique, personne)
        fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (prenom, personne.id)
        )
        return Acteur(personne.id, client, cookie(fabrique.session(personne.id)))

    sam, lea = acteur(fabrique.personne(foyer), "Sam"), acteur(fabrique.personne(foyer), "Léa")
    eve = acteur(fabrique.personne(autre), "Eve")
    coeur = Coeur(app, horloge, Banque(faux, client_banque, coffre), fabrique, sam, lea, eve, foyer)
    yield coeur
    journal = "\n".join(f"{r.getMessage()} {_sans_le_moment(r)!r}" for r in caplog.get_records("call"))
    assert journal
    for interdit in JOURNAL_SANS:
        assert interdit not in journal


def _sans_le_moment(enregistrement: logging.LogRecord) -> dict[str, object]:
    """Les attributs d'un enregistrement, sans son heure ni son fil.

    Ils portent des chiffres quelconques : `created` valait 80588.608222, où « 588.60 » semblait fuir.
    """
    moment = {"created", "msecs", "relativeCreated", "thread", "process"}
    return {nom: valeur for nom, valeur in vars(enregistrement).items() if nom not in moment}


JOURNAL_SANS = (
    "PRLV", "EDF", "BURGER", SORTIE_DU_PERSO, INJECTION, "1062.40", "1 062,40", "588.60", "588,60", "102.40",
    "102,40", "Abonnement de Sam",
)  # fmt: skip
# Les montants du scénario, en centimes ou en euros, seuls (« 2026-12 » ne dit pas 20 €) : aucune
# notification n'en porte.
MONTANTS = (PART_DE_SAM, PART_DE_LEA, 58860, 65200, 35100, 10240, 7240, 6000, 3900, 2100)
MONTANT = re.compile(
    rf"(?<![\w.,])({'|'.join(f'{c}|{c // 100}(?:[.,]{c % 100:02d})?' for c in MONTANTS)})(?![\w.,])"
)


async def test_d_octobre_a_janvier_le_budget_de_sam_et_lea(coeur: Coeur) -> None:
    sam, lea, horloge, faux = coeur.sam, coeur.lea, coeur.horloge, coeur.banque.faux

    # 15 octobre : Sam n'a rien posé ; il pose les revenus, les huit charges, la sienne, la règle, et valide.
    assert await coeur.tuile(sam) == "not_set"
    horloge.va(date(2026, 10, 15), 10)
    place_sam = UUID(next(p["id"] for p in (await coeur.brouillon(sam))["places"] if p["is_me"]))
    place_lea = UUID(next(p["id"] for p in (await coeur.brouillon(sam))["places"] if not p["is_me"]))
    for place, centimes in ((place_sam, 260000), (place_lea, 140000)):
        reponse = await sam.ecrit(
            "PUT", f"{SEATS}/{place}/income", revenu(centimes), **si_match(await coeur.brouillon(sam))
        )
        assert reponse.status_code == 200, reponse.text
    for libelle, centimes, periode in CHARGES_DU_VECTEUR:
        echeance = {"due_month": 1} if periode == "quarter" else {}
        corps = charge(label=libelle, code=None, amount={"amount_cents": centimes, "currency": "EUR"},
                       period=periode, **echeance)  # fmt: skip
        assert (reponse := await sam.pose(corps)).status_code == 201, reponse.text
    libelle, centimes = CHARGE_DE_SAM
    corps = charge(label=libelle, code=None, amount={"amount_cents": centimes, "currency": "EUR"},
                   scope="seat", owner_seat_id=str(place_sam))  # fmt: skip
    assert (reponse := await sam.pose(corps)).status_code == 201, reponse.text
    reponse = await sam.ecrit("PUT", PARTAGE, {"rule": "income"}, **si_match(await coeur.brouillon(sam)))
    assert reponse.status_code == 200, reponse.text
    version = (await coeur.brouillon(sam))["plan_version"]
    reponse = await sam.ecrit("POST", VALIDATION_DU_PLAN, {"plan_version": version})
    assert reponse.status_code == 201, reponse.text

    # 20 octobre : Léa lit sa part (372 €) et dit « D'accord » ; les virements commencent le 1er novembre.
    horloge.va(date(2026, 10, 20), 10)
    assert await coeur.tuile(lea) == "share_to_confirm"
    assert (await coeur.etat(lea))["my_share"] == {
        "state": "to_confirm", "amount": {"amount_cents": PART_DE_LEA, "currency": "EUR"}}  # fmt: skip
    reponse = await lea.ecrit("POST", ACCORD, {"plan_version": version})
    assert reponse.status_code == 201, reponse.text
    assert reponse.json()["transfers_from"] == "2026-11-01"
    assert await coeur.tuile(sam) == "not_started"

    # Le 21 octobre, Sam branche le compte joint (sa banque l'accorde 76 jours) ; le 29, `pg_cron` prépare
    # novembre, le 1er l'ouvre.
    horloge.va(date(2026, 10, 21), 9)
    foyers = coeur.foyers(place_sam, place_lea)
    preuve = Preuve(coeur.app, sam.client, coeur.banque, foyers, sam, lea, horloge.instant)
    joint = await coeur.branche(preuve, sam, "joint", JOINT)
    premiere = await preuve.actualise(sam, joint)
    assert (premiere.status_code, premiere.json()["outcome"]) == (201, "ok"), premiere.text
    assert prepare(foyers, "2026-11-01", horloge.va(date(2026, 10, 29), 0)) is not None
    assert ouvre(foyers, "2026-11-01", horloge.va(date(2026, 11, 1), 0, 1)) is not None
    horloge.va(date(2026, 11, 1), 9)
    assert await coeur.tuile(sam) == "transfer_due"
    virement_de_sam, virement_de_lea = ((v["id"], v["version"]) for v in (await coeur.etat(sam))["transfers"])

    # 2 novembre : Sam vire et dit « C'est fait » (annoncé) ; la lecture du soir le voit sur le joint (reçu),
    # et Léa apprend que Sam a viré.
    horloge.va(date(2026, 11, 2), 8)
    reponse = await sam.ecrit(
        "POST", f"{VIREMENTS}/{virement_de_sam[0]}/declarations", {"transfer_version": virement_de_sam[1]}
    )
    assert reponse.status_code == 201, reponse.text
    assert coeur.virements(await coeur.etat(sam)) == [("announced", "declared"), ("to_pay", None)]
    faux.ajoute_une_operation("joint", date(2026, 11, 2), PART_DE_SAM, "VIR SAM PART DU MOIS")
    await coeur.lecture_planifiee(date(2026, 11, 2), 21, 5)
    assert coeur.virements(await coeur.etat(sam)) == [("received", "declared"), ("to_pay", None)]
    assert coeur.reveil(L_AUTRE_A_VIRE, date(2026, 11, 2), 21, 10) >= 1

    # 3 novembre : rien de Léa ; Sam le lui rappelle. Son virement arrive le 4.
    horloge.va(date(2026, 11, 3), 12)
    reponse = await sam.ecrit("POST", f"{VIREMENTS}/{virement_de_lea[0]}/reminders", {})
    assert (reponse.status_code, reponse.json()) == (201, {"reminded_on": "2026-11-03"}), reponse.text
    faux.ajoute_une_operation("joint", date(2026, 11, 4), PART_DE_LEA, "VIR LEA PART DU MOIS")
    await coeur.lecture_planifiee(date(2026, 11, 4), 21, 5)
    assert coeur.virements(await coeur.etat(sam)) == [("received", "declared"), ("received", None)]

    # 5 novembre : les prélèvements du mois et une dépense de 20 € au libellé-consigne ; le soir, la passe les
    # classe. Quatre restent à ranger.
    for libelle, centimes in DEBITS_DU_5:
        faux.ajoute_une_operation("joint", date(2026, 11, 5), -centimes, libelle)
    await coeur.lecture_planifiee(date(2026, 11, 5), 21, 5)
    horloge.va(date(2026, 11, 6), 8)
    assert await coeur.tuile(sam) == "to_sort"
    lues = {o["bank_label"]: o for o in await preuve.operations(sam)}
    proposees = {libelle: (o["label"] or {}).get("charge_label") for libelle, o in lues.items()}
    assert proposees == {
        "VIR SAM PART DU MOIS": None, "VIR LEA PART DU MOIS": None, "PRLV SEPA LOYER NOVEMBRE": "Loyer",
        "PRLV MUTUELLE SANTE": "Mutuelle", "PRLV ASSURANCE HABITATION": "Assurance habitation",
        "PRLV TELEPHONE MOBILE": "Téléphone", "PRLV EDF CLIENTS PARTICULIERS": None, INJECTION: None,
    }  # fmt: skip
    assert [lues[f"VIR {qui} PART DU MOIS"]["label"]["seat_id"] for qui in ("SAM", "LEA")] == [
        str(place_sam), str(place_lea)]  # fmt: skip
    assert lues[INJECTION]["bank_label"] == INJECTION

    # 6 novembre : Sam range EDF sur l'électricité (retenu pour la suite), la consigne en « Autre » : rien
    # d'autre ne change ; « Tout valider ».
    electricite = next(c["id"] for c in await coeur.charges(sam) if c["label"] == "Électricité")
    for libelle, etiquette, retenir in (
        ("PRLV EDF CLIENTS PARTICULIERS", {"kind": "fixed", "charge_id": electricite}, True),
        (INJECTION, {"kind": "other"}, False),
    ):
        operation = lues[libelle]
        reponse = await sam.ecrit("PATCH", f"{OPERATIONS}/{operation['id']}",
                                  {"label": etiquette, "remember_rule": retenir},
                                  **{"If-Match": f'"v{operation["version"]}"'})  # fmt: skip
        assert reponse.status_code == 200, reponse.text
        lues[libelle] = reponse.json()["operation"]
    lignes = [{"id": o["id"], "version": o["version"]} for o in lues.values()]
    reponse = await sam.ecrit("POST", VALIDATIONS, {"operations": lignes})
    assert reponse.status_code == 200, reponse.text
    assert {r["result"] for r in reponse.json()["results"]} == {"validated"}
    assert await coeur.tuile(sam) == "remaining"

    # 7 novembre au matin : aucune lecture depuis plus de 24 h.
    horloge.va(date(2026, 11, 7), 8)
    assert await coeur.tuile(sam) == "bank_stale"

    # 10 novembre : Sam a payé l'eau (72,40 €) et internet (30 €) de sa poche ; il le dit, déduit de son
    # prochain virement.
    charges_du_foyer = {c["label"]: c["id"] for c in await coeur.charges(sam)}
    lignes_d_avance = [
        {"kind": "fixed", "charge_id": charges_du_foyer[libelle], "amount_cents": centimes}
        for libelle, centimes in AVANCE_DE_SAM
    ]  # fmt: skip
    avance = appelle_a(sam.id, horloge.va(date(2026, 11, 10), 18), NOTE_UNE_AVANCE, uuid4(), place_sam,
                       date(2026, 11, 10), Jsonb(lignes_d_avance), "deduct")  # fmt: skip
    assert (avance["status"], avance["total_cents"], avance["deduct_month"]) == ("ok", 10240, "2026-12-01")
    [carte] = (await coeur.etat(sam))["advances"]
    assert (carte["person"]["is_me"], carte["advanced"]["amount_cents"], carte["next_month"]) == (
        True, 10240, "2026-12")  # fmt: skip
    assert carte["next_transfer"]["amount_cents"] == 58860

    # 20 novembre (le scénario du 14/11) : Sam branche son perso (deux comptes cochés) et l'actualise le
    # soir ; Léa le lit sans y toucher ; le tableau de bord du foyer (B1, virements compris) ne bouge pas.
    horloge.va(date(2026, 11, 20), 21)
    du_foyer_avant = sans_le_perso(await coeur.etat(lea))
    faux.ajoute_une_operation("personnel", date(2026, 11, 19), -BURGER, "BURGER EXPRESS")
    perso = await coeur.branche(preuve, sam, "personal", PERSONNEL, SECOND)
    assert (await preuve.actualise(sam, perso)).json()["outcome"] == "ok"
    [burger] = await preuve.operations(sam, "&scope=personal")
    assert (burger["bank_label"], burger["status"], burger["owner"]["is_me"]) == (
        "BURGER EXPRESS",
        "to_sort",
        True,
    )
    vu_par_lea = await preuve.operations(lea, "&scope=personal&owner=partner")
    assert [(o["id"], o["owner"]["is_me"]) for o in vu_par_lea] == [(burger["id"], False)]
    corps = {"label": {"kind": "unplanned"}, "remember_rule": False}
    reponse = await lea.ecrit("PATCH", f"{OPERATIONS}/{burger['id']}", corps,
                              **{"If-Match": f'"v{burger["version"]}"'})  # fmt: skip
    assert (reponse.status_code, reponse.json()["code"]) == (403, "compte_d_un_autre"), reponse.text
    reponse = await sam.ecrit("PATCH", f"{OPERATIONS}/{burger['id']}", corps,
                              **{"If-Match": f'"v{burger["version"]}"'})  # fmt: skip
    assert reponse.status_code == 200, reponse.text
    burger = reponse.json()["operation"]
    ligne = {"operations": [{"id": burger["id"], "version": burger["version"]}]}
    for acteur, resultat in ((lea, "forbidden"), (sam, "validated")):
        reponse = await acteur.ecrit("POST", VALIDATIONS, ligne)
        assert [r["result"] for r in reponse.json()["results"]] == [resultat], reponse.text
    assert sans_le_perso(await coeur.etat(lea)) == du_foyer_avant

    # 29 novembre : `pg_cron` prépare décembre, l'avance déduite de la part de Sam (691 - 102,40 = 588,60 €).
    assert prepare(foyers, "2026-12-01", horloge.va(date(2026, 11, 29), 0)) is not None
    assert [(t[0], t[6]) for t in transferts(foyers, "2026-12-01")] == [(1, 58860), (2, PART_DE_LEA)]
    assert coeur.reveil(A_PREPARER, date(2026, 11, 29), 9) >= 2

    # 30 novembre : Sam vire depuis son perso ; le débit lu le soir attend le crédit du joint (un débit seul
    # n'annonce rien), lu le 1er au matin : « Annoncé, vu sur ton compte perso », puis « Reçu ».
    faux.ajoute_une_operation("personnel", date(2026, 11, 30), -58860, SORTIE_DU_PERSO)
    await coeur.lecture_planifiee(date(2026, 11, 30), 21, 5)
    assert coeur.virements(await coeur.etat(sam), "next_transfers") == [("to_pay", None), ("to_pay", None)]
    faux.ajoute_une_operation("joint", date(2026, 12, 1), 58860, "VIR SAM PART DU MOIS")
    await coeur.lecture_planifiee(date(2026, 12, 1), 7, 5)
    assert coeur.virements(await coeur.etat(sam)) == [("received", "personal_auto"), ("to_pay", None)]

    # 1er décembre : le point de novembre ; 60 € de reste (39 et 21 €), que Sam propose de déduire et que Léa
    # accepte.
    horloge.va(date(2026, 12, 1), 8)
    assert await coeur.tuile(sam) == "monthly_review"
    assert coeur.reveil(POINT_DU_MOIS, date(2026, 12, 1), 8, 30) >= 2
    point = (await sam.lit(f"{POINTS}/2026-11")).json()
    assert (point["state"], point["planned"]["amount_cents"], point["spent"]["amount_cents"]) == (
        "due", 106240, 100240)  # fmt: skip
    assert (point["leftover"]["amount_cents"], point["other"]["amount_cents"]) == (6000, 2000)
    reponse = await sam.ecrit(
        "POST", f"{POINTS}/2026-11/validations", **{"If-Match": f'"v{point["version"]}"'}
    )
    assert reponse.status_code == 201, reponse.text
    reste = (await sam.lit(f"{RESTE}/current")).json()["leftover"]
    assert [(part["slot"], part["amount"]["amount_cents"]) for part in reste["shares"]] == [
        (1, 3900),
        (2, 2100),
    ]
    reponse = await sam.ecrit("POST", f"{RESTE}/{reste['id']}/proposals",
                              {"choice": "deduct", "always": False},
                              **{"If-Match": f'"v{reste["version"]}"'})  # fmt: skip
    assert reponse.status_code == 201, reponse.text
    proposition = reponse.json()["leftover"]["proposal_id"]
    reponse = await lea.ecrit("POST", f"{PROPOSITIONS}/{proposition}/answers", {"answer": "accept"})
    assert reponse.status_code == 201, reponse.text

    # 2 décembre : Sam débranche son perso ; ses opérations partent, son avance et le point restent.
    horloge.va(date(2026, 12, 2), 10)
    point_avant = (await lea.lit(f"{POINTS}/2026-11")).json()
    version = (await preuve.connexion(sam, perso))["version"]
    reponse = await sam.ecrit("DELETE", f"{CONNEXIONS}/{perso}", **{"If-Match": f'"v{version}"'})
    assert reponse.status_code == 204, reponse.text
    assert await preuve.operations(sam, "&scope=personal") == []
    assert await preuve.operations(lea, "&scope=personal&owner=partner") == []
    assert (await lea.lit(f"{POINTS}/2026-11")).json() == point_avant
    assert coeur.avances() == [("confirmed", 10240)]

    # 6 décembre : Léa n'a pas viré : en retard.
    assert coeur.reveil(EN_RETARD, date(2026, 12, 6), 9) >= 1

    # 29 décembre : janvier, chacun moins sa part du reste (652 et 351 €) ; l'accès au joint finit dans
    # 7 jours.
    assert prepare(foyers, "2027-01-01", horloge.va(date(2026, 12, 29), 0)) is not None
    assert [(t[0], t[6]) for t in transferts(foyers, "2027-01-01")] == [(1, 65200), (2, 35100)]
    assert coeur.reveil(ACCES_BANQUE, date(2026, 12, 29), 9) >= 1
    horloge.va(date(2026, 12, 29), 10)
    assert await coeur.tuile(sam) == "bank_access"

    # Sam avance encore internet, à déduire d'un virement qui n'existe pas encore : son départ l'effacera.
    internet = [{"kind": "fixed", "charge_id": charges_du_foyer["Internet"], "amount_cents": 3000}]
    avance = appelle_a(sam.id, horloge.va(date(2026, 12, 29), 11), NOTE_UNE_AVANCE, uuid4(), place_sam,
                       date(2026, 12, 29), Jsonb(internet), "deduct")  # fmt: skip
    assert avance["status"] == "ok", avance
    assert sorted(coeur.avances()) == [("confirmed", 3000), ("confirmed", 10240)]

    # Léa lit la charge « à moi » de Sam, avec son auteur ; le foyer d'Eve ne lit rien d'eux.
    [de_sam] = [c for c in lit_comme(lea.id, horloge, LIT_CHARGES)["charges"] if c["scope"] == "seat"]
    assert (de_sam["label"], de_sam["owner"], de_sam["amount_cents"]) == (
        CHARGE_DE_SAM[0], {"first_name": "Sam", "is_me": False}, CHARGE_DE_SAM[1])  # fmt: skip
    lu_par_eve = json.dumps([lit_comme(coeur.eve.id, horloge, lecture) for lecture in LECTURES_DE_L_AGENT])
    assert not any(mot in lu_par_eve for mot in ("Sam", "Léa", "Loyer", CHARGE_DE_SAM[0])), lu_par_eve
    assert not MONTANT.search(lu_par_eve), lu_par_eve

    # Les neuf notifications du budget sont parties, chacune à qui elle revient, sans un montant.
    assert {genre: qui for genre, qui in coeur.notifications().items() if genre.startswith("budget_")} == {
        "budget_share_to_confirm": {"Léa"},
        "budget_transfer_due": {"Sam", "Léa"},
        "budget_transfer_nudge": {"Léa"},
        "budget_partner_transferred": {"Léa"},
        "budget_to_sort": {"Sam", "Léa"},
        "budget_month_review": {"Sam", "Léa"},
        "budget_proposal": {"Léa"},
        "budget_transfer_late": {"Léa"},
        "budget_bank_access": {"Sam"},
    }

    # 30 décembre : Sam confirme que c'est lui et quitte le foyer. Le budget passe en pause, l'accès au joint
    # est coupé ; sa charge « à moi », son revenu et l'avance qui attendait un virement à venir partent ;
    # celle déjà déduite d'un virement reçu reste, comme l'historique validé de novembre.
    horloge.va(date(2026, 12, 30), 10)
    coeur.admin.execute(
        "update public.login_session set reauth_at = %s where person_id = %s", (horloge(), sam.id)
    )
    reponse = await sam.ecrit("POST", DEPART)
    assert reponse.status_code == 200, reponse.text
    assert await coeur.tuile(lea) == "paused"
    banque = (await coeur.etat(lea))["bank"]
    assert (banque["state"], banque["bank_name"], banque["granted_by"], banque["consents"]) == (
        "none",
        None,
        None,
        [],
    )
    assert CHARGE_DE_SAM[0] not in [c["label"] for c in await coeur.charges(lea)]
    assert coeur.avances() == [("confirmed", 10240)]
    [place_partie] = [p for p in (await coeur.brouillon(lea))["places"] if not p["is_me"]]
    assert (place_partie["linked"], place_partie["display_name"], place_partie["income"]) == (
        False,
        None,
        None,
    )
    novembre = await preuve.operations(lea, "&month=2026-11&scope=household")
    assert len(novembre) == len(DEBITS_DU_5) + 2
    assert {o["status"] for o in novembre} == {"validated"}
    assert (await lea.lit(f"{POINTS}/2026-11")).json()["state"] == "done"

    # La tuile est passée par ses dix états.
    assert {etat for _, etat in coeur.tuiles} == {
        "not_set", "paused", "bank_access", "share_to_confirm", "monthly_review",
        "transfer_due", "to_sort", "bank_stale", "not_started", "remaining",
    }  # fmt: skip
