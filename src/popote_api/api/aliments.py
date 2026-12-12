"""`/api/v1/foods` : les aliments du foyer, et en apprendre un (plan « Aujourd'hui », P6).

Tout le foyer lit et apprend ses aliments. La liste se lit sous la RLS du foyer, par nom comparable (sans
casse, accents ni espaces en trop : l'index unique de 0124) ; `public.apprend_un_aliment` (0240) écrit sous
cet index.
"""

from decimal import Decimal
from typing import Annotated, Any, Final, LiteralString

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from psycopg import sql

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, REPONSE_304, etag_de_contenu, repond_ou_304
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.pagination import (
    Page,
    Parametres,
    Position,
    Tri,
    clause_apres,
    construit_page,
    lire_curseur,
    ordre,
    parametres_de_page,
)
from popote_api.schemas.aliments import FoodTaken, HouseholdFood, NewFood, aliment_de_la_ligne
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/foods", tags=["aujourdhui"])
routeur_de_l_apprentissage = APIRouter(prefix="/foods", tags=["aujourdhui"], route_class=RouteIdempotente)

TRI_DES_ALIMENTS: Final = Tri(nom="aliments", cle="nom", type_cle="texte")
LIT_LES_ALIMENTS: Final[LiteralString] = """
    select id, label, kcal_100g, protein_100g, unite, unite_g, source, public.nom_comparable(label) as nom
      from public.aliment
"""
APPREND: Final[LiteralString] = (
    "select public.apprend_un_aliment(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) as resultat"
)

ALIMENT_EXISTE: Final = "Un aliment du foyer porte déjà ce nom, avec d'autres valeurs."
IDENTIFIANT_PRIS: Final = "Cet identifiant est déjà pris."
DONNEES_INVALIDES: Final = "Certaines données ne sont pas valides."


@router.get(
    "",
    operation_id="list_foods",
    summary="Les aliments du foyer",
    description=(
        "Les aliments du foyer, par nom (sans casse ni accents), leurs valeurs pour 100 g. Tout le foyer lit "
        "tout. `403 aucun_foyer` sans foyer."
    ),
    response_model=Page[HouseholdFood],
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {"ETag": {"description": "Empreinte du contenu (fort).", "schema": {"type": "string"}}}
        },
        304: REPONSE_304,
        **reponses_erreur(400, 403, 412, 422),
    },
)
async def liste_les_aliments(
    request: Request, membre: PersonneDuFoyer, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Response:
    apres, parametres = clause_apres(TRI_DES_ALIMENTS, lire_curseur(TRI_DES_ALIMENTS, page.cursor))
    requete = sql.SQL("select * from ({lecture}) as aliments where {apres} order by {ordre} limit %s").format(
        lecture=sql.SQL(LIT_LES_ALIMENTS), apres=apres, ordre=ordre(TRI_DES_ALIMENTS)
    )
    curseur = membre.personne.curseur
    await curseur.execute(requete, (*parametres, page.limit + 1))
    lignes = await curseur.fetchall()
    positions = {ligne["id"]: Position(ligne["nom"], ligne["id"]) for ligne in lignes}
    aliments = construit_page(
        [aliment_de_la_ligne(ligne) for ligne in lignes],
        page.limit,
        TRI_DES_ALIMENTS,
        lambda aliment: positions[aliment.id],
    )
    corps = aliments.model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)


@routeur_de_l_apprentissage.post(
    "",
    operation_id="create_food",
    summary="Apprendre un aliment",
    description=(
        "Pour 100 g, ou pour une portion de `portion_g` grammes que le serveur ramène à 100 g (au dixième). "
        "Sans `portion_g`, l'aliment se compte au gramme (`unit: g`, `unit_g: 1`). Le même `id` renvoyé rend "
        "`200` et l'aliment, sans rien apprendre de plus ; un nom déjà pris dans le foyer (sans casse ni "
        "accents) rend `200` et l'aliment existant s'il a le même contenu (valeurs pour 100 g, unité et "
        "poids), sinon `409 aliment_existe` avec cet aliment. Un `id` déjà pris, ici pour un autre aliment "
        "ou dans un autre foyer, rend le même `409`. Pas de `Location` : un aliment se relit dans la liste."
    ),
    status_code=201,
    response_model=HouseholdFood,
    responses={
        200: {"description": "Le même `id` rejoué, ou un aliment du foyer au même nom et au même contenu."},
        201: {"description": "L'aliment est appris."},
        409: {
            "model": FoodTaken,
            "description": (
                "Nom déjà pris avec d'autres valeurs (`aliment_existe`, avec l'aliment), identifiant pris "
                "(`identifiant_deja_utilise`), ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def apprend_un_aliment(corps: NewFood, response: Response, membre: PersonneDuFoyer) -> HouseholdFood:
    valeurs = (corps.kcal, corps.protein_g, corps.carb_g, corps.fat_g, corps.fiber_g, corps.portion_g)
    curseur = membre.personne.curseur
    await curseur.execute(
        APPREND,
        (
            corps.id,
            corps.name,
            corps.basis,
            # Le nombre tel qu'il est écrit (0.2, jamais 0.200000000000000011) : la base calcule en `numeric`.
            *(None if valeur is None else Decimal(str(valeur)) for valeur in valeurs),
            corps.unit,
            corps.source,
        ),
    )
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    match resultat["status"]:
        case "ok":
            if not resultat["created"]:
                response.status_code = 200
            return aliment_de_la_ligne(resultat["food"])
        case "aliment_existe":
            existant = aliment_de_la_ligne(resultat["food"]).model_dump(mode="json")
            raise Probleme(409, "aliment_existe", ALIMENT_EXISTE, extensions={"food": existant})
        case "identifiant_deja_utilise":
            raise Probleme(409, "identifiant_deja_utilise", IDENTIFIANT_PRIS)
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case "donnees_invalides":
            # Le modèle refuse d'abord ; reste un blanc que Postgres compte comme tel et Python non.
            raise Probleme(422, "donnees_invalides", DONNEES_INVALIDES)
        case statut:
            msg = f"Statut inattendu de la base : {statut}."
            raise RuntimeError(msg)
