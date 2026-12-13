"""`/api/v1/assistant` : le réglage de modèle du foyer (plan socle 0.5 IA, § 11), les services où ses
données peuvent partir (§ 13), les écrans que la palette propose sans modèle (I9a), la limite du foyer (P9) et
la dictée (socle 0.6, J1).

La liste fermée est celle de `llm-config.yaml` (`reglage.options`) : la route la vérifie avant d'écrire, la
base n'en connaît que la forme. Changer le réglage demande la preuve récente : il décide où partent les
données de tout le foyer. Comme toute écriture d'un connecté, chaque `PUT` exige `Idempotency-Key`
(spec § 3.5).
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Final
from uuid import uuid4

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter

from popote_api.api.threads import session_facts
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import Probleme, reponses_erreur
from popote_api.formats import Instant, Montant, jour_a_paris
from popote_api.ia import limite, reglage, routeur
from popote_api.ia.adaptateurs.base import Result
from popote_api.ia.assistant import Assistant
from popote_api.ia.llm_config import LlmConfig, PresetName
from popote_api.ia.outils.ecrans import Catalogue, Viewer
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.ia.transcription import WAV_MIME_TYPE, AudioTooLongError, UnreadableAudioError, read_dictation
from popote_api.ia.vocabulaire import household_vocabulary
from popote_api.infra.db import Curseur
from popote_api.schemas.assistant import (
    AssistantLimit,
    ChosenFirst,
    ChosenPreset,
    DataService,
    DataServices,
    DictationResting,
    ModelOption,
    ModelSettings,
    PresetOffer,
    ScreenOffer,
    Screens,
    TaskSetting,
    Transcription,
    TranscriptionUsage,
)
from popote_api.security.debit import limite_des_dictees
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.reauth import EXIGE_UNE_REAUTHENTIFICATION
from popote_api.security.session import MembreDuFoyer, PersonneDeLaSession, PersonneDuFoyer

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


DICTATION_TASK: Final = "transcrire"
CANNOT_HEAR: Final = "Écris-moi, je ne t'entends pas pour le moment."
_INSTANT: Final = TypeAdapter(Instant)


async def _dictation_limit(request: Request, member: PersonneDuFoyer) -> MembreDuFoyer:
    await limite_des_dictees(request, str(member.personne.id))
    return member


async def _require_popote_awake(cursor: Curseur) -> None:
    """Le verdict de P9, avant de lire le son : Popote au repos n'écoute pas."""
    reading = await limite.read(cursor)
    if reading.limit.available:
        return
    if reading.limit.back_at is None:
        raise Probleme(503, "assistant_indisponible", "L'assistant est en pause pour le moment.")
    raise Probleme(
        409,
        "popote_au_repos",
        "Popote se repose ; elle revient à l'heure dite.",
        extensions=reading.limit.model_dump(mode="json", include={"back_at"}),
    )


async def _not_served(cursor: Curseur, outcome: routeur.Outcome[Result]) -> Probleme:
    if (
        isinstance(outcome, routeur.Unavailable)
        and outcome.reason == routeur.UnavailableReason.LIMIT
        and outcome.back_at is not None
    ):
        # À l'horloge de la base, celle qui a fixé `back_at`.
        await cursor.execute(
            "select greatest(1, ceil(extract(epoch from %s - public.maintenant())))::bigint as seconds",
            (outcome.back_at,),
        )
        row = await cursor.fetchone()
        assert row is not None  # noqa: S101  # un select sans from rend toujours sa ligne
        return Probleme(
            429,
            "limite_assistant",
            CANNOT_HEAR,
            headers={"Retry-After": str(row["seconds"])},
            extensions={"back_at": _INSTANT.dump_python(outcome.back_at, mode="json")},
        )
    return Probleme(503, "dictee_indisponible", CANNOT_HEAR)


@router.post(
    "/transcriptions",
    operation_id="post_assistant_transcription",
    summary="Transcrire une dictée",
    description=(
        f"Le corps est le son lui-même, `{WAV_MIME_TYPE}` (PCM 16 bits, mono, de 8 à 48 kHz) : 60 s et 1 Mio "
        "au plus. Il est lu en mémoire et n'est jamais écrit, ni sur disque, ni au journal, ni dans une "
        "erreur ; seul le texte rendu est gardé 24 h avec la clé d'idempotence. Le modèle reçoit les "
        "aliments que le foyer note le plus, jamais un prénom. Un autre type : `415 type_non_supporte` ; "
        "plus de 1 Mio : `413 corps_trop_gros` ; plus de 60 s : `413 audio_trop_long` ; pas un WAV "
        "attendu, ou sans son : `422 audio_illisible`. 8 dictées par minute et par personne : au-delà, "
        "`429 trop_de_requetes`. "
        "Popote au repos (`GET /assistant/limite` en `rest`) : `409 popote_au_repos`, avec `back_at`. Les "
        "modèles de transcription à leur limite : `429 limite_assistant`, avec `Retry-After` et `back_at`. "
        "L'assistant en pause ou sans modèle : `503 assistant_indisponible` ; aucun modèle de transcription "
        "ne répond : `503 dictee_indisponible`. `403 aucun_foyer` sans foyer."
    ),
    response_model=Transcription,
    responses={
        409: {"model": DictationResting, "description": "Popote se repose (`popote_au_repos`)."},
        **reponses_erreur(400, 403, 413, 415, 422, 429, 503),
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {WAV_MIME_TYPE: {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def transcribe(
    request: Request, member: Annotated[MembreDuFoyer, Depends(_dictation_limit, scope="function")]
) -> Transcription:
    cursor = member.personne.curseur
    await _require_popote_awake(cursor)
    assistant: Assistant | None = request.app.state.assistant
    if assistant is None:
        raise Probleme(503, "assistant_indisponible", "L'assistant est en pause pour le moment.")
    max_seconds = assistant.config.tasks[DICTATION_TASK].max_audio_seconds
    assert max_seconds is not None  # noqa: S101  # la configuration refuse une tâche audio sans durée
    try:
        dictation = read_dictation(await request.body(), max_seconds)
    except AudioTooLongError:
        raise Probleme(413, "audio_trop_long", f"Une dictée dure {max_seconds} s au plus.") from None
    except UnreadableAudioError:
        raise Probleme(
            422, "audio_illisible", "Le son doit être un WAV PCM 16 bits mono, de 8 à 48 kHz."
        ) from None
    facts = await session_facts(member)
    names = tuple(name for name in (facts["name"], facts["other_name"]) if name is not None)
    vocabulary = await household_vocabulary(cursor, member.foyer, names)
    outcome = await assistant.dictation_router(request.app.state.base).transcribe(
        routeur.Request(
            graph="dictee",
            node=DICTATION_TASK,
            task=DICTATION_TASK,
            household_id=member.foyer,
            person_id=member.personne.id,
            turn_id=uuid4(),
            system="",
            messages=(),
            member_names=names,
        ),
        dictation.audio,
        dictation.mime_type,
        vocabulary,
    )
    if not isinstance(outcome, routeur.Served):
        raise await _not_served(cursor, outcome)
    return Transcription(
        text=outcome.value.text.strip(), usage=TranscriptionUsage(audio_seconds=dictation.seconds)
    )
