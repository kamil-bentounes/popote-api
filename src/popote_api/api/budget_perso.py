"""`/api/v1/budget/personal-accounts` : « Mon compte », le perso d'une place lu par thème (B15, D42).

La base calcule tout (`public.budget_mon_compte`) ; la route y joint les dernières opérations du mois, lues
sous la RLS comme la liste des opérations. Les deux membres lisent le perso de chacun ; seul son titulaire
le gère (`can_manage`).
"""

from datetime import date
from typing import Annotated, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Query
from psycopg import sql

from popote_api.api.budget_mise_en_place import PersonneDuBudget, _appelle, _refuse
from popote_api.api.budget_operations import LIT_LES_OPERATIONS, MOIS, operation_de_la_ligne
from popote_api.errors import reponses_erreur
from popote_api.schemas.budget_perso import MonCompte

router = APIRouter(prefix="/budget", tags=["budget"])

DERNIERES_OPERATIONS: Final = 50
MON_COMPTE: Final[LiteralString] = "select public.budget_mon_compte(%s::uuid, %s::date) as resultat"
# Les bornes du mois sont celles de `budget_mon_compte` : la date de l'opération, jamais un mois figé.
LIT_LES_DERNIERES: Final = sql.SQL(
    "select * from ({lecture}) as operations"
    " where scope = 'personal'"
    " and owner_person_id = (select s.person_id from public.budget_seat s where s.id = %s)"
    " and op_date >= %s::date and op_date < (%s::date + interval '1 month')"
    " order by op_date desc, id desc limit %s"
).format(lecture=sql.SQL(LIT_LES_OPERATIONS))


@router.get(
    "/personal-accounts/{seat_id}/overview",
    operation_id="get_budget_personal_account_overview",
    summary="« Mon compte » : le perso d'une place, par thème",
    description=(
        "Pour la place `seat_id` du foyer et le mois dit (le mois courant sinon) : par thème le prévu, "
        "le dépensé (validé seulement), le reste et le dépassement ; les charges fixes attendues ; « Pas "
        "prévu » ; chaque compte perso et sa lecture ; les 50 dernières opérations. Calculé à la lecture, "
        "par la date des opérations : rien n'est figé. Les deux membres le lisent ; jamais le joint. "
        "`404 place_introuvable` pour une place d'un autre foyer."
    ),
    response_model=MonCompte,
    responses=reponses_erreur(403, 404, 422),
)
async def lit_mon_compte(
    personne: PersonneDuBudget,
    seat_id: UUID,
    month: Annotated[str | None, Query(pattern=MOIS, description="Un mois civil, `YYYY-MM`.")] = None,
) -> MonCompte:
    resultat = await _appelle(
        personne, MON_COMPTE, (seat_id, date(int(month[:4]), int(month[5:]), 1) if month else None)
    )
    if resultat["status"] != "ok":
        raise _refuse(resultat)
    mois = date.fromisoformat(f"{resultat['month']}-01")
    await personne.curseur.execute(LIT_LES_DERNIERES, (seat_id, mois, mois, DERNIERES_OPERATIONS))
    dernieres = [operation_de_la_ligne(ligne) for ligne in await personne.curseur.fetchall()]
    return MonCompte.model_validate({**resultat, "latest_operations": dernieres})
