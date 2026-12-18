"""`/api/v1/budget/label-rules` : ce que le classement a retenu (« Ce que j'ai retenu »).

Chacun lit les règles du foyer et celles de son perso ; il retire les unes et les autres, jamais celles du
perso de l'autre. Une règle se retire (`DELETE`) ; elle ne se corrige pas : une correction de la personne en
retient une autre pour le même motif. Un motif est une donnée : rendu tel quel, jamais journalisé.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from psycopg import sql

from popote_api.api.budget_mise_en_place import REFUS, PersonneDuBudget, _appelle
from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.pagination import (
    Page,
    Parametres,
    Position,
    Tri,
    clause_apres,
    construit_page,
    lire_curseur,
    ordre,
    parametres_de_page,
)
from popote_api.schemas.budget_etat import PersonneNommee
from popote_api.schemas.budget_regles import CibleDeRegle, RegleRetenue

router = APIRouter(prefix="/budget/label-rules", tags=["budget"])

TRI_DES_REGLES: Final = Tri(nom="budget-regles", cle="created_at", type_cle="instant", descendant=True)
OUBLIE: Final[LiteralString] = "select public.budget_oublie_une_regle(%s::uuid) as resultat"
REFUS_DE_L_OUBLI: Final[dict[str, tuple[int, str, str]]] = {
    "aucun_foyer": REFUS["aucun_foyer"],
    "regle_introuvable": REFUS["regle_introuvable"],
    "compte_d_un_autre": (
        403,
        "compte_d_un_autre",
        "Cette règle range le compte perso d'un autre membre du foyer : lui seul la retire.",
    ),
}
# La RLS ouvre au foyer les règles du perso de l'autre, comme ses opérations ; la liste ne les montre pas.
LIT_LES_REGLES: Final[LiteralString] = """
    select r.id, r.pattern, r.target_kind, r.charge_id, c.label as charge_label, r.seat_id,
           coalesce(u.display_name, s.display_name) as seat_name, r.source, r.created_at,
           r.created_by, a.display_name as author_name, r.created_by = auth.uid() as is_me,
           case when r.owner_person_id is null then 'household' else 'personal' end as scope,
           e.label as example_label
      from public.budget_label_rule r
      left join public.budget_charge c on c.id = r.charge_id
      left join public.budget_seat s on s.id = r.seat_id
      left join public.user_profile u on u.id = s.person_id
      left join public.user_profile a on a.id = r.created_by
      -- Le dernier libellé que la règle reconnaît, dans son périmètre : le joint ou le perso du titulaire.
      left join lateral (
        select o.label from public.budget_operation o
         where o.household_id = r.household_id
           and o.scope = case when r.owner_person_id is null then 'household' else 'personal' end
           and o.owner_person_id is not distinct from r.owner_person_id
           and o.label_pattern = r.pattern
         order by o.op_date desc, o.created_at desc
         limit 1
      ) e on true
     where r.owner_person_id is null or r.owner_person_id = auth.uid()
"""
# Enveloppée : un `and` ajouté au `where` ne lierait que la règle du perso, pas celles du foyer.
LIT_UNE_REGLE: Final = sql.SQL("select * from ({lecture}) as regles where id = %s").format(
    lecture=sql.SQL(LIT_LES_REGLES)
)


def regle_de_la_ligne(ligne: dict[str, Any]) -> RegleRetenue:
    return RegleRetenue(
        id=ligne["id"],
        pattern=ligne["pattern"],
        example_label=ligne["example_label"],
        target=CibleDeRegle(
            kind=ligne["target_kind"],
            charge_id=ligne["charge_id"],
            charge_label=ligne["charge_label"],
            seat_id=ligne["seat_id"],
            seat_name=ligne["seat_name"],
        ),
        scope=ligne["scope"],
        source=ligne["source"],
        created_at=ligne["created_at"],
        created_by=PersonneNommee(first_name=ligne["author_name"], is_me=ligne["is_me"])
        if ligne["created_by"]
        else None,
    )


async def lit_une_regle(curseur: Curseur, regle_id: UUID) -> RegleRetenue:
    """Une règle du foyer ou du perso de la personne, lue sous sa RLS."""
    await curseur.execute(LIT_UNE_REGLE, (regle_id,))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la règle vient d'être retenue, dans la même transaction
    return regle_de_la_ligne(ligne)


@router.get(
    "",
    operation_id="list_budget_label_rules",
    summary="Ce que le classement a retenu",
    description=(
        "Les règles du foyer et celles de ton perso (`scope`), la plus récente d'abord : un libellé "
        "normalisé et ce qu'il range (un poste, une charge fixe, un virement, une étiquette). Celles du "
        "perso de l'autre n'y sont pas."
    ),
    response_model=Page[RegleRetenue],
    responses=reponses_erreur(400, 403, 422),
)
async def liste_les_regles(
    personne: PersonneDuBudget, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[RegleRetenue]:
    apres, parametres = clause_apres(TRI_DES_REGLES, lire_curseur(TRI_DES_REGLES, page.cursor))
    requete = sql.SQL("select * from ({lecture}) as regles where {apres} order by {ordre} limit %s").format(
        lecture=sql.SQL(LIT_LES_REGLES), apres=apres, ordre=ordre(TRI_DES_REGLES)
    )
    await personne.curseur.execute(requete, (*parametres, page.limit + 1))
    lignes = await personne.curseur.fetchall()
    regles = [regle_de_la_ligne(ligne) for ligne in lignes]
    positions = {ligne["id"]: Position(ligne["created_at"], ligne["id"]) for ligne in lignes}
    return construit_page(regles, page.limit, TRI_DES_REGLES, lambda regle: positions[regle.id])


@router.delete(
    "/{regle_id}",
    operation_id="delete_budget_label_rule",
    summary="Oublier une règle retenue",
    description=(
        "Le classement ne reconnaîtra plus ce libellé tout seul. `404 regle_introuvable` si elle n'existe "
        "pas ou est d'un autre foyer ; `403 compte_d_un_autre` si elle range le perso de l'autre."
    ),
    status_code=204,
    response_class=Response,
    responses={204: {"description": "La règle est oubliée."}, **reponses_erreur(403, 404, 422)},
)
async def oublie_une_regle(regle_id: UUID, personne: PersonneDuBudget) -> Response:
    resultat = await _appelle(personne, OUBLIE, (regle_id,))
    statut = resultat["status"]
    if statut != "ok":
        if statut not in REFUS_DE_L_OUBLI:
            msg = f"Statut inattendu de la base : {statut}."
            raise RuntimeError(msg)
        raise Probleme(*REFUS_DE_L_OUBLI[statut])
    return Response(status_code=204)
