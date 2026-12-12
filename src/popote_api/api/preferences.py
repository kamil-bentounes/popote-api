"""`/api/v1/me/preferences` et `/api/v1/me/device-preferences` : « Popote parle » et « Mains libres » (R7).

Contexte « personne » : les fonctions SQL (0292) lisent `auth.uid()` ; la route passe la session de la
requête, jamais l'identifiant de la personne. Une personne partie du foyer garde ces routes. La liste des clés
est dans la base : une clé inconnue est un `404`, levé avant que `RouteIdempotente` garde la réponse.
"""

from typing import Annotated, Final, LiteralString

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import DEFI_D_AUTHENTIFICATION, PAS_DE_SESSION, Probleme, reponses_erreur
from popote_api.schemas.preferences import (
    DevicePreferences,
    PersonPreferences,
    PreferenceChange,
    Preferences,
    PreferenceSet,
)
from popote_api.schemas.reglages import SettingsCards, SettingsPatch
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDeLaSession

router = APIRouter(prefix="/me", tags=["preferences"])
writing_router = APIRouter(prefix="/me", tags=["preferences"], route_class=RouteIdempotente)

READ: Final[LiteralString] = "select speak_replies, hands_free from public.mes_preferences(%s)"
SET_PERSON: Final[LiteralString] = "select etat, enabled from public.regle_ma_preference(%s, %s, %s)"
SET_DEVICE: Final[LiteralString] = (
    "select etat, enabled from public.regle_la_preference_de_l_appareil(%s, %s, %s)"
)

Key = Annotated[str, Path(pattern=r"^[a-z0-9_]{1,64}$", description="La préférence à régler.")]


@router.get(
    "/preferences",
    operation_id="get_my_preferences",
    summary="Mes préférences et celles de cet appareil",
    description=(
        "`device` est celle de la session qui fait la requête. Tout vaut `false` tant que rien n'est réglé."
    ),
    response_model=Preferences,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 412),
    },
)
async def read_my_preferences(request: Request, person: PersonneDeLaSession) -> Response:
    await person.curseur.execute(READ, (person.session,))
    row = await person.curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    body = Preferences(
        person=PersonPreferences(speak_replies=row["speak_replies"]),
        device=DevicePreferences(hands_free=row["hands_free"]),
    ).model_dump(mode="json")
    # L'`ETag` est celui des octets que `repond_ou_304` enverra : il change quand la représentation change.
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


async def _set_preference(
    request: Request, person: PersonneDeLaSession, query: LiteralString, key: str, enabled: bool
) -> PreferenceSet:
    await person.curseur.execute(query, (person.session, key, enabled))
    row = await person.curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    match row["etat"]:
        case "preference_inconnue":
            raise Probleme(404, "preference_introuvable", "Cette préférence n'existe pas.")
        case "session_inconnue":
            # Fermée entre la lecture de la session et le verrou : effacement ou déconnexion concurrente.
            raise Probleme(
                401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
            )
    # Aucune carte de « Réglages » ne montre une préférence : l'écriture n'en change aucune.
    patch = SettingsPatch(cards=SettingsCards(), server_now=request.app.state.horloge())
    return PreferenceSet(key=key, enabled=row["enabled"], patch=patch)


@writing_router.put(
    "/preferences/{key}",
    operation_id="set_my_preference",
    summary="Régler une de mes préférences",
    description="`key` : `speak_replies` (« Popote parle », sur tous mes appareils). Autre clé : `404`.",
    response_model=PreferenceSet,
    responses=reponses_erreur(401, 404, 422),
)
async def set_my_preference(
    request: Request, person: PersonneDeLaSession, key: Key, change: PreferenceChange
) -> PreferenceSet:
    return await _set_preference(request, person, SET_PERSON, key, change.enabled)


@writing_router.put(
    "/device-preferences/{key}",
    operation_id="set_my_device_preference",
    summary="Régler une préférence de cet appareil",
    description=(
        "`key` : `hands_free` (« Mains libres »). Vaut pour la session qui fait la requête et part avec elle "
        "à la déconnexion. Autre clé : `404`."
    ),
    response_model=PreferenceSet,
    responses=reponses_erreur(401, 404, 422),
)
async def set_my_device_preference(
    request: Request, person: PersonneDeLaSession, key: Key, change: PreferenceChange
) -> PreferenceSet:
    return await _set_preference(request, person, SET_DEVICE, key, change.enabled)
