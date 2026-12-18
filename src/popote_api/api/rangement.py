"""Ranger une session (spec § 12.2 à § 12.4 ; plan Cuisiner C7c ; critères 20, 22, 38).

`GET …/storage-preview` propose où ranger les barquettes du dressage et dit ce que la session a pris au
placard ; `PUT …/storage-placements` garde un jeton déplacé dans le dressage, dont il avance la version
(« où ranger » en est un état, § 12.3) ; `POST …/storages` (« Tout ranger ») range tout, une fois. La route
ne garde du client que ses choix (frigo ou congélateur, ce qu'il reste au placard) : les barquettes et les
retraits se recalculent ici, du dressage lu à la version envoyée, et `public.cuisiner_range_la_session`
(réservée à `popote_api`, d'où une connexion à part) revérifie cette version sous verrou avant d'écrire, tout
ou rien.

Deux niveaux de rejeu : l'`Idempotency-Key` rend la réponse gardée ; la clé du corps, tirée une fois par
« Tout ranger », rend les mêmes barquettes quand la réponse s'est perdue avant d'être gardée (l'écriture est
validée dans sa propre transaction). Un autre « Tout ranger », sous une autre clé (l'autre téléphone, avec
peut-être d'autres choix), ne range rien et le dit : `409 session_deja_rangee`, avec ce qui est rangé.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Final, LiteralString
from uuid import UUID

from fastapi import APIRouter, Path, Query, Request, Response
from psycopg.types.json import Jsonb

from popote_api.api.dressing import (
    DressingRead,
    current_dressing,
    incompatible,
    read_dressing,
    recipe_factor,
    scaled_weights,
    stale_dressing,
    write_dressing,
)
from popote_api.api.plans import NOT_FOUND
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain import dressing, rangement
from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.quantity import UNSURE_FOOD
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, Probleme, reponses_erreur
from popote_api.formats import Jour, aujourdhui_a_paris
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.rangement import (
    NotFreezableWarning,
    PantryAnswer,
    PantryCard,
    PantryItem,
    Placement,
    Storage,
    StoragePlaced,
    StoragePlacement,
    StoragePlacements,
    StoragePreview,
    Stored,
    ToEatBefore,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import MembreDuFoyer, PersonneDuFoyer

router = APIRouter(prefix="/cooking-sessions", tags=["cuisiner"], route_class=RouteIdempotente)

FREEZABLE: Final[LiteralString] = "select id, freezable from public.recipe where id = any(%s)"
# Les repas encore à servir, de chacun : une case qui a déjà sa barquette n'en attend pas une autre.
PLANNED: Final[LiteralString] = """
select user_profile_id, count(*)::int as meals
  from public.meal_slot
 where state = 'prevu' and portion_id is null and meal in ('dejeuner', 'diner') and day between %s and %s
 group by user_profile_id
"""
# Dans l'ordre où la base les retire : les plus anciennes d'abord. Une ligne de recette dont l'aliment est à
# confirmer tient ce que sa ligne de la liste a fait entrer (`private.cuisiner_cle_a_confirmer`, 0700) et les
# articles sans aliment de son nom (`private.cuisiner_nom_a_confirmer`, 1320).
# Un aliment tient ce qui est rangé sous son nom ou sous une variante (`private.cuisiner_aliment_tenu`, 1251).
STOCK: Final[LiteralString] = """
select key.id as food_id, nullif(s.food_id, key.id) as variant_id, s.label, s.quantity, s.unit
  from public.stock_item s
 cross join lateral (select private.cuisiner_aliment_tenu(s.food_id, %s::uuid[]) as food_id) held
  join unnest(%s::uuid[], %s::boolean[]) as key(id, to_confirm)
    on case when key.to_confirm
            then s.food_id is null
                 and (s.shopping_line_id = 'label:a-confirmer--' || key.id
                      or public.nom_comparable(s.label) = private.cuisiner_nom_a_confirmer(key.id))
            else held.food_id = key.id end
 order by s.created_at, s.id
"""
STORE: Final[LiteralString] = "select public.cuisiner_range_la_session(%s, %s, %s, %s, %s, %s, %s) as result"
PLACE: Final[LiteralString] = "select public.cuisiner_place_les_barquettes(%s, %s, %s) as result"
# Personne n'est nommé quand c'est soi : « Léa vient de changer le dressage » parle de l'autre.
CHANGED_BY: Final[LiteralString] = (
    "select nullif(btrim(p.display_name), '') as first_name from public.cook_session s"
    " join public.user_profile p on p.id = s.dressing_changed_by"
    " where s.id = %s and p.id <> auth.uid()"
)

TENTH: Final = Decimal("0.1")
NO_VALUES: Final = dressing.Nutrients(
    kcal=Decimal(0), protein_g=Decimal(0), fiber_g=Decimal(0), carb_g=Decimal(0), fat_g=Decimal(0)
)

COOKED_ON_INVALID: Final = Probleme(
    422, "cuit_le_invalide", "« Cuit le » : aujourd'hui, ou l'un des trois jours d'avant."
)
FREEZE_TOO_LATE: Final = Probleme(
    422,
    "congeler_trop_tard",
    "Trop tard pour congeler : cuit il y a plus de deux jours, tout se range au frigo.",
)
INVALID_STORAGE: Final = Probleme(
    422,
    "rangement_invalide",
    "Chaque barquette du dressage se range une fois, au frigo ou au congélateur : relis la proposition.",
)
OFF_THE_CARD: Final = Probleme(
    422, "correction_hors_carte", "Cet aliment n'est pas sur la carte du placard de la session."
)
MORE_THAN_THERE: Final = Probleme(
    422,
    "correction_au_dela_du_placard",
    "Il ne peut pas en rester plus que le placard n'en avait : relis la carte du placard.",
)
REFUSALS: Final[dict[str, Probleme]] = {
    "session_introuvable": NOT_FOUND,
    "cuit_le_invalide": COOKED_ON_INVALID,
    "barquette_invraisemblable": Probleme(
        422,
        "barquette_invraisemblable",
        "Une barquette dépasse ce qu'une barquette peut tenir : pèse le plat de nouveau, ou fais-en plus.",
    ),
    "aucun_foyer": Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER),
}


@router.get(
    "/{id}/storage-preview",
    operation_id="get_cooking_storage_preview",
    summary="Où ranger les barquettes",
    description=(
        "Au frigo, pour chacun, une barquette par déjeuner ou dîner prévu d'ici la limite du frigo, deux "
        "sans rien de prévu, en alternant les recettes ; au congélateur, le reste ; ou les places "
        "choisies par `PUT …/storage-placements` tant que le nombre et le partage n'ont pas changé. Une "
        "recette qui ne se congèle pas, ou dont on ne le sait pas, reste au frigo, avec `warnings` quand "
        "quelqu'un en garde au frigo plus que de repas pour les manger à temps. Cuit il y a plus de deux "
        "jours, il est trop tard pour congeler : `freezer_offered` est faux, tout est au frigo, sans "
        "`warnings`. `pantry` : ce que la session a pris au placard, aliment par aliment, et le nombre "
        "d'aliments qui ne se comptent pas. "
        "`cooked_on` : aujourd'hui par défaut, trois jours en arrière au plus (`422 cuit_le_invalide`). "
        "`409 pesee_requise` (avec `recipe_ids`) tant qu'un plat sans poids n'est pas pesé ; "
        "`409 session_etat_incompatible` (avec `state`) hors du rangement ; `404 session_introuvable` hors "
        "du foyer."
    ),
    response_model=StoragePreview,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def get_cooking_storage_preview(
    request: Request,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    cooked_on: Annotated[Jour | None, Query(description="« Cuit le » ; aujourd'hui par défaut.")] = None,
) -> StoragePreview:
    today = aujourdhui_a_paris()
    cooked_on = today if cooked_on is None else cooked_on
    if not rangement.cooked_on_allowed(cooked_on, today):
        raise COOKED_ON_INVALID
    read = await read_dressing(request.app.state.base, member, session_id)
    if read.state != "to_store":
        raise incompatible(read.state)
    _require_weights(read)
    cursor = member.personne.curseur
    batches = await _batches(cursor, read)
    freezer_offered = rangement.freeze_allowed(cooked_on, today)
    placements = rangement.all_in_the_fridge(batches)
    warnings: tuple[rangement.NotFreezable, ...] = ()
    if freezer_offered:
        planned = await _planned(cursor, *rangement.meal_days(cooked_on, today))
        placements = _chosen(read) or rangement.propose(batches, planned)
        warnings = rangement.warnings_for(batches, placements, planned)
    card = await pantry_card(cursor, read.rows, read.lines)
    return StoragePreview(
        version=read.version,
        cooked_on=cooked_on,
        to_eat_before=ToEatBefore(
            fridge=rangement.last_fridge_day(cooked_on), freezer=rangement.last_freezer_day(cooked_on)
        ),
        freezer_offered=freezer_offered,
        placements=[
            StoragePlacement(
                recipe_id=placement.recipe_id,
                person_id=placement.person_id,
                fridge=placement.fridge,
                freezer=placement.freezer,
            )
            for placement in placements
        ],
        warnings=[
            NotFreezableWarning(
                kind="not_freezable",
                recipe_id=warning.recipe_id,
                count=warning.count,
                until=rangement.last_fridge_day(cooked_on),
                known=warning.known,
            )
            for warning in warnings
        ],
        pantry=pantry_view(card),
    )


@router.put(
    "/{id}/storage-placements",
    operation_id="set_cooking_storage_placements",
    summary="Changer des barquettes de place",
    description=(
        "Garde les places de toutes les barquettes, comme `placements` de « Tout ranger » : l'autre "
        "téléphone les lit dans la proposition, et son « Tout ranger » sur la version d'avant est refusé "
        '(`409 dressage_change`). `If-Match: "v<version>"` porte la version du dressage lue ; version '
        "périmée : `412` avec la version à jour. Reposer les mêmes places ne change pas la version. Changer "
        "le nombre ou le partage d'une recette rend la main à la proposition. `422 rangement_invalide` quand "
        "`placements` ne range pas chaque barquette une fois ; `409 pesee_requise` (avec `recipe_ids`) ; "
        "`409 session_etat_incompatible` (avec `state`) ; `404 session_introuvable`."
    ),
    response_model=StoragePlaced,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": {"ETag": {"description": "La nouvelle version.", "schema": {"type": "string"}}}},
        **reponses_erreur(400, 403, 404, 409, 412, 422, 428),
    },
)
async def set_cooking_storage_placements(
    request: Request,
    response: Response,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    change: StoragePlacements,
) -> StoragePlaced:
    version = exige_une_version(request)
    read = await read_dressing(request.app.state.base, member, session_id)
    if read.state != "to_store":
        raise incompatible(read.state)
    # Les comptes se valident sur le dressage de cette version : la base la revérifie sous verrou.
    if read.version != version:
        raise stale_dressing(read.version)
    _require_weights(read)
    places = [
        {"recipe_id": str(recipe), "person_id": str(person), "freezer": placement.freezer}
        for (recipe, person), placement in _placements(read, change.placements).items()
    ]
    result = await write_dressing(member, PLACE, (session_id, version, Jsonb(places)))
    if result["status"] == "version_perimee":
        raise stale_dressing(result["version"])
    response.headers["ETag"] = etag_de_version(result["version"])
    return StoragePlaced(version=result["version"])


@router.post(
    "/{id}/storages",
    operation_id="post_cooking_storage",
    summary="Tout ranger",
    description=(
        "Range chaque barquette du dressage lu à `dressing_version`, au frigo ou au congélateur selon "
        "`placements`, et retire du placard ce que la session a pris : `pantry_corrections` dit ce qu'il "
        "reste d'un aliment de la carte (« Il reste 2 oignons »), `touch_pantry: false` n'y touche pas. "
        "Les valeurs et les retraits se calculent ici, jamais d'après le client. Tout ou rien ; un renvoi "
        "de la même `key` rend les mêmes `portion_ids`. `409 session_deja_rangee` (avec `stored`, ce qui "
        "est rangé et par qui) quand un autre « Tout ranger » l'a rangée : rien de celui-ci ne se range. "
        "`409 dressage_change` (avec `dressing`, le "
        "dressage à jour, et `changed_by`, le prénom de l'autre qui l'a changé, nul s'il est inconnu ou si "
        "c'est soi) quand il a changé depuis la lecture : rien n'est rangé ; `422 rangement_invalide` "
        "quand `placements` ne range pas chaque barquette une fois ; `422 congeler_trop_tard` quand "
        "`placements` met au congélateur un plat cuit il y a plus de deux jours ; "
        "`422 correction_hors_carte` ; "
        "`422 correction_au_dela_du_placard` (il en resterait plus que le placard n'en avait) ; "
        "`422 cuit_le_invalide` ; `422 barquette_invraisemblable` ; `409 pesee_requise` (avec "
        "`recipe_ids`) ; `409 session_etat_incompatible` (avec `state`) ; `404 session_introuvable`."
    ),
    response_model=Stored,
    responses=reponses_erreur(403, 404, 409, 422),
)
async def post_cooking_storage(
    request: Request,
    member: PersonneDuFoyer,
    session_id: Annotated[UUID, Path(alias="id")],
    storage: Storage,
) -> Stored:
    base: Base = request.app.state.base
    read = await read_dressing(base, member, session_id)
    lots: list[dict[str, Any]] = []
    debits: list[dict[str, Any]] = []
    # Rangée : la base rend les barquettes de la première fois, sans rien recalculer.
    if read.state != "stored":
        if read.version != storage.dressing_version:
            raise await _dressing_changed(base, member, session_id)
        _require_weights(read)
        today = aujourdhui_a_paris()
        if not rangement.cooked_on_allowed(storage.cooked_on, today):
            raise COOKED_ON_INVALID
        placements = _placements(read, storage.placements)
        if not rangement.freeze_allowed(storage.cooked_on, today) and any(
            placement.freezer for placement in placements.values()
        ):
            raise FREEZE_TOO_LATE
        lots = _lots(read, placements)
        if storage.touch_pantry:
            debits = pantry_debits(await pantry_card(member.personne.curseur, read.rows, read.lines), storage)
    async with base.connexion() as cursor:
        await cursor.execute(
            STORE,
            (
                member.personne.id,
                session_id,
                storage.key,
                storage.dressing_version,
                storage.cooked_on,
                Jsonb(lots),
                Jsonb(debits),
            ),
        )
        row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    status = result["status"]
    if status in {"ok", "replay"}:
        return Stored(portion_ids=result["portion_ids"])
    if status in REFUSALS:
        raise REFUSALS[status]
    if status == "dressage_change":
        raise await _dressing_changed(base, member, session_id)
    if status == "deja_range":
        raise await _already_stored(base, member, session_id)
    if status == "session_etat_incompatible":
        raise incompatible(result["state"])
    msg = f"Statut inattendu de la base : {status}."
    raise RuntimeError(msg)


def _require_weights(read: DressingRead) -> None:
    if read.unweighed:
        raise Probleme(
            409,
            "pesee_requise",
            "Un plat n'a pas de poids : pèse-le avant de ranger.",
            extensions={"recipe_ids": [str(recipe) for recipe in read.unweighed]},
        )


async def _dressing_changed(base: Base, member: MembreDuFoyer, session_id: UUID) -> Probleme:
    fresh = await current_dressing(base, member, session_id)
    cursor = member.personne.curseur
    await cursor.execute(CHANGED_BY, (session_id,))
    changed_by = await cursor.fetchone()
    return Probleme(
        409,
        "dressage_change",
        "Le dressage vient de changer : regarde, et range.",
        extensions={
            "dressing": fresh.model_dump(mode="json"),
            "changed_by": None if changed_by is None else changed_by["first_name"],
        },
    )


async def _already_stored(base: Base, member: MembreDuFoyer, session_id: UUID) -> Probleme:
    stored = (await read_dressing(base, member, session_id)).stored
    assert stored is not None  # noqa: S101  # la base vient de la dire rangée : rangée, elle le reste
    return Probleme(
        409,
        "session_deja_rangee",
        "La session est déjà rangée : ce « Tout ranger » n'a rien changé.",
        extensions={"stored": stored.model_dump(mode="json")},
    )


def _counts(read: DressingRead) -> dict[tuple[UUID, UUID], int]:
    """Les barquettes de chacun, recette par recette dans l'ordre du menu, puis dans l'ordre du foyer."""
    counts: dict[tuple[UUID, UUID], int] = {}
    for recipe in read.dressed.recipes:
        owners = Counter(container.for_person_id for container in recipe.containers)
        counts |= {(recipe.recipe_id, person): owners[person] for person in read.people if owners[person]}
    return counts


async def _batches(cursor: Curseur, read: DressingRead) -> list[rangement.Batch]:
    await cursor.execute(FREEZABLE, ([recipe.recipe_id for recipe in read.dressed.recipes],))
    freezable = {row["id"]: row["freezable"] for row in await cursor.fetchall()}
    return [
        rangement.Batch(recipe, person, count, freezable.get(recipe))
        for (recipe, person), count in _counts(read).items()
    ]


def _chosen(read: DressingRead) -> tuple[rangement.Placement, ...] | None:
    """Les places gardées, si elles rangent encore chaque barquette du dressage une fois."""
    counts = _counts(read)
    freezer = {
        (row["recipe_id"], UUID(person)): count
        for row in read.rows
        if row["freezer"] is not None
        for person, count in row["freezer"].items()
    }
    if freezer.keys() != counts.keys() or any(freezer[key] > count for key, count in counts.items()):
        return None
    return tuple(
        rangement.Placement(recipe, person, count - freezer[recipe, person], freezer[recipe, person])
        for (recipe, person), count in counts.items()
    )


async def _planned(cursor: Curseur, first: date, last: date) -> dict[UUID, int]:
    await cursor.execute(PLANNED, (first, last))
    return {row["user_profile_id"]: row["meals"] for row in await cursor.fetchall()}


def _placements(read: DressingRead, sent: Sequence[Placement]) -> dict[tuple[UUID, UUID], Placement]:
    """Les choix du client, s'ils rangent chaque barquette du dressage une fois."""
    placements = {(placement.recipe_id, placement.person_id): placement for placement in sent}
    counts = _counts(read)
    if (
        len(placements) != len(sent)
        or placements.keys() != counts.keys()
        or any(placement.fridge + placement.freezer != counts[key] for key, placement in placements.items())
    ):
        raise INVALID_STORAGE
    return placements


def _lots(read: DressingRead, placements: Mapping[tuple[UUID, UUID], Placement]) -> list[dict[str, Any]]:
    """Une barquette par élément : les premières de chacun au frigo, autant que son choix en garde."""
    lots: list[dict[str, Any]] = []
    for recipe in read.dressed.recipes:
        values = read.values[recipe.recipe_id]
        total_g = sum(container.grams for container in recipe.containers)
        stored: Counter[UUID] = Counter()
        for container in recipe.containers:
            in_fridge = (
                stored[container.for_person_id] < placements[recipe.recipe_id, container.for_person_id].fridge
            )
            stored[container.for_person_id] += 1
            share = Decimal(container.grams) / total_g
            nutrients = container.values or NO_VALUES
            lots.append(
                {
                    "recipe_id": str(recipe.recipe_id),
                    "for_user_id": str(container.for_person_id),
                    "location": "frigo" if in_fridge else "congelateur",
                    "grams": container.grams,
                    "kcal": str(nutrients.kcal),
                    "protein_g": str(nutrients.protein_g),
                    "fiber_g": str(nutrients.fiber_g),
                    "carb_g": str(nutrients.carb_g),
                    "fat_g": str(nutrients.fat_g),
                    "kcal_margin": _margin(None if values is None else values.kcal, share),
                    "protein_g_margin": _margin(None if values is None else values.protein_g, share),
                    "values_unknown": container.values is None,
                }
            )
    return lots


def _margin(amount: nutrition.Amount | None, share: Decimal) -> str | None:
    """La demi-largeur de la fourchette de la recette, au prorata du poids de la barquette ; nulle sans
    fourchette."""
    if amount is None or amount.high == amount.low:
        return None
    return str(((amount.high - amount.low) / 2 * share).quantize(TENTH, ROUND_HALF_UP))


async def pantry_card(
    cursor: Curseur, rows: Iterable[Mapping[str, Any]], lines: Mapping[UUID, Sequence[Mapping[str, Any]]]
) -> rangement.PantryCard:
    """Ce que les recettes de `rows` (`recipe_id`, `servings`, `recipe_servings`) prennent au placard, d'après
    leurs lignes, sous la forme de `recipes.INGREDIENTS` et chacune avec son `ingredient_id`. Un aliment pas
    sûr n'est pas celui du placard : la liste l'achète sous sa ligne de recette (0700), et le placard n'en
    compte que ce qu'elle a fait entrer et les articles sans aliment de son nom (1320). Un dressage gelé avant
    que ses lignes portent leur id les laisse."""
    needs = []
    for row in rows:
        recipe_lines = lines[row["recipe_id"]]
        factor = recipe_factor(row)
        for weight, line in zip(scaled_weights(row, recipe_lines), recipe_lines, strict=True):
            to_confirm = weight.state in UNSURE_FOOD
            key = line.get("ingredient_id") if to_confirm else line["food_id"]
            if line["food_id"] is None or key is None:
                continue
            unit = rangement.comparable_unit(line["unit"])
            quantity = None if line["qty"] is None else line["qty"] * factor.numerator / factor.denominator
            count = quantity if unit not in rangement.GRAMS_PER_UNIT else None
            per_unit = rangement.GRAMS_PER_UNIT.get(unit or "")
            written = quantity * per_unit if quantity is not None and per_unit is not None else None
            millilitres = written if unit in rangement.VOLUME_UNITS else None
            # Un aliment à confirmer n'a pas de poids : le placard en compte la masse qu'écrit la recette.
            grams = written if to_confirm else weight.grams
            needs.append(rangement.Need(key, grams, count, unit, millilitres, to_confirm))
    keys = {need.food_id: need.to_confirm for need in needs}
    foods = [key for key, to_confirm in keys.items() if not to_confirm]
    await cursor.execute(STOCK, (foods, list(keys), list(keys.values())))
    stock = [
        rangement.Stock(row["food_id"], row["label"], row["quantity"], row["unit"], row["variant_id"])
        for row in await cursor.fetchall()
    ]
    return rangement.pantry_card(needs, stock)


def pantry_view(card: rangement.PantryCard) -> PantryCard:
    return PantryCard(
        items=[
            PantryItem(
                food_id=line.food_id,
                label=line.label,
                measure=line.measure,
                before=float(line.before),
                after=float(line.after),
                unit=line.unit,
                volume=line.volume,
            )
            for line in card.lines
        ],
        uncountable=card.uncountable,
    )


def pantry_debits(card: rangement.PantryCard, answer: PantryAnswer) -> list[dict[str, Any]]:
    corrections = {correction.food_id: correction.remaining for correction in answer.pantry_corrections}
    try:
        return [debit.as_json() for debit in rangement.debits(card, corrections)]
    except rangement.OffTheCard as error:
        raise OFF_THE_CARD from error
    except rangement.MoreThanThere as error:
        raise MORE_THAN_THERE from error
