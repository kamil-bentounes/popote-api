"""`/api/v1/cooking-sessions/{id}/crew`, `…/plans`, `…/plan-jobs` et `…/starts` : qui cuisine, avec quoi, le
calcul du plan, sa lecture et le lancement de la cuisine (spec Cuisiner § 10.1, § 10.2, § 10.4, K9, K10).

L'écran s'ouvre sur l'équipage de la session ; sans lui, sur celui de la dernière session du foyer, sans les
membres partis ; sans elle, sur la personne seule avec le four et les plaques. L'écriture appelle
`public.cuisiner_pose_l_equipage`, qui valide tout ; le corps n'est validé ici que pour le contrat.

La demande de plan met un travail en file, puis relit les entrées sous le verrou de la session qu'elle a
pris : un menu qu'aucun calcul ne planifierait est refusé, et le travail part avec la transaction annulée. Le
travail accepté est lancé une fois la transaction validée (`BackgroundTasks`) : lancé plus tôt, le travailleur
ne le verrait pas encore. La lecture qui le suit relance un travail resté en file ou dont le bail est échu :
le conteneur qui s'était endormi en plein calcul le termine ainsi.

Le plan se lit tel que le calcul l'a posé, sans relire les recettes : un instantané que l'équipage complète,
lu dans la même requête.

« C'est parti ! » relit les entrées et recalcule la version du plan qu'elles donnent : une recette corrigée
depuis la pose rend le plan périmé. La base compare cette version au plan lu et au plan courant, sous le
verrou de la session, puis copie le plan pour la cuisine.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Path, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.plan.bounds import Bounds
from popote_api.domain.plan.computation import (
    MissingDurations,
    MissingRecipes,
    check_before_queueing,
    missing_recipes,
    plan_version,
)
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
    MAX_COOKS,
    CookingPlan,
    Crew,
    CrewAppliance,
    CrewChange,
    CrewCook,
    CrewSource,
    CurrentPlan,
    Phrase,
    PlanBottleneck,
    PlanBounds,
    PlanCook,
    PlanExit,
    PlanJob,
    PlanRequest,
    PlanStep,
    PlanTimeline,
    SessionStart,
    StartedSession,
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
# La dernière créée ou lancée : une session créée plus tôt mais cuite après a l'équipage le plus récent.
LAST_SESSION: Final[LiteralString] = """
select c.session_id
  from public.cook_session_cook c
  join public.cook_session s on s.id = c.session_id
  left join public.user_profile p on p.id = c.person_id
 where p.id is not null or (c.person_id is null and c.display_name is not null)
 order by greatest(s.created_at, s.started_at) desc, s.id desc
 limit 1
"""
APPLIANCES: Final[LiteralString] = """
select a.code, coalesce(c.places, a.default_capacity) as places, c.available, c.out_since is not null as taken
  from public.appliance_catalog a
  left join public.cook_session_appliance c on c.session_id = %s and c.appliance_code = a.code
 order by a.code collate "C"
"""
SET_CREW: Final[LiteralString] = "select public.cuisiner_pose_l_equipage(%s, %s, %s, %s) as result"
EPOCH: Final[LiteralString] = "select inputs_epoch from public.cook_session where id = %s"
REQUEST_PLAN: Final[LiteralString] = "select public.cuisiner_demande_un_plan(%s, %s, %s) as result"
INPUTS: Final[LiteralString] = "select public.cuisiner_entrees_de_la_session(%s) as inputs"
START: Final[LiteralString] = "select public.cuisiner_lance_la_session(%s, %s, %s) as result"
# `locked_until` n'est posé que pendant le calcul : un bail échu est celui d'un calcul mort ou endormi.
JOB: Final[LiteralString] = """
select j.id, j.state, j.error_code, p.version as plan_version, j.preview_minutes as minutes_two,
       (j.state = 'queued' or j.locked_until <= now()) is true as to_start
  from public.cook_job j
  left join public.cook_plan p on p.id = j.result_plan_id
 where j.id = %s and j.session_id = %s
"""
# Les cuisiniers du calcul : les présents, plus un parti depuis la pose dont une étape porte le rang (un
# départ n'oublie pas le plan). Un membre parti du foyer n'est plus visible (RLS de `user_profile`) : anonyme.
# Le texte d'une étape se lit à jour, tel que la carte de la cuisine le copie au lancement (0710) : celui de
# sa première étape d'origine.
PLAN: Final[LiteralString] = """
select p.version, p.chain_gap, p.leave_min, p.finish_min, p.sequential_min, p.steps, p.phrases, p.bottleneck,
       p.bounds, p.no_plan_reason, public.maintenant() + make_interval(mins => p.finish_min) as finish_at,
       (select count(*) from public.cook_session_cook c
         where c.session_id = s.id and c.present and c.departed_at is null) as present_cooks,
       (select coalesce(jsonb_agg(jsonb_build_object(
                  'ref', c.rank,
                  'person_id', case when u.id is not null then c.person_id end,
                  'name', c.display_name) order by c.rank), '[]'::jsonb)
          from public.cook_session_cook c
          left join public.user_profile u on u.id = c.person_id
         where c.session_id = s.id
           and ((c.present and c.departed_at is null)
                or c.rank in (select (step ->> 'cook')::int from jsonb_array_elements(p.steps) step))
       ) as cooks,
       (select coalesce(jsonb_object_agg(step ->> 'id', rs.text), '{}'::jsonb)
          from jsonb_array_elements(p.steps) step
          join public.recipe_step rs
            on rs.recipe_id = split_part(step -> 'origin_step_ids' ->> 0, ':', 1)::uuid
           and rs.ordinal = split_part(step -> 'origin_step_ids' ->> 0, ':', 2)::int
         where step ->> 'label_code' is null
       ) as step_texts
  from public.cook_session s
  left join public.cook_plan p on p.id = s.current_plan_id
 where s.id = %s
"""
# L'issue « 5 minutes d'écart » : l'écart entre deux étapes enchaînées que le calcul retiendrait.
WIDER_CHAIN_GAP: Final = 5
# Le plan rend les noms de l'écran ; le calcul pose ceux de son domaine.
PHRASE_FIELDS: Final[dict[str, dict[str, str]]] = {
    "merged": {"recipes": "recipe_ids", "gesture": "gesture", "food": "food"},
    "oven_chain": {"recipes": "recipe_ids"},
    "during_cooking": {"cooking_recipe": "cooking_recipe_id", "working_recipe": "working_recipe_id"},
    "shared_work": {"cooks": "cook_refs", "minutes": "minutes"},
    "longest_first": {"recipe": "recipe_id"},
}
PHRASES: Final = TypeAdapter(list[Phrase])

NOT_FOUND: Final = Probleme(404, "session_introuvable", "Cette session n'existe pas.")
JOB_NOT_FOUND: Final = Probleme(404, "travail_introuvable", "Ce calcul de plan n'existe pas.")
PLAN_NOT_FOUND: Final = Probleme(
    404, "plan_introuvable", "Cette session n'a pas de plan à jour : demande-le."
)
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
    "prenom_deja_la": Probleme(
        422, "prenom_deja_la", "Ce prénom est déjà là : donne à l'invité un prénom à lui."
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
            available=row["code"] in DEFAULT_APPLIANCES
            if chosen_in is None
            # Pris en cuisine la dernière fois : une panne passe, le choix du plan était de l'allumer.
            else bool(row["available"]) or (source == "last_session" and row["taken"]),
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


@requests_router.put(
    "/{id}/crew",
    operation_id="set_cooking_crew",
    summary="Poser qui cuisine, avec quoi",
    description=(
        "Avant la cuisine (menu, courses ou prête) : un à quatre cuisiniers, un membre du foyer "
        "(`person_id`) ou un prénom (`name`), et les appareils du catalogue avec leurs places. L'équipage "
        "posé remplace le précédent et oublie le plan. "
        '`If-Match: "v<version>"` porte la version lue ; version périmée : `412`. Reposer l\'équipage déjà '
        "posé rend `200` quelle que soit la version. `Idempotency-Key` obligatoire. "
        "`409 session_etat_incompatible` (avec `state`) une fois "
        "la cuisine lancée ; `409 cuisinier_hors_du_foyer` pour une personne qui n'est pas du foyer ; "
        "`422 equipage_invalide` pour une personne deux fois, un prénom blanc ou un appareil hors "
        "catalogue ; `422 prenom_deja_la` pour un invité qui porte le prénom d'un autre cuisinier de "
        "l'équipage, membre ou invité (sans casse ni accents)."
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
    match result["status"]:
        case "ok":
            pass
        case "version_perimee":
            raise Probleme(
                412,
                "precondition_echouee",
                "L'équipage a changé depuis que tu l'as lu : relis-le avant de réessayer.",
                headers={"ETag": etag_de_version(result["version"])},
            )
        case "session_etat_incompatible":
            raise Probleme(
                409,
                "session_etat_incompatible",
                "La cuisine est lancée ou la session est close : l'équipage ne change plus.",
                extensions={"state": result["state"]},
            )
        case status:
            msg = f"Statut inattendu de la base : {status}."
            raise RuntimeError(msg)
    crew = await _crew(member, session_id)
    response.headers["ETag"] = etag_de_version(crew.version)
    return crew


async def _set_crew(member: MembreDuFoyer, parameters: tuple[Any, ...]) -> dict[str, Any]:
    """La réponse de `cuisiner_pose_l_equipage`, ses refus communs (`REFUSALS`) levés."""
    curseur = member.personne.curseur
    await curseur.execute(SET_CREW, parameters)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] in REFUSALS:
        raise REFUSALS[result["status"]]
    return result


async def _pose_the_crew_shown(member: MembreDuFoyer, session_id: UUID) -> None:
    """Un plan demandé sans équipage posé se calcule avec celui que montre `GET …/crew` : la demande le pose,
    comme l'aurait fait l'écran, dans sa transaction."""
    crew = await _crew(member, session_id)
    if crew.source == "session":
        return
    cooks = [
        {"person_id": str(cook.person_id)} if cook.person_id else {"name": cook.name} for cook in crew.cooks
    ]
    appliances = [appliance.model_dump(mode="json") for appliance in crew.appliances]
    result = await _set_crew(member, (session_id, crew.version, Jsonb(cooks), Jsonb(appliances)))
    if result["status"] == "version_perimee":
        raise _plan_refused({"status": "entrees_perimees"})
    if result["status"] != "ok":
        raise _plan_refused(result)


@requests_router.post(
    "/{id}/plans",
    operation_id="request_cooking_plan",
    summary="Demander le plan",
    description=(
        "Pendant les courses ou une fois la session prête : met en file le calcul du plan des entrées "
        "actuelles (menu, équipage) et rend `202` avec le travail et son adresse (`Location`), à relire "
        "jusqu'à `done`. Sans équipage posé, la demande pose d'abord celui que montre `GET …/crew`. "
        "Une demande pendant qu'un calcul des mêmes entrées est en file ou en cours rend ce "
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
    await _pose_the_crew_shown(member, session_id)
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
        "L'état du calcul, à relire chaque seconde ou deux jusqu'à `done` (avec `plan_version`, ou "
        "`minutes_two` pour le temps d'un menu proposé), `failed` (avec `error_code`) ou `superseded` (les "
        "entrées ont changé : redemander le plan, ou le menu). La lecture relance un calcul resté en file "
        "ou interrompu."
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


@router.get(
    "/{id}/plans/current",
    operation_id="get_cooking_plan",
    summary="Lire le plan",
    description=(
        "Le plan courant tel que le calcul l'a posé : une recette corrigée depuis n'y change rien. Les "
        "étapes portent le rang de leur cuisinier (`cook_ref`), que `cooks` nomme ; `finish_at` est l'heure "
        "de fin si la cuisine commence maintenant. Sans plan possible : `plan` nul, `no_plan_reason` et les "
        "`exits` que la session peut prendre. L'`ETag` porte `version`, sans `304` : `finish_at` avance. "
        "`404 plan_introuvable` quand le plan n'a pas été calculé depuis le dernier changement du menu ou de "
        "l'équipage."
    ),
    response_model=CookingPlan,
    responses={
        200: {"headers": {"ETag": {"description": "La version du plan.", "schema": {"type": "string"}}}},
        **reponses_erreur(403, 404, 422),
    },
)
async def get_cooking_plan(
    response: Response, member: PersonneDuFoyer, session_id: Annotated[UUID, Path(alias="id")]
) -> CookingPlan:
    curseur = member.personne.curseur
    await curseur.execute(PLAN, (session_id,))
    row = await curseur.fetchone()
    if row is None:
        raise NOT_FOUND
    if row["version"] is None:
        raise PLAN_NOT_FOUND
    # Pas de `304` : `finish_at` avance avec l'heure, et un prénom change sans changer la version.
    response.headers["ETag"] = f'"{row["version"]}"'
    if row["no_plan_reason"] is not None:
        exits: list[PlanExit] = []
        if row["present_cooks"] < MAX_COOKS:
            exits.append("add_cook")
        if row["chain_gap"] < WIDER_CHAIN_GAP:
            exits.append("gap_5")
        return CookingPlan(
            version=row["version"], plan=None, no_plan_reason=row["no_plan_reason"], exits=exits
        )
    return CookingPlan(version=row["version"], plan=_timeline(row), no_plan_reason=None, exits=[])


@requests_router.post(
    "/{id}/starts",
    operation_id="start_cooking_session",
    summary="« C'est parti ! »",
    description=(
        "Lance une session prête, à l'heure du serveur, sur le plan lu (`plan_version`) : la cuisine suit la "
        "copie de ce plan, qu'une recette corrigée ensuite ne change pas. Une session déjà lancée rend `200` "
        "et son état : deux téléphones qui lancent ensemble ne lancent qu'une fois. `409 "
        "session_etat_incompatible` (avec `state`) pour une session qui n'est pas prête ; `409 "
        "autre_session_en_cuisine` (avec l'`id` de celle qui est en cuisine, en pause ou à ranger) ; `409 "
        "plan_perime` quand le plan lu n'est plus le plan courant, ou que le menu, l'équipage ou une "
        "recette a changé depuis qu'il a été calculé ; `409 recette_introuvable` (avec les `recipe_ids` qui "
        "n'existent plus) ; `409 aucun_plan` quand aucun plan ne tient le menu."
    ),
    response_model=StartedSession,
    responses={
        200: {
            "headers": {"ETag": {"description": "La version de la session.", "schema": {"type": "string"}}}
        },
        **reponses_erreur(403, 404, 409, 422),
    },
)
async def start_cooking_session(
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    demand: SessionStart,
) -> StartedSession:
    curseur = member.personne.curseur
    await curseur.execute(INPUTS, (session_id,))
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    inputs: dict[str, Any] | None = row["inputs"]
    if inputs is None:
        raise NOT_FOUND
    await curseur.execute(START, (session_id, demand.plan_version, plan_version(inputs)))
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    if result["status"] not in {"ok", "replay"}:
        raise _start_refused(result, inputs)
    response.headers["ETag"] = etag_de_version(result["version"])
    return StartedSession(
        id=result["id"], version=result["version"], state=result["state"], started_at=result["started_at"]
    )


def _timeline(row: dict[str, Any]) -> PlanTimeline:
    return PlanTimeline(
        leave_min=row["leave_min"],
        finish_min=row["finish_min"],
        sequential_min=row["sequential_min"],
        finish_at=row["finish_at"],
        cooks=[PlanCook(**cook) for cook in row["cooks"]],
        steps=[
            PlanStep(
                step_id=step["id"],
                recipe_ids=step["recipe_ids"],
                label_code=step["label_code"],
                cook_ref=step["cook"],
                start_min=step["start"],
                duration_min=step["duration"],
                nature=step["nature"],
                appliance=step["appliance"],
                temperature=step["temperature"],
                text=row["step_texts"].get(step["id"]),
            )
            for step in row["steps"]
        ],
        phrases=PHRASES.validate_python(
            [
                {"code": phrase["code"]}
                | {name: phrase[key] for key, name in PHRASE_FIELDS[phrase["code"]].items()}
                for phrase in row["phrases"]
            ]
        ),
        bottleneck=None if row["bottleneck"] is None else PlanBottleneck(**row["bottleneck"]),
        bounds=PlanBounds(gap=row["leave_min"] - Bounds(**row["bounds"]).leave),
    )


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


def _start_refused(result: dict[str, Any], inputs: dict[str, Any]) -> Exception:
    match result["status"]:
        case "session_introuvable":
            # La session lue juste avant vient d'être supprimée.
            return NOT_FOUND
        case "session_etat_incompatible":
            return Probleme(
                409,
                "session_etat_incompatible",
                "Seule une session prête se lance.",
                extensions={"state": result["state"]},
            )
        case "autre_session_en_cuisine":
            return Probleme(
                409,
                "autre_session_en_cuisine",
                "Une autre session est déjà en cuisine : termine-la d'abord.",
                extensions={"id": result["id"]},
            )
        case "plan_perime":
            if gone := missing_recipes(inputs):
                return _unplannable(MissingRecipes(gone))
            return Probleme(
                409, "plan_perime", "Le menu, l'équipage ou une recette a changé depuis ce plan : relis-le."
            )
        case "aucun_plan":
            return Probleme(
                409, "aucun_plan", "Aucun plan ne tient ce menu : ajoute un cuisinier ou change le menu."
            )
        case status:
            return RuntimeError(f"Statut inattendu de la base : {status}.")
