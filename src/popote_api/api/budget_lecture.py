"""`/api/v1/budget/bank-readings` : « Actualiser » (B6).

La route enchaîne quatre temps et n'en tient aucun à la fois : (1) la base réserve la lecture sous le
verrou du foyer et refuse selon la pause, le quota et le blocage ; (2) la base rend la session et les
`uid` chiffrés, la route les déchiffre ; (3) la banque est appelée HORS de toute transaction ; (4) la
base range tout ou rien. La route ne décide d'aucune règle de quota : elle lit des statuts.
"""

import asyncio
import logging
from datetime import UTC, date, datetime
from typing import Any, Final, LiteralString
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request, Response
from psycopg.types.json import Jsonb

from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.banque import EnTetesPsu
from popote_api.infra.banque_lecture import CompteALire, Demande, en_tetes_fournissables, lit
from popote_api.infra.secrets_banque import Coffre, SecretIllisible
from popote_api.relais import ip_de
from popote_api.schemas.budget_lecture import LectureDemandee, LectureRendue
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDeLaSession

journal = logging.getLogger(__name__)

router = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteIdempotente)

RESERVE: Final[LiteralString] = "select public.budget_reserve_une_lecture(%s, %s, %s, %s) as resultat"
LIT_LE_SECRET: Final[LiteralString] = "select * from public.budget_secret_pour_lire(%s, %s)"  # noqa: S105
RANGE: Final[LiteralString] = (
    "select public.budget_range_une_lecture(%s, %s, %s, %s, %s, %s, %s, %s, %s) as resultat"
)
LIT_LA_LECTURE: Final[LiteralString] = (
    "select id, connection_id, account_id, outcome, started_at, finished_at, new_count, pending_count,"
    " pages, with_psu from public.budget_bank_read where id = %s"
)
LIT_LES_EN_TETES: Final[LiteralString] = (
    "select required_psu_headers from public.budget_bank_connection where id = %s"
)
PARIS = ZoneInfo("Europe/Paris")

REFUS: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": (403, "aucun_foyer", "Vous n'avez pas de foyer."),
    "introuvable": (404, "introuvable", "Connexion ou compte introuvable."),
    "compte_d_un_autre": (403, "compte_d_un_autre", "Ce compte est celui d'un autre membre du foyer."),
    "banque_non_branchee": (409, "banque_non_branchee", "La banque n'est pas branchée."),
    "acces_arrete": (409, "acces_arrete", "L'accès à la banque s'est arrêté : il faut le renouveler."),
    "lecture_en_cours": (409, "lecture_en_cours", "Une lecture est déjà en cours."),
    "identifiant_pris": (409, "identifiant_pris", "Cet identifiant de lecture est déjà pris."),
    "parametre_invalide": (400, "requete_mal_formee", "La requête n'est pas acceptée."),
    "lecture_en_pause": (429, "lecture_en_pause", "La banque vient d'être lue : réessayez dans un instant."),
    "lecture_bloquee": (429, "lecture_bloquee", "La banque a limité les lectures : réessayez plus tard."),
    "lecture_hors_quota": (429, "lecture_hors_quota", "Le plafond de lectures du jour est atteint."),
}


def _refuse(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    http, code, detail = REFUS[statut]
    attente = resultat.get("retry_after_s")
    return Probleme(http, code, detail, headers={"Retry-After": str(attente)} if attente else None)


def _en_tetes_de_la_personne(request: Request) -> EnTetesPsu | None:
    ip, agent = ip_de(request), request.headers.get("user-agent")
    if not ip or not agent:
        return None
    entetes = request.headers
    return EnTetesPsu(
        ip_address=ip,
        user_agent=agent,
        referer=entetes.get("referer"),
        accept=entetes.get("accept"),
        accept_charset=entetes.get("accept-charset"),
        accept_encoding=entetes.get("accept-encoding"),
        accept_language=entetes.get("accept-language"),
    )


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


async def _range(base: Any, parametres: tuple[Any, ...]) -> dict[str, Any] | None:
    """Le rangement va au bout même si la requête est annulée : sinon la lecture resterait `running`."""
    async with base.connexion() as curseur:
        await curseur.execute(RANGE, parametres)
        ligne: dict[str, Any] | None = await curseur.fetchone()
        return ligne


def _jour(instant: datetime) -> date:
    return instant.astimezone(PARIS).date()


def _rendue(ligne: dict[str, Any]) -> LectureRendue:
    return LectureRendue(
        id=ligne["id"],
        connection_id=ligne["connection_id"],
        account_id=ligne["account_id"],
        outcome=ligne["outcome"],
        started_at=ligne["started_at"],
        finished_at=ligne["finished_at"],
        new_operations=ligne["new_count"],
        pending=ligne["pending_count"],
        pages=ligne["pages"],
        with_person=ligne["with_psu"],
    )


@router.post(
    "/bank-readings",
    operation_id="start_bank_reading",
    summary="Actualiser : lire la banque maintenant",
    description=(
        "Réserve une lecture (pause de 10 minutes par compte, quota de 4 requêtes par jour sans la personne, "
        "blocage après une limite de la banque), lit la banque hors de toute transaction puis range les "
        "opérations d'un seul tenant. `id` est tiré par le client. Les en-têtes de la personne ne partent "
        "que "
        "si la banque les liste et que l'application peut tous les fournir. Rend l'issue : `ok`, `partial` "
        "(coupée à 8 pages), `unreachable`, `rate_limited`, `lost_access` ou `failed`."
    ),
    status_code=201,
    response_model=LectureRendue,
    responses=reponses_erreur(400, 403, 404, 409, 422, 429, 503),
)
async def lance_une_lecture(
    corps: LectureDemandee, request: Request, personne: PersonneDeLaSession
) -> LectureRendue:
    dispositif = request.app.state.banque_configuree
    if not dispositif.configure or dispositif.coffre is None or dispositif.cle_de_dedoublonnage is None:
        raise Probleme(503, "banque_indisponible", "La banque n'est pas disponible pour le moment.")
    base = request.app.state.base
    psu_possible = _en_tetes_de_la_personne(request)

    # La barrière du quota ne croit « avec la personne » que si les en-têtes que la banque exige partiront.
    async with base.personne(personne.id) as curseur:
        await curseur.execute(LIT_LES_EN_TETES, (corps.connection_id,))
        exigees = await curseur.fetchone()
    psu_prevu = (
        en_tetes_fournissables(tuple(exigees["required_psu_headers"] or ()), psu_possible)
        if exigees is not None
        else None
    )

    async with base.personne(personne.id) as curseur:
        await curseur.execute(
            RESERVE, (corps.id, corps.connection_id, corps.account_id, psu_prevu is not None)
        )
        ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    reservation: dict[str, Any] = ligne["resultat"]
    if reservation["status"] != "ok":
        raise _refuse(reservation)
    if reservation.get("replay"):
        async with base.personne(personne.id) as curseur:
            await curseur.execute(LIT_LA_LECTURE, (corps.id,))
            existante = await curseur.fetchone()
        if existante is None:
            raise _refuse({"status": "introuvable"})
        return _rendue(existante)

    async with base.connexion() as curseur:
        await curseur.execute(LIT_LE_SECRET, (personne.id, corps.id))
        lignes = await curseur.fetchall()
    session, comptes = _comptes_a_lire(lignes, [c["id"] for c in reservation["accounts"]], dispositif.coffre)
    maintenant: datetime = request.app.state.horloge().astimezone(UTC)
    if session is None or not comptes:
        resultat_issue, comptes_lus, requetes, chargements, pages, avec_psu = "failed", [], 0, 0, 0, False
        pending = 0
    else:
        psu = en_tetes_fournissables(tuple(reservation["required_psu_headers"]), psu_possible)
        # Sans la personne, la banque compte chaque requête : une page et un solde par compte, pas davantage.
        requetes_max = None if psu is not None else len(comptes) + sum(c.joint for c in comptes)
        derniere = lignes[0]["last_complete_read_at"]
        lue = await lit(
            dispositif.banque,
            Demande(
                session=session,
                comptes=tuple(comptes),
                psu=psu,
                jour=_jour(maintenant),
                derniere_lecture_complete=None if derniere is None else _jour(derniere),
                cle_de_dedoublonnage=dispositif.cle_de_dedoublonnage,
                requetes_max=requetes_max,
            ),
        )
        resultat_issue, comptes_lus, requetes = lue.issue, lue.comptes, lue.requetes
        chargements, pages, avec_psu = lue.chargements, lue.pages, lue.avec_psu
        if resultat_issue == "ok" and len(comptes) < len(reservation["accounts"]):
            resultat_issue = "partial"  # un compte écarté ne doit pas avancer le jour d'où l'on relit
        pending = sum(compte["pending_count"] for compte in comptes_lus)

    ligne = await asyncio.shield(
        _range(
            base,
            (
                personne.id,
                corps.id,
                Jsonb(comptes_lus),
                requetes,
                chargements,
                pages,
                resultat_issue,
                maintenant,
                avec_psu,
            ),
        )
    )
    assert ligne is not None  # noqa: S101
    rangement: dict[str, Any] = ligne["resultat"]
    if rangement["status"] == "parametre_invalide":
        resultat_issue, pending, rangement = "failed", 0, {"new_operation_ids": []}
    elif rangement["status"] != "ok":
        raise _refuse(rangement)
    return LectureRendue(
        id=corps.id,
        connection_id=corps.connection_id,
        account_id=corps.account_id,
        outcome=resultat_issue,  # type: ignore[arg-type]
        started_at=maintenant,
        finished_at=maintenant,
        new_operations=len(rangement["new_operation_ids"]),
        pending=pending,
        pages=pages,
        with_person=avec_psu,
    )


@router.get(
    "/bank-readings/{reading_id}",
    operation_id="get_bank_reading",
    summary="L'état d'une lecture",
    response_model=LectureRendue,
    responses=reponses_erreur(403, 404),
)
async def lit_une_lecture(
    reading_id: UUID, personne: PersonneDeLaSession, response: Response
) -> LectureRendue:
    await personne.curseur.execute(LIT_LA_LECTURE, (reading_id,))
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        raise _refuse({"status": "introuvable"})
    response.headers["Cache-Control"] = "no-store"
    return _rendue(ligne)
