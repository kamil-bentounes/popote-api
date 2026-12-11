"""`GET /api/v1/food-references` : chercher un aliment du référentiel par son nom, accents ignorés."""

from typing import Annotated, Final, LiteralString

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import reponses_erreur
from popote_api.schemas.food_references import FoodReferences
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/food-references", tags=["cuisiner"])

MAX_LIMIT: Final = 20

# `public.nom_comparable` ôte les accents mais garde les ligatures, que le référentiel écrit en deux lettres.
LIGATURES: Final = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE"})

# Chaque mot tapé est un début de mot (`:*`), et tous doivent se trouver ; l'expression cherchée est celle
# de l'index de 0263. La requête est bâtie des lexèmes, jamais du texte tapé ; un lexème garde parfois une
# apostrophe (`ex.fr/a'b`), d'où la règle de citation de `tsquery`. Des mots vides seuls ne donnent aucun
# lexème, donc une requête nulle, qui ne trouve rien.
SEARCH_FOOD: Final[LiteralString] = """
    with recherche as (
      select public.nom_comparable(%(q)s) as texte,
             (select string_agg('''' || replace(replace(lexeme, '\\', '\\\\'), '''', '''''') || ''':*', ' & ')
                from unnest(to_tsvector('french', public.nom_comparable(%(q)s))))::tsquery as requete
    )
    select f.id, f.name
      from public.food f, recherche r
     where to_tsvector('french', public.nom_comparable(f.name)) @@ r.requete
     order by starts_with(public.nom_comparable(f.name), r.texte) desc, char_length(f.name), f.name, f.id
     limit %(limit)s
"""


@router.get(
    "",
    operation_id="search_food_references",
    summary="Chercher un aliment du référentiel",
    description=(
        "Chaque mot tapé est un début de mot, et tous doivent se trouver ; accents, ligatures et casse ne "
        "comptent pas. Le nom qui commence par la recherche d'abord, puis le plus court. Des mots vides "
        "seuls (« de la ») ne trouvent rien. Gardé une heure par le navigateur (`private, max-age=3600`)."
    ),
    response_model=FoodReferences,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412, 422),
    },
)
async def search_food_references(
    request: Request,
    member: PersonneDuFoyer,
    q: Annotated[str, Query(min_length=2, max_length=80, description="Le nom cherché.")],
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Le nombre d'aliments rendus.")] = MAX_LIMIT,
) -> Response:
    cursor = member.personne.curseur
    await cursor.execute(SEARCH_FOOD, {"q": q.translate(LIGATURES), "limit": limit})
    body = FoodReferences.model_validate({"items": await cursor.fetchall()}).model_dump(mode="json")
    return repond_ou_304(
        request, etag_de_contenu(bytes(JSONResponse(body).body)), body, cache_control="private, max-age=3600"
    )
