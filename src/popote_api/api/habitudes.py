"""`/api/v1/me/habits` : les habitudes de la personne, en enregistrer une, la doser (plan « Aujourd'hui »,
P6), la corriger et la supprimer (plan « Foyer et réglages », G10b).

Une habitude est à la personne : la RLS de `habit` (0241) ne lui montre que les siennes, et la lecture le
redit. `public.enregistre_une_habitude` (0241) juge chaque ligne selon son aliment et rend un statut ; la
route en fait un `422` qui pointe la ligne en cause, ou un `409`, avant que `RouteIdempotente` garde la
réponse. `public.corrige_une_habitude` et `public.supprime_une_habitude` (0304) prennent la personne, puis
l'habitude sous verrou, et jugent sa version : celle d'une autre personne est introuvable, comme une
inconnue. Le dosage lit ce que `public.dosage_d_une_habitude` (0242) rend et le calcule ici, sans base
(`domain/dosage.py`), sur le jour de l'horloge de l'application.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from psycopg import sql
from pydantic import TypeAdapter

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.dosage import LigneHabitude, dose
from popote_api.domain.moment import moment_de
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
from popote_api.schemas.aujourdhui import Gauge
from popote_api.schemas.habitudes import (
    PAS_DU_MODE,
    DayAfter,
    DosageTotals,
    DosedItem,
    Habit,
    HabitChange,
    HabitDosage,
    HabitOutdated,
    HabitTaken,
    NewHabit,
    PopoteResting,
    RemainingBefore,
    habitude_de_la_ligne,
    unite_de_la_ligne,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/me/habits", tags=["aujourdhui"])
routeur_des_ecritures = APIRouter(prefix="/me/habits", tags=["aujourdhui"], route_class=RouteIdempotente)

# La plus récente d'abord : reprise en dernier, ou à défaut enregistrée en dernier.
TRI_DES_HABITUDES: Final = Tri(nom="habitudes", cle="recente", type_cle="instant", descendant=True)
# Une ligne est disponible tant que son aliment existe avec l'unité et le poids de l'instantané (le mode suit
# l'unité) : un pot devenu gramme ne se relit jamais « 2 g ». Le nom et les valeurs peuvent changer.
LIT_LES_HABITUDES: Final[LiteralString] = """
    select h.id, h.name, h.last_used_at, h.version, coalesce(h.last_used_at, h.created_at) as recente,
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
CORRIGE: Final[LiteralString] = "select public.corrige_une_habitude(%s, %s, %s, %s, %s) as resultat"
SUPPRIME: Final[LiteralString] = "select public.supprime_une_habitude(%s, %s) as resultat"
DOSE: Final[LiteralString] = "select public.dosage_d_une_habitude(%s, %s) as resultat"
INSTANT: Final = TypeAdapter(datetime | None)

HABITUDE_EXISTE: Final = "Vous avez déjà une habitude de ce nom, avec d'autres lignes."
NOM_PRIS: Final = "Vous avez déjà une autre habitude de ce nom."
IDENTIFIANT_PRIS: Final = "Cet identifiant est déjà pris."
DONNEES_INVALIDES: Final = "Certaines données ne sont pas valides."
ALIMENT_INCONNU: Final = "Cet aliment n'est pas un aliment du foyer."
QUANTITE_HORS_DOMAINE: Final = (
    "Pour cet aliment : au gramme, un multiple de 5 de 5 à 200 ; à la pièce, de 1 à 20, 5 kg au plus."
)
ENERGIE_HORS_DOMAINE: Final = "Plus de 10 000 kcal en tout."
HABITUDE_INTROUVABLE: Final = "Cette habitude n'existe pas."
HABITUDE_PERIMEE: Final = (
    "Cette habitude a changé depuis que vous l'avez lue : relisez-la avant de réessayer."
)
HABITUDE_OBSOLETE: Final = (
    "Un aliment de cette habitude a été retiré, a changé d'unité ou de poids, ou la porte au-delà de "
    "10 000 kcal : enregistrez-la de nouveau."
)
POPOTE_AU_REPOS: Final = "Popote se repose : pas de dosage pour l'instant."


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


@routeur_des_ecritures.post(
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


@routeur_des_ecritures.patch(
    "/{habit_id}",
    operation_id="update_my_habit",
    summary="Corriger une habitude",
    description=(
        "JSON Merge Patch : une clé absente ne change rien, rien ne s'efface. `items` remplace toutes les "
        "lignes, jugées comme à l'enregistrement et recopiées de l'aliment tel qu'il est (une ligne refusée "
        "rend un `422` qui la pointe) ; sans `items`, les lignes restent telles qu'enregistrées. "
        '`If-Match: "v<version>"` ; version périmée : `412` avec l\'habitude à jour ; ce qui ne change rien '
        "garde la version. `404 habitude_introuvable` pour une habitude inconnue ou d'une autre personne (le "
        "même corps) ; `409 habitude_existe` avec l'habitude qui porte déjà ce nom."
    ),
    response_model=Habit,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {
            "headers": {
                "ETag": {"description": "La nouvelle version de l'habitude.", "schema": {"type": "string"}}
            }
        },
        409: {
            "model": HabitTaken,
            "description": (
                "Nom déjà pris par une autre habitude (`habitude_existe`, avec elle), ou un envoi en cours "
                "(`requete_en_cours`)."
            ),
        },
        412: {"model": HabitOutdated, "description": "L'habitude a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 422, 428),
    },
)
async def corrige_une_habitude(
    habit_id: UUID, corps: HabitChange, request: Request, response: Response, membre: PersonneDuFoyer
) -> Habit:
    version = exige_une_version(request)
    lignes = corps.items
    curseur = membre.personne.curseur
    resultat = await _ecrit(
        curseur,
        habit_id,
        CORRIGE,
        (
            habit_id,
            version,
            corps.name,
            None if lignes is None else [ligne.food_id for ligne in lignes],
            None if lignes is None else [ligne.usual_quantity for ligne in lignes],
        ),
    )
    match resultat["status"]:
        case "ok":
            habitude = await _lit_l_habitude(curseur, habit_id)
            response.headers["ETag"] = etag_de_version(habitude.version)
            return habitude
        case "habitude_existe":
            existante = (await _lit_l_habitude(curseur, resultat["habit_id"])).model_dump(mode="json")
            raise Probleme(409, "habitude_existe", NOM_PRIS, extensions={"habit": existante})
        case "aliment_inconnu":
            raise _refus_pointe(("items", resultat["index"], "food_id"), ALIMENT_INCONNU)
        case "quantite_hors_domaine":
            raise _refus_pointe(("items", resultat["index"], "usual_quantity"), QUANTITE_HORS_DOMAINE)
        case "energie_hors_domaine":
            raise _refus_pointe(("items",), ENERGIE_HORS_DOMAINE)
        case statut:
            msg = f"Statut inattendu de la base : {statut}."
            raise RuntimeError(msg)


@routeur_des_ecritures.delete(
    "/{habit_id}",
    operation_id="delete_my_habit",
    summary="Supprimer une habitude",
    description=(
        '`If-Match: "v<version>"` ; version périmée : `412` avec l\'habitude à jour. Pas '
        "d'`Idempotency-Key` : une habitude supprimée n'existe plus (`404`). `404 habitude_introuvable` pour "
        "une habitude inconnue ou d'une autre personne (le même corps). Les repas déjà notés ne changent pas."
    ),
    status_code=204,
    response_class=Response,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        204: {"description": "L'habitude est supprimée."},
        412: {"model": HabitOutdated, "description": "L'habitude a changé (`current`)."},
        **reponses_erreur(400, 403, 404, 428),
    },
)
async def supprime_une_habitude(habit_id: UUID, request: Request, membre: PersonneDuFoyer) -> Response:
    version = exige_une_version(request)
    resultat = await _ecrit(membre.personne.curseur, habit_id, SUPPRIME, (habit_id, version))
    if resultat["status"] != "ok":
        msg = f"Statut inattendu de la base : {resultat['status']}."
        raise RuntimeError(msg)
    return Response(status_code=204)


async def _ecrit(
    curseur: Curseur, habitude: UUID, ecriture: LiteralString, parametres: tuple[Any, ...]
) -> dict[str, Any]:
    """Appelle la fonction qui corrige ou supprime l'habitude ; rend son résultat une fois passés les refus
    qu'elles partagent : la ressource, la précondition, la personne."""
    await curseur.execute(ecriture, parametres)
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    match resultat["status"]:
        case "habitude_introuvable":
            raise Probleme(404, "habitude_introuvable", HABITUDE_INTROUVABLE)
        case "version_perimee":
            courante = await _lit_l_habitude(curseur, habitude)
            raise Probleme(
                412,
                "precondition_echouee",
                HABITUDE_PERIMEE,
                headers={"ETag": etag_de_version(courante.version)},
                extensions={"current": courante.model_dump(mode="json")},
            )
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case "donnees_invalides":
            # Le modèle refuse d'abord ; la base revérifie, au cas où elle jugerait un nom autrement.
            raise Probleme(422, "donnees_invalides", DONNEES_INVALIDES)
    return resultat


@router.get(
    "/{habit_id}/dosage",
    operation_id="get_my_habit_dosage",
    summary="Doser une habitude",
    description=(
        "Les quantités de l'habitude ajustées au reste du jour (l'objectif d'énergie moins ce qui est noté), "
        "sur le jour du serveur (`day`) : chaque ligne entre un pas et sa quantité habituelle, l'énergie au "
        "plus près du reste sans le dépasser, à égalité la plus riche en protéines. Sans IA et sans rien "
        "écrire ; les valeurs de l'aliment sont lues maintenant. `404 habitude_introuvable` pour une "
        "habitude inconnue ou d'une autre personne (le même corps) ; `409 habitude_obsolete` quand un "
        "aliment a été retiré, a changé d'unité ou de poids, ou que ses valeurs portent l'habitude "
        "au-delà de 10 000 kcal ; `409 popote_au_repos` (avec `back_at`) quand Popote se repose, même "
        "pour une habitude obsolète."
    ),
    response_model=HabitDosage,
    responses={
        409: {
            "model": PopoteResting,
            "description": (
                "Un aliment a changé (`habitude_obsolete`), ou Popote se repose (`popote_au_repos`)."
            ),
        },
        **reponses_erreur(403, 404, 422),
    },
)
async def dose_une_habitude(habit_id: UUID, request: Request, membre: PersonneDuFoyer) -> HabitDosage:
    jour = moment_de(request.app.state.horloge()).day
    curseur = membre.personne.curseur
    await curseur.execute(DOSE, (habit_id, jour))
    ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    resultat: dict[str, Any] = ligne["resultat"]
    match resultat["status"]:
        case "ok":
            return _dosage(jour, resultat["items"], resultat["day"])
        case "habitude_introuvable":
            raise Probleme(404, "habitude_introuvable", HABITUDE_INTROUVABLE)
        case "habitude_obsolete":
            raise Probleme(409, "habitude_obsolete", HABITUDE_OBSOLETE)
        case "popote_au_repos":
            # Le même instant que `popote.back_at` de `/me/today`, écrit de la même façon.
            retour = INSTANT.dump_python(INSTANT.validate_python(resultat["back_at"]), mode="json")
            raise Probleme(409, "popote_au_repos", POPOTE_AU_REPOS, extensions={"back_at": retour})
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case statut:
            msg = f"Statut inattendu de la base : {statut}."
            raise RuntimeError(msg)


def _dosage(jour: date, items: Sequence[Mapping[str, Any]], journee: Mapping[str, Any]) -> HabitDosage:
    """Le calcul sur ce que la base a lu ; la journée d'après s'arrondit une fois, depuis les sommes
    exactes."""
    lignes = [
        LigneHabitude(
            food_id=UUID(item["food_id"]),
            name=item["name"],
            unit=unite_de_la_ligne(item["mode"], item["unit_label"]),
            mode=item["mode"],
            usual_quantity=_decimal(item["usual_quantity"]),
            unit_g=_decimal(item["unit_g"]),
            kcal_100g=_decimal(item["kcal_100g"]),
            protein_100g=_decimal(item["protein_100g"]),
        )
        for item in items
    ]
    objectifs: bool = journee["goals_set"]
    reste = journee["energy_goal"] - journee["energy"] if objectifs else None
    dosage = dose(lignes, reste)
    return HabitDosage(
        day=jour,
        mode=dosage.mode,
        fits=dosage.fits,
        items=[
            DosedItem(
                food_id=item.line.food_id,
                name=item.line.name,
                unit=item.line.unit,
                step=PAS_DU_MODE[item.line.mode],
                usual_quantity=int(item.line.usual_quantity),
                quantity=int(item.quantity),
                kcal=item.kcal,
                protein_g=float(item.protein_g),
            )
            for item in dosage.items
        ],
        totals=DosageTotals(kcal=dosage.total_kcal, protein_g=float(dosage.total_protein)),
        day_after=DayAfter(
            energy=Gauge(
                value=_entier(_decimal(journee["energy_exact"]) + dosage.total_kcal),
                goal=journee["energy_goal"],
            ),
            protein=Gauge(
                value=_entier(_decimal(journee["protein_exact"]) + dosage.total_protein),
                goal=journee["protein_goal"],
            ),
        ),
        remaining_before=(
            RemainingBefore(energy=reste, protein=journee["protein_goal"] - journee["protein"])
            if reste is not None
            else None
        ),
    )


def _decimal(valeur: float) -> Decimal:
    """Un nombre lu dans le `jsonb` : son texte le plus court est celui de la base."""
    return Decimal(str(valeur))


def _entier(valeur: Decimal) -> int:
    """Demi vers le haut, comme `round` de Postgres qui arrondit la journée de `/me/today`."""
    return int(valeur.quantize(Decimal(1), ROUND_HALF_UP))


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
