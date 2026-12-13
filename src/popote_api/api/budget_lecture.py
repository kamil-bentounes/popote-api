"""`/api/v1/budget/bank-readings` : « Actualiser » (B6).

La route enchaîne quatre temps et n'en tient aucun à la fois : (1) la base réserve la lecture sous le
verrou du foyer et refuse selon la pause, le quota et le blocage ; (2) la base rend la session et les
`uid` chiffrés, que `infra.banque_lecture` déchiffre ; (3) la banque est appelée HORS de toute
transaction, celle de la session comprise (`RouteSansTransaction`) ; (4) la base range tout ou rien. La
route ne décide d'aucune règle de quota : elle lit des statuts. L'`id` tiré par le client fait son
idempotence : la réservation d'un `id` déjà pris par la personne rend sa lecture.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response
from psycopg.types.json import Jsonb

from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.banque import EnTetesPsu
from popote_api.infra.banque_lecture import en_tetes_fournissables, lit_la_reservation
from popote_api.relais import ip_de
from popote_api.schemas.budget_lecture import LectureDemandee, LectureRendue
from popote_api.security.session import PersonneDeLaSession, RouteSansTransaction

router = APIRouter(prefix="/budget", tags=["budget"])
routeur_de_l_actualisation = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteSansTransaction)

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


async def _range(base: Any, parametres: tuple[Any, ...]) -> dict[str, Any] | None:
    """Le rangement va au bout même si la requête est annulée : sinon la lecture resterait `running`."""
    async with base.connexion() as curseur:
        await curseur.execute(RANGE, parametres)
        ligne: dict[str, Any] | None = await curseur.fetchone()
        return ligne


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


@routeur_de_l_actualisation.post(
    "/bank-readings",
    operation_id="start_bank_reading",
    summary="Actualiser : lire la banque maintenant",
    description=(
        "Réserve une lecture (pause de 10 minutes par compte, quota de 4 requêtes par jour sans la personne, "
        "blocage après une limite de la banque), lit la banque hors de toute transaction puis range les "
        "opérations d'un seul tenant. `id` est tiré par le client et fait l'idempotence : le même `id` rend "
        "la même lecture, sans `Idempotency-Key`. Les en-têtes de la personne ne partent que si la banque "
        "les liste et que l'application peut tous les fournir. Rend l'issue : `ok`, `partial` (coupée à 8 "
        "pages), `unreachable`, `rate_limited`, `lost_access` ou `failed`."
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

    async with base.personne(personne.id) as curseur:
        # Le quota ne croit « avec la personne » que si les en-têtes que la banque exige partiront.
        await curseur.execute(LIT_LES_EN_TETES, (corps.connection_id,))
        exigees = await curseur.fetchone()
        psu_prevu = (
            en_tetes_fournissables(tuple(exigees["required_psu_headers"] or ()), psu_possible)
            if exigees is not None
            else None
        )
        await curseur.execute(
            RESERVE, (corps.id, corps.connection_id, corps.account_id, psu_prevu is not None)
        )
        ligne = await curseur.fetchone()
        assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
        reservation: dict[str, Any] = ligne["resultat"]
        existante = None
        if reservation["status"] == "ok" and reservation.get("replay"):
            await curseur.execute(LIT_LA_LECTURE, (corps.id,))
            existante = await curseur.fetchone()
    if reservation["status"] != "ok":
        raise _refuse(reservation)
    if reservation.get("replay"):
        if existante is None:
            raise _refuse({"status": "introuvable"})
        return _rendue(existante)

    async with base.connexion() as curseur:
        await curseur.execute(LIT_LE_SECRET, (personne.id, corps.id))
        lignes = await curseur.fetchall()
    maintenant: datetime = request.app.state.horloge().astimezone(UTC)
    lue = await lit_la_reservation(
        dispositif.banque,
        dispositif.coffre,
        dispositif.cle_de_dedoublonnage,
        lignes,
        [c["id"] for c in reservation["accounts"]],
        en_tetes_fournissables(tuple(reservation["required_psu_headers"]), psu_possible),
        maintenant,
    )
    resultat_issue = lue.issue
    pending = sum(compte["pending_count"] for compte in lue.comptes)

    ligne = await asyncio.shield(
        _range(
            base,
            (
                personne.id,
                corps.id,
                Jsonb(lue.comptes),
                lue.requetes,
                lue.chargements,
                lue.pages,
                resultat_issue,
                maintenant,
                lue.avec_psu,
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
        pages=lue.pages,
        with_person=lue.avec_psu,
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
