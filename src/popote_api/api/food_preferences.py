"""« Ce que je mange » : `GET /api/v1/household/food-preferences`, `PUT /api/v1/me/food-preferences/{key}`,
`PUT /api/v1/me/allergies` et `DELETE /api/v1/me/allergies` (amendement n° 14).

Les allergies sont une donnée de santé : l'accord explicite accompagne chaque enregistrement, son retrait
les efface, et elles ne s'écrivent dans aucun journal. Les fonctions SQL (0350) lisent `auth.uid()` ; la route
passe la session de la requête, jamais l'identifiant de la personne. Chacun lit ce que dit son foyer, n'écrit
que le sien, et une personne partie règle encore le sien et retire encore son accord.
"""

from typing import Annotated, Any, Final, Literal, LiteralString
from urllib.parse import unquote

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import DEFI_D_AUTHENTIFICATION, PAS_DE_SESSION, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.food_preferences import (
    AllergiesDeclaration,
    HouseholdFoodPreferences,
    MemberFood,
    TasteChange,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDeLaSession, PersonneDuFoyer

router = APIRouter(tags=["food-preferences"])
writing_router = APIRouter(prefix="/me", tags=["food-preferences"], route_class=RouteIdempotente)

TASTES_PATH: Final = "/api/v1/me/food-preferences/"
ALLERGIES_PATH: Final = "/api/v1/me/allergies"

COLUMNS: Final = "member_id, first_name, is_me, vegetarian, more_protein, consented, allergens"
READ_HOUSEHOLD: Final[LiteralString] = f"select {COLUMNS} from public.ce_que_mange_le_foyer()"  # noqa: S608
READ_MINE: Final[LiteralString] = f"select {COLUMNS} from public.ce_que_je_mange()"  # noqa: S608
SET_TASTE: Final[LiteralString] = "select public.regle_mon_gout(%s, %s, %s) as etat"
SAVE_ALLERGIES: Final[LiteralString] = "select public.enregistre_mes_allergies(%s, %s, true) as etat"
WITHDRAW_ALLERGIES: Final[LiteralString] = "select public.retire_mes_allergies(%s) as etat"
KEPT_PUTS: Final[LiteralString] = (
    "select key, path from public.idempotency_key where person_id = auth.uid() and method = 'PUT'"
)
FORGET_KEPT: Final[LiteralString] = (
    "delete from public.idempotency_key where person_id = auth.uid() and key = any(%s)"
)

TasteKey = Annotated[Literal["vegetarian", "more_protein"], Path(description="Le goût à régler.")]


def _member(row: dict[str, Any]) -> MemberFood:
    return MemberFood.model_validate(
        {
            "member_id": row["member_id"],
            "first_name": row["first_name"],
            "is_me": row["is_me"],
            "vegetarian": row["vegetarian"],
            "more_protein": row["more_protein"],
            "allergies": {"consented": row["consented"], "allergens": row["allergens"]},
        }
    )


async def _mine(curseur: Curseur, etat: str) -> MemberFood:
    if etat == "session_inconnue":
        # Fermée entre la lecture de la session et le verrou : effacement ou déconnexion concurrente.
        raise Probleme(
            401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
        )
    await curseur.execute(READ_MINE)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours sa ligne
    return _member(row)


async def _state(curseur: Curseur) -> str:
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return str(row["etat"])


@router.get(
    "/household/food-preferences",
    operation_id="get_household_food_preferences",
    summary="Ce que mange chaque membre du foyer",
    description="Chacun voit ce que l'autre a dit, allergies comprises.",
    response_model=HouseholdFoodPreferences,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412),
    },
)
async def read_household_food_preferences(request: Request, member: PersonneDuFoyer) -> Response:
    curseur = member.personne.curseur
    await curseur.execute(READ_HOUSEHOLD)
    body = HouseholdFoodPreferences(members=[_member(row) for row in await curseur.fetchall()]).model_dump(
        mode="json"
    )
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(body).body)), body)


@writing_router.put(
    "/food-preferences/{key}",
    operation_id="set_my_taste",
    summary="Régler un de mes goûts",
    description="`key` : `vegetarian` ou `more_protein`. Rend ma ligne.",
    response_model=MemberFood,
    responses=reponses_erreur(401, 422),
)
async def set_my_taste(person: PersonneDeLaSession, key: TasteKey, change: TasteChange) -> MemberFood:
    await person.curseur.execute(SET_TASTE, (person.session, key, change.enabled))
    return await _mine(person.curseur, await _state(person.curseur))


@writing_router.put(
    "/allergies",
    operation_id="save_my_allergies",
    summary="Enregistrer mes allergies, avec mon accord",
    description=(
        "Remplace la liste et horodate l'accord. Sans `consent: true`, `422` et rien ne s'enregistre. "
        "Rend ma ligne."
    ),
    response_model=MemberFood,
    responses=reponses_erreur(401, 422),
)
async def save_my_allergies(person: PersonneDeLaSession, declaration: AllergiesDeclaration) -> MemberFood:
    allergens = [allergen.value for allergen in declaration.allergens]
    await person.curseur.execute(SAVE_ALLERGIES, (person.session, allergens))
    return await _mine(person.curseur, await _state(person.curseur))


@router.delete(
    "/me/allergies",
    operation_id="withdraw_my_allergies",
    summary="Retirer mon accord et effacer mes allergies",
    description=(
        "Efface aussi les réponses gardées pour un rejeu qui les portaient : une vieille clé rejouée après "
        "le retrait refait l'écriture. Rend ma ligne."
    ),
    response_model=MemberFood,
    responses=reponses_erreur(401),
)
async def withdraw_my_allergies(person: PersonneDeLaSession) -> MemberFood:
    curseur = person.curseur
    await curseur.execute(WITHDRAW_ALLERGIES, (person.session,))
    mine = await _mine(curseur, await _state(curseur))
    # Chaque réponse gardée d'une écriture de « Ce que je mange » porte ma ligne, donc mes allergies. Le
    # chemin gardé est brut : décodé, il se compare à celui que la route a servi, même écrit `%66ood-…`.
    await curseur.execute(KEPT_PUTS)
    carrying = [
        row["key"]
        for row in await curseur.fetchall()
        if (path := unquote(row["path"])) == ALLERGIES_PATH or path.startswith(TASTES_PATH)
    ]
    if carrying:
        await curseur.execute(FORGET_KEPT, (carrying,))
    return mine
