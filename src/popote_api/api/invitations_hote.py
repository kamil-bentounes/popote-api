"""`/api/v1/me/invitations` : les invitations de l'hôte (créer et envoyer par mail, lister, révoquer).

Contexte « personne » : la fonction SQL lit `auth.uid()`, la route ne passe jamais l'identifiant de la
personne. Le jeton (256 bits, base64url, 43 caractères) est tiré ICI ; seul son SHA-256 (de la chaîne ASCII
que la personne recevra, et que l'acceptation recevra et hachera de même) part en base. Il n'entre dans aucune
adresse d'API, aucun journal, aucun `repr`, aucune réponse, et pas dans la table d'idempotence.

Le mail part APRÈS la réponse (`BackgroundTasks`), donc après la validation de la transaction : la route rend
`201` avec `mail.state = queued` et le front relit la liste. L'adresse et le prénom de l'invité sont des
champs secrets du routeur de création : la ligne d'idempotence ne les garde pas (un rejeu les rend à `null`).

La liste et la révocation lisent aussi `auth.uid()` : le foyer est celui de la personne, un lien d'un autre
foyer est « inconnu » (`404`). `DELETE` est naturellement idempotent (révoquer deux fois laisse le même
état) : pas d'`Idempotency-Key`, qui ne vaut que pour les `POST` à effet (exemption écrite dans
`docs/normes-api.md`).
"""

import hashlib
import secrets
from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response

from popote_api.errors import Probleme, reponses_erreur
from popote_api.pagination import (
    Page,
    Parametres,
    Position,
    Tri,
    construit_page,
    lire_curseur,
    parametres_de_page,
)
from popote_api.schemas.invitations import (
    EtatDeLEnvoi,
    InvitationCreee,
    InvitationDemandee,
    InvitationDuFoyer,
    LienDeSecours,
    RenvoiDemande,
)
from popote_api.security.empreintes import email_normalise
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.invitations import courrier_d_invitation, envoie_l_invitation, lien_d_invitation
from popote_api.security.session import PersonneDeLaSession

CHAMPS_DE_L_INVITE: Final = ("first_name", "email")
routeur_de_creation = APIRouter(
    prefix="/me/invitations",
    tags=["invitations"],
    route_class=RouteIdempotente.avec(champs_secrets=CHAMPS_DE_L_INVITE),
)
routeur_des_renvois = APIRouter(prefix="/me/invitations", tags=["invitations"], route_class=RouteIdempotente)
routeur_des_liens = APIRouter(
    prefix="/me/invitations",
    tags=["invitations"],
    route_class=RouteIdempotente.avec(champs_secrets=("link",)),
)
router = APIRouter(prefix="/me/invitations", tags=["invitations"], route_class=RouteIdempotente)

OCTETS_DU_JETON: Final = 32
CREE: Final[LiteralString] = (
    "select etat, id, created_at, expires_at, attente, host_first_name"
    " from public.cree_invitation_par_mail(%s, %s, %s)"
)


TRI: Final = Tri(nom="invitations", cle="created_at", type_cle="instant", descendant=True)
LISTE: Final[LiteralString] = (
    "select id, first_name, email, status, mail_state, created_at, expires_at, last_sent_at, resend_count,"
    " renewal_requested_at from public.liste_les_invitations(%s, %s, %s)"
)
RENVOI: Final[LiteralString] = (
    "select etat, attente, email, invited_first_name, host_first_name, expires_at"
    " from public.renvoie_une_invitation(%s, %s)"
)
LIEN: Final[LiteralString] = "select etat, expires_at from public.donne_un_lien(%s, %s)"
ADRESSE_DE_L_HOTE: Final[LiteralString] = "select public.mon_email() as email"
RETRAIT: Final[LiteralString] = "select public.retire_une_invitation(%s) as etat"
INCONNUE: Final = Probleme(404, "invitation_introuvable", "Cette invitation n'existe pas.")
A_SOI_MEME: Final = Probleme(
    422, "invitation_a_soi_meme", "C'est ton adresse : écris celle de la personne que tu invites."
)
TERMINEE: Final = Probleme(
    409,
    "invitation_terminee",
    "Cette invitation est acceptée, annulée ou trop ancienne : elle ne se renvoie plus.",
)


def tire_un_jeton() -> tuple[str, bytes]:
    """Un jeton neuf (43 caractères base64url) et son empreinte SHA-256 (32 octets)."""
    jeton = secrets.token_urlsafe(OCTETS_DU_JETON)
    return jeton, hashlib.sha256(jeton.encode("ascii")).digest()


@routeur_de_creation.post(
    "",
    operation_id="create_my_invitation",
    summary="Inviter une personne dans mon foyer par mail",
    description=(
        "L'hôte saisit le prénom et l'adresse de l'invité : le lien part par mail APRÈS la réponse "
        "(`mail.state` vaut `queued`, le front relit la liste). Le jeton n'est dans aucune réponse. Un rejeu "
        "(même `Idempotency-Key`) rend la même réponse sans le prénom ni l'adresse (`null`) et n'envoie "
        "rien. Dix invitations par 24 h glissantes pour le foyer, révoquées comprises (`429 "
        "quota_invitations` avec "
        "`Retry-After`). Un seul lien en attente par adresse (`409 invitation_deja_en_attente`). "
        "L'adresse de l'hôte est refusée (`422 invitation_a_soi_meme`) : il ne peut pas rejoindre son propre "
        "foyer. Aucune vérification qu'un compte existe pour une autre adresse."
    ),
    status_code=201,
    response_model=InvitationCreee,
    responses={
        201: {
            "description": "L'invitation est créée ; l'envoi suit.",
            "headers": {
                "Location": {
                    "description": "La ressource de l'invitation.",
                    "schema": {"type": "string"},
                }
            },
        },
        **reponses_erreur(403, 409, 422, 429, 503),
    },
)
async def cree_une_invitation(
    corps: InvitationDemandee,
    personne: PersonneDeLaSession,
    request: Request,
    response: Response,
    taches: BackgroundTasks,
) -> InvitationCreee:
    await personne.curseur.execute(ADRESSE_DE_L_HOTE)
    hote = await personne.curseur.fetchone()
    if hote is not None and hote["email"] and email_normalise(hote["email"]) == corps.email:
        raise A_SOI_MEME
    jeton, empreinte = tire_un_jeton()
    lien = lien_d_invitation(request.app.state.settings, jeton)
    await personne.curseur.execute(CREE, (empreinte, corps.first_name, corps.email))
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        msg = "cree_invitation_par_mail rend toujours une ligne."
        raise RuntimeError(msg)
    match ligne["etat"]:
        case "aucun_foyer":
            raise Probleme(403, "aucun_foyer", "Ton compte n'appartient à aucun foyer : rien à inviter.")
        case "foyer_complet":
            raise Probleme(409, "foyer_complet", "Ton foyer a déjà tous ses membres : personne à inviter.")
        case "deja_en_attente":
            raise Probleme(
                409, "invitation_deja_en_attente", "Une invitation est déjà en attente pour cette adresse."
            )
        case "quota":
            raise Probleme(
                429,
                "quota_invitations",
                "Dix invitations par 24 heures et par foyer, révoquées comprises : réessaie plus tard.",
                {"Retry-After": str(ligne["attente"])},
            )
    courrier = courrier_d_invitation(
        lien,
        invitation=ligne["id"],
        hote=personne.id,
        adresse=corps.email,
        prenom_invite=corps.first_name,
        prenom_hote=ligne["host_first_name"],
        expire_le=ligne["expires_at"],
    )
    taches.add_task(envoie_l_invitation, request.app.state, courrier)
    response.headers["Location"] = f"/api/v1/me/invitations/{ligne['id']}"
    return InvitationCreee(
        id=ligne["id"],
        first_name=corps.first_name,
        email=corps.email,
        status="sent",
        mail=EtatDeLEnvoi(state="queued"),
        expires_at=ligne["expires_at"],
    )


@router.get(
    "",
    operation_id="list_my_invitations",
    summary="Les invitations de mon foyer",
    description=(
        "Les invitations en attente ou échues depuis moins de sept jours, et les acceptées des 30 derniers "
        "jours, la plus récente d'abord. Un envoi encore `queued` après cinq minutes se lit `failed`. "
        "L'adresse n'est rendue que tant que l'invitation n'est pas acceptée ; jamais le jeton."
    ),
    response_model=Page[InvitationDuFoyer],
    responses=reponses_erreur(400, 422),
)
async def liste_les_invitations(
    personne: PersonneDeLaSession, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[InvitationDuFoyer]:
    position = lire_curseur(TRI, page.cursor)
    apres = (position.cle, position.identifiant) if position else (None, None)
    await personne.curseur.execute(LISTE, (page.limit + 1, *apres))
    invitations = [
        InvitationDuFoyer.model_validate(
            {**ligne, "mail": {"state": ligne["mail_state"]} if ligne["mail_state"] else None}
        )
        for ligne in await personne.curseur.fetchall()
    ]
    return construit_page(invitations, page.limit, TRI, lambda i: Position(i.created_at, i.id))


@routeur_des_renvois.post(
    "/{id}/deliveries",
    operation_id="resend_my_invitation",
    summary="Renvoyer une invitation",
    description=(
        "Un nouveau jeton et un nouveau mail, après la réponse ; l'ancien lien répond `404`, l'invitation "
        "vit sept jours de plus (une invitation échue depuis moins de sept jours ressuscite). Trois renvois "
        "au plus (`429 renvois_epuises`), dix minutes d'écart (`429 renvoi_trop_proche` avec `Retry-After`). "
        "Une invitation acceptée, annulée ou trop ancienne : `409 invitation_terminee`."
    ),
    status_code=201,
    response_model=RenvoiDemande,
    responses={
        201: {"description": "Le renvoi est pris en compte ; le mail suit."},
        **reponses_erreur(404, 409, 429, 503),
    },
)
async def renvoie_une_invitation(
    id: UUID, personne: PersonneDeLaSession, request: Request, taches: BackgroundTasks
) -> RenvoiDemande:
    jeton, empreinte = tire_un_jeton()
    lien = lien_d_invitation(request.app.state.settings, jeton)
    await personne.curseur.execute(RENVOI, (id, empreinte))
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        msg = "renvoie_une_invitation rend toujours une ligne."
        raise RuntimeError(msg)
    match ligne["etat"]:
        case "inconnue":
            raise INCONNUE
        case "terminee":
            raise TERMINEE
        case "epuisee":
            raise Probleme(
                429,
                "renvois_epuises",
                "Trois renvois au plus : copie le lien de secours ou invite à nouveau.",
            )
        case "trop_proche":
            raise Probleme(
                429,
                "renvoi_trop_proche",
                "Dix minutes entre deux envois : réessaie plus tard.",
                {"Retry-After": str(ligne["attente"])},
            )
    courrier = courrier_d_invitation(
        lien,
        invitation=id,
        hote=personne.id,
        adresse=ligne["email"],
        prenom_invite=ligne["invited_first_name"],
        prenom_hote=ligne["host_first_name"],
        expire_le=ligne["expires_at"],
    )
    taches.add_task(envoie_l_invitation, request.app.state, courrier)
    return RenvoiDemande(id=id, mail=EtatDeLEnvoi(state="queued"), expires_at=ligne["expires_at"])


@routeur_des_liens.post(
    "/{id}/links",
    operation_id="give_my_invitation_link",
    summary="Copier le lien d'une invitation",
    description=(
        "Le lien de secours, rendu UNE seule fois : il remplace le jeton, donc le lien du mail meurt, et "
        "l'invité devra prouver sa boîte par un code. Ne compte pas comme un renvoi, n'envoie rien. Un "
        "rejeu (même `Idempotency-Key`) rend `link: null`. Une invitation acceptée, annulée ou trop "
        "ancienne : `409 invitation_terminee`."
    ),
    status_code=201,
    response_model=LienDeSecours,
    responses={201: {"description": "Le lien est rendu."}, **reponses_erreur(404, 409, 503)},
)
async def donne_le_lien(id: UUID, personne: PersonneDeLaSession, request: Request) -> LienDeSecours:
    jeton, empreinte = tire_un_jeton()
    lien = lien_d_invitation(request.app.state.settings, jeton)
    await personne.curseur.execute(LIEN, (id, empreinte))
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        msg = "donne_un_lien rend toujours une ligne."
        raise RuntimeError(msg)
    if ligne["etat"] == "inconnue":
        raise INCONNUE
    if ligne["etat"] == "terminee":
        raise TERMINEE
    return LienDeSecours(link=lien, expires_at=ligne["expires_at"])


@router.delete(
    "/{id}",
    operation_id="revoke_my_invitation",
    summary="Retirer une invitation de mon foyer",
    description=(
        "Révoque l'invitation et efface l'adresse aussitôt. Retirer une invitation déjà retirée est sans "
        "effet (`204`). Une invitation d'un autre foyer ou inconnue est un `404` : elle n'est ni révélée ni "
        "touchée. Une invitation déjà acceptée ne se retire pas (`409 invitation_utilisee`). Pas "
        "d'`Idempotency-Key` : l'effet est idempotent."
    ),
    status_code=204,
    response_class=Response,
    responses={204: {"description": "L'invitation est retirée."}, **reponses_erreur(403, 404, 409, 422)},
)
async def retire_une_invitation(personne: PersonneDeLaSession, id: UUID) -> Response:
    await personne.curseur.execute(RETRAIT, (id,))
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        msg = "retire_une_invitation rend toujours une ligne."
        raise RuntimeError(msg)
    if ligne["etat"] == "inconnue":
        raise INCONNUE
    if ligne["etat"] == "utilisee":
        raise Probleme(
            409, "invitation_utilisee", "Cette invitation a déjà été acceptée : elle ne se retire plus."
        )
    return Response(status_code=204)
