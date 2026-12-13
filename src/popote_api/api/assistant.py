"""`/api/v1/assistant` : le réglage de modèle du foyer (plan socle 0.5 IA, § 11), les services où ses
données peuvent partir (§ 13), les écrans que la palette propose sans modèle (I9a) et la limite du foyer (P9).

La liste fermée est celle de `llm-config.yaml` (`reglage.options`) : la route la vérifie avant d'écrire, la
base n'en connaît que la forme. Changer le réglage demande la preuve récente : il décide où partent les
données de tout le foyer. Comme toute écriture d'un connecté, chaque `PUT` exige `Idempotency-Key`
(spec § 3.5).
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.formats import Montant, jour_a_paris
from popote_api.ia import limite, reglage
from popote_api.ia.llm_config import LlmConfig, PresetName
from popote_api.ia.outils.ecrans import Catalogue, Viewer
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.infra.db import Curseur
from popote_api.schemas.assistant import (
    AssistantLimit,
    ChosenFirst,
    ChosenPreset,
    DataService,
    DataServices,
    ModelOption,
    ModelSettings,
    PresetOffer,
    ScreenOffer,
    Screens,
    TaskSetting,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.reauth import EXIGE_UNE_REAUTHENTIFICATION
from popote_api.security.session import PersonneDeLaSession, PersonneDuFoyer

router = APIRouter(prefix="/assistant", tags=["assistant"], route_class=RouteIdempotente)

READ_DESCRIPTION = (
    "Les coûts sont en euros au taux du jour, au centime supérieur. La liste ne montre que les tâches qui "
    "ont au moins un modèle admis par son évaluation."
)


def _euros(microusd: int, usd_per_eur: Decimal) -> Montant:
    return Montant(amount_cents=reglage.euro_cents(microusd, usd_per_eur), currency="EUR")


def _settings(config: LlmConfig, reading: reglage.HouseholdReading) -> ModelSettings:
    setting, usd_per_eur = reading.setting, reading.usd_per_eur
    tasks = []
    for task_name in config.chains:
        options = reglage.options(config, task_name)
        if not options:
            continue
        choice = setting.choice(config, task_name)
        first = choice.first if choice is not None else None
        tasks.append(
            TaskSetting(
                task=task_name,
                preset=setting.preset,
                first=first if any(option.link == first for option in options) else None,
                options=[
                    ModelOption(
                        id=option.link,
                        label=option.label,
                        where=option.location,
                        kept=option.keeps,
                        cost_hint_month=None
                        if option.month_microusd is None
                        else _euros(option.month_microusd, usd_per_eur),
                        free_per_day=option.free_per_day,
                        level="reduced" if option.reduced else "normal",
                    )
                    for option in options
                ],
            )
        )
    return ModelSettings(
        preset=setting.preset,
        presets=[
            PresetOffer(
                id=preset,
                cost_hint_month=_euros(reglage.preset_month_microusd(config, preset), usd_per_eur),
                available=reglage.affordable(config, preset, reading.cap_microusd),
            )
            for preset in PresetName
        ],
        tasks=tasks,
    )


async def _read(config: LlmConfig, cursor: Curseur) -> ModelSettings:
    return _settings(config, await reglage.read(cursor))


@router.get(
    "/modeles",
    operation_id="get_assistant_models",
    summary="Le réglage de modèle du foyer",
    description=READ_DESCRIPTION,
    response_model=ModelSettings,
    responses=reponses_erreur(403),
)
async def read_model_settings(request: Request, member: PersonneDuFoyer) -> ModelSettings:
    return await _read(request.app.state.llm_config, member.personne.curseur)


@router.put(
    "/modeles",
    operation_id="put_assistant_preset",
    summary="Choisir le préréglage du foyer",
    description=(
        "Le préréglage repart de ses propres modèles : les choix tâche par tâche sont effacés. Un préréglage "
        "dont le mois dépasse le plafond d'un foyer que fixe l'instance : `422 prereglage_trop_cher`. Chaque "
        f"changement s'écrit au journal du foyer. {READ_DESCRIPTION}"
    ),
    response_model=ModelSettings,
    responses=reponses_erreur(403, 422),
)
async def choose_preset(
    request: Request,
    body: ChosenPreset,
    member: PersonneDuFoyer,
    _proof: Annotated[None, EXIGE_UNE_REAUTHENTIFICATION],
) -> ModelSettings:
    config: LlmConfig = request.app.state.llm_config
    reading = await reglage.read(member.personne.curseur)
    if not reglage.affordable(config, body.preset, reading.cap_microusd):
        raise Probleme(422, "prereglage_trop_cher", "Ce préréglage dépasse le plafond d'un foyer.")
    await reglage.choose_preset(member.personne.curseur, body.preset)
    return await _read(config, member.personne.curseur)


@router.put(
    "/modeles/{task}",
    operation_id="put_assistant_task_model",
    summary="Choisir le modèle en tête d'une tâche",
    description=(
        "Un modèle hors de la liste de la tâche (non admis, sans la capacité, interdit pour ses données, "
        "inconnu) : `422 modele_hors_liste`. La chaîne de repli ne change pas. Chaque changement s'écrit au "
        f"journal du foyer. {READ_DESCRIPTION}"
    ),
    response_model=ModelSettings,
    responses=reponses_erreur(403, 404, 422),
)
async def choose_task_model(
    request: Request,
    task: Annotated[str, Path(max_length=63)],
    body: ChosenFirst,
    member: PersonneDuFoyer,
    _proof: Annotated[None, EXIGE_UNE_REAUTHENTIFICATION],
) -> ModelSettings:
    config: LlmConfig = request.app.state.llm_config
    if task not in config.chains:
        raise Probleme(404, "tache_introuvable", "Cette tâche n'existe pas.")
    if body.first is not None and all(option.link != body.first for option in reglage.options(config, task)):
        raise Probleme(422, "modele_hors_liste", "Ce modèle ne se propose pas pour cette tâche.")
    await reglage.choose_first(member.personne.curseur, task, body.first)
    return await _read(config, member.personne.curseur)


@router.get(
    "/services",
    operation_id="get_assistant_services",
    summary="Les services où les données de l'assistant peuvent partir",
    description=(
        "Lu de la configuration des modèles : chaque fournisseur ouvert, et les tâches qui peuvent l'appeler."
    ),
    response_model=DataServices,
)
async def read_data_services(request: Request) -> DataServices:
    return DataServices(
        services=[
            DataService(
                name=service.name,
                location=service.location,
                kept=service.keeps,
                may_train=service.trains,
                human_review=service.human_review,
                used_for=list(service.used_for),
            )
            for service in reglage.services(request.app.state.llm_config)
        ]
    )


@router.get(
    "/limite",
    operation_id="get_assistant_limit",
    summary="La limite de l'assistant du foyer",
    description=(
        "La même pour les deux membres du foyer. `normal` : Popote répond à son niveau ; `reduced` : un "
        "plafond payant atteint ou un maillon fermé, un maillon plus léger répond ; `rest` : plus aucun ne "
        "peut, un tour rend `429 limite_assistant` jusqu'à `back_at`, ou `503` sans heure connue. Les restes "
        "du jour et du mois sont ceux du plafond payant. Non mis en cache ; `ETag` pour les lectures "
        "conditionnelles. `403 aucun_foyer` sans foyer."
    ),
    response_model=AssistantLimit,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def read_limit(request: Request, member: PersonneDuFoyer) -> Response:
    reading = await limite.read(member.personne.curseur)
    body = reading.limit.model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


async def _viewer(cursor: Curseur) -> Viewer:
    """Ce que la personne peut ouvrir : son foyer, son rôle, l'autre membre (un foyer en a deux au plus)."""
    await cursor.execute(
        "select p.household_id, p.role = 'owner' as is_owner,"
        " (select o.id from public.user_profile o where o.household_id = p.household_id and o.id <> p.id)"
        " as other_member"
        " from public.user_profile p where p.id = auth.uid()"
    )
    row = await cursor.fetchone()
    if row is None:
        return Viewer(household=None, is_owner=False, other_member=None)
    return Viewer(household=row["household_id"], is_owner=row["is_owner"], other_member=row["other_member"])


@router.get(
    "/ecrans",
    operation_id="get_assistant_screens",
    summary="Les écrans que la personne peut ouvrir",
    description=(
        "Sans modèle : les écrans ouverts à la personne dont un nom contient la demande ou commence par ce "
        "qu'elle a tapé, tous sans `q`, dans l'ordre du catalogue. Une personne sans foyer a les siens."
    ),
    response_model=Screens,
    responses=reponses_erreur(422),
)
async def search_screens(
    request: Request,
    person: PersonneDeLaSession,
    q: Annotated[str, Query(max_length=200, description="Ce que la personne a tapé.")] = "",
) -> Screens:
    catalogue: Catalogue = request.app.state.catalogue
    viewer = await _viewer(person.curseur)
    today = jour_a_paris(datetime.now(UTC))
    return Screens(
        screens=[
            ScreenOffer(
                id=ScreenId(screen.id), title=screen.title, params=screen.settle_params({}, viewer, today)
            )
            for screen in catalogue.search(q, viewer)
        ]
    )
