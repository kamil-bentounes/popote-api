"""`/api/v1/budget/advances` : les gestes sur une avance (B9, spec Budget § 9).

Une avance se dit dans un bloc du chat (C12) ; ces routes la confirment, l'annulent, la font rembourser
plutôt que déduire, ou la répètent chaque mois. Chaque geste est une fonction SQL (0212) qui rend un statut ;
ce module le traduit en HTTP et rend l'avance telle que le foyer la lit, sous sa RLS. La liste du mois
(« Les dernières opérations ») se lit directement, sous la même RLS.
"""

from typing import Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Request, Response

from popote_api.api.budget_mise_en_place import REFUS, PersonneDuBudget, _appelle
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.errors import Probleme, reponses_erreur
from popote_api.formats import Montant
from popote_api.infra.db import Curseur
from popote_api.schemas.budget_avances import (
    Avance,
    AvanceDuMois,
    AvancesDuMois,
    GesteSurLAvance,
    ProblemeAvancePerimee,
    RepetitionDAvance,
)
from popote_api.schemas.budget_etat import LigneDAvance, PersonneNommee
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/budget/advances", tags=["budget"], route_class=RouteIdempotente)

# La base dit `introuvable` d'une avance d'un autre foyer comme d'une avance qui n'existe pas.
REFUS_DES_AVANCES: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": REFUS["aucun_foyer"],
    "introuvable": (404, "avance_introuvable", "Cette avance n'existe pas."),
    "reserve_au_payeur": (
        403,
        "reserve_au_payeur",
        "Ce geste revient à la personne qui a payé cette avance.",
    ),
    "annulee": (409, "avance_annulee", "Cette avance est annulée : elle ne change plus."),
    "a_confirmer": (
        409,
        "avance_a_confirmer",
        "Cette avance attend le « C'est ça » de la personne qui l'a payée.",
    ),
    "mois_valide": (409, "mois_valide", "Le point de ce mois est validé : l'avance ne change plus."),
    "budget_non_pose": (
        409,
        "plan_non_pose",
        "Le budget n'est pas posé, ou il est en pause : aucun virement ne peut en tenir compte.",
    ),
}

LIT_UNE_AVANCE: Final[LiteralString] = """
    select a.id, a.version, a.state, a.mode, a.recurring, a.incurred_on, a.counted_month, a.deduct_month,
           a.total_cents, a.double_payment, a.cancelled_at,
           coalesce(p.display_name, s.display_name) as payer_name,
           coalesce(s.person_id = auth.uid(), false) as payer_is_me,
           a.created_by, d.display_name as said_by_name,
           coalesce(a.created_by = auth.uid(), false) as said_by_me,
           (select jsonb_agg(jsonb_build_object('kind', l.kind, 'charge_id', l.charge_id, 'label', l.label,
                                                'amount_cents', l.amount_cents) order by l.position)
              from public.budget_advance_line l where l.advance_id = a.id) as lines
      from public.budget_advance a
      join public.budget_seat s on s.id = a.payer_seat_id
      left join public.user_profile p on p.id = s.person_id
      left join public.user_profile d on d.id = a.created_by
     where a.id = %s
"""
DERNIERES_AVANCES: Final = 50
# `can_cancel` reprend la règle de `budget_annule_une_avance` (0212) : payeur ou auteur, point non validé.
# Une série : l'avance d'origine et ses copies des mois suivants (`repeat_of`, 0212). La dernière la
# représente, comme dans les réglages (0225) : `budget_regle_une_avance` arrête la série depuis l'une d'elles.
LIT_LES_AVANCES: Final[LiteralString] = """
    select a.id, a.version, a.state, a.recurring, a.incurred_on, a.total_cents,
           a.origin = 'said' and lignes.postes_seulement as depense_a_la_main, lignes.libelle,
           coalesce(p.display_name, s.display_name) as payer_name,
           coalesce(s.person_id = auth.uid(), false) as payer_is_me,
           coalesce(a.created_by = auth.uid() or s.person_id = auth.uid(), false)
             and not exists (select 1 from public.budget_review r
                              where r.household_id = a.household_id and r.month = a.counted_month
                                and r.validated_at is not null) as can_cancel
      from public.budget_advance a
      join public.budget_seat s on s.id = a.payer_seat_id
      left join public.user_profile p on p.id = s.person_id
      cross join lateral (
        select bool_and(l.kind = 'post') as postes_seulement,
               string_agg(l.label, ', ' order by l.position) as libelle
          from public.budget_advance_line l where l.advance_id = a.id) as lignes
     where a.household_id = %(foyer)s and a.state <> 'cancelled'
       and case when %(repetees)s
                then a.id in (select distinct on (coalesce(r.repeat_of, r.id)) r.id
                                from public.budget_advance r
                               where r.household_id = %(foyer)s and r.recurring and r.state = 'confirmed'
                               order by coalesce(r.repeat_of, r.id), r.counted_month desc, r.created_at desc)
                else a.counted_month = public.budget_mois_courant() end
     order by a.incurred_on desc, a.created_at desc, a.id desc
     limit %(limite)s
"""
CONFIRME: Final[LiteralString] = "select public.budget_confirme_une_avance(%s::uuid) as resultat"
ANNULE: Final[LiteralString] = "select public.budget_annule_une_avance(%s::uuid) as resultat"
REMBOURSE: Final[LiteralString] = "select public.budget_rembourse_une_avance(%s::uuid) as resultat"
REGLE: Final[LiteralString] = (
    "select public.budget_regle_une_avance(%s::uuid, %s::boolean, %s::integer) as resultat"
)


def _refus(resultat: dict[str, Any]) -> Probleme:
    statut = resultat["status"]
    if statut not in REFUS_DES_AVANCES:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    return Probleme(*REFUS_DES_AVANCES[statut])


def _euros(centimes: int) -> Montant:
    return Montant(amount_cents=centimes, currency="EUR")


async def lit_l_avance(curseur: Curseur, avance_id: UUID) -> Avance:
    await curseur.execute(LIT_UNE_AVANCE, (avance_id,))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la base vient de la trouver, sous le verrou du foyer
    return Avance(
        id=ligne["id"],
        version=ligne["version"],
        state=ligne["state"],
        mode=ligne["mode"],
        recurring=ligne["recurring"],
        incurred_on=ligne["incurred_on"],
        counted_month=ligne["counted_month"].strftime("%Y-%m"),
        deduct_month=ligne["deduct_month"].strftime("%Y-%m") if ligne["deduct_month"] else None,
        total=_euros(ligne["total_cents"]),
        payer=PersonneNommee(first_name=ligne["payer_name"], is_me=ligne["payer_is_me"]),
        said_by=PersonneNommee(first_name=ligne["said_by_name"], is_me=ligne["said_by_me"])
        if ligne["created_by"]
        else None,
        lines=[
            LigneDAvance(
                kind=rang["kind"],
                charge_id=rang["charge_id"],
                label=rang["label"],
                amount=_euros(rang["amount_cents"]),
            )
            for rang in ligne["lines"]
        ],
        double_payment=ligne["double_payment"],
        cancelled_at=ligne["cancelled_at"],
    )


async def _geste(
    personne: PersonneDuBudget, requete: LiteralString, avance_id: UUID, response: Response
) -> GesteSurLAvance:
    resultat = await _appelle(personne, requete, (avance_id,))
    if resultat["status"] != "ok":
        raise _refus(resultat)
    rejoue = resultat.get("replayed", False)
    if rejoue:
        response.status_code = 200
    return GesteSurLAvance(
        outcome="already_done" if rejoue else "done",
        advance=await lit_l_avance(personne.curseur, avance_id),
    )


@router.get(
    "",
    operation_id="list_budget_advances",
    summary="Les avances et dépenses à la main du mois, ou les avances répétées",
    description=(
        "Celles qui comptent dans le mois courant, confirmées ou à confirmer (jamais une annulée), la plus "
        "récente d'abord, 50 au plus. `can_cancel` dit si la personne peut l'annuler : elle l'a payée ou "
        "l'a dite, et le point du mois n'est pas validé. Avec `recurring=true` : les avances répétées de "
        "chacun (ligne « Avances » des réglages), la dernière de chaque série, de quelque mois qu'elle "
        "soit ; son payeur l'arrête par `PATCH /budget/advances/{id}` sous sa `version`, et toute la série "
        "s'arrête. Rien d'un autre foyer. `403 aucun_foyer` sans foyer."
    ),
    response_model=AvancesDuMois,
    responses=reponses_erreur(403),
)
async def liste_les_avances_du_mois(membre: PersonneDuFoyer, recurring: bool = False) -> AvancesDuMois:
    curseur = membre.personne.curseur
    await curseur.execute(
        LIT_LES_AVANCES, {"foyer": membre.foyer, "repetees": recurring, "limite": DERNIERES_AVANCES}
    )
    return AvancesDuMois(
        advances=[
            AvanceDuMois(
                id=ligne["id"],
                version=ligne["version"],
                kind="expense" if ligne["depense_a_la_main"] else "advance",
                label=ligne["libelle"],
                amount=_euros(ligne["total_cents"]),
                payer=PersonneNommee(first_name=ligne["payer_name"], is_me=ligne["payer_is_me"]),
                incurred_on=ligne["incurred_on"],
                state=ligne["state"],
                recurring=ligne["recurring"],
                can_cancel=ligne["can_cancel"],
            )
            for ligne in await curseur.fetchall()
        ]
    )


REPONSES_D_UN_GESTE: Final[dict[int | str, dict[str, Any]]] = {
    200: {"model": GesteSurLAvance, "description": "Déjà fait : rien n'a changé."},
    **reponses_erreur(403, 404, 409),
}


@router.post(
    "/{avance_id}/confirmations",
    operation_id="create_budget_advance_confirmation",
    summary="Dire « C'est ça » à une avance dite pour moi",
    description=(
        "Seule la personne de la place qui a payé confirme (`403 reserve_au_payeur`). L'avance compte "
        "alors dans le mois où elle tombe aujourd'hui et, à déduire, se retire de son prochain virement "
        "(`409 plan_non_pose` si le budget n'est pas posé ou est en pause). `409 avance_annulee`. "
        "Rejouée : `200`, `outcome: already_done`."
    ),
    status_code=201,
    response_model=GesteSurLAvance,
    responses=REPONSES_D_UN_GESTE,
)
async def confirme_une_avance(
    avance_id: UUID, response: Response, personne: PersonneDuBudget
) -> GesteSurLAvance:
    return await _geste(personne, CONFIRME, avance_id, response)


@router.post(
    "/{avance_id}/cancellations",
    operation_id="create_budget_advance_cancellation",
    summary="Annuler une avance",
    description=(
        "La personne qui a payé, ou celle qui l'a dite (`403 reserve_au_payeur` pour toute autre), tant que "
        "le point de son mois n'est pas validé (`409 mois_valide`). Ce qu'elle retirait du virement est "
        "rendu ; l'opération perso qui l'avait notée redevient à ranger. Rejouée : `200`, "
        "`outcome: already_done`."
    ),
    status_code=201,
    response_model=GesteSurLAvance,
    responses=REPONSES_D_UN_GESTE,
)
async def annule_une_avance(
    avance_id: UUID, response: Response, personne: PersonneDuBudget
) -> GesteSurLAvance:
    return await _geste(personne, ANNULE, avance_id, response)


@router.post(
    "/{avance_id}/reimbursements",
    operation_id="create_budget_advance_reimbursement",
    summary="Me rembourser plutôt",
    description=(
        "L'avance ne se retire plus du virement : le joint la rembourse. Seule la personne qui a payé "
        "(`403 reserve_au_payeur`), une fois l'avance confirmée (`409 avance_a_confirmer`, "
        "`409 avance_annulee`) et tant que le point de son mois n'est pas validé (`409 mois_valide`). "
        "Rejouée : `200`, `outcome: already_done`."
    ),
    status_code=201,
    response_model=GesteSurLAvance,
    responses=REPONSES_D_UN_GESTE,
)
async def rembourse_une_avance(
    avance_id: UUID, response: Response, personne: PersonneDuBudget
) -> GesteSurLAvance:
    return await _geste(personne, REMBOURSE, avance_id, response)


@router.patch(
    "/{avance_id}",
    operation_id="update_budget_advance",
    summary="Répéter une avance chaque mois, ou l'arrêter",
    description=(
        "Seule la personne qui a payé (`403 reserve_au_payeur`), une fois l'avance confirmée "
        "(`409 avance_a_confirmer`, `409 avance_annulee`). Répétée, elle est recopiée à chaque mois "
        'préparé ; arrêtée, les copies déjà faites restent. `If-Match: "v<version>"` ; version périmée : '
        "`412` avec l'avance à jour. Demander l'état qu'elle a déjà ne change rien."
    ),
    response_model=Avance,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        412: {"model": ProblemeAvancePerimee, "description": "L'avance a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def regle_une_avance(
    avance_id: UUID,
    corps: RepetitionDAvance,
    request: Request,
    response: Response,
    personne: PersonneDuBudget,
) -> Avance:
    version = exige_une_version(request)
    resultat = await _appelle(personne, REGLE, (avance_id, corps.recurring, version))
    if resultat["status"] == "version_perimee":
        courante = await lit_l_avance(personne.curseur, avance_id)
        raise Probleme(
            412,
            "precondition_echouee",
            "Cette avance a changé depuis que tu l'as lue : relis-la avant de réessayer.",
            headers={"ETag": etag_de_version(courante.version)},
            extensions={"current": courante.model_dump(mode="json")},
        )
    if resultat["status"] != "ok":
        raise _refus(resultat)
    avance = await lit_l_avance(personne.curseur, avance_id)
    response.headers["ETag"] = etag_de_version(avance.version)
    return avance
