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
    InvitationEnAttente,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.invitations import courrier_d_invitation, envoie_l_invitation, lien_d_invitation
from popote_api.security.session import PersonneDeLaSession

CHAMPS_DE_L_INVITE: Final = ("first_name", "email")
routeur_de_creation = APIRouter(
    prefix="/me/invitations",
    tags=["invitations"],
    route_class=RouteIdempotente.avec(champs_secrets=CHAMPS_DE_L_INVITE),
)
router = APIRouter(prefix="/me/invitations", tags=["invitations"], route_class=RouteIdempotente)

OCTETS_DU_JETON: Final = 32
CREE: Final[LiteralString] = (
    "select etat, id, created_at, expires_at, attente, host_first_name"
    " from public.cree_invitation_par_mail(%s, %s, %s)"
)


TRI: Final = Tri(nom="invitations", cle="created_at", type_cle="instant", descendant=True)
LISTE: Final[LiteralString] = "select id, created_at, expires_at from public.mes_invitations(%s, %s, %s)"
REVOQUE: Final[LiteralString] = "select public.revoque_invitation(%s) as etat"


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
        "`Retry-After`). Un seul lien en attente par adresse (`409 invitation_deja_en_attente`). Aucune "
        "vérification qu'un compte existe pour cette adresse."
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
    summary="Les liens d'invitation en attente de mon foyer",
    response_description="Les liens ni expirés, ni utilisés, ni révoqués, le plus récent d'abord.",
    response_model=Page[InvitationEnAttente],
    responses=reponses_erreur(400, 422),
)
async def liste_les_invitations(
    personne: PersonneDeLaSession, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[InvitationEnAttente]:
    position = lire_curseur(TRI, page.cursor)
    apres = (position.cle, position.identifiant) if position else (None, None)
    await personne.curseur.execute(LISTE, (page.limit + 1, *apres))
    invitations = [InvitationEnAttente.model_validate(ligne) for ligne in await personne.curseur.fetchall()]
    return construit_page(invitations, page.limit, TRI, lambda i: Position(i.created_at, i.id))


@router.delete(
    "/{id}",
    operation_id="revoke_my_invitation",
    summary="Révoquer un lien d'invitation de mon foyer",
    description=(
        "Révoquer un lien déjà révoqué (ou échu) est sans effet (`204`). Un lien d'un autre foyer ou inconnu "
        "est un `404` : il n'est ni révélé ni touché. Un lien déjà accepté ne se révoque pas "
        "(`409 invitation_utilisee`). Pas d'`Idempotency-Key` : l'effet est idempotent."
    ),
    status_code=204,
    response_class=Response,
    responses={204: {"description": "Le lien est révoqué."}, **reponses_erreur(403, 404, 409, 422)},
)
async def revoque_une_invitation(personne: PersonneDeLaSession, id: UUID) -> Response:
    await personne.curseur.execute(REVOQUE, (id,))
    ligne = await personne.curseur.fetchone()
    if ligne is None:
        msg = "revoque_invitation rend toujours une ligne."
        raise RuntimeError(msg)
    if ligne["etat"] == "inconnue":
        raise Probleme(404, "invitation_introuvable", "Cette invitation n'existe pas.")
    if ligne["etat"] == "utilisee":
        raise Probleme(409, "invitation_utilisee", "Ce lien a déjà été utilisé : il ne se révoque plus.")
    return Response(status_code=204)
