"""`GET /api/v1/food-references` : chercher un aliment du référentiel par son nom, accents ignorés."""

import asyncio
from typing import Annotated, Final, LiteralString

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from popote_api.api.recipe_readings import FOODS
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood, recognize
from popote_api.domain.recipes.quantity import SURE_CONFIDENCE
from popote_api.errors import reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.food_references import FoodReferences
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/food-references", tags=["cuisiner"])

MAX_LIMIT: Final = 20

# `public.nom_comparable` ôte les accents mais garde les ligatures, que le référentiel écrit en deux lettres.
LIGATURES: Final = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE"})

# Chaque mot tapé est un début de mot (`:*`) ; un nom se trouve dès qu'il en a un, et ceux qui en ont le plus
# passent d'abord. L'expression cherchée est celle de l'index de 0263. La requête est bâtie des lexèmes,
# jamais du texte tapé ; un lexème garde parfois une apostrophe (`ex.fr/a'b`), d'où la règle de citation de
# `tsquery`. Des mots vides seuls ne donnent aucun lexème, donc une requête nulle, qui ne trouve rien.
# À nombre de mots égal, le nom qui commence par la recherche en mot entier (« Lait écrémé » pour « lait »)
# passe avant celui qui commence par un début de mot (« Laitue »), puis le plus court.
SEARCH_FOOD: Final[LiteralString] = """
    with recherche as (
      select public.nom_comparable(%(q)s) as texte,
             array(select ('''' || replace(replace(lexeme, '\\', '\\\\'), '''', '''''') || ''':*')::tsquery
                     from unnest(to_tsvector('french', public.nom_comparable(%(q)s)))) as mots
    ),
    trouves as (
      select f.id, f.name, public.nom_comparable(f.name) as nom,
             (select count(*) from unnest(r.mots) m
               where to_tsvector('french', public.nom_comparable(f.name)) @@ m) as mots_trouves
        from public.food f, recherche r
       where to_tsvector('french', public.nom_comparable(f.name))
             @@ (select string_agg(m::text, ' | ') from unnest(r.mots) m)::tsquery
    )
    select t.id, t.name
      from trouves t, recherche r
     order by t.mots_trouves desc,
              starts_with(t.nom, r.texte)
                and substr(t.nom, char_length(r.texte) + 1, 1) !~ '[[:alnum:]]' desc,
              starts_with(t.nom, r.texte) desc,
              char_length(t.name), t.name, t.id
     limit %(limit)s
"""
# Quelques millisecondes pour des milliers d'aliments, contre des centaines pour replier l'index.
FOODS_FINGERPRINT: Final[LiteralString] = """
    select coalesce(md5(string_agg(id::text || state || name, ',' order by id)), '') as fingerprint
      from public.food
"""


class RecognitionIndex:
    """Le référentiel plié pour la reconnaissance des lignes, gardé tant que `public.food` ne change pas.
    Le référentiel est le même pour tous les foyers : un index par application suffit."""

    def __init__(self) -> None:
        self._folded: tuple[str, FoodIndex] | None = None
        self._lock = asyncio.Lock()

    async def current(self, cursor: Curseur) -> FoodIndex:
        await cursor.execute(FOODS_FINGERPRINT)
        [row] = await cursor.fetchall()  # un agrégat rend toujours une ligne
        fingerprint: str = row["fingerprint"]
        # Une seule recherche replie l'index ; les autres l'attendent plutôt que de le replier aussi.
        async with self._lock:
            if self._folded is None or self._folded[0] != fingerprint:
                await cursor.execute(FOODS)
                foods = [IndexedFood(f["id"], f["name"], f["state"]) for f in await cursor.fetchall()]
                self._folded = (fingerprint, await asyncio.to_thread(FoodIndex, foods))
            return self._folded[1]


@router.get(
    "",
    operation_id="search_food_references",
    summary="Chercher un aliment du référentiel",
    description=(
        "Chaque mot tapé est un début de mot ; accents, ligatures et casse ne comptent pas. Les noms qui ont "
        "le plus de mots tapés d'abord ; à égalité, le nom qui commence par la recherche en mot entier, puis "
        "par un début de mot, puis le plus court. Avant eux, les aliments (trois au plus) que la lecture "
        "d'une recette rattacherait sans demander pour ce nom : « crème fraîche » trouve d'abord la crème de "
        "lait, « oeufs » l'oeuf cru. Des mots vides seuls (« de la ») ne trouvent rien. Gardé une heure par "
        "le navigateur (`private, max-age=3600`)."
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
    index: RecognitionIndex = request.app.state.recognition_index
    recognition = recognize(q, await index.current(cursor))
    candidates = [
        candidate
        for candidate in (() if recognition is None else recognition.candidates)
        if candidate.confidence >= SURE_CONFIDENCE
    ]
    recognized = [{"id": candidate.food_id, "name": candidate.name} for candidate in candidates]
    await cursor.execute(SEARCH_FOOD, {"q": q.translate(LIGATURES), "limit": limit})
    already = {candidate.food_id for candidate in candidates}
    found = [row for row in await cursor.fetchall() if row["id"] not in already]
    items = (recognized + found)[:limit]
    body = FoodReferences.model_validate({"items": items}).model_dump(mode="json")
    return repond_ou_304(
        request, etag_de_contenu(bytes(JSONResponse(body).body)), body, cache_control="private, max-age=3600"
    )
