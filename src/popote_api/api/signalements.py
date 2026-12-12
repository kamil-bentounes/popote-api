"""`/api/v1/me/bug-reports` et `/api/v1/me/bug-report-views` : les signalements de bug de la personne (R9).

Contexte « personne » : les fonctions SQL (0299, 0300) lisent `auth.uid()` et ne voient que les signalements
de la personne, foyer ou pas ; celui d'un autre, même du foyer, se dit comme un inconnu. Aucune route ne
change l'état d'un signalement : seul l'outil local du propriétaire le fait. Le texte est une donnée de tiers,
jamais journalisée ni interprétée.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Response

from popote_api.errors import DEFI_D_AUTHENTIFICATION, PAS_DE_SESSION, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.pagination import (
    Page,
    Parametres,
    Position,
    Tri,
    construit_page,
    lire_curseur,
    parametres_de_page,
)
from popote_api.schemas.signalements import (
    CarteDeLAide,
    CartesRetouchees,
    LigneDeSignalement,
    MotAjoute,
    MotDemande,
    MotDuSignalement,
    RetoucheDeLAide,
    Signalement,
    SignalementDemande,
    SignalementEnvoye,
    SignalementsVus,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/me/bug-reports", tags=["signalements"], route_class=RouteIdempotente)
routeur_des_vues = APIRouter(prefix="/me/bug-report-views", tags=["signalements"])

TRI: Final = Tri(nom="bug-reports", cle="created_at", type_cle="instant", descendant=True)
INTROUVABLE: Final = (404, "signalement_introuvable", "Ce signalement n'existe pas.")
REFUS_DES_SIGNALEMENTS: Final[dict[str, tuple[int, str, str]]] = {
    "identifiant_deja_utilise": (
        409,
        "identifiant_deja_utilise",
        "Cet identifiant est déjà pris par un autre envoi : génère-en un neuf.",
    ),
    "trop_de_signalements_ouverts": (
        409,
        "trop_de_signalements_ouverts",
        "Tu as déjà cinq signalements en cours. On regarde ceux-là d'abord ; tu peux compléter l'un d'eux.",
    ),
    "signalement_introuvable": INTROUVABLE,
    "signalement_clos": (409, "signalement_clos", "Ce signalement est clos : écris-en un nouveau au besoin."),
    "trop_de_mots": (
        409,
        "trop_de_mots",
        "Ce signalement a déjà vingt mots : écris-en un nouveau au besoin.",
    ),
}
QUOTA: Final = "C'est noté pour aujourd'hui. Tu pourras en envoyer d'autres demain."

CREE: Final[LiteralString] = (
    "select o_status, ceil(extract(epoch from o_retry_at - public.maintenant()))::integer as retry_after_s"
    " from public.cree_un_signalement(%s, %s, %s, %s, %s, %s)"
)
# Le même début que `mes_signalements` (0299), pour la ligne que la liste montrera.
LIGNE: Final[LiteralString] = """
    select id, pg_catalog.left(text, 80) as text_start, state, created_at, state_at,
           state = 'fixed' and fixed_seen_at is null as fixed_unseen
      from public.bug_report
     where id = %s and person_id = auth.uid()
"""
CARTE: Final[LiteralString] = """
    select count(*) filter (where state in ('received', 'seen')) as open_reports,
           count(*) filter (where state = 'fixed' and fixed_seen_at is null) as fixed_unseen
      from public.bug_report
     where person_id = auth.uid()
"""
LISTE: Final[LiteralString] = (
    "select o_id, o_text_start, o_state, o_created_at, o_state_at, o_fixed_unseen"
    " from public.mes_signalements(%s, %s, %s)"
)
DETAIL: Final[LiteralString] = (
    "select o_id, o_text, o_screen, o_app_version, o_error_refs, o_device_os, o_device_browser, o_state,"
    " o_created_at, o_state_at, o_messages from public.un_signalement(%s)"
)
AJOUTE: Final[LiteralString] = "select o_status from public.ajoute_un_mot(%s, %s, %s)"
MOT: Final[LiteralString] = """
    select id, author, body, created_at
      from public.bug_report_message
     where id = %s and person_id = auth.uid()
"""
VUS: Final[LiteralString] = "select public.marque_les_signalements_vus()"


def refus(statut: str) -> Probleme:
    if statut not in REFUS_DES_SIGNALEMENTS:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    return Probleme(*REFUS_DES_SIGNALEMENTS[statut])


async def _une_ligne(curseur: Curseur, requete: LiteralString, valeurs: tuple[object, ...]) -> dict[str, Any]:
    await curseur.execute(requete, valeurs)
    ligne = await curseur.fetchone()
    if ligne is None:
        msg = "Ces lectures suivent une écriture réussie de la même transaction : elles rendent une ligne."
        raise RuntimeError(msg)
    return ligne


async def _retouche(curseur: Curseur) -> RetoucheDeLAide:
    carte = CarteDeLAide.model_validate(await _une_ligne(curseur, CARTE, ()))
    return RetoucheDeLAide(cards=CartesRetouchees(help=carte))


@router.post(
    "",
    operation_id="create_my_bug_report",
    summary="Signaler un bug",
    description=(
        "Le texte est nettoyé (contrôles, bidi, largeur nulle) puis gardé tel quel ; l'appareil vient de la "
        "session, jamais du corps. Rejoué avec le même `id` et le même contenu : `200`, `outcome: "
        "already_done` ; un autre contenu : `409 identifiant_deja_utilise`. Dix par jour de Paris (`429 "
        "quota_signalements`, `Retry-After` jusqu'à minuit de Paris), cinq en cours au plus (`409 "
        "trop_de_signalements_ouverts`). Rend la ligne de la liste et la carte de l'aide."
    ),
    status_code=201,
    response_model=SignalementEnvoye,
    responses={
        201: {
            "description": "Le signalement est reçu.",
            "headers": {
                "Location": {"description": "La ressource du signalement.", "schema": {"type": "string"}}
            },
        },
        200: {"description": "Ce signalement existait déjà : rien n'a été créé.", "model": SignalementEnvoye},
        **reponses_erreur(401, 409, 422, 429),
    },
)
async def signale_un_bug(
    corps: SignalementDemande, personne: PersonneDeLaSession, response: Response
) -> SignalementEnvoye:
    resultat = await _une_ligne(
        personne.curseur,
        CREE,
        (corps.id, corps.text, corps.screen, corps.app_version, corps.error_refs, personne.session),
    )
    statut = resultat["o_status"]
    if statut == "quota_signalements":
        attente = max(1, resultat["retry_after_s"])
        raise Probleme(429, "quota_signalements", QUOTA, headers={"Retry-After": str(attente)})
    if statut == "session_inconnue":
        raise Probleme(
            401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
        )
    if statut not in {"done", "already_done"}:
        raise refus(statut)
    if statut == "already_done":
        response.status_code = 200
    response.headers["Location"] = f"/api/v1/me/bug-reports/{corps.id}"
    return SignalementEnvoye(
        outcome=statut,
        report=LigneDeSignalement.model_validate(await _une_ligne(personne.curseur, LIGNE, (corps.id,))),
        patch=await _retouche(personne.curseur),
    )


@router.get(
    "",
    operation_id="list_my_bug_reports",
    summary="Mes signalements",
    description="Le plus récent d'abord ; le début du texte seulement.",
    response_model=Page[LigneDeSignalement],
    responses=reponses_erreur(400, 422),
)
async def liste_mes_signalements(
    personne: PersonneDeLaSession, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[LigneDeSignalement]:
    position = lire_curseur(TRI, page.cursor)
    apres = (position.cle, position.identifiant) if position else (None, None)
    await personne.curseur.execute(LISTE, (page.limit + 1, *apres))
    lignes = [
        LigneDeSignalement(
            id=ligne["o_id"],
            text_start=ligne["o_text_start"],
            state=ligne["o_state"],
            created_at=ligne["o_created_at"],
            state_at=ligne["o_state_at"],
            fixed_unseen=ligne["o_fixed_unseen"],
        )
        for ligne in await personne.curseur.fetchall()
    ]
    return construit_page(lignes, page.limit, TRI, lambda s: Position(s.created_at, s.id))


@router.get(
    "/{id}",
    operation_id="get_my_bug_report",
    summary="Un de mes signalements, avec ses mots",
    description="Celui d'une autre personne, même du foyer, est un `404` comme un inconnu.",
    response_model=Signalement,
    responses=reponses_erreur(404, 422),
)
async def lit_un_signalement(
    personne: PersonneDeLaSession, id: Annotated[UUID, Path(description="UUID du signalement.")]
) -> Signalement:
    await personne.curseur.execute(DETAIL, (id,))
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        raise Probleme(*INTROUVABLE)
    return Signalement(
        id=ligne["o_id"],
        text=ligne["o_text"],
        screen=ligne["o_screen"],
        app_version=ligne["o_app_version"],
        error_refs=ligne["o_error_refs"],
        device_os=ligne["o_device_os"],
        device_browser=ligne["o_device_browser"],
        state=ligne["o_state"],
        created_at=ligne["o_created_at"],
        state_at=ligne["o_state_at"],
        messages=[MotDuSignalement.model_validate(mot) for mot in ligne["o_messages"]],
    )


@router.post(
    "/{id}/words",
    operation_id="add_a_word_to_my_bug_report",
    summary="Compléter un signalement",
    description=(
        "Ajoute un mot à un signalement reçu ou vu : `409 signalement_clos` une fois réparé ou clos, `409 "
        "trop_de_mots` au-delà de vingt. Rejoué avec le même `id` et le même texte : `200`, `outcome: "
        "already_done`."
    ),
    status_code=201,
    response_model=MotAjoute,
    responses={
        200: {"description": "Ce mot existait déjà : rien n'a été ajouté.", "model": MotAjoute},
        **reponses_erreur(404, 409, 422),
    },
)
async def ajoute_un_mot(
    corps: MotDemande,
    personne: PersonneDeLaSession,
    response: Response,
    id: Annotated[UUID, Path(description="UUID du signalement.")],
) -> MotAjoute:
    statut = (await _une_ligne(personne.curseur, AJOUTE, (id, corps.id, corps.text)))["o_status"]
    if statut not in {"done", "already_done"}:
        raise refus(statut)
    if statut == "already_done":
        response.status_code = 200
    return MotAjoute(
        outcome=statut,
        message=MotDuSignalement.model_validate(await _une_ligne(personne.curseur, MOT, (corps.id,))),
    )


@routeur_des_vues.post(
    "",
    operation_id="mark_my_bug_reports_seen",
    summary="Éteindre le point vert des signalements réparés",
    description=(
        "Marque vus les signalements réparés : le point vert ne revient pas au rechargement. Pas "
        "d'`Idempotency-Key` : l'effet est idempotent."
    ),
    response_model=SignalementsVus,
)
async def marque_mes_signalements_vus(personne: PersonneDeLaSession) -> SignalementsVus:
    await personne.curseur.execute(VUS)
    return SignalementsVus(patch=await _retouche(personne.curseur))
