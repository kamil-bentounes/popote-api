"""Les gestes sur une ligne de la liste de courses (spec Cuisiner § 9.2).

`PUT /api/v1/shopping-lines/{line_key}/taken` coche : la base pose la quantité prise, range l'article et dit
les sessions devenues prêtes (`public.cuisiner_coche`, 0374). `DELETE` décoche : la base sort l'article du
placard, sans jamais en retirer plus qu'il n'en reste (`public.cuisiner_decoche`, 0375). Un geste pose un
état, il n'a pas de clé d'idempotence : le rejouer rend `already_done`. La réponse porte la liste, que l'écran
affiche sans la relire.
"""

from typing import Annotated, Any, Final, LiteralString

from fastapi import APIRouter, Path, Request, Response
from psycopg.types.json import Jsonb

from popote_api.api.shopping_list import read_shopping_list
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.schemas.shopping_list import (
    LINE_KEY_PATTERN,
    CheckedLine,
    StaleLine,
    TakenChange,
    UncheckedLine,
)
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/shopping-lines", tags=["cuisiner"])

CHECK: Final[LiteralString] = "select public.cuisiner_coche(%s, %s, %s) as result"
UNCHECK: Final[LiteralString] = "select public.cuisiner_decoche(%s, %s) as result"

LineKey = Annotated[str, Path(pattern=LINE_KEY_PATTERN, description="La `line_key` lue sur la liste.")]


@router.put(
    "/{line_key}/taken",
    operation_id="check_shopping_line",
    summary="Cocher une ligne de la liste",
    description=(
        "La quantité prise est celle que la personne avait sous les yeux ; l'article entre au placard au "
        "lieu que dit son rayon (l'entretien et l'hygiène n'y entrent pas). "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Recocher de la même quantité rend `200` `already_done` quelle que soit la version ; une autre "
        "quantité, une version périmée ou une ligne qui n'est plus sur la liste : `409 ligne_changee` "
        "avec la liste à jour."
    ),
    response_model=CheckedLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La version de la ligne.", "schema": {"type": "string"}}}},
        409: {"model": StaleLine, "description": "La ligne a changé (`shopping_list`)."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def check_shopping_line(
    request: Request, response: Response, member: PersonneDuFoyer, line_key: LineKey, change: TakenChange
) -> CheckedLine:
    taken = [quantity.model_dump() for quantity in change.taken]
    result = await _gesture(member, CHECK, (line_key, Jsonb(taken), exige_une_version(request)))
    response.headers["ETag"] = etag_de_version(result["version"])
    return CheckedLine(
        outcome="checked" if result["status"] == "ok" else "already_done",
        ready_sessions=result.get("ready", []),
        shopping_list=await read_shopping_list(member),
    )


@router.delete(
    "/{line_key}/taken",
    operation_id="uncheck_shopping_line",
    summary="Décocher une ligne de la liste",
    description=(
        "Défait la coche : chaque quantité prise sort du placard, sans jamais en retirer plus qu'il n'en "
        "reste (l'entrée de la ligne d'abord, puis les autres du même aliment, des plus récentes aux plus "
        "anciennes). `removed` dit ce qui est sorti, `kept` ce que le placard n'avait plus. N'importe qui du "
        "foyer décoche. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste. Une ligne qui n\'est pas '
        "cochée rend `200` `already_done` quelle que soit la version ; une version périmée ou une ligne qui "
        "n'est plus sur la liste : `409 ligne_changee` avec la liste à jour."
    ),
    response_model=UncheckedLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La version de la ligne.", "schema": {"type": "string"}}}},
        409: {"model": StaleLine, "description": "La ligne a changé (`shopping_list`)."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def uncheck_shopping_line(
    request: Request, response: Response, member: PersonneDuFoyer, line_key: LineKey
) -> UncheckedLine:
    result = await _gesture(member, UNCHECK, (line_key, exige_une_version(request)))
    response.headers["ETag"] = etag_de_version(result["version"])
    return UncheckedLine(
        outcome="unchecked" if result["status"] == "ok" else "already_done",
        removed=result.get("removed", []),
        kept=result.get("kept", []),
        shopping_list=await read_shopping_list(member),
    )


async def _gesture(member: MembreDuFoyer, query: LiteralString, params: tuple[object, ...]) -> dict[str, Any]:
    """Joue le geste en base ; rend son résultat s'il a eu lieu (`ok`) ou l'était déjà (`already_done`)."""
    curseur = member.personne.curseur
    await curseur.execute(query, params)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok" | "already_done":
            return result
        case "ligne_changee":
            shopping_list = await read_shopping_list(member)
            raise Probleme(
                409,
                "ligne_changee",
                "Cette ligne a changé depuis que tu as lu la liste : voici la liste à jour.",
                extensions={"shopping_list": shopping_list.model_dump(mode="json", by_alias=True)},
            )
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case status:
            msg = f"Statut inattendu de la base : {status}."
            raise RuntimeError(msg)
