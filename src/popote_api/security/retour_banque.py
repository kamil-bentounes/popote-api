"""Le retour de la banque (B5, D9) : la demande désignée par le `state`, l'échange du `code`, l'issue rangée.

Public : le `state` seul désigne la demande ; une session présente n'y ajoute qu'un refus, celle d'une autre
personne. Trois temps, jamais deux à la fois : (1) une transaction compare le secret et passe la demande en
`exchanging` (bail de 60 s) ; (2) la banque échange le `code`, hors de toute transaction ; (3) une
transaction range l'issue. Un `state` mal formé ne touche ni la base ni la banque.

Ces temps tournent dans une tâche que l'annulation de la requête n'atteint pas : dès l'échange, le `code` est
consommé chez le prestataire, et la session obtenue doit finir rangée ou en file de fermeture, jamais perdue.
Un rechargement de la page lit alors l'issue rangée. Ni le `state`, ni le `code`, ni la session, ni un `uid`
n'entrent au journal.
"""

import asyncio
import base64
import binascii
import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal, LiteralString
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from popote_api.domain.banque.proposition import comptes_offerts
from popote_api.infra.banque import Banque, BanqueDeLaListe, CodeRefuse, Session
from popote_api.infra.banque_liste import ListeDesBanques
from popote_api.infra.db import Base, Curseur
from popote_api.infra.secrets_banque import Coffre
from popote_api.security.connexion import empreinte_presentee

journal = logging.getLogger(__name__)

Issue = Literal["received", "refused", "no_accounts"]


@dataclass(frozen=True, slots=True)
class IssueDuRetour:
    """L'issue, et la demande qu'elle termine : l'écran relance ou annonce le bon parcours (§ 11.6).

    La banque de la demande : après un refus, l'écran y retourne sans redemander la caisse (§ 11.1).
    """

    issue: Issue
    account_use: Literal["joint", "personal"]
    purpose: Literal["new", "renew", "take_over", "change_bank"]
    supersedes: UUID | None
    aspsp_name: str
    aspsp_country: str


# `<identifiant de la demande, forme canonique>.<32 octets en base64url, sans remplissage>`.
FORME_DU_STATE: Final = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.([A-Za-z0-9_-]{43})"
)
# Sous les 25 s de la requête : la liste des banques (gardée 24 h) et l'échange, 15 s au plus chacun chez le
# client. Au-delà, la route rend `503` et la tâche continue : le bail de 60 s couvre les deux appels.
DELAI_DU_RETOUR_S: Final = 20.0
# À l'arrêt, le temps laissé aux échanges en cours : les deux appels au prestataire et le rangement.
ATTENTE_A_L_ARRET_S: Final = 35.0
ISSUES: Final[dict[str, Issue]] = {"consumed": "received", "refused": "refused", "no_accounts": "no_accounts"}

LIT_LA_PERSONNE: Final[LiteralString] = "select person_id from public.lit_la_session(%s)"
PREND: Final[LiteralString] = "select public.budget_prend_la_demande(%s, %s, %s, %s) as resultat"
IDENTITES_BRANCHEES: Final[LiteralString] = "select identity_hex from public.budget_identites_branchees(%s)"
TERMINE: Final[LiteralString] = (
    "select public.budget_termine_la_demande(%s, %s, %s, %s, %s, %s, %s, %s, %s) as resultat"
)
ECARTE: Final[LiteralString] = "select public.budget_ecarte_la_demande(%s, %s, %s, %s)"

# Les échanges en cours : une tâche sans référence forte peut être ramassée avant d'avoir fini.
ECHANGES_EN_COURS: Final[set[asyncio.Task[IssueDuRetour | None]]] = set()


@dataclass(frozen=True, slots=True)
class Retour:
    """Ce que le front recopie de l'adresse de retour, et le cookie présenté. Les secrets hors du `repr`."""

    state: str = field(repr=False)
    code: str | None = field(repr=False)
    erreur: str | None
    jeton_de_session: str | None = field(repr=False)


@dataclass(frozen=True, slots=True)
class Moyens:
    base: Base
    banque: Banque
    coffre: Coffre
    cle_de_dedoublonnage: bytes = field(repr=False)
    liste_des_banques: ListeDesBanques
    horloge: Callable[[], datetime]


def lit_le_state(state: str) -> tuple[UUID, bytes] | None:
    """L'identifiant et le secret, ou rien. Le dernier caractère est canonique : un secret, une écriture."""
    forme = FORME_DU_STATE.fullmatch(state)
    if forme is None:
        return None
    try:
        secret = base64.urlsafe_b64decode(forme[2] + "=")
    except binascii.Error:
        return None
    if base64.urlsafe_b64encode(secret).rstrip(b"=").decode("ascii") != forme[2]:
        return None
    return UUID(forme[1]), secret


async def revient(retour: Retour, moyens: Moyens) -> IssueDuRetour | None:
    """L'issue du retour ; `None` : la demande est introuvable, quelle qu'en soit la raison (un seul `404`).

    Lève `BanqueError` (prestataire en panne : la demande reste en `exchanging` jusqu'à la fin de son bail)
    et `TimeoutError` (au-delà de `DELAI_DU_RETOUR_S` : l'échange va au bout sans la requête).
    """
    lu = lit_le_state(retour.state)
    if lu is None:
        return None
    tache = asyncio.create_task(_traite(lu[0], lu[1], retour, moyens))
    ECHANGES_EN_COURS.add(tache)
    tache.add_done_callback(ECHANGES_EN_COURS.discard)
    try:
        async with asyncio.timeout(DELAI_DU_RETOUR_S):
            return await asyncio.shield(tache)
    except (asyncio.CancelledError, TimeoutError):
        tache.add_done_callback(_journalise_un_echec_sans_temoin)
        raise


def _journalise_un_echec_sans_temoin(tache: asyncio.Task[IssueDuRetour | None]) -> None:
    """La requête est partie : un échec de la tâche ne remonte plus à personne, le journal le garde."""
    if not tache.cancelled() and (erreur := tache.exception()) is not None:
        journal.warning(
            "Le retour de la banque a échoué après le départ de la requête (%s).", type(erreur).__name__
        )


async def _traite(demande: UUID, secret: bytes, retour: Retour, moyens: Moyens) -> IssueDuRetour | None:
    async with moyens.base.connexion() as curseur:
        personne = await _personne_presentee(curseur, retour.jeton_de_session)
        await curseur.execute(PREND, (demande, hashlib.sha256(secret).digest(), personne, moyens.horloge()))
        prise = await _resultat(curseur)
    if prise["status"] != "ok":
        return None
    voulue = prise["request"]
    issue = ISSUES[prise["outcome"]] if prise["replay"] else await _termine(demande, voulue, retour, moyens)
    if issue is None:
        return None
    remplacee = voulue["supersedes_id"]
    return IssueDuRetour(
        issue=issue,
        account_use=voulue["account_use"],
        purpose=voulue["purpose"],
        supersedes=None if remplacee is None else UUID(remplacee),
        aspsp_name=voulue["aspsp_name"],
        aspsp_country=voulue["aspsp_country"],
    )


async def _termine(demande: UUID, voulue: dict[str, Any], retour: Retour, moyens: Moyens) -> Issue | None:
    """La demande vient d'être prise : le refus se range, le `code` s'échange et la session se range."""
    if retour.erreur is not None or retour.code is None:
        return await _range_un_refus(moyens, demande)

    # La liste avant l'échange : une liste illisible ne doit pas consommer le code chez le prestataire.
    banques = await moyens.liste_des_banques.lit(moyens.banque, moyens.horloge())
    try:
        session = await moyens.banque.echange(retour.code)
    except CodeRefuse:  # périmé, déjà échangé ou inconnu du prestataire : la personne recommence
        return await _range_un_refus(moyens, demande)

    connexion = uuid4()
    session_enc = moyens.coffre.chiffre(
        session.session_id.encode(), f"budget_bank_secret|session|{connexion}".encode()
    )
    banque = (session.aspsp_name, session.aspsp_country)
    try:
        if banque != (voulue["aspsp_name"], voulue["aspsp_country"]):
            # Un `code` obtenu dans une autre banque : jamais branché, la session part en fermeture.
            journal.warning(
                "Retour de la banque : la session vient d'une autre banque, la demande est écartée."
            )
            await _ecarte(moyens, demande, connexion, session_enc)
            return None
        return await _range_la_session(
            moyens, demande, connexion, session, session_enc, _en_tetes(banques, banque)
        )
    except Exception:
        await _ne_perd_pas_la_session(moyens, demande, connexion, session.session_id, session_enc)
        raise


async def _ecarte(moyens: Moyens, demande: UUID, connexion: UUID, session_enc: bytes) -> None:
    async with moyens.base.connexion() as curseur:
        await curseur.execute(ECARTE, (demande, connexion, session_enc, moyens.coffre.id_courant))


async def _ne_perd_pas_la_session(
    moyens: Moyens, demande: UUID, connexion: UUID, session_id: str, session_enc: bytes
) -> None:
    """Le rangement a échoué après l'échange : la session part en file de fermeture, à défaut elle est fermée.

    Sinon l'accès resterait ouvert chez le prestataire jusqu'à son échéance (180 jours au plus).
    """
    try:
        await _ecarte(moyens, demande, connexion, session_enc)
        return
    except Exception as erreur:
        journal.warning(
            "Retour de la banque : la file de fermeture est indisponible (%s).", type(erreur).__name__
        )
    try:
        await moyens.banque.ferme(session_id)
    except Exception as erreur:
        journal.error(
            "Retour de la banque : une session obtenue n'est ni rangée ni fermée (%s).", type(erreur).__name__
        )


async def laisse_finir_les_echanges() -> None:
    """À l'arrêt, avant de fermer la base : un échange coupé perdrait la session qu'il a obtenue."""
    if not ECHANGES_EN_COURS:
        return
    _, restants = await asyncio.wait(set(ECHANGES_EN_COURS), timeout=ATTENTE_A_L_ARRET_S)
    if restants:
        journal.warning("Retours de la banque inachevés à l'arrêt : %d.", len(restants))


def _en_tetes(banques: tuple[BanqueDeLaListe, ...], banque: tuple[str, str]) -> tuple[str, ...]:
    """Les en-têtes de la personne que la banque exige pour une lecture ; aucun si elle a quitté la liste."""
    return next((b.required_psu_headers for b in banques if (b.name, b.country) == banque), ())


async def _range_un_refus(moyens: Moyens, demande: UUID) -> Issue | None:
    async with moyens.base.connexion() as curseur:
        await curseur.execute(
            TERMINE, (demande, None, None, None, None, "refused", None, None, moyens.horloge())
        )
        return _issue(await _resultat(curseur))


async def _range_la_session(
    moyens: Moyens,
    demande: UUID,
    connexion: UUID,
    session: Session,
    session_enc: bytes,
    en_tetes: tuple[str, ...],
) -> Issue | None:
    """Les comptes offerts et la session chiffrée ; sans compte à offrir, la session part en fermeture."""
    async with moyens.base.connexion() as curseur:
        await curseur.execute(IDENTITES_BRANCHEES, (demande,))
        branchees = frozenset(ligne["identity_hex"] for ligne in await curseur.fetchall())
        offerts = comptes_offerts(session.comptes, moyens.cle_de_dedoublonnage, branchees)
        await curseur.execute(
            TERMINE,
            (
                demande,
                connexion,
                session_enc,
                moyens.coffre.id_courant,
                Jsonb([compte.pour_la_base() for compte in offerts]),
                "consumed" if offerts else "no_accounts",
                session.valid_until,
                list(en_tetes),
                # Relue : le bail de la demande se juge à l'instant du rangement, pas à celui de la prise.
                moyens.horloge(),
            ),
        )
        return _issue(await _resultat(curseur))


def _issue(rangement: dict[str, Any]) -> Issue | None:
    statut = rangement["status"]
    if statut == "ok":
        return ISSUES[rangement["outcome"]]
    if statut in {"introuvable", "demande_perimee"}:  # la base a déjà mis la session en fermeture
        return None
    # `parametre_invalide` : les comptes sont formés ici, un tel statut est une faute de programme.
    msg = f"Statut inattendu de la base : {statut}."
    raise RuntimeError(msg)


async def _personne_presentee(curseur: Curseur, jeton: str | None) -> UUID | None:
    """La personne d'une session ouverte ; un cookie absent, illisible ou d'une session close : personne."""
    empreinte = empreinte_presentee(jeton)
    if empreinte is None:
        return None
    await curseur.execute(LIT_LA_PERSONNE, (empreinte,))
    ligne = await curseur.fetchone()
    return None if ligne is None else ligne["person_id"]


async def _resultat(curseur: Curseur) -> dict[str, Any]:
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    return resultat
