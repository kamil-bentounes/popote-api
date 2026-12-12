"""`/api/v1/me/habits` : les habitudes de la personne, et en enregistrer une (plan « Aujourd'hui », P6).

Une habitude est à la personne : la RLS de `habit` (0241) ne lui montre que les siennes, et la lecture le
redit. `public.enregistre_une_habitude` (0241) juge chaque ligne selon son aliment et rend un statut ; la
route en fait un `422` qui pointe la ligne en cause, ou un `409`, avant que `RouteIdempotente` garde la
réponse.
"""

from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from fastapi.exceptions import RequestValidationError
from psycopg import sql

from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, ValeurRefusee, reponses_erreur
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
from popote_api.schemas.habitudes import Habit, HabitTaken, NewHabit, habitude_de_la_ligne
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me/habits", tags=["aujourdhui"])
routeur_de_l_enregistrement = APIRouter(
    prefix="/me/habits", tags=["aujourdhui"], route_class=RouteIdempotente
)

# La plus récente d'abord : reprise en dernier, ou à défaut enregistrée en dernier.
TRI_DES_HABITUDES: Final = Tri(nom="habitudes", cle="recente", type_cle="instant", descendant=True)
# Une ligne est disponible tant que son aliment existe avec l'unité et le poids de l'instantané (le mode suit
# l'unité) : un pot devenu gramme ne se relit jamais « 2 g ». Le nom et les valeurs peuvent changer.
LIT_LES_HABITUDES: Final[LiteralString] = """
    select h.id, h.name, h.last_used_at, coalesce(h.last_used_at, h.created_at) as recente,
           (select jsonb_agg(jsonb_build_object(
                     'food_id', i.food_id, 'name', i.name, 'mode', i.mode, 'unit_label', i.unit_label,
                     'usual_quantity', i.usual_quantity,
                     'available', a.id is not null and a.unite = i.unit_label and a.unite_g = i.unit_g)
                   order by i.position)
              from public.habit_item i
              left join public.aliment a on a.id = i.food_id
             where i.habit_id = h.id) as items
      from public.habit h
     where h.person_id = (select auth.uid())
"""
ENREGISTRE: Final[LiteralString] = "select public.enregistre_une_habitude(%s, %s, %s, %s) as resultat"

HABITUDE_EXISTE: Final = "Vous avez déjà une habitude de ce nom, avec d'autres lignes."
IDENTIFIANT_PRIS: Final = "Cet identifiant est déjà pris."
DONNEES_INVALIDES: Final = "Certaines données ne sont pas valides."
ALIMENT_INCONNU: Final = "Cet aliment n'est pas un aliment du foyer."
QUANTITE_HORS_DOMAINE: Final = (
    "Pour cet aliment : au gramme, un multiple de 5 de 5 à 200 ; à la pièce, de 1 à 20, 5 kg au plus."
)
ENERGIE_HORS_DOMAINE: Final = "Plus de 10 000 kcal en tout."


@router.get(
    "",
    operation_id="list_my_habits",
    summary="Mes habitudes",
    description=(
        "Les habitudes de la personne, la plus récemment reprise (ou enregistrée) d'abord ; l'autre membre "
        "du foyer n'en lit aucune. Une ligne garde l'aliment tel qu'il était à l'enregistrement ; "
        "`available` "
        "est faux quand il a été retiré, ou qu'il a changé d'unité ou de poids. `403 aucun_foyer` sans foyer."
    ),
    response_model=Page[Habit],
    responses=reponses_erreur(400, 403, 422),
)
async def liste_mes_habitudes(
    membre: PersonneDuFoyer, page: Annotated[Parametres, Depends(parametres_de_page)]
) -> Page[Habit]:
    apres, parametres = clause_apres(TRI_DES_HABITUDES, lire_curseur(TRI_DES_HABITUDES, page.cursor))
    requete = sql.SQL(
        "select * from ({lecture}) as habitudes where {apres} order by {ordre} limit %s"
    ).format(lecture=sql.SQL(LIT_LES_HABITUDES), apres=apres, ordre=ordre(TRI_DES_HABITUDES))
    curseur = membre.personne.curseur
    await curseur.execute(requete, (*parametres, page.limit + 1))
    lignes = await curseur.fetchall()
    positions = {ligne["id"]: Position(ligne["recente"], ligne["id"]) for ligne in lignes}
    return construit_page(
        [habitude_de_la_ligne(ligne) for ligne in lignes],
        page.limit,
        TRI_DES_HABITUDES,
        lambda habitude: positions[habitude.id],
    )


@routeur_de_l_enregistrement.post(
    "",
    operation_id="create_my_habit",
    summary="Enregistrer une habitude",
    description=(
        "De 1 à 6 lignes, chacune un aliment du foyer et sa quantité habituelle, dans l'unité de l'aliment : "
        "au gramme, un multiple de 5 de 5 à 200 ; à la pièce, de 1 à 20 (5 kg au plus) ; 10 000 kcal au plus "
        "en tout. Une ligne refusée par la base rend un `422` qui la pointe (`/items/<rang>/food_id` ou "
        "`/usual_quantity`), le total trop lourd pointe `/items`. Le même `id` renvoyé rend `200` et "
        "l'habitude, sans rien enregistrer de plus ; un nom déjà pris par la personne (sans casse ni "
        "accents) rend `200` et l'existante si elle a les mêmes lignes, sinon `409 habitude_existe` avec "
        "elle. Un `id` déjà pris, ici ou par quelqu'un d'autre, rend `409 identifiant_deja_utilise`. Pas de "
        "`Location` : "
        "une habitude se relit dans la liste."
    ),
    status_code=201,
    response_model=Habit,
    responses={
        200: {"description": "Le même `id` rejoué, ou une habitude au même nom et aux mêmes lignes."},
        201: {"description": "L'habitude est enregistrée."},
        409: {
            "model": HabitTaken,
            "description": (
                "Nom déjà pris avec d'autres lignes (`habitude_existe`, avec l'habitude), identifiant pris "
                "(`identifiant_deja_utilise`), ou un envoi en cours (`requete_en_cours`)."
            ),
        },
        **reponses_erreur(403, 422),
    },
)
async def enregistre_une_habitude(corps: NewHabit, response: Response, membre: PersonneDuFoyer) -> Habit:
    curseur = membre.personne.curseur
    await curseur.execute(
        ENREGISTRE,
        (
            corps.id,
            corps.name,
            [ligne.food_id for ligne in corps.items],
            [ligne.usual_quantity for ligne in corps.items],
        ),
    )
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    match resultat["status"]:
        case "ok":
            if not resultat["created"]:
                response.status_code = 200
            return await _lit_l_habitude(curseur, resultat["habit_id"])
        case "habitude_existe":
            existante = (await _lit_l_habitude(curseur, resultat["habit_id"])).model_dump(mode="json")
            raise Probleme(409, "habitude_existe", HABITUDE_EXISTE, extensions={"habit": existante})
        case "identifiant_deja_utilise":
            raise Probleme(409, "identifiant_deja_utilise", IDENTIFIANT_PRIS)
        case "aliment_inconnu":
            raise _refus_pointe(("items", resultat["index"], "food_id"), ALIMENT_INCONNU)
        case "quantite_hors_domaine":
            raise _refus_pointe(("items", resultat["index"], "usual_quantity"), QUANTITE_HORS_DOMAINE)
        case "energie_hors_domaine":
            raise _refus_pointe(("items",), ENERGIE_HORS_DOMAINE)
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case "donnees_invalides":
            # Le modèle refuse d'abord ; la base revérifie, au cas où elle jugerait un nom autrement.
            raise Probleme(422, "donnees_invalides", DONNEES_INVALIDES)
        case statut:
            msg = f"Statut inattendu de la base : {statut}."
            raise RuntimeError(msg)


async def _lit_l_habitude(curseur: Curseur, habitude: UUID) -> Habit:
    requete = sql.SQL("select * from ({lecture}) as habitudes where id = %s").format(
        lecture=sql.SQL(LIT_LES_HABITUDES)
    )
    await curseur.execute(requete, (habitude,))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # la fonction vient de la rendre, à la personne, sous sa transaction
    return habitude_de_la_ligne(ligne)


def _refus_pointe(chemin: tuple[str | int, ...], message: str) -> RequestValidationError:
    """Le `422` de validation, pointé sur le corps, pour un refus que seule la base peut juger."""
    return RequestValidationError(
        [
            {
                "type": "value_error",
                "loc": ("body", *chemin),
                "msg": "",
                "ctx": {"error": ValeurRefusee(message)},
            }
        ]
    )
