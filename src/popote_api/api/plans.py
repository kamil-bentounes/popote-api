"""`/api/v1/cooking-sessions/{id}/crew` : qui cuisine, avec quoi (spec Cuisiner § 10.1, K9).

L'écran s'ouvre sur l'équipage de la session ; sans lui, sur celui de la dernière session du foyer, sans les
membres partis ; sans elle, sur la personne seule avec le four et les plaques. L'écriture appelle
`public.cuisiner_pose_l_equipage`, qui valide tout ; le corps n'est validé ici que pour le contrat.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Request, Response
from psycopg.types.json import Jsonb

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.errors import Probleme, reponses_erreur
from popote_api.schemas.plans import Crew, CrewAppliance, CrewChange, CrewCook, CrewSource
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])

DEFAULT_APPLIANCES: Final = frozenset({"four", "plaques"})

SESSION: Final[LiteralString] = """
select s.version, exists (select 1 from public.cook_session_cook c where c.session_id = s.id) as posed
  from public.cook_session s
 where s.id = %s
"""
# Un membre parti du foyer n'est plus visible (RLS de `user_profile`) : restent les membres et les prénoms.
COOKS: Final[LiteralString] = """
select c.person_id, c.display_name as name
  from public.cook_session_cook c
  left join public.user_profile p on p.id = c.person_id
 where c.session_id = %s and (p.id is not null or (c.person_id is null and c.display_name is not null))
 order by c.rank
"""
# La dernière session dont un cuisinier resterait, au sens de `COOKS` ; lue pour une session sans équipage.
LAST_SESSION: Final[LiteralString] = """
select c.session_id
  from public.cook_session_cook c
  join public.cook_session s on s.id = c.session_id
  left join public.user_profile p on p.id = c.person_id
 where p.id is not null or (c.person_id is null and c.display_name is not null)
 order by s.created_at desc, s.id desc
 limit 1
"""
APPLIANCES: Final[LiteralString] = """
select a.code, coalesce(c.places, a.default_capacity) as places, c.available
  from public.appliance_catalog a
  left join public.cook_session_appliance c on c.session_id = %s and c.appliance_code = a.code
 order by a.code collate "C"
"""
SET_CREW: Final[LiteralString] = "select public.cuisiner_pose_l_equipage(%s, %s, %s, %s) as result"

NOT_FOUND: Final = Probleme(404, "session_introuvable", "Cette session n'existe pas.")
REFUSALS: Final[dict[str, Probleme]] = {
    "session_introuvable": NOT_FOUND,
    "parametre_invalide": Probleme(
        422,
        "equipage_invalide",
        "Un à quatre cuisiniers, chacun une fois avec un prénom non vide, et des appareils du catalogue.",
    ),
    "cuisinier_hors_du_foyer": Probleme(
        409, "cuisinier_hors_du_foyer", "Une personne cochée n'est plus du foyer : relis l'équipage."
    ),
}


async def _crew(member: MembreDuFoyer, session_id: UUID) -> Crew:
    curseur = member.personne.curseur
    await curseur.execute(SESSION, (session_id,))
    session = await curseur.fetchone()
    if session is None:
        raise NOT_FOUND
    source: CrewSource = "session"
    chosen_in: UUID | None = session_id
    if not session["posed"]:
        await curseur.execute(LAST_SESSION)
        last = await curseur.fetchone()
        source, chosen_in = ("last_session", last["session_id"]) if last else ("default", None)
    if chosen_in is None:
        cooks = [CrewCook(person_id=member.personne.id, name=None)]
    else:
        await curseur.execute(COOKS, (chosen_in,))
        cooks = [CrewCook(**row) for row in await curseur.fetchall()]
    await curseur.execute(APPLIANCES, (chosen_in,))
    appliances = [
        CrewAppliance(
            code=row["code"],
            places=row["places"],
            available=row["code"] in DEFAULT_APPLIANCES if chosen_in is None else bool(row["available"]),
        )
        for row in await curseur.fetchall()
    ]
    return Crew(version=session["version"], source=source, cooks=cooks, appliances=appliances)


@router.get(
    "/{id}/crew",
    operation_id="get_cooking_crew",
    summary="Qui cuisine, avec quoi",
    description=(
        "Les cuisiniers dans l'ordre de l'écran et le catalogue entier des appareils, allumés ou non. "
        "`source` dit d'où vient l'équipage : celui de la session, celui de la dernière session du foyer "
        "(ses membres partis en moins), ou toi seul avec le four et les plaques. L'`ETag` et `version` "
        "portent la version de la session, à rendre dans `If-Match` pour poser l'équipage."
    ),
    response_model=Crew,
    responses={
        200: {
            "headers": {"ETag": {"description": "La version de la session.", "schema": {"type": "string"}}}
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def get_cooking_crew(
    response: Response, member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")]
) -> Crew:
    crew = await _crew(member, session_id)
    response.headers["ETag"] = etag_de_version(crew.version)
    return crew


@router.put(
    "/{id}/crew",
    operation_id="set_cooking_crew",
    summary="Poser qui cuisine, avec quoi",
    description=(
        "Avant la cuisine (menu, courses ou prête) : un à quatre cuisiniers, un membre du foyer "
        "(`person_id`) ou un prénom (`name`), et les appareils du catalogue avec leurs places. L'équipage "
        "posé remplace le précédent et oublie le plan. "
        '`If-Match: "v<version>"` porte la version lue ; version périmée : `412`. Reposer l\'équipage déjà '
        "posé rend `200` quelle que soit la version. `409 session_etat_incompatible` (avec `state`) une fois "
        "la cuisine lancée ; `409 cuisinier_hors_du_foyer` pour une personne qui n'est pas du foyer ; "
        "`422 equipage_invalide` pour une personne deux fois, un prénom blanc ou un appareil hors catalogue."
    ),
    response_model=Crew,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def set_cooking_crew(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    change: CrewChange,
) -> Crew:
    version = exige_une_version(request)
    cooks = [cook.model_dump(mode="json") for cook in change.cooks]
    appliances = [appliance.model_dump(mode="json") for appliance in change.appliances]
    result = await _set_crew(member, (session_id, version, Jsonb(cooks), Jsonb(appliances)))
    if result["status"] == "version_perimee":
        raise Probleme(
            412,
            "precondition_echouee",
            "L'équipage a changé depuis que tu l'as lu : relis-le avant de réessayer.",
            headers={"ETag": etag_de_version(result["version"])},
        )
    crew = await _crew(member, session_id)
    response.headers["ETag"] = etag_de_version(crew.version)
    return crew


async def _set_crew(member: MembreDuFoyer, parameters: tuple[Any, ...]) -> dict[str, Any]:
    curseur = member.personne.curseur
    await curseur.execute(SET_CREW, parameters)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    status = result["status"]
    if status in REFUSALS:
        raise REFUSALS[status]
    if status == "session_etat_incompatible":
        raise Probleme(
            409,
            "session_etat_incompatible",
            "La cuisine est lancée ou la session est close : l'équipage ne change plus.",
            extensions={"state": result["state"]},
        )
    if status not in {"ok", "version_perimee"}:
        msg = f"Statut inattendu de la base : {status}."
        raise RuntimeError(msg)
    return result
