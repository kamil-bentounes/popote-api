"""`/api/v1/assistant` : le réglage de modèle du foyer (plan socle 0.5 IA, § 11), les services où ses
données peuvent partir (§ 13), les écrans que la palette propose sans modèle (I9a), la limite du foyer (P9) et
« Ce n'est pas ça » sous une réponse (évaluations, I14c), la dictée, la voix de Popote et la lecture d'une
étiquette (socle 0.6, J1, J2 et J7).

La liste fermée est celle de `llm-config.yaml` (`reglage.options`) : la route la vérifie avant d'écrire, la
base n'en connaît que la forme. Changer le réglage demande la preuve récente : il décide où partent les
données de tout le foyer. Comme toute écriture d'un connecté, chaque `PUT` exige `Idempotency-Key`
(spec § 3.5).
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import Annotated, Any, Final
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from popote_api.api.threads import session_facts
from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    exige_une_version,
    repond_ou_304,
)
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, not_yet_possible, reponses_erreur
from popote_api.formats import Instant, Montant, jour_a_paris
from popote_api.ia import etiquette, faits, fil, limite, reglage, routeur, suivi, voix
from popote_api.ia.assistant import Assistant
from popote_api.ia.faits import MAX_FACTS, FactObject
from popote_api.ia.llm_config import LlmConfig, PresetName
from popote_api.ia.outils.ecrans import Catalogue, Viewer
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.ia.transcription import WAV_MIME_TYPE, AudioTooLongError, UnreadableAudioError, read_dictation
from popote_api.ia.vocabulaire import household_vocabulary
from popote_api.infra.db import Curseur
from popote_api.infra.photos import read_photo_form
from popote_api.schemas.assistant import (
    AssistantLimit,
    ChosenFirst,
    ChosenPreset,
    DataService,
    DataServices,
    DictationResting,
    Fact,
    FactChange,
    Facts,
    Feedback,
    FeedbackRequest,
    LabelReading,
    ModelOption,
    ModelSettings,
    PresetOffer,
    ProblemeDuFait,
    ScreenOffer,
    Screens,
    TaskSetting,
    Transcription,
    TranscriptionUsage,
    VoiceRequest,
)
from popote_api.security.debit import limite_des_dictees, limite_des_etiquettes, limite_des_voix
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.reauth import EXIGE_UNE_REAUTHENTIFICATION
from popote_api.security.session import (
    MembreDuFoyer,
    PersonneConnectee,
    PersonneDeLaSession,
    PersonneDuFoyer,
    RouteSansTransaction,
)

router = APIRouter(prefix="/assistant", tags=["assistant"], route_class=RouteIdempotente)
# La voix n'a pas de clé d'idempotence : la rejouer redirait la même réponse, que le plafond du jour borne.
voice_router = APIRouter(prefix="/assistant", tags=["assistant"])
# Une lecture de photo n'a pas de clé d'idempotence : elle n'écrit rien, et les mêmes photos relues sortent
# du cache. Elle attend le modèle sans tenir de transaction, la session comprise.
reading_router = APIRouter(prefix="/assistant", tags=["assistant"], route_class=RouteSansTransaction)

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
                        may_train=option.trains,
                        human_review=option.human_review,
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
    return DataServices(services=data_services(request.app.state.llm_config))


def data_services(config: LlmConfig) -> list[DataService]:
    return [
        DataService(
            name=service.name,
            location=service.location,
            kept=service.keeps,
            may_train=service.trains,
            human_review=service.human_review,
            used_for=list(service.used_for),
        )
        for service in reglage.services(config)
    ]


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


_FACTS: Final = (
    "select f.id, f.version, f.portee, f.categorie, f.food_id, f.valeur, d.name as food_name, f.revoir_le"
    " from public.ia_fait f left join public.food d on d.id = f.food_id"
)
# Sous la session : la RLS ne montre que les faits `moi` de la personne et ceux de son foyer.
READ_FACTS: Final = _FACTS + " order by f.portee = 'foyer', f.modifie_le desc, f.id"
READ_FACT: Final = _FACTS + " where f.id = %s"
FOOD_EXISTS: Final = "select exists (select from public.food where id = %s) as found"
HELD: Final = "select public.ia_lit_le_fait(%s, %s, %s, %s) as result"
CORRECT: Final = "select issue from private.ia_corrige_un_fait(%s, %s, %s, %s, %s, %s)"
DELETE: Final = "select private.ia_supprime_un_fait(%s, %s, %s) as deleted"
FACT_NOT_FOUND: Final = "Ce fait n'existe pas ou n'est pas le tien."


def _fact(row: Mapping[str, Any]) -> Fact:
    return Fact(
        id=row["id"],
        version=row["version"],
        scope=row["portee"],
        category=row["categorie"],
        food_id=row["food_id"],
        value=row["valeur"],
        label=faits.label(row["categorie"], row["food_name"] or row["valeur"]),
        review_at=row["revoir_le"],
    )


async def _read_fact(cursor: Curseur, fact: UUID) -> Fact:
    await cursor.execute(READ_FACT, (fact,))
    row = await cursor.fetchone()
    if row is None:
        raise Probleme(404, "fait_introuvable", FACT_NOT_FOUND)
    return _fact(row)


def _stale(current: Fact) -> Probleme:
    return Probleme(
        412,
        "precondition_echouee",
        "Ce fait a changé depuis que tu l'as lu : relis-le avant de réessayer.",
        extensions={"current": current.model_dump(mode="json")},
    )


async def _corrected_object(cursor: Curseur, current: Fact, change: FactChange) -> FactObject:
    """L'objet que la base admettra : la base refuse le reste par une erreur, pas par une issue."""
    if current.category in faits.FOOD_CATEGORIES:
        if "value" in change.model_fields_set:
            raise Probleme(422, "objet_hors_categorie", "Un goût porte un aliment, pas une valeur.")
        if change.food_id is not None:
            await cursor.execute(FOOD_EXISTS, (change.food_id,))
            row = await cursor.fetchone()
            if row is None or not row["found"]:
                raise Probleme(
                    422, "aliment_introuvable", "Cet aliment n'est pas dans la table de référence."
                )
        return FactObject(food_id=change.food_id or current.food_id)
    if "food_id" in change.model_fields_set:
        raise Probleme(422, "objet_hors_categorie", "Seul un goût porte un aliment.")
    value = change.value or current.value
    if value not in faits.VALUES[current.category]:
        raise Probleme(422, "objet_hors_categorie", "Cette valeur n'est pas de la catégorie du fait.")
    return FactObject(valeur=value)


async def _refuse_a_full_or_held_target(
    cursor: Curseur, current: Fact, scope: str, fact_object: FactObject
) -> None:
    """La base refuserait par une erreur : le même fait déjà retenu dans la portée visée, ou un fait de plus
    dans une portée qui en tient 60."""
    await cursor.execute(HELD, (current.category, scope, fact_object.food_id, fact_object.valeur))
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("une lecture de l'assistant rend toujours une ligne")
    if row["result"]["known"]:
        raise Probleme(409, "fait_deja_retenu", "Ce fait est déjà retenu.")
    if scope != current.scope and row["result"]["held"] >= MAX_FACTS:
        raise Probleme(409, "faits_au_plafond", "Popote retient déjà 60 faits ici : retires-en un d'abord.")


@router.get(
    "/faits",
    operation_id="get_assistant_facts",
    summary="Ce que l'assistant retient",
    description=(
        "Les faits que la personne a validés : les siens (`moi`) et ceux du foyer, jamais les faits `moi` de "
        "l'autre membre. Chacun dit sa catégorie et son objet, fermés, et un libellé écrit par le serveur."
    ),
    response_model=Facts,
    responses=reponses_erreur(403),
)
async def read_facts(member: PersonneDuFoyer) -> Facts:
    cursor = member.personne.curseur
    await cursor.execute(READ_FACTS)
    return Facts(facts=[_fact(row) for row in await cursor.fetchall()])


@router.patch(
    "/faits/{id}",
    operation_id="patch_assistant_fact",
    summary="Corriger ou confirmer un fait",
    description=(
        "`application/merge-patch+json` et `If-Match: \"v<version>\"` : la portée, l'aliment d'un goût ou "
        "la valeur des autres catégories se changent, jamais la catégorie ; un corps vide confirme le fait. "
        "Toute correction repousse la revue d'un an. Un objet hors de la catégorie ou un aliment inconnu : "
        "`422`. La portée visée tient déjà 60 faits : `409 faits_au_plafond` ; le même fait y est : "
        "`409 fait_deja_retenu`. Un fait de l'autre membre ou inconnu : `404 fait_introuvable`. Sans "
        "`If-Match` : `428` ; version périmée : `412` avec le fait à jour."
    ),
    response_model=Fact,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        412: {"model": ProblemeDuFait, "description": "Le fait a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def correct_fact(request: Request, member: PersonneDuFoyer, id: UUID, body: FactChange) -> Fact:
    version = exige_une_version(request)
    cursor = member.personne.curseur
    current = await _read_fact(cursor, id)
    if current.version != version:
        raise _stale(current)
    fact_object = await _corrected_object(cursor, current, body)
    scope = body.scope or current.scope
    if (scope, fact_object) != (current.scope, FactObject(food_id=current.food_id, valeur=current.value)):
        await _refuse_a_full_or_held_target(cursor, current, scope, fact_object)
    async with request.app.state.base.connexion() as private:
        await private.execute(
            CORRECT,
            (
                member.foyer,
                member.personne.id,
                id,
                version,
                Jsonb(fact_object.model_dump(mode="json", exclude_none=True)),
                scope,
            ),
        )
        row = await private.fetchone()
    issue = None if row is None else row["issue"]
    if issue == "fait_introuvable":
        raise Probleme(404, "fait_introuvable", FACT_NOT_FOUND)
    if issue == "version_perimee":
        raise _stale(await _read_fact(cursor, id))
    if issue != "corrige":
        raise RuntimeError(f"issue inattendue de la base : {issue}")
    return await _read_fact(cursor, id)


@router.delete(
    "/faits/{id}",
    operation_id="delete_assistant_fact",
    summary="Oublier un fait",
    description="Un fait de l'autre membre ou inconnu : `404 fait_introuvable`.",
    status_code=204,
    responses=reponses_erreur(403, 404),
)
async def delete_fact(request: Request, member: PersonneDuFoyer, id: UUID) -> Response:
    async with request.app.state.base.connexion() as cursor:
        await cursor.execute(DELETE, (member.foyer, member.personne.id, id))
        row = await cursor.fetchone()
    if row is None or not row["deleted"]:
        raise Probleme(404, "fait_introuvable", FACT_NOT_FOUND)
    return Response(status_code=204)


FEEDBACK_TURN: Final = (
    "select t.texte, t.reponse from public.ia_tour t where t.fil_id = %s and t.id = %s and t.etat = 'fini'"
)
WITHDRAW_CONSENT: Final = "select private.ia_retire_mon_accord(%s, %s)"
NOTE_FEEDBACK: Final = (
    "select issue, phrase_gardee from private.ia_note_un_retour(%s, %s, %s, %s, %s, %s, %s, %s)"
)


async def _kept_phrase(member: MembreDuFoyer, body: FeedbackRequest) -> suivi.KeptPhrase | None:
    """Lue sous la RLS de la personne : le tour d'un autre n'a pas de phrase, et la base le refusera."""
    names = await session_facts(member)
    cursor = member.personne.curseur
    await cursor.execute(FEEDBACK_TURN, (body.thread_id, body.turn_id))
    turn = await cursor.fetchone()
    if turn is None or turn["texte"] is None:
        return None
    member_names = tuple(name for name in (names["name"], names["other_name"]) if name is not None)
    return suivi.kept_phrase(turn["texte"], turn["reponse"], member_names)


@router.post(
    "/retours",
    operation_id="post_assistant_feedback",
    summary="« Ce n'est pas ça »",
    description=(
        "Sous une réponse de Popote : une cause parmi quatre, et l'accord de garder la phrase pour "
        "apprendre. Le retour se garde sans texte, 90 jours. Avec l'accord, la phrase et la réponse sont "
        "gardées, les prénoms du foyer masqués, les adresses et les identifiants retirés : 30 jours au plus "
        "en base, puis dans le jeu privé d'évaluation, hors de la base ; le renvoyer sans accord les efface. "
        "Le même tour renvoyé change la cause et l'accord. Un tour de "
        "l'autre membre, en cours ou inconnu : `404 reponse_introuvable`."
    ),
    response_model=Feedback,
    responses=reponses_erreur(403, 404, 422),
)
async def note_feedback(request: Request, member: PersonneDuFoyer, body: FeedbackRequest) -> Feedback:
    kept = await _kept_phrase(member, body) if body.keep_phrase else None
    async with request.app.state.base.connexion() as cursor:
        await cursor.execute(
            NOTE_FEEDBACK,
            (
                member.foyer,
                member.personne.id,
                body.thread_id,
                body.turn_id,
                body.cause,
                body.keep_phrase,
                None if kept is None else kept.phrase,
                None if kept is None else kept.answer,
            ),
        )
        row = await cursor.fetchone()
    issue = None if row is None else row["issue"]
    if issue == "reponse_introuvable":
        raise Probleme(404, "reponse_introuvable", "Cette réponse n'existe pas.")
    if row is None or issue != "note":
        raise RuntimeError(f"issue inattendue de la base : {issue}")
    return Feedback(cause=body.cause, keep_phrase=body.keep_phrase, phrase_kept=row["phrase_gardee"])


@router.delete(
    "/retours/phrases",
    operation_id="delete_assistant_kept_phrases",
    summary="Retirer l'accord de garder ses phrases",
    description=(
        "D'un geste, pour toutes ses phrases gardées : l'accord passe à non sur chaque retour, les phrases "
        "encore en base sont effacées, et celles déjà sorties vers le jeu privé d'évaluation en sont "
        "retirées au prochain ménage, le lendemain au plus tard. Les retours restent, sans texte."
    ),
    status_code=204,
    responses=reponses_erreur(403),
)
async def withdraw_consent(request: Request, member: PersonneDuFoyer) -> Response:
    async with request.app.state.base.connexion() as cursor:
        await cursor.execute(WITHDRAW_CONSENT, (member.foyer, member.personne.id))
    return Response(status_code=204)


DICTATION_TASK: Final = "transcrire"
CANNOT_HEAR: Final = "Écris-moi, je ne t'entends pas pour le moment."
_INSTANT: Final = TypeAdapter(Instant)


async def _dictation_limit(request: Request, member: PersonneDuFoyer) -> MembreDuFoyer:
    await limite_des_dictees(request, str(member.personne.id))
    return member


async def require_popote_awake(cursor: Curseur) -> None:
    """Le verdict de P9, avant de lire le son ou la photo : Popote au repos n'écoute pas."""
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


async def not_served(
    cursor: Curseur, outcome: routeur.Unavailable | routeur.Declined | routeur.Restart, code: str, detail: str
) -> Probleme:
    """`429 limite_assistant` quand la chaîne entière se repose et dit jusqu'à quand,
    `503 pas_encore_possible` quand aucun maillon admis ne la sert ; `503 code` sinon."""
    if isinstance(outcome, routeur.Unavailable) and outcome.reason == routeur.UnavailableReason.IMPOSSIBLE:
        return not_yet_possible()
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
            detail,
            headers={"Retry-After": str(row["seconds"])},
            extensions={"back_at": _INSTANT.dump_python(outcome.back_at, mode="json")},
        )
    return Probleme(503, code, detail)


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
        "admis : `503 pas_encore_possible` ; aucun ne répond : `503 dictee_indisponible`. `403 aucun_foyer` "
        "sans foyer."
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
    await require_popote_awake(cursor)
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
        raise await not_served(cursor, outcome, "dictee_indisponible", CANNOT_HEAR)
    return Transcription(
        text=outcome.value.text.strip(), usage=TranscriptionUsage(audio_seconds=dictation.seconds)
    )


async def _voice_limit(request: Request, member: PersonneDuFoyer) -> MembreDuFoyer:
    await limite_des_voix(request, str(member.personne.id))
    return member


@voice_router.post(
    "/voix",
    operation_id="speak_assistant_turn",
    summary="La voix de Popote, en flux",
    description=(
        "Dit la réponse d'un tour fini, phrase par phrase. Rend `text/event-stream` : `phrases` "
        "(`sentences`, les phrases à dire, d'abord ; une phrase qui porte un montant devient « Je te "
        "l'affiche. »), `son` (`sentence`, son rang ; `pcm`, en base 64, du PCM 16 bits signé "
        "petit-boutiste, 24 kHz, mono), puis `fin` : `device_from`, le rang de la première phrase que "
        "l'appareil lit avec sa voix à lui (`null` si Popote a tout dit), et `reason` : `plafond` "
        "(8 réponses dites par jour et par foyer), `donnee_personnelle` (la phrase porte un prénom, un "
        "identifiant ou une adresse), `indisponible`, `panne` ou `delai`. Une phrase coupée en plein son se "
        "relit en entier. Que Popote ne puisse pas parler n'est jamais une erreur. 8 voix par minute et par "
        "personne : "
        "au-delà, `429 trop_de_requetes`. Un fil d'un autre, d'un autre foyer ou échu : "
        "`404 fil_introuvable` ; un tour absent ou pas fini : `404 tour_introuvable`. `403 aucun_foyer` "
        "sans foyer."
    ),
    response_model=None,
    responses={
        200: {
            "description": "Le flux de la voix.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **reponses_erreur(403, 404, 422, 429),
    },
)
async def speak(
    request: Request,
    member: Annotated[MembreDuFoyer, Depends(_voice_limit, scope="function")],
    body: VoiceRequest,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(
        "select 1 from public.ia_fil where id = %s and household_id = %s and expire_a > public.maintenant()",
        (body.thread_id, member.foyer),
    )
    if await cursor.fetchone() is None:
        raise fil.thread_not_found()
    await cursor.execute(
        "select reponse from public.ia_tour where fil_id = %s and id = %s and etat = 'fini'",
        (body.thread_id, body.turn_id),
    )
    turn = await cursor.fetchone()
    if turn is None:
        raise Probleme(404, "tour_introuvable", "Ce tour n'a pas de réponse à dire.")
    facts = await session_facts(member)
    names = tuple(name for name in (facts["name"], facts["other_name"]) if name is not None)
    base = request.app.state.base
    assistant: Assistant | None = request.app.state.assistant
    voice, sentence_seconds = None, 0.0
    # Sans maillon admis, l'appareil lit tout, sans compter la réponse au plafond du jour.
    if assistant is not None and assistant.config.admitted_chain(voix.SPEAKING_TASK):
        voice = voix.popote_voice(
            assistant.voice_router(base),
            routeur.Request(
                graph="voix",
                node=voix.SPEAKING_TASK,
                task=voix.SPEAKING_TASK,
                household_id=member.foyer,
                person_id=member.personne.id,
                turn_id=body.turn_id,
                system="",
                messages=(),
                member_names=names,
            ),
        )
        sentence_seconds = assistant.config.tasks[voix.SPEAKING_TASK].timeout_seconds
    return voix.VoiceStream(
        voix.Speech(
            sentences=voix.speakable_sentences(turn["reponse"]["segments"]),
            member_names=names,
            voice=voice,
            sentence_seconds=sentence_seconds,
            count_spoken_answer=partial(voix.count_spoken_answer, base, member.foyer),
        )
    )


CANNOT_READ: Final = "Je ne peux pas lire de photo maintenant. Écris-le, je le note."
UNREADABLE_LABEL: Final = "Je n'arrive pas à lire cette étiquette."
PHOTO_READER: Final = (
    "select p.household_id, nullif(btrim(p.display_name), '') as name,"
    " nullif(btrim(o.display_name), '') as other_name"
    " from public.user_profile p"
    " left join public.user_profile o on o.household_id = p.household_id and o.id <> p.id"
    " where p.id = auth.uid()"
)


async def _label_limit(request: Request, person: PersonneDeLaSession) -> PersonneConnectee:
    await limite_des_etiquettes(request, str(person.id))
    return person


@reading_router.post(
    "/etiquettes",
    operation_id="read_food_label",
    summary="Lire l'étiquette d'un produit",
    description=(
        "Un formulaire `multipart/form-data` : 1 à 3 parties `photo` (JPEG, PNG ou WEBP, 4 Mio chacune "
        "au plus), recto et verso d'un même emballage. Rend le produit à la forme de `POST /foods`, sans "
        "rien enregistrer : les valeurs viennent des seules cases du tableau nutritionnel (pour 100 g, ou "
        "pour une portion de poids imprimé), une valeur absente ou douteuse est nulle, et le texte de "
        "l'emballage n'est qu'une donnée. Le client l'envoie avec `source: label` une fois relue. Les "
        "photos ne sont gardées nulle part ; la lecture des mêmes photos l'est 10 minutes, servie sans "
        "rappeler de modèle. Sans clé d'idempotence. Un autre type : `415 type_non_supporte` ; plus de "
        "3 photos : `422 photos_trop_nombreuses` ; une photo illisible : `422 lecture_illisible` ; aucune "
        "valeur lisible : `422 etiquette_illisible`. 8 lectures par minute et par personne : au-delà, "
        "`429 trop_de_requetes`. Popote au repos : `409 popote_au_repos`, avec `back_at`. Les modèles de "
        "vision à leur limite : `429 limite_assistant`, avec `Retry-After` et `back_at`. L'assistant en "
        "pause ou sans modèle : `503 assistant_indisponible` ; aucun modèle admis pour les étiquettes : "
        "`503 pas_encore_possible` ; aucun ne répond : `503 lecture_indisponible`. `403 aucun_foyer` sans "
        "foyer."
    ),
    response_model=LabelReading,
    responses={
        409: {"model": DictationResting, "description": "Popote se repose (`popote_au_repos`)."},
        **reponses_erreur(400, 403, 413, 415, 422, 429, 503),
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["photo"],
                        "properties": {
                            "photo": {
                                "type": "array",
                                "items": {"type": "string", "format": "binary"},
                                "minItems": 1,
                                "maxItems": 3,
                            }
                        },
                    }
                }
            },
        }
    },
)
async def read_food_label(
    request: Request, person: Annotated[PersonneConnectee, Depends(_label_limit, scope="function")]
) -> LabelReading:
    base = request.app.state.base
    async with base.personne(person.id) as cursor:
        await cursor.execute(PHOTO_READER)
        reader = await cursor.fetchone()
        if reader is None:
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        await require_popote_awake(cursor)
    assistant: Assistant | None = request.app.state.assistant
    if assistant is None:
        raise Probleme(503, "assistant_indisponible", "L'assistant est en pause pour le moment.")
    photos = (await read_photo_form(request, frozenset())).photos
    outcome = await assistant.photo_router(base).structure(
        routeur.Request(
            graph=etiquette.TASK,
            node=etiquette.TASK,
            task=etiquette.TASK,
            household_id=reader["household_id"],
            person_id=person.id,
            turn_id=uuid4(),
            system=etiquette.PROMPT.read_text(encoding="utf-8"),
            messages=(etiquette.label_message(photos),),
            member_names=tuple(name for name in (reader["name"], reader["other_name"]) if name is not None),
        ),
        etiquette.LabelCells,
        etiquette.cache_input(photos),
    )
    if isinstance(outcome, routeur.Served):
        reading = etiquette.propose(outcome.value.value)
    elif isinstance(outcome, routeur.Declined):
        reading = None
    else:
        async with base.personne(person.id) as cursor:
            raise await not_served(cursor, outcome, "lecture_indisponible", CANNOT_READ)
    if reading is None:
        raise Probleme(422, "etiquette_illisible", UNREADABLE_LABEL)
    return reading
