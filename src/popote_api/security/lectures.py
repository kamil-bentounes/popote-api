"""La passe planifiée de la banque (K6) : les tours du matin et du soir, leur reprise, la file de fermeture.

`POST /internal/budget/readings` la lance : le réveil `pg_cron` (0204), le workflow `budget-lectures.yml`
ou `ops/lit_le_budget.py`. La base dit ce qui est dû et réserve chaque lecture sous le verrou du foyer
(0177) : une passe rejouée, ou lancée deux fois en même temps, ne trouve plus rien de dû et ne lit rien de
plus. Comme « Actualiser », la banque est appelée entre deux transactions, jamais dans l'une d'elles ; elle
ne reçoit jamais les en-têtes `Psu-*` : personne n'est là.

La même route interne vérifie aussi, pour l'effacement de la preuve (K9), que des sessions de la file de
fermeture sont bien fermées chez la banque : elle lit leur état sans rien écrire, ni en base ni chez elle.

Le travail s'arrête à `DELAI_DU_TRAVAIL_S`, sous les 25 s de `limites.Delai` : une lecture ne commence que
s'il reste de quoi la finir et la ranger, une fermeture que s'il reste de quoi l'attendre. Ce qui reste
attend la passe suivante, et le bilan le compte (`remaining`). Ni session, ni `uid`, ni identifiant n'entre
au journal.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb

from popote_api.infra.banque import AccesPerdu, Banque, BanqueError
from popote_api.infra.banque_enable import SESSIONS_DEJA_FINIES
from popote_api.infra.banque_lecture import DUREE_MAX_S, Resultat, lit_la_reservation
from popote_api.infra.db import Base
from popote_api.infra.secrets_banque import Coffre, SecretIllisible

journal = logging.getLogger(__name__)

# La limite que `budget_lectures_du_jour` reçoit : le budget de temps n'en lit de toute façon pas davantage.
LECTURES_PAR_PASSE: Final = 5
DELAI_DU_TRAVAIL_S: Final = 18.0
# Le rangement d'une lecture tient dans ce délai, une fois la banque lue (au plus `DUREE_MAX_S`).
MARGE_DU_RANGEMENT_S: Final = 3.0
DUREE_MAX_D_UNE_FERMETURE_S: Final = 5.0
# Une session dans l'un de ces états ne lit plus rien : `ferme` tient les mêmes pour déjà fermées.
STATUTS_FERMES: Final = frozenset({"CLOSED", "REVOKED", "EXPIRED"})
# Les états de `budget_etat_du_reveil` (0204) où le réveil fait son travail.
REVEIL_SAIN: Final = frozenset({"inactif_sans_travail", "ok"})

ETAT_DU_REVEIL: Final[LiteralString] = "select public.budget_etat_du_reveil(%s) as etat"
DUES: Final[LiteralString] = "select connection_id, kind from public.budget_lectures_du_jour(%s, %s)"
RESERVE: Final[LiteralString] = "select public.budget_reserve_une_lecture_de_service(%s, %s, %s) as resultat"
LIT_LE_SECRET: Final[LiteralString] = "select * from public.budget_secret_du_service(%s)"  # noqa: S105
RANGE: Final[LiteralString] = (
    "select public.budget_range_une_lecture(null, %s, %s, %s, %s, %s, %s, %s, %s) as resultat"
)
PREND_UNE_FERMETURE: Final[LiteralString] = (
    "select id from public.budget_prend_les_fermetures(%s, 1) as f (id)"
)
LIT_LA_SESSION_A_FERMER: Final[LiteralString] = (
    "select session_enc, aad from public.budget_secret_de_fermeture(%s)"
)
NOTE_LA_FERMETURE: Final[LiteralString] = "select public.budget_note_la_fermeture(%s, %s, %s)"
BILAN: Final[LiteralString] = "select remaining, stale from public.budget_bilan_des_lectures(%s)"


@dataclass(frozen=True, slots=True)
class Lecteur:
    """Ce que la passe tient de l'application : la banque, le coffre, la clé de dédoublonnage et l'heure."""

    banque: Banque
    coffre: Coffre
    cle_de_dedoublonnage: bytes = field(repr=False)
    horloge: Callable[[], datetime]


@dataclass(slots=True)
class BilanDesLectures:
    """Des nombres seulement ; `cron_alive` est relevé avant la passe, `remaining` et `stale` après."""

    read: int = 0
    failed: int = 0
    rate_limited: int = 0
    lost_access: int = 0
    closed: int = 0
    closure_failed: int = 0
    remaining: int = 0
    stale: int = 0
    cron_alive: bool = True

    def compte(self, issue: str) -> None:
        match issue:
            case "ok" | "partial":
                self.read += 1
            case "rate_limited":
                self.rate_limited += 1
            case "lost_access":
                self.lost_access += 1
            case _:
                self.failed += 1


async def passe_les_lectures(base: Base, lecteur: Lecteur) -> BilanDesLectures:
    boucle = asyncio.get_running_loop()
    fin = boucle.time() + DELAI_DU_TRAVAIL_S
    bilan = BilanDesLectures()
    async with base.service() as curseur:
        maintenant = lecteur.horloge()
        await curseur.execute(ETAT_DU_REVEIL, (maintenant,))
        etat = await curseur.fetchone()
        await curseur.execute(DUES, (maintenant, LECTURES_PAR_PASSE))
        dues = await curseur.fetchall()
    assert etat is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    bilan.cron_alive = etat["etat"] in REVEIL_SAIN

    for due in dues:
        if fin - boucle.time() < DUREE_MAX_S + MARGE_DU_RANGEMENT_S:
            break
        issue = await _lit(base, lecteur, due["connection_id"], due["kind"])
        if issue is not None:
            bilan.compte(issue)

    while fin - boucle.time() >= DUREE_MAX_D_UNE_FERMETURE_S:
        prise = await _prend_une_fermeture(base, lecteur)
        if prise is None:
            break
        fermeture, a_fermer = prise
        if a_fermer is None:
            continue  # à `purge_at` pour la base : la purge l'efface, il n'y a plus rien à fermer
        if await _ferme(base, lecteur, fermeture, a_fermer):
            bilan.closed += 1
        else:
            bilan.closure_failed += 1

    async with base.service() as curseur:
        await curseur.execute(BILAN, (lecteur.horloge(),))
        reste = await curseur.fetchone()
    assert reste is not None  # noqa: S101
    bilan.remaining, bilan.stale = reste["remaining"], reste["stale"]
    journal.info(
        "Passe de la banque : %s lue(s), %s échec(s), %s limitée(s), %s accès perdu(s), %s fermée(s),"
        " %s fermeture(s) en échec, %s restant(s), %s figé(s).",
        bilan.read,
        bilan.failed,
        bilan.rate_limited,
        bilan.lost_access,
        bilan.closed,
        bilan.closure_failed,
        bilan.remaining,
        bilan.stale,
    )
    return bilan


async def _lit(base: Base, lecteur: Lecteur, connexion: UUID, genre: str) -> str | None:
    """Réserve, lit hors transaction, range ; l'issue rangée, ou `None` si la base a refusé la réservation."""
    async with base.service() as curseur:
        await curseur.execute(RESERVE, (connexion, genre, lecteur.horloge()))
        ligne = await curseur.fetchone()
        assert ligne is not None  # noqa: S101
        reservation: dict[str, Any] = ligne["resultat"]
        if reservation["status"] != "ok":
            # Une passe concurrente l'a prise, ou l'état a changé depuis la liste : rien à lire.
            journal.info("Lecture planifiée écartée par la base : %s.", reservation["status"])
            return None
        await curseur.execute(LIT_LE_SECRET, (reservation["read_id"],))
        lignes = await curseur.fetchall()
    lue = await lit_la_reservation(
        lecteur.banque,
        lecteur.coffre,
        lecteur.cle_de_dedoublonnage,
        lignes,
        [compte["id"] for compte in reservation["accounts"]],
        None,
        lecteur.horloge(),
    )
    return await asyncio.shield(_range(base, lecteur, reservation["read_id"], lue))


async def _range(base: Base, lecteur: Lecteur, lecture: UUID, lue: Resultat) -> str:
    """Le rangement va au bout même si la passe est annulée : sinon la lecture resterait `running`."""
    parametres = (
        lecture,
        Jsonb(lue.comptes),
        lue.requetes,
        lue.chargements,
        lue.pages,
        lue.issue,
        lecteur.horloge(),
        lue.avec_psu,
    )
    async with base.service() as curseur:
        await curseur.execute(RANGE, parametres)
        ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101
    statut = ligne["resultat"]["status"]
    if statut == "ok":
        return lue.issue
    # `parametre_invalide` range la lecture en `failed` ; `introuvable` ne devrait pas arriver.
    journal.warning("Lecture planifiée rangée en échec par la base : %s.", statut)
    return "failed"


async def _prend_une_fermeture(base: Base, lecteur: Lecteur) -> tuple[UUID, dict[str, Any] | None] | None:
    """Une fermeture échue, prise pour 2 minutes, et sa session chiffrée ; `None` s'il n'y en a plus."""
    async with base.service() as curseur:
        await curseur.execute(PREND_UNE_FERMETURE, (lecteur.horloge(),))
        prise = await curseur.fetchone()
        if prise is None:
            return None
        await curseur.execute(LIT_LA_SESSION_A_FERMER, (prise["id"],))
        return prise["id"], await curseur.fetchone()


async def _ferme(base: Base, lecteur: Lecteur, fermeture: UUID, a_fermer: dict[str, Any]) -> bool:
    """Ferme la session chez la banque et note l'issue : un échec reprend à 1 h, 6 h puis 24 h (0204)."""
    try:
        session = lecteur.coffre.dechiffre(bytes(a_fermer["session_enc"]), a_fermer["aad"].encode()).decode()
        async with asyncio.timeout(DUREE_MAX_D_UNE_FERMETURE_S):
            await lecteur.banque.ferme(session)
        fermee = True
    except (SecretIllisible, UnicodeDecodeError, BanqueError, TimeoutError) as erreur:
        journal.warning("Fermeture d'une session de la banque en échec (%s).", type(erreur).__name__)
        fermee = False
    async with base.service() as curseur:
        await curseur.execute(NOTE_LA_FERMETURE, (fermeture, fermee, lecteur.horloge()))
    return fermee


@dataclass(slots=True)
class BilanDesFermetures:
    """`unverified` : rien ne prouve la fermeture (secret absent ou illisible, banque muette) ; `unchecked` :
    pas lue, faute de temps."""

    closed: int = 0
    open: int = 0
    unverified: int = 0
    unchecked: int = 0


async def verifie_les_fermetures(base: Base, lecteur: Lecteur, fermetures: list[UUID]) -> BilanDesFermetures:
    boucle = asyncio.get_running_loop()
    fin = boucle.time() + DELAI_DU_TRAVAIL_S
    bilan = BilanDesFermetures()
    for rang, fermeture in enumerate(fermetures):
        if fin - boucle.time() < DUREE_MAX_D_UNE_FERMETURE_S:
            bilan.unchecked = len(fermetures) - rang
            break
        match await _etat_de_la_fermeture(base, lecteur, fermeture):
            case True:
                bilan.closed += 1
            case False:
                bilan.open += 1
            case None:
                bilan.unverified += 1
    journal.info(
        "Vérification des fermetures : %s fermée(s), %s ouverte(s), %s non vérifiée(s), %s non lue(s).",
        bilan.closed,
        bilan.open,
        bilan.unverified,
        bilan.unchecked,
    )
    return bilan


async def _etat_de_la_fermeture(base: Base, lecteur: Lecteur, fermeture: UUID) -> bool | None:
    """Fermée chez la banque, ouverte, ou `None` si rien ne permet de le dire."""
    async with base.service() as curseur:
        await curseur.execute(LIT_LA_SESSION_A_FERMER, (fermeture,))
        a_fermer = await curseur.fetchone()
    if a_fermer is None:
        return None
    try:
        session = lecteur.coffre.dechiffre(bytes(a_fermer["session_enc"]), a_fermer["aad"].encode()).decode()
        async with asyncio.timeout(DUREE_MAX_D_UNE_FERMETURE_S):
            detail = await lecteur.banque.session(session)
    except AccesPerdu as erreur:
        # La banque ne connaît plus la session, ou la dit finie : c'est la fermeture.
        return True if erreur.code in SESSIONS_DEJA_FINIES else None
    except (SecretIllisible, UnicodeDecodeError, BanqueError, TimeoutError) as erreur:
        journal.warning("Vérification d'une fermeture impossible (%s).", type(erreur).__name__)
        return None
    return detail.status in STATUTS_FERMES
