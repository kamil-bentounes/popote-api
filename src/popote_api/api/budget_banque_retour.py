"""`POST /api/v1/budget/bank-authorizations/returns` : le retour de la banque (B5, D9).

Publique (`ROUTES_PUBLIQUES`) : la banque renvoie la personne sur le front, qui recopie ici les paramètres
de l'adresse ; le cookie n'est pas exigé (la personne peut revenir dans un autre navigateur). Sans
`Idempotency-Key` : sans personne, pas de clé ; le rejeu est celui de la base (la même demande rend la même
issue pendant ses 15 minutes). Un seul `404` pour toute demande inconnue, périmée, en cours ou d'une autre
personne : la route ne dit pas laquelle.
"""

from fastapi import APIRouter, Request

from popote_api.api.budget_banque import INDISPONIBLE, NON_CONFIGUREE
from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.banque import BanqueError
from popote_api.infra.banque_fabrique import DispositifBancaire
from popote_api.routes_publiques import RETOUR_DE_BANQUE
from popote_api.schemas.budget_banque import BanqueDeLaDemande, RetourDeBanque, RetourRendu
from popote_api.security.retour_banque import Moyens, Retour, revient

router = APIRouter(tags=["budget"])

INTROUVABLE = (
    404,
    "autorisation_introuvable",
    "Cette demande d'accès n'existe pas ou n'est plus valable : recommence depuis Popote.",
)


@router.post(
    RETOUR_DE_BANQUE,
    operation_id="return_from_bank",
    summary="Revenir de la banque",
    description=(
        "Publique : le `state` désigne la demande, aucune session n'est exigée ; celle d'une autre personne "
        "rend `404`. Échange le `code` et range les comptes à choisir (`received`), ou constate le refus "
        "(`refused` : `error` présent, `code` absent ou expiré) ; `no_accounts` si tous les comptes sont "
        "déjà branchés dans le foyer. La réponse dit aussi la demande terminée (`account_use`, `purpose`, "
        "`supersedes`), pour relancer ou annoncer le bon parcours. Recharger la page rend la même réponse "
        "sans second échange pendant les 15 minutes de la demande. `404 autorisation_introuvable` pour "
        "toute demande inconnue, périmée, en cours d'échange, d'une autre personne ou dont la banque n'est "
        "pas celle demandée. Sans `Idempotency-Key` (route publique)."
    ),
    response_model=RetourRendu,
    responses=reponses_erreur(404, 422, 429, 503),
)
async def revient_de_la_banque(corps: RetourDeBanque, request: Request) -> RetourRendu:
    app = request.app
    dispositif: DispositifBancaire = app.state.banque_configuree
    if not dispositif.configure or dispositif.coffre is None or dispositif.cle_de_dedoublonnage is None:
        raise Probleme(*NON_CONFIGUREE)
    moyens = Moyens(
        base=app.state.base,
        banque=dispositif.banque,
        coffre=dispositif.coffre,
        cle_de_dedoublonnage=dispositif.cle_de_dedoublonnage,
        liste_des_banques=app.state.liste_des_banques,
        horloge=app.state.horloge,
    )
    retour = Retour(
        state=corps.state,
        code=corps.code,
        erreur=corps.error,
        jeton_de_session=request.cookies.get(app.state.settings.nom_du_cookie_de_session),
    )
    try:
        issue = await revient(retour, moyens)
    except (BanqueError, TimeoutError) as erreur:
        raise Probleme(*INDISPONIBLE) from erreur
    if issue is None:
        raise Probleme(*INTROUVABLE)
    return RetourRendu(
        outcome=issue.issue,
        account_use=issue.account_use,
        purpose=issue.purpose,
        supersedes=issue.supersedes,
        aspsp=BanqueDeLaDemande(name=issue.aspsp_name, country=issue.aspsp_country),
    )
