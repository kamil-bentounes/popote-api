"""`/api/v1/foods` : les aliments du foyer, en apprendre un (plan « Aujourd'hui », P6), les corriger et les
retirer (« Nos produits », plan « Foyer et réglages », G8b).

Tout le foyer lit, apprend, corrige et retire ses aliments. La liste se lit sous la RLS du foyer, par nom
comparable (sans casse, accents ni espaces en trop : l'index unique de 0124) ; `public.apprend_un_aliment`
(0240) écrit sous cet index. `public.corrige_un_produit` et `public.retire_un_produit` (0293) prennent le
foyer, puis le produit sous verrou, et jugent la version : le produit d'un autre foyer est introuvable, comme
un inconnu. Ce qui est déjà noté (repas, habitudes) garde sa copie : retirer un produit n'y change rien.
"""

from decimal import Decimal
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from psycopg import sql
from psycopg.types.json import Jsonb

from popote_api.conditionnel import (
    EN_TETES_CONDITIONNELS,
    REPONSE_304,
    etag_de_contenu,
    etag_de_version,
    exige_une_version,
    repond_ou_304,
)
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.infra.db import Curseur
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
from popote_api.schemas.aliments import (
    EditableFood,
    FoodChange,
    FoodOutdated,
    FoodTaken,
    HouseholdFood,
    NewFood,
    aliment_de_la_ligne,
    produit_de_la_ligne,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/foods", tags=["aujourdhui"])
routeur_des_ecritures = APIRouter(prefix="/foods", tags=["aujourdhui"], route_class=RouteIdempotente)

TRI_DES_ALIMENTS: Final = Tri(nom="aliments", cle="nom", type_cle="texte")
LIT_LES_ALIMENTS: Final[LiteralString] = """
    select id, label, kcal_100g, protein_100g, unite, unite_g, source, version,
           public.nom_comparable(label) as nom
      from public.aliment
"""
LIT_UN_PRODUIT: Final[LiteralString] = LIT_LES_ALIMENTS + " where id = %s"
CORRIGE: Final[LiteralString] = "select etat from public.corrige_un_produit(%s, %s, %s)"
RETIRE: Final[LiteralString] = "select etat from public.retire_un_produit(%s, %s)"
APPREND: Final[LiteralString] = (
    "select public.apprend_un_aliment(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) as resultat"
)

ALIMENT_EXISTE: Final = "Un aliment du foyer porte déjà ce nom, avec d'autres valeurs."
IDENTIFIANT_PRIS: Final = "Cet identifiant est déjà pris."
DONNEES_INVALIDES: Final = "Certaines données ne sont pas valides."
PRODUIT_PERIME: Final = "Ce produit a changé depuis que tu l'as lu : relis-le avant de réessayer."
REFUS_DU_PRODUIT: Final = {
    "produit_introuvable": (404, "Ce produit n'existe pas."),
    "aliment_existe": (409, "Un autre produit du foyer porte déjà ce nom."),
    "produit_complement": (409, "C'est ton complément. Choisis-en un autre d'abord."),
    "complement_sans_proteines": (
        422,
        "C'est ton complément : ses protéines ne passent pas à 0. Choisis-en un autre d'abord.",
    ),
}


@router.get(
    "",
    operation_id="list_foods",
    summary="Les aliments du foyer",
    description=(
        "Les aliments du foyer, par nom (sans casse ni accents), leurs valeurs pour 100 g, leur `version` "
        "(pour les corriger ou les retirer) et s'ils peuvent être le complément. Tout le foyer lit tout. "
        "`403 aucun_foyer` sans foyer."
    ),
    response_model=Page[EditableFood],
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
        [produit_de_la_ligne(ligne) for ligne in lignes],
        page.limit,
        TRI_DES_ALIMENTS,
        lambda aliment: positions[aliment.id],
    )
    corps = aliments.model_dump(mode="json")
    return repond_ou_304(request, etag_de_contenu(bytes(JSONResponse(corps).body)), corps)


@routeur_des_ecritures.post(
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


@routeur_des_ecritures.patch(
    "/{id}",
    operation_id="update_food",
    summary="Corriger un produit",
    description=(
        "JSON Merge Patch, valeurs pour 100 g : une clé absente ne change rien, rien ne s'efface ; `unit` et "
        '`unit_g` vont ensemble. `If-Match: "v<version>"` ; version périmée : `412` avec le produit à jour. '
        "Tout le foyer corrige. `404 produit_introuvable` pour un produit d'un autre foyer ou inconnu ; "
        "`409 aliment_existe` pour un nom déjà pris ; `422 complement_sans_proteines` pour le complément "
        "ramené à 0 g de protéines."
    ),
    response_model=EditableFood,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {
                "ETag": {"description": "La nouvelle version du produit.", "schema": {"type": "string"}}
            }
        },
        412: {"model": FoodOutdated, "description": "Le produit a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 422, 428),
    },
)
async def corrige_un_produit(
    id: UUID, corps: FoodChange, request: Request, response: Response, membre: PersonneDuFoyer
) -> EditableFood:
    version = exige_une_version(request)
    curseur = membre.personne.curseur
    await _ecrit(curseur, id, CORRIGE, (id, Jsonb(corps.pour_la_base()), version))
    produit = await _relu(curseur, id)
    response.headers["ETag"] = etag_de_version(produit.version)
    return produit


@routeur_des_ecritures.delete(
    "/{id}",
    operation_id="delete_food",
    summary="Retirer un produit",
    description=(
        '`If-Match: "v<version>"` ; version périmée : `412` avec le produit à jour. Pas '
        "d'`Idempotency-Key` : un produit retiré n'existe plus (`404`). Le complément ne se retire pas "
        "(`409 produit_complement`) : en choisir un autre, ou aucun, d'abord. Les repas notés et les "
        "habitudes gardent leur copie."
    ),
    status_code=204,
    response_class=Response,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        204: {"description": "Le produit est retiré."},
        412: {"model": FoodOutdated, "description": "Le produit a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 409, 428),
    },
)
async def retire_un_produit(id: UUID, request: Request, membre: PersonneDuFoyer) -> Response:
    version = exige_une_version(request)
    await _ecrit(membre.personne.curseur, id, RETIRE, (id, version))
    return Response(status_code=204)


async def _ecrit(curseur: Curseur, id: UUID, ecriture: LiteralString, parametres: tuple[Any, ...]) -> None:
    """Appelle la fonction d'écriture du produit ; tout autre état que `ok` devient un `Probleme`."""
    await curseur.execute(ecriture, parametres)
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # une fonction `returns table` rend ici toujours une ligne
    match ligne["etat"]:
        case "ok":
            return
        case "version_perimee":
            courant = await _relu(curseur, id)
            raise Probleme(
                412,
                "precondition_echouee",
                PRODUIT_PERIME,
                headers={"ETag": etag_de_version(courant.version)},
                extensions={"current": courant.model_dump(mode="json")},
            )
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case etat if etat in REFUS_DU_PRODUIT:
            statut, detail = REFUS_DU_PRODUIT[etat]
            raise Probleme(statut, etat, detail)
        case etat:
            msg = f"État inattendu de la base : {etat}."
            raise RuntimeError(msg)


async def _relu(curseur: Curseur, id: UUID) -> EditableFood:
    """Le produit tel que la transaction le voit : la fonction vient de le trouver, sous verrou."""
    await curseur.execute(LIT_UN_PRODUIT, (id,))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # trouvé sous verrou par la fonction, dans cette transaction
    return produit_de_la_ligne(ligne)
