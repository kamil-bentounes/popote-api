"""`/api/v1/cooking-sessions/{id}/menu-proposals` et `…/menu-confirmations` : Popote propose un menu, « Autre
menu », « Changer » une carte, « J'en propose », « Ça me va » (spec Cuisiner § 6.2 et § 6.3, K3).

La base rend les entrées du menu (`cuisiner_entrees_du_menu`) ; le classement, pur et déterministe, les range
ici ; la base garde le menu proposé sous l'empreinte qu'elle calcule, sans toucher à la session.
« Changer » relit le menu affiché par son empreinte, et « J'en propose » les recettes retenues, sous la
sécurité des lignes du foyer. « Ça me va » relit le menu par son empreinte et le retient en une écriture
(`cuisiner_valide_un_menu`). Un menu proposé sur des entrées que la session a dépassées depuis est refusé.

`minutes_two` est le temps du vrai plan du menu : la base met en file son calcul (`preview`), lancé une fois
la transaction validée (`BackgroundTasks`), comme un plan ; le client le suit par `minutes_job_id`. Le même
menu reprend le même calcul, et rend son temps une fois fini. `estimate_cents` est ce que le menu ajoute à la
liste du foyer, aux derniers prix du foyer (`cuisiner_estime_un_menu`) : nul dès qu'un aliment à acheter n'a
pas de prix, le cas normal au début, ou que le menu ne fait rien acheter (« affichée seulement quand elle est
connue »).

Les filtres de la personne ne s'écrivent nulle part : chaque proposition rend ceux en vigueur, que le client
renvoie avec la demande suivante. Une phrase est lue par `app.state.menu_filter_reader`, qui ne reçoit
qu'elle et les codes du catalogue des appareils ; `menu_filters.understand` ne garde de sa lecture que ce qui
est dans l'énumération, le catalogue et les aliments des recettes proposables.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Path, Request, Response
from psycopg.types.json import Jsonb

from popote_api.conditionnel import etag_de_version
from popote_api.domain.menu import (
    FreezesWell,
    Liked,
    Menu,
    MenuFilters,
    MenuLine,
    NeverTried,
    Protein,
    Quick,
    Reason,
    WithStock,
    change_recipe,
    rank_menus,
)
from popote_api.domain.menu_filters import MAX_EXCLUDED_FOODS, MenuFilterReader, combine, understand
from popote_api.domain.menu_proposal import MenuInputs, read_inputs
from popote_api.errors import Probleme, reponses_erreur
from popote_api.infra.db import Curseur
from popote_api.schemas.menu import (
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
from popote_api.security.session import PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

INPUTS: Final[LiteralString] = "select public.cuisiner_entrees_du_menu(%s) as result"
PROPOSE: Final[LiteralString] = "select public.cuisiner_propose_un_menu(%s, %s, %s) as result"
CONFIRM: Final[LiteralString] = "select public.cuisiner_valide_un_menu(%s, %s, %s) as result"
ESTIMATE: Final[LiteralString] = "select public.cuisiner_estime_un_menu(%s, %s) as result"
SHOWN: Final[LiteralString] = (
    "select menu from public.cook_menu_proposal"
    " where session_id = %s and hash = %s and inputs_epoch = %s and expires_at > public.maintenant()"
)
CATALOGUE: Final[LiteralString] = "select code from public.appliance_catalog"
RETAINED: Final[LiteralString] = (
    "select recipe_id, servings from public.cook_session_recipe"
    " where session_id = %s and dropped_at is null order by recipe_id"
)

NOT_FOUND: Final = Probleme(404, "session_introuvable", "Cette session n'existe pas.")
NO_MORE_MENU: Final = Probleme(
    409, "plus_de_menu", "Je n'ai pas d'autre menu à te proposer : choisis les recettes toi-même."
)
STALE_MENU: Final = Probleme(409, "menu_perime", "Ce menu n'est plus à jour : demande-m'en un autre.")
CARD_NOT_IN_MENU: Final = Probleme(422, "carte_hors_du_menu", "Cette recette n'est pas dans le menu affiché.")
TOO_MANY_FILTERS: Final = Probleme(
    422, "trop_de_filtres", "Tu écartes déjà trop d'aliments : retire des filtres avant d'en ajouter."
)
CANNOT_READ: Final = Probleme(
    503, "lecture_indisponible", "Je ne peux pas lire ta phrase pour le moment : réessaie plus tard."
)


@router.post(
    "/{id}/menu-proposals",
    operation_id="propose_cooking_menu",
    summary="Proposer un menu",
    description=(
        "Avant la cuisine : le meilleur menu pour les parts de la session (`propose`), ou le suivant du "
        "classement (`another`, avec le `rank` du menu affiché). « Changer » (`change`, avec le `menu_hash` "
        "du menu affiché et la recette `card`) : la recette cède sa place, aux mêmes parts, à celle qui la "
        "suit dans le classement des recettes hors du reste du menu. « J'en propose » (`complete`) : les "
        "recettes retenues gardent leurs parts, et Popote complète jusqu'à la cible. Les mêmes entrées "
        "redonnent le même menu. Chaque recette porte une raison d'une liste fermée. Le menu n'est pas "
        "retenu : `menu_hash` le désigne une heure pour « Ça me va ». Son temps (`minutes_two`) se calcule "
        "à part : `minutes_job_id` se suit par `GET …/plan-jobs/{id}`. `reduced_to` quand la cible ne se "
        "fait pas ; `allergy_notice: unknown` tant que les allergies du foyer ne sont pas connues. `409 "
        "plus_de_menu` au bout du classement, sans recette à proposer, sans part qui manque ou avec une "
        "recette retenue qu'on ne peut plus proposer ; `409 menu_perime` pour un menu à changer inconnu, de "
        "plus d'une heure ou proposé avant un changement de la session ; `422 carte_hors_du_menu` ; `409 "
        "session_etat_incompatible` (avec `state`) une fois la cuisine lancée. Les filtres (`filters`) "
        "écartent des types de plat, des aliments et les recettes plus longues que `max_minutes`, et "
        "veulent qu'au moins un plat se serve de `want_appliance` ; ils ne touchent pas une recette déjà "
        "retenue ni le reste d'un menu à changer. Avec `propose`, `phrase` y ajoute ce qu'elle dit "
        "(`understood`) ; si elle n'en dit rien, `understood` est nul et le menu affiché ne change pas ; "
        "`422 trop_de_filtres` si elle porte les aliments écartés au-delà de ce qu'une demande accepte. "
        "`503 lecture_indisponible` quand Popote ne peut pas lire la phrase."
    ),
    response_model=MenuProposal,
    responses=reponses_erreur(403, 404, 409, 422, 503),
)
async def propose_cooking_menu(
    request: Request,
    background: BackgroundTasks,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    demand: MenuDemand,
) -> MenuProposal:
    curseur = member.personne.curseur
    inputs = read_inputs(_checked(await _call(curseur, INPUTS, session_id)))
    filters = _chosen(demand.filters)
    understood = None
    if demand.phrase is not None:
        understood = await _understood(curseur, request.app.state.menu_filter_reader, demand.phrase, inputs)
        if understood is not None:
            filters = combine(filters, understood)
    if len(filters.excluded_foods) > MAX_EXCLUDED_FOODS:  # la demande suivante ne pourrait plus les rendre
        raise TOO_MANY_FILTERS
    context = replace(inputs.context, filters=filters)
    rank: int | None = None
    if demand.menu_hash is not None and demand.card is not None:  # `change` : le modèle les lui réserve
        shown = await _shown(curseur, session_id, demand.menu_hash, inputs.epoch)
        if all(line.recipe_id != demand.card for line in shown):
            raise CARD_NOT_IN_MENU
        changed = change_recipe(inputs.candidates, context, inputs.target, shown, demand.card)
        if changed is None:
            raise NO_MORE_MENU
        menu = changed
    else:
        kept = await _retained(curseur, session_id) if demand.mode == "complete" else ()
        rank = 0 if demand.rank is None else demand.rank + 1
        menus = rank_menus(inputs.candidates, context, inputs.target, kept)
        if rank >= len(menus):
            raise NO_MORE_MENU
        menu = menus[rank]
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
        filters=_filter_set(filters),
        understood=None if understood is None else _understood_set(understood, inputs.food_names),
    )


@router.post(
    "/{id}/menu-confirmations",
    operation_id="confirm_cooking_menu",
    summary="« Ça me va »",
    description=(
        "Retient le menu proposé sous `menu_hash` en une écriture : les recettes hors du menu sont retirées, "
        "celles du menu retenues avec leurs parts, et le menu est validé. La même `key` rejoue la validation "
        "sans rien écrire. `409 menu_perime` pour un menu inconnu, de plus d'une heure, proposé avant un "
        "changement de la session, ou dont une recette n'est plus proposable ; `409 "
        "session_etat_incompatible` (avec `state`) une fois la cuisine lancée."
    ),
    response_model=ConfirmedMenu,
    responses={
        200: {"headers": {"ETag": {"description": "La version.", "schema": {"type": "string"}}}},
        **reponses_erreur(403, 404, 409, 422),
    },
)
async def confirm_cooking_menu(
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    confirmation: MenuConfirmation,
) -> ConfirmedMenu:
    result = _checked(
        await _call(member.personne.curseur, CONFIRM, confirmation.key, session_id, confirmation.menu_hash)
    )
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


async def _understood(
    curseur: Curseur, reader: MenuFilterReader | None, phrase: str, inputs: MenuInputs
) -> MenuFilters | None:
    if reader is None:
        raise CANNOT_READ
    await curseur.execute(CATALOGUE)
    appliances = frozenset(row["code"] for row in await curseur.fetchall())
    reading = await reader.read(phrase, appliances)
    return understand(reading, inputs.food_names, appliances)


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
        reduced_to=menu.servings if menu.servings < inputs.target else None,
        all_freeze=menu.all_freeze,
        allergy_notice="unknown" if inputs.context.allergies is None else None,
        filters=filters,
        understood=understood,
    )


def _reason(reason: Reason, inputs: MenuInputs) -> MenuReason:
    match reason:
        case WithStock(food_id):
            return WithStockReason(code="with_stock", food_id=food_id, food_name=inputs.food_names[food_id])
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
