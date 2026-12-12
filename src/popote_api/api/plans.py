"""`/api/v1/cooking-sessions/{id}/crew`, `…/plans` et `…/plan-jobs` : qui cuisine, avec quoi, et le calcul du
plan (spec Cuisiner § 10.1, K9).

L'écran s'ouvre sur l'équipage de la session ; sans lui, sur celui de la dernière session du foyer, sans les
membres partis ; sans elle, sur la personne seule avec le four et les plaques. L'écriture appelle
`public.cuisiner_pose_l_equipage`, qui valide tout ; le corps n'est validé ici que pour le contrat.

La demande de plan met un travail en file, puis relit les entrées sous le verrou de la session qu'elle a
pris : un menu qu'aucun calcul ne planifierait est refusé, et le travail part avec la transaction annulée. Le
travail accepté est lancé une fois la transaction validée (`BackgroundTasks`) : lancé plus tôt, le travailleur
ne le verrait pas encore. La lecture qui le suit relance un travail resté en file ou dont le bail est échu :
le conteneur qui s'était endormi en plein calcul le termine ainsi.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Path, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.plan.computation import MissingDurations, MissingRecipes, check_before_queueing
from popote_api.domain.plan.scaling import (
    ApplianceTooSmall,
    DependencyCycle,
    MissingAppliance,
    PlanRefusal,
    PlanTooBig,
)
from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.plans import (
    Crew,
    CrewAppliance,
    CrewChange,
    CrewCook,
    CrewSource,
    CurrentPlan,
    PlanJob,
    PlanRequest,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"])
requests_router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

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
EPOCH: Final[LiteralString] = "select inputs_epoch from public.cook_session where id = %s"
REQUEST_PLAN: Final[LiteralString] = "select public.cuisiner_demande_un_plan(%s, %s, %s) as result"
INPUTS: Final[LiteralString] = "select public.cuisiner_entrees_de_la_session(%s) as inputs"
# `locked_until` n'est posé que pendant le calcul : un bail échu est celui d'un calcul mort ou endormi.
JOB: Final[LiteralString] = """
select j.id, j.state, j.error_code, p.version as plan_version,
       (j.state = 'queued' or j.locked_until <= now()) is true as to_start
  from public.cook_job j
  left join public.cook_plan p on p.id = j.result_plan_id
 where j.id = %s and j.session_id = %s
"""

NOT_FOUND: Final = Probleme(404, "session_introuvable", "Cette session n'existe pas.")
JOB_NOT_FOUND: Final = Probleme(404, "travail_introuvable", "Ce calcul de plan n'existe pas.")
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


@requests_router.post(
    "/{id}/plans",
    operation_id="request_cooking_plan",
    summary="Demander le plan",
    description=(
        "Pendant les courses ou une fois la session prête : met en file le calcul du plan des entrées "
        "actuelles (menu, équipage) et rend `202` avec le travail et son adresse (`Location`), à relire "
        "jusqu'à `done`. Une demande pendant qu'un calcul des mêmes entrées est en file ou en cours rend ce "
        "travail-là. Si le plan courant répond déjà aux entrées : `200` avec sa version, sans calcul. "
        "`409 session_etat_incompatible` (avec `state`) hors des courses et de la session prête ; "
        "`409 entrees_perimees` si le menu ou l'équipage change pendant la demande ; `409 identifiant_pris` "
        "pour un `job_id` qui désigne un autre travail. Un menu qu'aucun calcul ne planifierait est refusé "
        "sans travail, dans cet ordre : `409 recette_introuvable` (avec les `recipe_ids` qui n'existent "
        "plus), `422 plan_trop_gros` (avec `max_steps`), `409 appareil_manquant` "
        "(avec `appliance` et `recipe_ids`), `422 appareil_trop_petit` (avec `appliance`, `needed`, "
        "`places`), `422 dependance_en_boucle` (avec `recipe_id` et les `steps` du plan en boucle), puis "
        "`422 durees_manquantes` (avec `steps`, `{recipe_id, rank}` des étapes sans durée)."
    ),
    status_code=202,
    response_model=PlanJob,
    responses={
        200: {"model": CurrentPlan, "description": "Le plan courant répond déjà aux entrées."},
        202: {
            "description": "Le calcul est en file ou en cours.",
            "headers": {"Location": {"description": "Le travail, à relire.", "schema": {"type": "string"}}},
        },
        **reponses_erreur(403, 404, 409, 422),
    },
)
async def request_cooking_plan(
    request: Request,
    response: Response,
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    demand: PlanRequest,
) -> PlanJob | JSONResponse:
    curseur = member.personne.curseur
    await curseur.execute(EPOCH, (session_id,))
    session = await curseur.fetchone()
    if session is None:
        raise NOT_FOUND
    await curseur.execute(REQUEST_PLAN, (demand.job_id, session_id, session["inputs_epoch"]))
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    status = result["status"]
    if status == "plan_a_jour":
        return JSONResponse(CurrentPlan(plan_version=result["version"]).model_dump(mode="json"))
    if status not in {"ok", "replay"}:
        raise _plan_refused(result)
    # Rejouée, la demande rend son travail tel qu'il a été mis en file.
    if status == "ok":
        await _check_inputs(curseur, session_id)
    job = await _job(request, background, member, session_id, UUID(result["job"]["id"]))
    response.headers["Location"] = f"/api/v1/cooking-sessions/{session_id}/plan-jobs/{job.id}"
    return job


@router.get(
    "/{id}/plan-jobs/{job_id}",
    operation_id="get_cooking_plan_job",
    summary="Suivre le calcul du plan",
    description=(
        "L'état du calcul, à relire chaque seconde ou deux jusqu'à `done` (avec `plan_version`), `failed` "
        "(avec `error_code`) ou `superseded` (les entrées ont changé : redemander le plan). La lecture "
        "relance un calcul resté en file ou interrompu."
    ),
    response_model=PlanJob,
    responses=reponses_erreur(403, 404, 422),
)
async def get_cooking_plan_job(
    request: Request,
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    job_id: UUID,
) -> PlanJob:
    return await _job(request, background, member, session_id, job_id)


async def _job(
    request: Request, background: BackgroundTasks, member: MembreDuFoyer, session_id: UUID, job_id: UUID
) -> PlanJob:
    curseur = member.personne.curseur
    await curseur.execute(JOB, (job_id, session_id))
    row = await curseur.fetchone()
    if row is None:
        raise JOB_NOT_FOUND
    if row.pop("to_start"):
        background.add_task(request.app.state.plan_worker.start, job_id)
    return PlanJob(**row)


async def _check_inputs(curseur: Curseur, session_id: UUID) -> None:
    await curseur.execute(INPUTS, (session_id,))
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    try:
        check_before_queueing(row["inputs"])
    except PlanRefusal as refusal:
        raise _unplannable(refusal) from None


def _unplannable(refusal: PlanRefusal) -> Exception:
    match refusal:
        case MissingRecipes():
            return Probleme(
                409,
                "recette_introuvable",
                "Une recette du menu n'existe plus : retire-la du menu.",
                extensions={"recipe_ids": list(refusal.recipe_ids)},
            )
        case PlanTooBig():
            return Probleme(
                422,
                "plan_trop_gros",
                "Il y a trop de recettes pour un seul plan.",
                extensions={"max_steps": refusal.max_steps},
            )
        case MissingAppliance():
            return Probleme(
                409,
                "appareil_manquant",
                "Une recette demande un appareil éteint dans l'équipage.",
                extensions={"appliance": refusal.appliance, "recipe_ids": list(refusal.recipes)},
            )
        case ApplianceTooSmall():
            return Probleme(
                422,
                "appareil_trop_petit",
                "Un plat ne tient pas dans son appareil : ajoute des places ou baisse les parts.",
                extensions={
                    "appliance": refusal.appliance,
                    "needed": refusal.needed,
                    "places": refusal.places,
                },
            )
        case DependencyCycle():
            return Probleme(
                422,
                "dependance_en_boucle",
                "Des étapes de la recette s'attendent l'une l'autre.",
                extensions={"recipe_id": refusal.recipe, "steps": list(refusal.steps)},
            )
        case MissingDurations():
            return Probleme(
                422,
                "durees_manquantes",
                "Des étapes n'ont pas de durée.",
                extensions={"steps": [{"recipe_id": recipe, "rank": rank} for recipe, rank in refusal.steps]},
            )
        case _:
            return RuntimeError(f"Refus inattendu : {type(refusal).__name__}.")


def _plan_refused(result: dict[str, Any]) -> Exception:
    match result["status"]:
        case "session_introuvable":
            # La session lue juste avant vient d'être supprimée.
            return NOT_FOUND
        case "session_etat_incompatible":
            return Probleme(
                409,
                "session_etat_incompatible",
                "Le plan se demande pendant les courses ou une fois la session prête.",
                extensions={"state": result["state"]},
            )
        case "entrees_perimees":
            return Probleme(
                409, "entrees_perimees", "Le menu ou l'équipage vient de changer : redemande le plan."
            )
        case "identifiant_pris":
            return Probleme(
                409, "identifiant_pris", "Cet identifiant désigne un autre calcul : choisis-en un autre."
            )
        case status:
            return RuntimeError(f"Statut inattendu de la base : {status}.")
