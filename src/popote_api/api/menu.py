"""`/api/v1/cooking-sessions/{id}/menu-proposals` et `…/menu-confirmations` : Popote propose un menu, « Autre
menu », « Changer » une carte ou ses parts (« moins » et « plus »), « J'en propose », « Ça me va » (spec
Cuisiner § 6.2 et § 6.3, K3).

La base rend les entrées du menu (`cuisiner_entrees_du_menu`) ; le classement, pur et déterministe, les range
ici ; la base garde le menu proposé sous l'empreinte qu'elle calcule, sans toucher à la session.
« Changer » et les parts relisent le menu affiché par son empreinte, et « J'en propose » les recettes
retenues, sous la sécurité des lignes du foyer. « Ça me va » relit le menu par son empreinte et le retient
en une écriture (`cuisiner_valide_un_menu`). Un menu proposé sur des entrées que la session a dépassées
depuis est refusé. « On passe aux courses » d'un menu choisi à la main (« Je choisis ») valide, sans
empreinte, les recettes retenues telles quelles (`cuisiner_valide_le_menu_retenu`).

`minutes_two` est le temps du vrai plan du menu : la base met en file son calcul (`preview`), lancé une fois
la transaction validée (`BackgroundTasks`), comme un plan ; le client le suit par `minutes_job_id`. Le même
menu reprend le même calcul, et rend son temps une fois fini. `estimate_cents` est ce que le menu ajoute à la
liste du foyer, aux derniers prix du foyer (`cuisiner_estime_un_menu`) : nul dès qu'un aliment à acheter n'a
pas de prix, le cas normal au début, ou que le menu ne fait rien acheter (« affichée seulement quand elle est
connue »).

Les filtres de la personne ne s'écrivent nulle part : chaque proposition rend ceux en vigueur, que le client
renvoie avec la demande suivante. Une phrase est lue par `app.state.menu_filter_reader` (le modèle, par le
routeur : `ia.graphes.filtres_du_menu`), qui ne reçoit qu'elle, les codes du catalogue des appareils et les
prénoms du foyer à masquer ; `menu_filters.understand` ne garde de sa lecture que ce qui est dans
l'énumération, le catalogue et les aliments des recettes proposables. La proposition lit la phrase hors de
toute transaction (`RouteSansTransaction`) : un modèle lent n'affame pas le pool. Elle n'a donc pas de réponse
gardée : la même demande redonne le même menu, gardé sous la même empreinte.

Les goûts du foyer passent par la base et le classement, jamais par le modèle : un foyer végétarien ne se voit
proposer aucune recette où la base trouve de la viande ou du poisson, et « plus protéiné » fait de l'objectif
de protéines un plancher (`domain/menu.py`).
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, Any, Final, LiteralString, Protocol
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Path, Request, Response
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.menu import (
    FreezesWell,
    Liked,
    Menu,
    MenuContext,
    MenuFilters,
    MenuLine,
    NeverTried,
    Protein,
    Quick,
    Reason,
    WithStock,
    change_recipe,
    rank_menus,
    resize_recipe,
)
from popote_api.domain.menu_filters import MAX_EXCLUDED_FOODS, FilterReading, combine, understand
from popote_api.domain.menu_proposal import MenuInputs, read_inputs
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, not_yet_possible, reponses_erreur
from popote_api.ia.routeur import Unavailable, UnavailableReason
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.menu import (
    AssistantLimited,
    ConfirmedMenu,
    ExcludedFood,
    FreezesWellReason,
    LikedReason,
    MenuConfirmation,
    MenuDemand,
    MenuFilterChoice,
    MenuFilterSet,
    MenuItem,
    MenuProposal,
    MenuReason,
    MenuSummary,
    NeverTriedReason,
    ProteinReason,
    QuickReason,
    UnderstoodFilters,
    WithStockReason,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import PersonneDeLaSession, PersonneDuFoyer, RouteSansTransaction

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)
# La proposition lit la phrase par le modèle : aucune connexion du pool tenue pendant ce temps.
proposal_router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteSansTransaction)

INPUTS: Final[LiteralString] = "select public.cuisiner_entrees_du_menu(%s) as result"
PROPOSE: Final[LiteralString] = "select public.cuisiner_propose_un_menu(%s, %s, %s) as result"
CONFIRM: Final[LiteralString] = "select public.cuisiner_valide_un_menu(%s, %s, %s) as result"
VALIDATE_RETAINED: Final[LiteralString] = "select public.cuisiner_valide_le_menu_retenu(%s, %s) as result"
ESTIMATE: Final[LiteralString] = "select public.cuisiner_estime_un_menu(%s, %s) as result"
SHOWN: Final[LiteralString] = (
    "select menu from public.cook_menu_proposal"
    " where session_id = %s and hash = %s and inputs_epoch = %s and expires_at > public.maintenant()"
)
CATALOGUE: Final[LiteralString] = "select code from public.appliance_catalog"
# Sous la sécurité des lignes : la personne ne voit que les profils de son foyer.
HOUSEHOLD: Final[LiteralString] = (
    "select p.household_id, array(select o.display_name from public.user_profile o"
    " where o.household_id = p.household_id order by o.display_name) as member_names"
    " from public.user_profile p where p.id = auth.uid()"
)
INSTANT: Final = TypeAdapter(datetime | None)
RETAINED: Final[LiteralString] = (
    "select recipe_id, servings from public.cook_session_recipe"
    " where session_id = %s and dropped_at is null order by recipe_id"
)

NOT_FOUND: Final = Probleme(404, "session_introuvable", "Cette session n'existe pas.")
NO_MORE_MENU: Final = Probleme(
    409, "plus_de_menu", "Je n'ai pas d'autre menu à te proposer : choisis les recettes toi-même."
)
STALE_MENU: Final = Probleme(409, "menu_perime", "Ce menu n'est plus à jour : demande-m'en un autre.")
EMPTY_MENU: Final = Probleme(409, "menu_vide", "Choisis au moins une recette avant de passer aux courses.")
CARD_NOT_IN_MENU: Final = Probleme(422, "carte_hors_du_menu", "Cette recette n'est pas dans le menu affiché.")
LAST_CARD: Final = Probleme(
    422, "derniere_carte", "Un menu garde au moins une recette : change-la plutôt que de la retirer."
)
TOO_MANY_FILTERS: Final = Probleme(
    422, "trop_de_filtres", "Tu écartes déjà trop d'aliments : retire des filtres avant d'en ajouter."
)
CANNOT_READ: Final = Probleme(
    503, "lecture_indisponible", "Je ne peux pas lire ta phrase pour le moment : réessaie plus tard."
)
NO_HOUSEHOLD: Final = Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
LIMITED: Final = "Popote a atteint sa limite : elle pourra lire ta phrase à son retour."


class MenuFilterReader(Protocol):
    async def read(
        self,
        phrase: str,
        *,
        appliances: frozenset[str],
        household_id: UUID,
        person_id: UUID,
        member_names: tuple[str, ...],
    ) -> FilterReading | Unavailable | None:
        """Ce que le modèle lit dans `phrase`, ce qui l'empêche de la lire (`Unavailable`), ou rien (refus du
        modèle). `appliances` : les codes du catalogue, les seuls qu'il peut rendre ; `member_names` : les
        prénoms du foyer, qui ne partent jamais au modèle. Le lecteur tient son échéance sous le délai de la
        requête."""
        ...


@dataclass(frozen=True, slots=True)
class Household:
    id: UUID
    member_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PhraseRead:
    reading: FilterReading | None
    appliances: frozenset[str]


@proposal_router.post(
    "/{id}/menu-proposals",
    operation_id="propose_cooking_menu",
    summary="Proposer un menu",
    description=(
        "Avant la cuisine : le meilleur menu pour les parts de la session (`propose`), ou le suivant du "
        "classement (`another`, avec le `rank` du menu affiché). « Changer » (`change`, avec le `menu_hash` "
        "du menu affiché et la recette `card`) : la recette cède sa place, aux mêmes parts, à celle qui la "
        "suit dans le classement des recettes hors du reste du menu. « moins » et « plus » (`resize`, avec le"
        " `menu_hash` du menu affiché, la recette `card` et ses nouvelles parts `servings`, de 0 à 20) : la "
        "recette prend ces parts, ou s'en va à 0, et le reste ne bouge pas. « J'en propose » (`complete`) : "
        "les recettes retenues gardent leurs parts, et Popote complète jusqu'à la cible. Les mêmes entrées "
        "redonnent le même menu. Chaque recette porte une raison d'une liste fermée. Le menu n'est pas retenu"
        " : `menu_hash` le désigne une heure pour « Ça me va ». Son temps (`minutes_two`) se calcule à part :"
        " `minutes_job_id` se suit par `GET …/plan-jobs/{id}`. `reduced_to` quand Popote ne fait pas la "
        "cible (jamais après « Changer », « moins » ou « plus ») ; "
        "`allergy_notice: unknown` tant que les allergies du foyer ne sont pas connues. `409 plus_de_menu` au"
        " bout du classement, sans recette à proposer, sans part qui manque ou avec une recette retenue qu'on"
        " ne peut plus proposer ; `409 menu_perime` pour un menu à changer inconnu, de plus d'une heure ou "
        "proposé avant un changement de la session, ou pour des parts à changer dans un menu dont une recette"
        " n'est plus proposable ; `422 carte_hors_du_menu` ; `422 derniere_carte` pour retirer la seule "
        "recette du menu ; `409 session_etat_incompatible` (avec `state`) une fois la cuisine lancée. Les "
        "filtres (`filters`) écartent des types de plat, des aliments et les recettes plus longues que "
        "`max_minutes`, et veulent qu'au moins un plat se serve de `want_appliance` ; ils ne touchent pas une"
        " recette déjà retenue, ni le reste d'un menu à changer, ni un menu dont on change les parts. Avec "
        "`propose`, `phrase` y ajoute ce qu'elle dit (`understood`) ; si elle n'en dit rien, `understood` est"
        " nul et le menu affiché ne change pas ; `422 trop_de_filtres` si elle porte les aliments écartés "
        "au-delà de ce qu'une demande accepte. `429 limite_assistant` (avec `back_at` et `Retry-After`) quand"
        " la limite de Popote est atteinte ; `503 pas_encore_possible` quand aucun modèle admis ne sait la "
        "lire ; `503 lecture_indisponible` quand Popote ne peut pas lire la phrase. Sans réponse gardée : "
        "`Idempotency-Key` n'est pas lue, la même demande redonne le même menu."
    ),
    response_model=MenuProposal,
    responses={
        429: {
            "model": AssistantLimited,
            "description": "La limite de Popote est atteinte (`limite_assistant`).",
            "headers": {
                "Retry-After": {
                    "description": "Secondes jusqu'au retour de Popote, quand on le connaît.",
                    "schema": {"type": "integer"},
                }
            },
        },
        **reponses_erreur(403, 404, 409, 422, 503),
    },
)
async def propose_cooking_menu(
    request: Request,
    background: BackgroundTasks,
    person: PersonneDeLaSession,
    session_id: Annotated[UUID, Path(alias="id")],
    demand: MenuDemand,
) -> MenuProposal:
    base: Base = request.app.state.base
    phrase = (
        None if demand.phrase is None else await _read(request, base, person.id, session_id, demand.phrase)
    )
    async with base.personne(person.id) as curseur:
        await _household(curseur)
        return await _propose(request, background, curseur, session_id, demand, phrase)


async def _read(request: Request, base: Base, person_id: UUID, session_id: UUID, phrase: str) -> PhraseRead:
    """La phrase lue hors de toute transaction, après avoir vérifié la session : une demande refusée ne coûte
    rien de la limite de Popote."""
    reader: MenuFilterReader | None = request.app.state.menu_filter_reader
    if reader is None:
        raise CANNOT_READ
    async with base.personne(person_id) as curseur:
        household = await _household(curseur)
        _checked(await _call(curseur, INPUTS, session_id))
        await curseur.execute(CATALOGUE)
        appliances = frozenset(row["code"] for row in await curseur.fetchall())
    reading = await reader.read(
        phrase,
        appliances=appliances,
        household_id=household.id,
        person_id=person_id,
        member_names=household.member_names,
    )
    match reading:
        case Unavailable(reason=UnavailableReason.LIMIT, back_at=back_at):
            raise _limited(back_at, request.app.state.horloge())
        case Unavailable(reason=UnavailableReason.IMPOSSIBLE):
            raise not_yet_possible()
        case Unavailable():
            raise CANNOT_READ
        case _:
            return PhraseRead(reading, appliances)


async def _propose(
    request: Request,
    background: BackgroundTasks,
    curseur: Curseur,
    session_id: UUID,
    demand: MenuDemand,
    phrase: PhraseRead | None,
) -> MenuProposal:
    inputs = read_inputs(_checked(await _call(curseur, INPUTS, session_id)))
    filters = _chosen(demand.filters)
    understood = None
    if phrase is not None and phrase.reading is not None:
        understood = understand(phrase.reading, inputs.food_names, phrase.appliances)
        if understood is not None:
            filters = combine(filters, understood)
    if len(filters.excluded_foods) > MAX_EXCLUDED_FOODS:  # la demande suivante ne pourrait plus les rendre
        raise TOO_MANY_FILTERS
    context = replace(inputs.context, filters=filters)
    rank: int | None = None
    reduced_to: int | None = None
    if demand.menu_hash is not None and demand.card is not None:  # le modèle les réserve à une carte
        shown = await _shown(curseur, session_id, demand.menu_hash, inputs.epoch)
        if all(line.recipe_id != demand.card for line in shown):
            raise CARD_NOT_IN_MENU
        if demand.servings is None:
            menu = _changed(inputs, context, shown, demand.card)
        else:
            menu = _resized(inputs, context, shown, demand.card, demand.servings)
    else:
        kept = await _retained(curseur, session_id) if demand.mode == "complete" else ()
        rank = 0 if demand.rank is None else demand.rank + 1
        menus = rank_menus(inputs.candidates, context, inputs.target, kept)
        if rank >= len(menus):
            raise NO_MORE_MENU
        menu = menus[rank]
        # Seul le menu que Popote compose manque la cible faute de recettes. « Moins », « plus » et
        # « Changer » partent du menu montré, dont les parts ont déjà été dites : Popote ne les reproche pas.
        reduced_to = menu.servings if menu.servings < inputs.target else None
    lines = [{"recipe_id": str(item.recipe_id), "servings": item.servings} for item in menu.recipes]
    proposed = _checked(await _call(curseur, PROPOSE, session_id, inputs.epoch, Jsonb(lines)))
    preview = proposed["preview"]
    if preview is not None and preview["to_start"]:
        background.add_task(request.app.state.plan_worker.start, UUID(preview["id"]))
    estimate = _checked(await _call(curseur, ESTIMATE, session_id, proposed["hash"]))
    return _proposal(
        proposed["hash"],
        rank,
        menu,
        inputs,
        preview,
        estimate["estimate_cents"],
        reduced_to=reduced_to,
        filters=_filter_set(filters),
        understood=None if understood is None else _understood_set(understood, inputs.food_names),
    )


def _changed(inputs: MenuInputs, context: MenuContext, shown: list[MenuLine], card: UUID) -> Menu:
    changed = change_recipe(inputs.candidates, context, inputs.target, shown, card)
    if changed is None:
        raise NO_MORE_MENU
    return changed


def _resized(
    inputs: MenuInputs, context: MenuContext, shown: list[MenuLine], card: UUID, servings: int
) -> Menu:
    if servings == 0 and len(shown) == 1:
        raise LAST_CARD
    resized = resize_recipe(inputs.candidates, context, shown, card, servings)
    if resized is None:  # comme « Ça me va » : une recette qu'on ne peut plus proposer périme le menu
        raise STALE_MENU
    return resized


@router.post(
    "/{id}/menu-confirmations",
    operation_id="confirm_cooking_menu",
    summary="« Ça me va »",
    description=(
        "Retient le menu proposé sous `menu_hash` en une écriture : les recettes hors du menu sont retirées, "
        "celles du menu retenues avec leurs parts, et le menu est validé. La même `key` rejoue la validation "
        "sans rien écrire. `409 menu_perime` pour un menu inconnu, de plus d'une heure, proposé avant un "
        "changement de la session, ou dont une recette n'est plus proposable. Sans `menu_hash` (« On passe "
        "aux courses » de « Je choisis »), le menu retenu à la main est validé tel quel, à la cible ou sous "
        'elle, sous `If-Match: "v<version>"` : `428` sans lui, `412` si la session a changé, `409 menu_vide` '
        "sans recette retenue ; un menu déjà validé ne s'écrit pas une seconde fois. `409 "
        "session_etat_incompatible` (avec `state`) une fois la cuisine lancée."
    ),
    response_model=ConfirmedMenu,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La version.", "schema": {"type": "string"}}}},
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def confirm_cooking_menu(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    confirmation: MenuConfirmation,
) -> ConfirmedMenu:
    curseur = member.personne.curseur
    if confirmation.menu_hash is None:
        result = _checked(await _call(curseur, VALIDATE_RETAINED, session_id, exige_une_version(request)))
    else:
        result = _checked(await _call(curseur, CONFIRM, confirmation.key, session_id, confirmation.menu_hash))
    response.headers["ETag"] = etag_de_version(result["version"])
    return ConfirmedMenu(id=result["id"], version=result["version"], state=result["state"])


async def _call(curseur: Curseur, query: LiteralString, *parameters: object) -> dict[str, Any]:
    await curseur.execute(query, parameters)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    return result


def _chosen(choice: MenuFilterChoice) -> MenuFilters:
    return MenuFilters(
        excluded_dish_types=frozenset(choice.exclude_dish_types),
        excluded_foods=frozenset(choice.exclude_foods),
        wanted_appliance=choice.want_appliance,
        max_minutes=choice.max_minutes,
    )


async def _household(curseur: Curseur) -> Household:
    """Le foyer de la personne et les prénoms de ses membres ; `403 aucun_foyer` sans profil."""
    await curseur.execute(HOUSEHOLD)
    row = await curseur.fetchone()
    if row is None:
        raise NO_HOUSEHOLD
    return Household(row["household_id"], tuple(row["member_names"]))


def _limited(back_at: datetime | None, now: datetime) -> Probleme:
    """`Retry-After` en secondes entières (RFC 9110 § 10.2.3), arrondi au-dessus et d'une au moins."""
    headers = (
        None if back_at is None else {"Retry-After": str(max(1, math.ceil((back_at - now).total_seconds())))}
    )
    return Probleme(
        429,
        "limite_assistant",
        LIMITED,
        headers=headers,
        extensions={"back_at": INSTANT.dump_python(back_at, mode="json")},
    )


def _filter_set(filters: MenuFilters) -> MenuFilterSet:
    return MenuFilterSet(
        exclude_dish_types=sorted(filters.excluded_dish_types),
        exclude_foods=sorted(filters.excluded_foods),
        want_appliance=filters.wanted_appliance,
        max_minutes=filters.max_minutes,
    )


def _understood_set(understood: MenuFilters, names: Mapping[UUID, str]) -> UnderstoodFilters:
    """Ce que la phrase a dit, ses aliments nommés : `understand` ne les prend que parmi `names`."""
    return UnderstoodFilters(
        exclude_dish_types=sorted(understood.excluded_dish_types),
        exclude_foods=[
            ExcludedFood(food_id=food, name=names[food]) for food in sorted(understood.excluded_foods)
        ],
        want_appliance=understood.wanted_appliance,
        max_minutes=understood.max_minutes,
    )


async def _shown(curseur: Curseur, session_id: UUID, menu_hash: str, epoch: int) -> list[MenuLine]:
    """Le menu affiché, tant qu'il vaut pour les entrées du moment."""
    await curseur.execute(SHOWN, (session_id, menu_hash, epoch))
    row = await curseur.fetchone()
    if row is None:
        raise STALE_MENU
    return [MenuLine(UUID(line["recipe_id"]), line["servings"]) for line in row["menu"]]


async def _retained(curseur: Curseur, session_id: UUID) -> list[MenuLine]:
    await curseur.execute(RETAINED, (session_id,))
    return [MenuLine(row["recipe_id"], row["servings"]) for row in await curseur.fetchall()]


def _checked(result: dict[str, Any]) -> dict[str, Any]:
    status = result["status"]
    if status in {"ok", "replay"}:
        return result
    if status == "session_introuvable":
        raise NOT_FOUND
    if status == "session_etat_incompatible":
        raise Probleme(
            409,
            "session_etat_incompatible",
            "La cuisine est lancée : le menu ne change plus.",
            extensions={"state": result["state"]},
        )
    if status == "menu_perime":
        raise STALE_MENU
    if status == "version_perimee":
        raise Probleme(
            412,
            "precondition_echouee",
            "La session a changé depuis que tu l'as lue : relis-la avant de réessayer.",
            headers={"ETag": etag_de_version(result["version"])},
        )
    if status == "menu_vide":
        raise EMPTY_MENU
    msg = f"Statut inattendu de la base : {status}."
    raise RuntimeError(msg)


def _proposal(
    menu_hash: str,
    rank: int | None,
    menu: Menu,
    inputs: MenuInputs,
    preview: dict[str, Any] | None,
    estimate_cents: int | None,
    *,
    reduced_to: int | None,
    filters: MenuFilterSet,
    understood: UnderstoodFilters | None,
) -> MenuProposal:
    return MenuProposal(
        menu_hash=menu_hash,
        rank=rank,
        menu=[
            MenuItem(
                recipe_id=item.recipe_id,
                title=inputs.titles[item.recipe_id],
                image_id=item.recipe_id if item.recipe_id in inputs.pictured else None,
                servings=item.servings,
                reason=_reason(item.reason, inputs),
            )
            for item in menu.recipes
        ],
        summary=MenuSummary(
            servings=menu.servings,
            minutes_two=None if preview is None else preview["minutes"],
            minutes_job_id=None if preview is None else preview["id"],
            estimate_cents=estimate_cents,
        ),
        reduced_to=reduced_to,
        all_freeze=menu.all_freeze,
        allergy_notice="unknown" if inputs.context.allergies is None else None,
        filters=filters,
        understood=understood,
    )


def _reason(reason: Reason, inputs: MenuInputs) -> MenuReason:
    match reason:
        case WithStock(food_id):
            name = inputs.everyday_names[food_id]
            return WithStockReason(code="with_stock", food_id=food_id, food_name=name)
        case Protein(grams):
            return ProteinReason(code="protein", grams=grams)
        case NeverTried(minutes):
            return NeverTriedReason(code="never_tried", minutes=minutes)
        case Liked():
            return LikedReason(code="liked")
        case Quick(minutes):
            return QuickReason(code="quick", minutes=minutes)
        case FreezesWell():
            return FreezesWellReason(code="freezes_well")
