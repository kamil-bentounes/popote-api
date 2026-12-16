"""`/api/v1/budget/banks` et `/api/v1/budget/bank-authorizations` : choisir sa banque, partir vers elle (B5).

Le départ appelle la banque AVANT d'écrire la demande : la base ne garde que des demandes dont la personne
a reçu l'adresse. Un refus de la base après l'appel laisse chez le prestataire un accord que personne ne
suivra ; il expire seul. Le secret du `state` ne quitte la route que vers la banque : la base n'en garde que
le SHA-256, le journal rien.
"""

import asyncio
import base64
import hashlib
import secrets
from datetime import datetime
from typing import Annotated, Any, Final, LiteralString
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.banque import annuaire
from popote_api.domain.banque.accord import (
    LECTURES_AUTOMATIQUES_PAR_JOUR,
    LECTURES_SANS_PRESENCE_PAR_24H,
    fin_de_l_accord,
)
from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.banque import BanqueDeLaListe, BanqueError
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.pagination import Page, Parametres, parametres_de_page
from popote_api.schemas.budget_banque import (
    AccordDemande,
    AccordDemarre,
    Annonce,
    BanqueProposee,
    GroupeDeBanques,
    Usage,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneConnectee, PersonneDeLaSession

router = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteIdempotente)

DEMARRE: Final[LiteralString] = (
    "select public.budget_demarre_un_accord(%s, %s, %s, %s, %s, %s, %s) as resultat"
)
LIT_LA_BANQUE_DU_CONSENTEMENT: Final[LiteralString] = (
    "select aspsp_name, aspsp_country from public.budget_bank_connection where id = %s and account_use = %s"
)
CHEMIN_DU_RETOUR: Final = "/budget/banque/retour"
# La transaction de la personne attend la banque sans rien dire à la base, qui la coupe après 15 s
# d'inactivité (`DELAIS_API`) : la liste à relire et le départ tiennent ensemble en 12 s, comme une lecture.
DELAI_DE_LA_BANQUE_S: Final = 12.0

INDISPONIBLE: Final = (503, "banque_indisponible", "La banque n'est pas disponible pour le moment.")
# Un réglage manque sur ce conteneur : réessayer n'y change rien, le front annonce le branchement à venir.
NON_CONFIGUREE: Final = (503, "banque_non_configuree", "Le branchement de la banque n'est pas encore ouvert.")
REFUS: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": (
        403,
        "aucun_foyer",
        "Ton compte n'appartient à aucun foyer : le budget est celui d'un foyer.",
    ),
    "sans_plan": (409, "budget_non_commence", "Le budget n'est pas encore commencé."),
    "plan_en_pause": (
        409,
        "plan_en_pause",
        "Le budget est en pause : il reprend quand un second membre rejoint le foyer.",
    ),
    "identifiant_pris": (409, "identifiant_pris", "Cet identifiant de demande est déjà pris."),
    "connexion_existante": (409, "connexion_existante", "Le compte joint est déjà branché."),
    "introuvable": (404, "connexion_introuvable", "Ce consentement n'existe pas."),
    "acces_d_un_autre": (
        403,
        "acces_d_un_autre",
        "Cet accès a été donné par l'autre membre : lui seul le renouvelle.",
    ),
    "reprise_de_soi": (422, "reprise_de_soi", "Tu as donné cet accès : renouvelle-le."),
    "reprise_impossible": (422, "reprise_impossible", "Seul le compte joint se reprend."),
    "demande_en_cours": (
        409,
        "demande_en_cours",
        "L'autre membre est en train de brancher le compte joint.",
    ),
}


def _refuse(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS:
        # `parametre_invalide` compris : le corps est validé avant, un tel statut est une faute de programme.
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    return Probleme(*REFUS[statut])


def _dispositif(request: Request, *, pour_brancher: bool) -> DispositifBancaire:
    dispositif: DispositifBancaire = request.app.state.banque_configuree
    complet = dispositif.coffre is not None and dispositif.cle_de_dedoublonnage is not None
    if not dispositif.configure or (pour_brancher and not complet):
        raise Probleme(*NON_CONFIGUREE)
    return dispositif


async def _banques(request: Request, dispositif: DispositifBancaire) -> tuple[BanqueDeLaListe, ...]:
    """La liste gardée, sinon attendue `DELAI_DE_LA_BANQUE_S` au plus ; sa lecture continue sans nous."""
    try:
        async with asyncio.timeout(DELAI_DE_LA_BANQUE_S):
            liste: tuple[BanqueDeLaListe, ...] = await request.app.state.liste_des_banques.lit(
                dispositif.banque, request.app.state.horloge()
            )
    except (BanqueError, TimeoutError) as erreur:
        raise Probleme(*INDISPONIBLE) from erreur
    return liste


def _proposee(entree: annuaire.Entree) -> BanqueProposee:
    return BanqueProposee(
        name=entree.name,
        country=entree.country,
        group=None if entree.group is None else GroupeDeBanques(name=entree.group),
        entities_count=entree.entities_count,
    )


@router.get(
    "/banks",
    operation_id="list_banks",
    summary="Les banques à brancher",
    description=(
        "Les banques du prestataire, un groupe en une entrée (`entities_count` caisses) ; `?group=` liste "
        "ses caisses. Les banques les plus courantes viennent d'abord, puis les autres par ordre "
        "alphabétique. `query` cherche sans accent ni casse. La liste est gardée 24 heures côté API. "
        "`503 banque_indisponible` si la banque ne répond pas, `503 banque_non_configuree` si elle n'est pas "
        "configurée."
    ),
    response_model=Page[BanqueProposee],
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412, 422, 503),
    },
)
async def liste_les_banques(
    request: Request,
    page: Annotated[Parametres, Depends(parametres_de_page)],
    query: Annotated[str | None, Query(max_length=annuaire.NOM_MAX, description="Le texte cherché.")] = None,
    group: Annotated[
        str | None, Query(min_length=1, max_length=annuaire.NOM_MAX, description="Le groupe à détailler.")
    ] = None,
) -> Response:
    liste = await _banques(request, _dispositif(request, pour_brancher=False))
    lue = annuaire.page(
        annuaire.entrees(liste, groupe=group, recherche=query), page.cursor, page.limit, groupe=group
    )
    corps = Page[BanqueProposee](
        items=[_proposee(entree) for entree in lue.items], next_cursor=lue.next_cursor
    ).model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)


async def _banque_visee(personne: PersonneConnectee, corps: AccordDemande) -> tuple[str, str]:
    """La banque demandée, sinon celle du consentement remplacé.

    Le consentement remplacé est lu sous la RLS avant tout appel à la banque, même quand l'accord en
    nomme une autre : celui d'un autre foyer ne fait partir personne.
    """
    if corps.supersedes is not None:
        await personne.curseur.execute(LIT_LA_BANQUE_DU_CONSENTEMENT, (corps.supersedes, corps.account_use))
        remplace = await personne.curseur.fetchone()
        if remplace is None:
            raise _refuse({"status": "introuvable"})
        if corps.aspsp is None:
            return remplace["aspsp_name"], remplace["aspsp_country"]
    assert corps.aspsp is not None  # noqa: S101  # `AccordDemande` : sans consentement remplacé, une banque
    return corps.aspsp.name, corps.aspsp.country


def _annonce(usage: Usage, maintenant: datetime, fin: datetime) -> Annonce:
    joint = usage == "joint"
    return Annonce(
        automatic_reads_per_day=LECTURES_AUTOMATIQUES_PAR_JOUR,
        min_reads_per_day=LECTURES_AUTOMATIQUES_PAR_JOUR if joint else 1,
        manual_refresh=True,
        max_unattended_reads_per_24h=LECTURES_SANS_PRESENCE_PAR_24H,
        balance=joint,
        consent_days=(fin - maintenant).days,
    )


@router.post(
    "/bank-authorizations",
    operation_id="start_bank_authorization",
    summary="Partir vers la banque pour donner l'accès",
    description=(
        "Ouvre une demande d'accord de 15 minutes et rend l'adresse de la banque (`https`) et ce que "
        "l'accès permettra (`disclosure`). `renew` et `change_bank` : celui qui a donné l'accès ; "
        "`take_over` : le joint seulement, par l'autre membre. `422 banque_inconnue` si la banque n'est "
        "pas dans la liste."
    ),
    status_code=201,
    response_model=AccordDemarre,
    responses=reponses_erreur(403, 404, 409, 422, 503),
)
async def demarre_un_accord(
    corps: AccordDemande, request: Request, personne: PersonneDeLaSession
) -> AccordDemarre:
    dispositif = _dispositif(request, pour_brancher=True)
    origine = request.app.state.settings.public_base_url
    if origine is None:
        raise Probleme(*NON_CONFIGUREE)
    nom, pays = await _banque_visee(personne, corps)
    maintenant: datetime = request.app.state.horloge()
    secret = secrets.token_bytes(32)
    state = f"{corps.id}.{base64.urlsafe_b64encode(secret).decode('ascii').rstrip('=')}"
    try:
        async with asyncio.timeout(DELAI_DE_LA_BANQUE_S):
            aspsp = next(
                (b for b in await _banques(request, dispositif) if (b.name, b.country) == (nom, pays)), None
            )
            if aspsp is None:
                raise Probleme(422, "banque_inconnue", "Cette banque n'est pas proposée.")
            fin = fin_de_l_accord(maintenant, aspsp.maximum_consent_validity_s)
            depart = await dispositif.banque.demarre(
                aspsp,
                fin,
                f"{str(origine).rstrip('/')}{CHEMIN_DU_RETOUR}",
                state,
                avec_soldes=corps.account_use == "joint",
            )
    except (BanqueError, TimeoutError) as erreur:
        raise Probleme(*INDISPONIBLE) from erreur
    # Le client le vérifie déjà ; la route ne renvoie jamais une personne vers une adresse en clair.
    if urlsplit(depart.url).scheme != "https":
        raise Probleme(*INDISPONIBLE)

    await personne.curseur.execute(
        DEMARRE,
        (
            corps.id,
            corps.purpose,
            corps.account_use,
            nom,
            pays,
            corps.supersedes,
            hashlib.sha256(secret).digest(),
        ),
    )
    ligne = await personne.curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    return AccordDemarre(
        id=corps.id,
        url=depart.url,
        expires_at=resultat["expires_at"],
        disclosure=_annonce(corps.account_use, maintenant, fin),
    )
