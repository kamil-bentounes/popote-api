"""Lire les comptes d'un consentement : déchiffrement, appels à la banque, normalisation, compte des requêtes.

Ni base ni HTTP ici : « Actualiser » et la passe planifiée donnent ce que la base rend d'une réservation
(session et `uid` chiffrés) et reçoivent de quoi ranger. Chaque appel envoyé à la banque compte une
requête, qu'il réussisse ou non (le quota du prestataire les compte toutes). Aucune exception du
prestataire ne sort : elle devient l'issue de la lecture.
"""

import asyncio
import logging
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from popote_api.domain.banque.normalisation import OperationRangee, choisit_le_solde, range_les_operations
from popote_api.infra.banque import (
    AccesPerdu,
    Banque,
    BanqueError,
    BanqueIndisponible,
    EnTetesPsu,
    EnTetesPsuRefuses,
    LimiteDeLecture,
    OperationLue,
    SoldeLu,
)
from popote_api.infra.secrets_banque import Coffre, SecretIllisible

journal = logging.getLogger(__name__)

PAGES_MAX: Final = 8
JOURS_LUS: Final = 90
MARGE_DE_RELECTURE: Final = timedelta(days=7)
# Sous le délai de l'API (25 s) et celui d'une transaction qui attend (15 s) : la lecture se coupe seule.
DUREE_MAX_S: Final = 12.0
PARIS: Final = ZoneInfo("Europe/Paris")

# Les en-têtes que l'application sait fournir ; `Psu-Geo-Location` n'en fait jamais partie.
FOURNISSABLES: Final = frozenset(
    {
        "psu-ip-address",
        "psu-user-agent",
        "psu-referer",
        "psu-accept",
        "psu-accept-charset",
        "psu-accept-encoding",
        "psu-accept-language",
    }
)


@dataclass(frozen=True, slots=True)
class CompteALire:
    """Un compte retenu, son `uid` déjà déchiffré (jamais écrit dans un journal)."""

    id: str
    uid: str
    identite: str
    joint: bool

    def __repr__(self) -> str:
        return f"CompteALire({self.id})"


@dataclass(frozen=True, slots=True)
class Demande:
    session: str = field(repr=False)
    comptes: tuple[CompteALire, ...]
    psu: EnTetesPsu | None
    jour: date
    derniere_lecture_complete: date | None
    cle_de_dedoublonnage: bytes = field(repr=False)
    requetes_max: int | None = None


@dataclass(slots=True)
class Resultat:
    """Ce qui a été lu, au format de `budget_range_une_lecture`, et ce que la lecture a coûté."""

    issue: str = "ok"
    comptes: list[dict[str, Any]] = field(default_factory=list)
    requetes: int = 0
    chargements: int = 0
    pages: int = 0
    avec_psu: bool = False
    operations_lues: int = 0


def en_tetes_fournissables(requises: tuple[str, ...], psu: EnTetesPsu | None) -> EnTetesPsu | None:
    """Les en-têtes de la personne si la banque les liste et que l'application les a, sinon aucun."""
    if psu is None or any(nom.casefold() not in FOURNISSABLES for nom in requises):
        return None
    demandes = {nom.casefold() for nom in requises}
    valeurs = {
        "psu-referer": psu.referer,
        "psu-accept": psu.accept,
        "psu-accept-charset": psu.accept_charset,
        "psu-accept-encoding": psu.accept_encoding,
        "psu-accept-language": psu.accept_language,
    }
    if any(valeurs.get(nom, "x") is None for nom in demandes):
        return None
    return psu


def jour_a_paris(instant: datetime) -> date:
    return instant.astimezone(PARIS).date()


def jour_de_depart(jour: date, derniere_lecture_complete: date | None) -> date:
    """`date_from` est inclusif : 90 jours, c'est aujourd'hui moins 89 ; une relecture recule de 7 jours."""
    plancher = jour - timedelta(days=JOURS_LUS - 1)
    if derniere_lecture_complete is None:
        return plancher
    return max(plancher, derniere_lecture_complete - MARGE_DE_RELECTURE)


class _Interrompue(Exception):
    def __init__(self, issue: str) -> None:
        super().__init__(issue)
        self.issue = issue


class _Compteur:
    def __init__(self, maximum: int | None) -> None:
        self.requetes = 0
        self.pages = 0
        self.maximum = maximum

    @property
    def epuise(self) -> bool:
        return self.maximum is not None and self.requetes >= self.maximum


async def _appelle[T](compteur: _Compteur, appel: Awaitable[T]) -> T:
    """Un appel à la banque, compté, dont l'échec devient l'issue de la lecture."""
    if compteur.epuise:
        appel.close()  # type: ignore[attr-defined]
        raise _Interrompue("partial")
    compteur.requetes += 1
    try:
        return await appel
    except LimiteDeLecture:
        raise _Interrompue("rate_limited") from None
    except AccesPerdu:
        raise _Interrompue("lost_access") from None
    except BanqueIndisponible:
        raise _Interrompue("unreachable") from None
    except EnTetesPsuRefuses:
        raise
    except BanqueError:
        raise _Interrompue("failed") from None


async def _lit_les_soldes(
    banque: Banque, compte: CompteALire, psu: EnTetesPsu | None, compteur: _Compteur
) -> tuple[SoldeLu, ...]:
    return await _appelle(compteur, banque.soldes(compte.uid, psu))


async def _lit_les_operations(
    banque: Banque,
    compte: CompteALire,
    depart: date,
    psu: EnTetesPsu | None,
    compteur: _Compteur,
    restantes: int,
) -> tuple[list[OperationLue], int, bool]:
    """Les opérations d'un compte, page par page : (opérations, en attente, coupée si des pages restaient).

    Coupée à `restantes` pages ou au budget de requêtes, la lecture garde ce qu'elle a lu.
    """
    operations: list[OperationLue] = []
    en_attente = 0
    cle: str | None = None
    vues: set[str] = set()
    for _ in range(restantes):
        page = await _appelle(compteur, banque.operations(compte.uid, depart, cle, psu))
        compteur.pages += 1
        operations.extend(page.operations)
        en_attente += page.pending
        cle = page.continuation_key
        if cle is None:
            return operations, en_attente, False
        if cle in vues:
            raise _Interrompue("failed")
        vues.add(cle)
        if compteur.epuise:
            break  # sans la personne, la page lue est gardée : la suivante attend une autre lecture
    return operations, en_attente, True


async def _lit_un_compte(
    banque: Banque, demande: Demande, compte: CompteALire, psu: EnTetesPsu | None, compteur: _Compteur
) -> tuple[dict[str, Any], int, bool]:
    solde = None
    if compte.joint:
        solde = choisit_le_solde(await _lit_les_soldes(banque, compte, psu, compteur))
    depart = jour_de_depart(demande.jour, demande.derniere_lecture_complete)
    lues, en_attente, coupee = await _lit_les_operations(
        banque, compte, depart, psu, compteur, PAGES_MAX - compteur.pages
    )
    rangees: tuple[OperationRangee, ...] = range_les_operations(
        demande.cle_de_dedoublonnage, compte.identite, tuple(lues), demande.jour
    )
    lu = {
        "account_id": compte.id,
        "operations": [
            {
                "op_date": r.op_date.isoformat(),
                "amount_cents": r.amount_cents,
                "label": r.label,
                "dedupe_key": r.dedupe_key.hex(),
                "undated": r.undated,
            }
            for r in rangees
        ],
        "pending_count": en_attente,
        "balance": None
        if solde is None
        else {
            "balance_kind": solde.kind,
            "amount_cents": solde.amount_cents,
            "pending_debit_cents": 0,
            "pending_charge_ids": [],
        },
    }
    return lu, len(rangees), coupee


async def lit(banque: Banque, demande: Demande) -> Resultat:
    """Lit les comptes dans l'ordre reçu, au plus `DUREE_MAX_S` ; ce qui est lu jusque-là est rendu."""
    resultat = Resultat(avec_psu=demande.psu is not None)
    compteur = _Compteur(demande.requetes_max)
    try:
        async with asyncio.timeout(DUREE_MAX_S):
            await _lit_les_comptes(banque, demande, resultat, compteur)
    except TimeoutError:
        journal.warning("La lecture de la banque a dépassé %s s.", DUREE_MAX_S)
        resultat.issue = "partial" if resultat.comptes else "unreachable"
    resultat.requetes = compteur.requetes
    resultat.chargements = len(resultat.comptes)
    resultat.pages = compteur.pages
    if resultat.issue not in {"ok", "partial"}:
        resultat.comptes = []
        resultat.operations_lues = 0
    return resultat


async def _lit_les_comptes(banque: Banque, demande: Demande, resultat: Resultat, compteur: _Compteur) -> None:
    """Une seule reprise sans en-têtes si la banque refuse ceux-là."""
    psu = demande.psu
    for compte in demande.comptes:
        if compteur.pages >= PAGES_MAX:
            resultat.issue = "partial"
            break
        try:
            try:
                lu, nombre, coupee = await _lit_un_compte(banque, demande, compte, psu, compteur)
            except EnTetesPsuRefuses:
                if psu is None:
                    raise _Interrompue("failed") from None
                journal.info("En-têtes de la personne refusés par la banque : une reprise sans eux.")
                psu = None
                resultat.avec_psu = False
                lu, nombre, coupee = await _lit_un_compte(banque, demande, compte, psu, compteur)
        except EnTetesPsuRefuses:
            resultat.issue = "failed"
            break
        except _Interrompue as arret:
            resultat.issue = arret.issue
            break
        resultat.comptes.append(lu)
        resultat.operations_lues += nombre
        if coupee:
            resultat.issue = "partial"
            break


def _comptes_a_lire(
    lignes: list[dict[str, Any]], ordre: list[str], coffre: Coffre
) -> tuple[str | None, list[CompteALire]]:
    """La session et les comptes déchiffrés, dans l'ordre de la rotation ; un illisible n'est jamais lu."""
    if not lignes:
        return None, []
    connexion = lignes[0]["connection_id"]
    try:
        session = coffre.dechiffre(
            bytes(lignes[0]["session_enc"]), f"budget_bank_secret|session|{connexion}".encode()
        ).decode()
    except (SecretIllisible, UnicodeDecodeError):
        journal.warning("Session de la banque illisible pour une connexion.")
        return None, []
    par_id = {str(ligne["account_id"]): ligne for ligne in lignes}
    comptes: list[CompteALire] = []
    for identifiant in ordre:
        ligne = par_id.get(identifiant)
        if ligne is None or ligne["uid_enc"] is None:
            continue
        try:
            uid = coffre.dechiffre(
                bytes(ligne["uid_enc"]), f"budget_bank_account|uid|{identifiant}".encode()
            ).decode()
        except (SecretIllisible, UnicodeDecodeError):
            journal.warning("Identifiant de compte illisible : le compte n'est pas lu.")
            continue
        comptes.append(CompteALire(identifiant, uid, ligne["identity_hex"], ligne["account_use"] == "joint"))
    return session, comptes


async def lit_la_reservation(
    banque: Banque,
    coffre: Coffre,
    cle_de_dedoublonnage: bytes,
    lignes: list[dict[str, Any]],
    ordre: list[str],
    psu: EnTetesPsu | None,
    maintenant: datetime,
) -> Resultat:
    """Lit les comptes réservés (`ordre`) d'après les lignes de `budget_secret_pour_lire` ou `…_du_service`.

    Rien de lisible : `failed`, sans appel. Sans la personne, la banque compte chaque requête : une page
    et un solde par compte, pas davantage (D7).
    """
    session, comptes = _comptes_a_lire(lignes, ordre, coffre)
    if session is None or not comptes:
        return Resultat(issue="failed")
    derniere = lignes[0]["last_complete_read_at"]
    lue = await lit(
        banque,
        Demande(
            session=session,
            comptes=tuple(comptes),
            psu=psu,
            jour=jour_a_paris(maintenant),
            derniere_lecture_complete=None if derniere is None else jour_a_paris(derniere),
            cle_de_dedoublonnage=cle_de_dedoublonnage,
            requetes_max=None if psu is not None else len(comptes) + sum(c.joint for c in comptes),
        ),
    )
    if lue.issue == "ok" and len(comptes) < len(ordre):
        lue.issue = "partial"  # un compte écarté ne doit pas avancer le jour d'où l'on relit
    return lue
