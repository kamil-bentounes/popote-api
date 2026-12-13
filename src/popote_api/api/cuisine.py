"""`/api/v1/household/kitchen` : la cuisine du foyer, ses appareils et son complément (R5, G8a).

Contexte « foyer » : les fonctions SQL (0293) lisent `auth.uid()` et jugent la version sous le verrou du
foyer. L'`ETag` est cette version : elle change dès que ce que la cuisine rend change, nom du complément
compris. Une version périmée rend `412` avec la cuisine à jour. Chaque statut devient `Probleme` avant que
`RouteIdempotente` garde la réponse.
"""

from typing import Annotated, Any, Final, LiteralString

from fastapi import APIRouter, Path, Request, Response

from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.cuisine import (
    ApplianceChange,
    HouseholdKitchen,
    StaleKitchen,
    SupplementChange,
    UpdatedKitchen,
)
from popote_api.schemas.reglages import KitchenCard, SettingsCards, SettingsPatch, SupplementCard
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/household", tags=["kitchen"])
writing_router = APIRouter(prefix="/household", tags=["kitchen"], route_class=RouteIdempotente)

READ: Final[LiteralString] = "select public.ma_cuisine() as kitchen"
SET_APPLIANCE: Final[LiteralString] = "select etat, version from public.regle_un_appareil(%s, %s, %s, %s)"
SET_SUPPLEMENT: Final[LiteralString] = "select etat, version from public.regle_le_complement(%s, %s)"

REFUSALS: Final[dict[str, tuple[int, str]]] = {
    "appareil_inconnu": (404, "Cet appareil n'existe pas."),
    "produit_introuvable": (404, "Ce produit n'existe pas."),
    "complement_sans_proteines": (
        422,
        "Ce produit n'a pas de protéines : il ne peut pas être le complément.",
    ),
}

ETAG: Final[dict[str, Any]] = {
    "ETag": {"description": 'La version : `"v<version>"`.', "schema": {"type": "string"}}
}
WRITE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {"headers": ETAG},
    412: {"model": StaleKitchen, "description": "La cuisine a changé depuis sa lecture (`current`)."},
}

Code = Annotated[str, Path(pattern=r"^[a-z0-9_-]{1,64}$", description="L'appareil, un code du catalogue.")]


async def _kitchen(cursor: Curseur) -> HouseholdKitchen:
    await cursor.execute(READ)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if row["kitchen"] is None:
        # Parti du foyer entre la garde de la route et cette lecture.
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    return HouseholdKitchen.model_validate(row["kitchen"])


def _card(kitchen: HouseholdKitchen) -> KitchenCard:
    return KitchenCard(
        state="set" if kitchen.configured else "to_set",
        appliances=[appliance.code for appliance in kitchen.appliances if appliance.owned],
        supplement=SupplementCard(name=kitchen.supplement.name) if kitchen.supplement else None,
    )


async def _write(
    request: Request,
    response: Response,
    member: MembreDuFoyer,
    query: LiteralString,
    parameters: tuple[Any, ...],
) -> UpdatedKitchen:
    cursor = member.personne.curseur
    await cursor.execute(query, parameters)
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    status = row["etat"]
    if status == "aucun_foyer":
        raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
    if status in REFUSALS:
        code, detail = REFUSALS[status]
        raise Probleme(code, status, detail)
    kitchen = await _kitchen(cursor)
    if status == "version_perimee":
        raise Probleme(
            412,
            "precondition_echouee",
            "La cuisine a changé depuis que tu l'as lue : relis-la avant de réessayer.",
            headers={"ETag": etag_de_version(kitchen.version)},
            extensions={"current": kitchen.model_dump(mode="json")},
        )
    if status != "ok":
        msg = f"Statut inattendu de la cuisine : {status}"
        raise RuntimeError(msg)
    response.headers["ETag"] = etag_de_version(kitchen.version)
    patch = SettingsPatch(cards=SettingsCards(kitchen=_card(kitchen)), server_now=request.app.state.horloge())
    return UpdatedKitchen(**kitchen.model_dump(), patch=patch)


@router.get(
    "/kitchen",
    operation_id="get_household_kitchen",
    summary="La cuisine du foyer",
    description=(
        "Tout le catalogue des appareils, éteints compris ; tant que la cuisine n'est pas réglée "
        "(`configured: false`, version 0), le foyer a tout, à la capacité par défaut. "
        "L'`ETag` est la version."
    ),
    response_model=HouseholdKitchen,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={200: {"headers": ETAG}, 304: REPONSE_304, **reponses_erreur(400, 403, 412)},
)
async def read_household_kitchen(request: Request, member: PersonneDuFoyer) -> Response:
    kitchen = await _kitchen(member.personne.curseur)
    return repond_ou_304(request, etag_de_version(kitchen.version), kitchen.model_dump(mode="json"))


@writing_router.put(
    "/kitchen/appliances/{code}",
    operation_id="set_household_appliance",
    summary="Allumer, éteindre ou régler un appareil de la cuisine",
    description=(
        '`If-Match: "v<version>"`. Éteint : `capacity` absente. Allumé sans `capacity` : il garde la sienne, '
        "ou prend celle par défaut. Le premier réglage part de tout le catalogue. Une session déjà planifiée "
        "garde ses appareils. `404 appareil_inconnu` hors catalogue."
    ),
    dependencies=[EN_TETES_CONDITIONNELS],
    response_model=UpdatedKitchen,
    responses={**WRITE_RESPONSES, **reponses_erreur(400, 403, 404, 422, 428)},
)
async def set_household_appliance(
    request: Request, response: Response, member: PersonneDuFoyer, code: Code, change: ApplianceChange
) -> UpdatedKitchen:
    version = exige_une_version(request)
    return await _write(
        request, response, member, SET_APPLIANCE, (code, change.owned, change.capacity, version)
    )


@writing_router.put(
    "/kitchen/supplement",
    operation_id="set_household_supplement",
    summary="Choisir le complément protéiné du foyer",
    description=(
        '`If-Match: "v<version>"`. `food_id: null` : aucun complément. `404 produit_introuvable` pour un '
        "produit d'un autre foyer ou inconnu ; `422 complement_sans_proteines` pour un produit sans "
        "protéines."
    ),
    dependencies=[EN_TETES_CONDITIONNELS],
    response_model=UpdatedKitchen,
    responses={**WRITE_RESPONSES, **reponses_erreur(400, 403, 404, 422, 428)},
)
async def set_household_supplement(
    request: Request, response: Response, member: PersonneDuFoyer, change: SupplementChange
) -> UpdatedKitchen:
    version = exige_une_version(request)
    return await _write(request, response, member, SET_SUPPLEMENT, (change.food_id, version))
