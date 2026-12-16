"""`/api/v1/budget/personal-charge-suggestions`, `…/household-answers`, `…/household-advances` et
`…/transfer-link-answers` : trois questions du perso (B15, D43, D47).

« Je l'ajoute à tes charges ? » : une dépense « Pas prévu » de son perso devient une suggestion, puis,
validée, une charge « à moi » sur laquelle l'opération et les suivantes du même libellé se rangent. « C'était
pour le foyer ? » : `yes` rend le brouillon du bloc d'avance sans rien écrire, `no` range l'opération pour
soi ; le bloc validé note l'avance et range l'opération « pour le foyer » d'un même geste. « C'est ton
virement vers le joint ? » : `yes` annonce le virement, `no` range l'opération pour soi. Le titulaire seul
répond ; les fonctions SQL (0218, 0219) décident sous le verrou du foyer, ce module traduit.
"""

from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

from fastapi import APIRouter, Response
from psycopg.types.json import Jsonb

from popote_api.api.budget_avances import REFUS_DES_AVANCES, lit_l_avance
from popote_api.api.budget_mise_en_place import PersonneDuBudget, _appelle, _refus_de_charge
from popote_api.api.budget_operations import REFUS_DU_RANGEMENT, _lit_une_operation
from popote_api.domain.budget.catalogue import pastille
from popote_api.errors import Probleme, reponses_erreur
from popote_api.formats import Montant
from popote_api.infra.db import Curseur
from popote_api.schemas.budget_mise_en_place import Charge, ProblemeChargeExistante
from popote_api.schemas.budget_operations import Operation
from popote_api.schemas.budget_suggestions import (
    AvanceDepuisLOperation,
    AvanceDuBrouillon,
    BrouillonDAvance,
    ChargeDeLaSuggestion,
    ProblemeDejaPassee,
    ReponseAuLien,
    ReponsePourLeFoyer,
    ReponseRendue,
    Suggestion,
    SuggestionDemandee,
    SuggestionValidee,
)
from popote_api.security.idempotence import RouteIdempotente

router = APIRouter(prefix="/budget", tags=["budget"], route_class=RouteIdempotente)

PROPOSE: Final[LiteralString] = (
    "select public.budget_propose_une_charge_perso(%s::uuid, %s::uuid) as resultat"
)
VALIDE: Final[LiteralString] = (
    "select public.budget_valide_une_suggestion(%s::uuid, %s::text, %s::bigint, %s::text, %s::smallint,"
    " %s::smallint) as resultat"
)
ECARTE: Final[LiteralString] = "select public.budget_ecarte_une_suggestion(%s::uuid) as resultat"
REPOND: Final[LiteralString] = "select public.budget_repond_pour_le_foyer(%s::uuid, %s::text) as resultat"
REPOND_AU_LIEN: Final[LiteralString] = "select public.budget_repond_au_lien(%s::uuid, %s::text) as resultat"
# Le titulaire paie de sa place (une par personne) ; l'avance se retire de son prochain virement
# (§ 8.1, critère 30).
NOTE_DEPUIS_L_OPERATION: Final[LiteralString] = (
    "select public.budget_note_une_avance(%s::uuid,"
    " (select s.id from public.budget_seat s where s.person_id = auth.uid()), %s::date, %s::jsonb, 'deduct',"
    " %s::uuid) as resultat"
)
# Sous la RLS : seul le titulaire lit ses suggestions.
LIT_UNE_SUGGESTION: Final[LiteralString] = (
    "select id, operation_id, state, theme, suggested_code, charge_id,"
    " to_char(public.budget_mois_courant(), 'YYYY-MM') as month"
    " from public.budget_personal_charge_suggestion where id = %s"
)

# Les refus propres aux deux questions ; ceux de la charge posée suivent la mise en place.
REFUS_DES_SUGGESTIONS: Final[dict[str, tuple[int, str, str]]] = {
    "introuvable": REFUS_DU_RANGEMENT["introuvable"],
    "compte_d_un_autre": REFUS_DU_RANGEMENT["compte_d_un_autre"],
    "mois_clos": REFUS_DU_RANGEMENT["mois_clos"],
    "etiquette_hors_liste": REFUS_DU_RANGEMENT["etiquette_hors_liste"],
    "trop_de_regles": REFUS_DU_RANGEMENT["trop_de_regles"],
    "hors_pas_prevu": (
        409,
        "hors_pas_prevu",
        "Seule une dépense « Pas prévu » de ton compte perso devient une charge.",
    ),
    "suggestion_introuvable": (404, "suggestion_introuvable", "Cette suggestion n'existe pas."),
    "suggestion_close": (409, "suggestion_close", "Cette suggestion est déjà validée ou écartée."),
    "already_for_household": (
        409,
        "deja_pour_le_foyer",
        "Cette dépense est déjà notée pour le foyer : son avance existe.",
    ),
}


# Les refus du bloc d'avance qui naît d'une opération ; `introuvable`, `payeur_invalide` et
# `place_sans_personne` ne peuvent pas venir : la place est celle de la personne, liée par `PersonneDuBudget`.
REFUS_DU_BLOC_D_AVANCE: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": REFUS_DES_AVANCES["aucun_foyer"],
    "budget_non_pose": REFUS_DES_AVANCES["budget_non_pose"],
    "operation_introuvable": REFUS_DU_RANGEMENT["introuvable"],
    "compte_d_un_autre": REFUS_DES_SUGGESTIONS["compte_d_un_autre"],
    "etiquette_hors_liste": REFUS_DES_SUGGESTIONS["etiquette_hors_liste"],
    "already_for_household": REFUS_DES_SUGGESTIONS["already_for_household"],
    "mois_clos": REFUS_DES_SUGGESTIONS["mois_clos"],
    "montant_au_dela": (
        422,
        "montant_au_dela",
        "L'avance dépasse le montant de l'opération.",
    ),
    "date_invalide": (
        422,
        "date_invalide",
        "Le jour de l'avance va du début du suivi du budget à aujourd'hui.",
    ),
    "charge_invalide": (
        422,
        "charge_invalide",
        "Cette charge n'est pas une charge à deux du foyer, de cette nature.",
    ),
    "deja_passee": (
        409,
        "deja_passee",
        "Cette charge est déjà passée sur le compte joint ce mois-ci : pas deux fois.",
    ),
    "deja_avancee": (
        409,
        "deja_avancee",
        "Cette charge a déjà son avance ce mois-ci : pas deux fois.",
    ),
}


def _refus_du_bloc(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS_DU_BLOC_D_AVANCE:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    return Probleme(
        *REFUS_DU_BLOC_D_AVANCE[statut],
        extensions={"paid_on": resultat["op_date"]} if statut == "deja_passee" else None,
    )


LIEN_CLOS: Final = (
    409,
    "question_close",
    "Popote ne demande pas si cette opération est ton virement vers le joint.",
)


def _refus(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut in REFUS_DES_SUGGESTIONS:
        return Probleme(*REFUS_DES_SUGGESTIONS[statut])
    return _refus_de_charge(resultat)


async def _lit_une_suggestion(curseur: Curseur, suggestion_id: UUID) -> Suggestion:
    await curseur.execute(LIT_UNE_SUGGESTION, (suggestion_id,))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la base vient de la rendre à son titulaire, sous le verrou du foyer
    du_catalogue = pastille(ligne["suggested_code"]) if ligne["suggested_code"] else None
    return Suggestion(
        id=ligne["id"],
        operation_id=ligne["operation_id"],
        state=ligne["state"],
        theme=ligne["theme"],
        suggested_code=ligne["suggested_code"],
        suggested_name=du_catalogue.label if du_catalogue else None,
        charge_id=ligne["charge_id"],
        month=ligne["month"],
    )


@router.post(
    "/personal-charge-suggestions",
    operation_id="create_budget_personal_charge_suggestion",
    summary="« Je l'ajoute à tes charges ? » : suggérer une charge pour une dépense « Pas prévu »",
    description=(
        "Pour un débit « Pas prévu » de ton compte perso (`409 hors_pas_prevu` sinon), par toi seul "
        "(`403 compte_d_un_autre`). Le thème et le nom viennent de l'enseigne reconnue au catalogue, jamais "
        "du libellé de la banque ; inconnue : tout est nul (« À nommer »). Rien d'autre n'est écrit avant "
        "la validation. Une suggestion par opération : `200` rend celle qui existe."
    ),
    status_code=201,
    response_model=Suggestion,
    responses={
        200: {"model": Suggestion, "description": "Cette opération a déjà sa suggestion."},
        **reponses_erreur(403, 404, 409, 422),
    },
)
async def propose_une_charge(
    corps: SuggestionDemandee, response: Response, personne: PersonneDuBudget
) -> Suggestion:
    resultat = await _appelle(personne, PROPOSE, (corps.id, corps.operation_id))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    if not resultat["created"]:
        response.status_code = 200
    return await _lit_une_suggestion(personne.curseur, resultat["id"])


@router.post(
    "/personal-charge-suggestions/{id}/validations",
    operation_id="validate_budget_personal_charge_suggestion",
    summary="Valider la suggestion : la charge « à moi », sa règle et l'opération rangée dessus",
    description=(
        "D'un bloc : la charge (un poste de ta place, posé comme `POST /budget/charges`), la règle perso du "
        "libellé (l'opération suivante du même libellé se range dessus) et l'opération validée sur elle "
        "(`409 trop_de_regles` au-delà de 500 règles : rien n'est écrit). Une charge du même nom et du même "
        "montant est reprise ; d'un autre montant, `409 charge_existe` avec elle. Rejouée : la même charge."
    ),
    response_model=SuggestionValidee,
    responses={
        409: {
            "model": ProblemeChargeExistante,
            "description": "Autre montant (`charge_existe`), suggestion close, ou déjà pour le foyer.",
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def valide_une_suggestion(
    id: UUID, corps: ChargeDeLaSuggestion, personne: PersonneDuBudget
) -> SuggestionValidee:
    resultat = await _appelle(
        personne,
        VALIDE,
        (id, corps.name, corps.amount.amount_cents, corps.period, corps.theme, corps.due_month),
    )
    if resultat["status"] != "ok":
        raise _refus(resultat)
    suggestion = await _lit_une_suggestion(personne.curseur, id)
    return SuggestionValidee(
        suggestion=suggestion,
        charge=Charge.depuis_la_base(resultat["charge"]),
        operation=await _lit_une_operation(personne.curseur, suggestion.operation_id),
    )


@router.post(
    "/personal-charge-suggestions/{id}/dismissals",
    operation_id="dismiss_budget_personal_charge_suggestion",
    summary="« Non, juste cette fois » : écarter la suggestion",
    description=(
        "La suggestion se clôt ; l'opération reste « Pas prévu » et la suivante du même libellé sera de "
        "nouveau suggérée. Rejouée : la même réponse ; déjà validée : `409 suggestion_close`."
    ),
    response_model=Suggestion,
    responses=reponses_erreur(403, 404, 409),
)
async def ecarte_une_suggestion(id: UUID, personne: PersonneDuBudget) -> Suggestion:
    resultat = await _appelle(personne, ECARTE, (id,))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    return await _lit_une_suggestion(personne.curseur, id)


@router.post(
    "/operations/{id}/household-answers",
    operation_id="answer_budget_operation_for_household",
    summary="« C'était pour le foyer ? » : répondre pour un débit de son perso",
    description=(
        "`yes` n'écrit rien : il rend le brouillon du bloc d'avance (la charge du foyer que le libellé "
        "évoque, le montant, le jour, ta place). `no` range l'opération sur une charge « à moi » que son "
        "libellé désigne, sinon « Pas prévu ». Un débit de ton perso seulement (`422 etiquette_hors_liste` "
        "pour un crédit), par toi seul ; déjà pour le foyer : `409 deja_pour_le_foyer`."
    ),
    response_model=ReponseRendue,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def repond_pour_le_foyer(
    id: UUID, corps: ReponsePourLeFoyer, personne: PersonneDuBudget
) -> ReponseRendue:
    resultat = await _appelle(personne, REPOND, (id, corps.answer))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    brouillon = resultat.get("advance_draft")
    return ReponseRendue(
        operation=await _lit_une_operation(personne.curseur, id),
        advance_draft=BrouillonDAvance(
            charge_id=brouillon["charge_id"],
            kind=brouillon["kind"],
            amount=Montant(amount_cents=brouillon["amount_cents"], currency="EUR"),
            incurred_on=brouillon["incurred_on"],
            payer_seat_id=brouillon["payer_seat_id"],
        )
        if brouillon
        else None,
    )


@router.post(
    "/operations/{id}/household-advances",
    operation_id="create_budget_operation_household_advance",
    summary="Valider le bloc d'avance de « C'était pour le foyer ? »",
    description=(
        "Note l'avance que ce débit de ton perso a payée pour le foyer et range l'opération « pour le "
        "foyer », d'un même geste : l'avance est confirmée et se retire de ton prochain virement. Le corps "
        "reprend le brouillon de `household-answers`, modifiable ; sa charge, nulle dans le brouillon, se "
        "choisit avant. Par toi seul (`403 compte_d_un_autre`), pour un débit (`422 etiquette_hors_liste`), "
        "au plus son montant (`422 montant_au_dela`). Une seule avance par opération : "
        "`409 deja_pour_le_foyer`. Une charge fixe déjà passée sur le joint ou déjà avancée ce mois-ci : "
        "`409 deja_passee` (avec `paid_on`) ou `409 deja_avancee`."
    ),
    status_code=201,
    response_model=AvanceDepuisLOperation,
    responses={
        409: {
            "model": ProblemeDejaPassee,
            "description": "Déjà pour le foyer, mois clos, budget non posé, ou « pas deux fois ».",
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def note_l_avance_de_l_operation(
    id: UUID, corps: AvanceDuBrouillon, personne: PersonneDuBudget
) -> AvanceDepuisLOperation:
    avance_id = uuid4()
    ligne = {"kind": corps.kind, "charge_id": str(corps.charge_id), "amount_cents": corps.amount.amount_cents}
    resultat = await _appelle(
        personne, NOTE_DEPUIS_L_OPERATION, (avance_id, corps.incurred_on, Jsonb([ligne]), id)
    )
    if resultat["status"] != "ok":
        raise _refus_du_bloc(resultat)
    return AvanceDepuisLOperation(
        advance=await lit_l_avance(personne.curseur, avance_id),
        operation=await _lit_une_operation(personne.curseur, id),
    )


@router.post(
    "/operations/{id}/transfer-link-answers",
    operation_id="answer_budget_transfer_link",
    summary="« C'est ton virement vers le joint ? » : répondre pour un débit de son perso",
    description=(
        "Popote la pose quand un débit de ton perso a le montant de ton virement du mois sans qu'un "
        "crédit du joint le confirme. `yes` annonce ce virement (s'il n'est pas encore reçu) et range "
        "l'opération en « Virement vers le joint » ; `no` la range sur une charge « à moi » que son libellé "
        "désigne, sinon « Pas prévu », et Popote ne la rapproche plus. Un débit de ton perso seulement "
        "(`422 etiquette_hors_liste` pour un crédit), par toi seul ; sans la question : `409 question_close`."
    ),
    response_model=Operation,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def repond_au_lien(id: UUID, corps: ReponseAuLien, personne: PersonneDuBudget) -> Operation:
    resultat = await _appelle(personne, REPOND_AU_LIEN, (id, corps.answer))
    if resultat["status"] == "question_close":
        raise Probleme(*LIEN_CLOS)
    if resultat["status"] != "ok":
        raise _refus(resultat)
    return await _lit_une_operation(personne.curseur, id)
