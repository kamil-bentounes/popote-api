"""Les gestes sur une ligne de la liste de courses (spec Cuisiner § 9.2, § 9.3).

`PUT /api/v1/shopping-lines/{line_key}/taken` coche : la base pose la quantité prise, range l'article et dit
les sessions devenues prêtes (`public.cuisiner_coche`, 0374) ; elle complète une ligne prise en partie et
coche d'une prise vide une ligne sans quantité (0381). `DELETE` décoche : la base sort l'article du
placard, sans jamais en retirer plus qu'il n'en reste (`public.cuisiner_decoche`, 0375). `PUT …/aisle` range
la ligne dans un autre rayon (`public.cuisiner_change_le_rayon`, 0376). Un geste pose un état, il n'a pas de
clé d'idempotence : le rejouer rend `already_done`, sans attendre les verrous du foyer (0771). La réponse
porte la liste, que l'écran affiche sans la relire.

`DELETE /api/v1/shopping-lines/{line_key}` retire la ligne (`public.cuisiner_retire_une_ligne`, 0377) ; un
article qu'une recette demande ne se retire pas, la réponse nomme ces recettes, et l'écran demande de les
retirer du menu ou, sinon, dit « Non, j'en ai » par `PUT …/at-home` (`public.cuisiner_en_ai`, 0380).
`PUT …/recurring` pose ou enlève « Le remettre à chaque fois » (`public.cuisiner_remet_a_chaque_fois`, 0377).

`POST /api/v1/shopping-lines` ajoute un article (`public.cuisiner_ajoute_un_article`, 0376) et
`POST …/at-home-outs` dit « Je n'en ai plus » d'une ligne de « Déjà chez toi »
(`public.cuisiner_sort_du_placard`, 0378) : en `POST`, ils portent une clé d'idempotence et rendent un accusé
(la réponse gardée est bornée), pas la liste. De même `POST …/not-found` (« Pas trouvé » :
`public.cuisiner_pas_trouve`, 0379), qui propose un remplaçant sans rien écrire, marque la ligne « à
reprendre » ou fait sans un ingrédient mineur, et `POST …/substitutions` (« D'accord » :
`public.cuisiner_remplace`, 0379).

`POST …/replacement-proposals` (« Remplacer ») rend d'abord la proposition de la table, sans modèle ; pour un
aliment hors de la table, il demande des noms au modèle (`app.state.food_replacer` : le routeur,
`ia.graphes.remplacer_un_aliment`) hors de toute transaction (`RouteSansTransaction`), les rattache au
référentiel et laisse la base garder le premier qui respecte les allergies, le régime et la quantité
(`public.cuisiner_retient_un_remplacant`, 0623). Sans réponse gardée : la proposition, gardée une heure, est
son effet.
"""

from decimal import Decimal
from typing import Annotated, Any, Final, LiteralString, Protocol
from uuid import UUID

from fastapi import APIRouter, Path, Request, Response
from psycopg.types.json import Jsonb

from popote_api.api.assistant import not_served
from popote_api.api.food_index import FOOD_INDEXES
from popote_api.api.shopping_list import read_shopping_list, shopping_list_in
from popote_api.conditionnel import EN_TETES_CONDITIONNELS, etag_de_version, exige_une_version
from popote_api.domain.recipes.food_recognition import FoodIndex, recognize
from popote_api.domain.tastes import Tastes
from popote_api.errors import AUCUN_FOYER, CODE_AUCUN_FOYER, ProblemDetails, Probleme, reponses_erreur
from popote_api.ia.graphes.remplacer_un_aliment import Question, Suggestion
from popote_api.ia.routeur import Unavailable
from popote_api.infra.db import Base, Curseur
from popote_api.schemas.menu import AssistantLimited
from popote_api.schemas.shopping_list import (
    LINE_KEY_PATTERN,
    AddedLine,
    AisleChange,
    AtHomeLine,
    AtHomeOut,
    CheckedLine,
    MovedLine,
    NewItem,
    NotFoundChoice,
    NotFoundLine,
    NotFoundOutcome,
    RecurringChange,
    RecurringLine,
    Removal,
    RemovedLine,
    ReplacementProposal,
    StaleLine,
    SubstitutedLine,
    SubstitutionChoice,
    TakenChange,
    UncheckedLine,
)
from popote_api.security.idempotence import RouteIdempotente
from popote_api.security.session import (
    MembreDuFoyer,
    PersonneDeLaSession,
    PersonneDuFoyer,
    RouteSansTransaction,
)

router = APIRouter(prefix="/shopping-lines", tags=["cuisiner"], route_class=RouteIdempotente)
# « Remplacer » peut attendre le modèle : aucune connexion du pool tenue pendant ce temps.
replacement_router = APIRouter(prefix="/shopping-lines", tags=["cuisiner"], route_class=RouteSansTransaction)

ADD: Final[LiteralString] = "select public.cuisiner_ajoute_un_article(%s, %s, %s) as result"
# Une coche rejouée se lit sans attendre les verrous du foyer (0771, C10) ;
# `coalesce` ne coche que si elle n'a rien rendu.
CHECK: Final[LiteralString] = (
    "select coalesce(public.cuisiner_coche_rejouee(g.line, g.taken, g.version),"
    " public.cuisiner_coche(g.line, g.taken, g.version)) as result"
    " from (select %s::text as line, %s::jsonb as taken, %s::int as version) g"
)
UNCHECK: Final[LiteralString] = "select public.cuisiner_decoche(%s, %s) as result"
MOVE: Final[LiteralString] = "select public.cuisiner_change_le_rayon(%s, %s, %s) as result"
REMOVE: Final[LiteralString] = "select public.cuisiner_retire_une_ligne(%s, %s) as result"
HAVE_IT: Final[LiteralString] = "select public.cuisiner_en_ai(%s, %s) as result"
MARK_RECURRING: Final[LiteralString] = "select public.cuisiner_remet_a_chaque_fois(%s, %s, %s) as result"
TAKE_OUT: Final[LiteralString] = "select public.cuisiner_sort_du_placard(%s, %s) as result"
NOT_FOUND: Final[LiteralString] = "select public.cuisiner_pas_trouve(%s, %s, %s) as result"
SUBSTITUTE: Final[LiteralString] = "select public.cuisiner_remplace(%s, %s, %s) as result"
QUESTION: Final[LiteralString] = "select public.cuisiner_question_de_remplacement(%s, %s) as result"
RETAIN: Final[LiteralString] = "select public.cuisiner_retient_un_remplacant(%s, %s, %s, %s) as result"
# Sous la sécurité des lignes : la personne ne voit que les profils de son foyer.
HOUSEHOLD: Final[LiteralString] = (
    "select p.household_id, array(select o.display_name from public.user_profile o"
    " where o.household_id = p.household_id order by o.display_name) as member_names"
    " from public.user_profile p where p.id = auth.uid()"
)
REMOVAL_OUTCOMES: Final[dict[str, Removal]] = {
    "ok": "removed",
    "already_done": "already_done",
    "remove_recipe": "remove_recipe",
}
NOT_FOUND_OUTCOMES: Final[dict[tuple[str, str], NotFoundOutcome]] = {
    ("replace", "ok"): "proposed",
    ("later", "ok"): "resume_later",
    ("later", "already_done"): "already_done",
    ("without", "ok"): "removed",
    ("without", "already_done"): "already_done",
    ("without", "remove_recipe"): "remove_recipe",
    ("without_anyway", "ok"): "removed",
    ("without_anyway", "already_done"): "already_done",
}
REFUSALS: Final = {
    "ligne_changee": "Cette ligne a changé depuis que tu as lu la liste : voici la liste à jour.",
    "pas_a_la_main": "Seul un article ajouté à la main revient à chaque fois : voici la liste à jour.",
    "remplacant_refuse": "Ce remplaçant ne convient plus : voici la liste à jour.",
    "pas_une_recette": "Aucune recette ne demande cet article : voici la liste à jour.",
}
ID_ALREADY_USED: Final = "Cet identifiant a déjà ajouté un autre article."
CANNOT_REPLACE: Final = "Popote ne peut pas chercher de remplaçant pour le moment : réessaie plus tard."
UNAVAILABLE: Final = Probleme(503, "assistant_indisponible", CANNOT_REPLACE)
VERSION_HEADER: Final = {"ETag": {"description": "La version de la ligne.", "schema": {"type": "string"}}}

LineKey = Annotated[str, Path(pattern=LINE_KEY_PATTERN, description="La `line_key` lue sur la liste.")]


@router.put(
    "/{line_key}/taken",
    operation_id="check_shopping_line",
    summary="Cocher une ligne de la liste",
    description=(
        "La quantité prise est celle que la personne avait sous les yeux ; l'article entre au placard au "
        "lieu que dit son rayon (l'entretien et l'hygiène n'y entrent pas). Une ligne sans quantité se "
        "coche d'une prise vide, rien n'entre au placard ; une ligne `partly` se complète de son reste, à "
        "sa version : la prise devient la somme. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Recocher de la même quantité rend `200` `already_done` quelle que soit la version ; une autre "
        "quantité, une version périmée, une ligne déjà dans « Déjà chez toi » ou qui n'est plus sur la "
        "liste : `409 ligne_changee` avec la liste à jour."
    ),
    response_model=CheckedLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": VERSION_HEADER},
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
        200: {"headers": VERSION_HEADER},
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


@router.post(
    "",
    operation_id="add_shopping_item",
    summary="Ajouter un article à la liste",
    description=(
        "L'article devient une ligne à acheter, dans le rayon deviné de son nom : un nom courant prend "
        "son nom de liste (« sopalin » : « Essuie-tout », en entretien), sinon le rayon d'un aliment du même "
        "nom, sinon « Autre ». Le nom est gardé tel qu'il est dit, espaces resserrés. `201` `added` ; un "
        "article déjà à acheter, ajouté à la main ou demandé par un menu, rend `200` `already_on_list`, "
        "au singulier comme au pluriel (« courgettes » : la ligne « Courgette ») ; un article pris ou "
        "retiré revient à acheter, avec cette quantité. `id` identifie le geste : renvoyé avec le "
        "même nom et la même quantité, même sous une autre clé d'idempotence, il n'ajoute rien de plus ; "
        "avec un autre contenu, `409 identifiant_deja_utilise`."
    ),
    status_code=201,
    response_model=AddedLine,
    responses={
        200: {
            "model": AddedLine,
            "description": "L'article était déjà à acheter.",
            "headers": VERSION_HEADER,
        },
        201: {"description": "L'article est sur la liste.", "headers": VERSION_HEADER},
        409: {
            "model": ProblemDetails,
            "description": "Cet `id` a ajouté un autre article (`identifiant_deja_utilise`), ou un envoi en "
            "cours (`requete_en_cours`).",
        },
        **reponses_erreur(403, 422),
    },
)
async def add_shopping_item(response: Response, member: PersonneDuFoyer, item: NewItem) -> AddedLine:
    quantity = Jsonb(item.quantity.model_dump()) if item.quantity else None
    result = await _gesture(member, ADD, (item.id, item.name, quantity))
    response.headers["ETag"] = etag_de_version(result["version"])
    if result["status"] == "already_done":
        response.status_code = 200
        return AddedLine(outcome="already_on_list", line_key=result["line_key"], version=result["version"])
    return AddedLine(outcome="added", line_key=result["line_key"], version=result["version"])


@router.put(
    "/{line_key}/aisle",
    operation_id="move_shopping_line",
    summary="Ranger une ligne dans un autre rayon",
    description=(
        "Corrige le rayon deviné ; la ligne le garde, même cochée puis redemandée. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Le rayon qu'elle a déjà rend `200` `already_done` quelle que soit la version ; une version périmée "
        "ou une ligne qui n'est plus sur la liste : `409 ligne_changee` avec la liste à jour."
    ),
    response_model=MovedLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": VERSION_HEADER},
        409: {"model": StaleLine, "description": "La ligne a changé (`shopping_list`)."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def move_shopping_line(
    request: Request, response: Response, member: PersonneDuFoyer, line_key: LineKey, change: AisleChange
) -> MovedLine:
    result = await _gesture(member, MOVE, (line_key, change.aisle, exige_une_version(request)))
    response.headers["ETag"] = etag_de_version(result["version"])
    return MovedLine(
        outcome="moved" if result["status"] == "ok" else "already_done",
        shopping_list=await read_shopping_list(member),
    )


@router.delete(
    "/{line_key}",
    operation_id="remove_shopping_line",
    summary="Retirer une ligne de la liste",
    description=(
        "Retire l'article de la liste, coché ou non ; il n'est plus « Toujours ». Un article qu'une recette "
        "du menu demande ne se retire pas : `200` `remove_recipe` nomme ces recettes, à retirer du menu ; "
        "pris en entier, il ne manque plus à aucune recette et se retire, ce qu'il a mis au placard le met "
        "dans « Déjà chez toi ». "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Une ligne qui n'est plus sur la liste rend `200` `already_done` quelle que soit la version ; une "
        "version périmée : `409 ligne_changee` avec la liste à jour."
    ),
    response_model=RemovedLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        409: {"model": StaleLine, "description": "La ligne a changé (`shopping_list`)."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def remove_shopping_line(request: Request, member: PersonneDuFoyer, line_key: LineKey) -> RemovedLine:
    result = await _gesture(member, REMOVE, (line_key, exige_une_version(request)))
    return RemovedLine(
        outcome=REMOVAL_OUTCOMES[result["status"]],
        recipes=result.get("recipes", []),
        shopping_list=await read_shopping_list(member),
    )


@router.put(
    "/{line_key}/at-home",
    operation_id="have_shopping_line_at_home",
    summary="Dire « Non, j'en ai » d'un article qu'une recette demande",
    description=(
        "Au lieu de retirer les recettes qui le demandent : l'article passe dans « Déjà chez toi » pour "
        "les sessions que la ligne ne couvre pas encore et celles qui l'ont gardée pour plus tard (« J'ai "
        "fini », `keep_them`), sans rien ajouter au placard ; le reste gardé quitte la liste. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Une ligne déjà dans « Déjà chez toi » rend `200` `already_done` quelle que soit la version ; un "
        "article qu'aucune recette ne demande : `409 pas_une_recette` ; une version périmée ou une ligne "
        "qui n'est plus à acheter : `409 ligne_changee` ; les deux avec la liste à jour."
    ),
    response_model=AtHomeLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": VERSION_HEADER},
        409: {
            "model": StaleLine,
            "description": "La ligne a changé (`ligne_changee`) ou aucune recette ne la demande "
            "(`pas_une_recette`) ; la liste à jour dans `shopping_list`.",
        },
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def have_shopping_line_at_home(
    request: Request, response: Response, member: PersonneDuFoyer, line_key: LineKey
) -> AtHomeLine:
    result = await _gesture(member, HAVE_IT, (line_key, exige_une_version(request)))
    response.headers["ETag"] = etag_de_version(result["version"])
    return AtHomeLine(
        outcome="at_home" if result["status"] == "ok" else "already_done",
        ready_sessions=result.get("ready", []),
        shopping_list=await read_shopping_list(member),
    )


@router.put(
    "/{line_key}/recurring",
    operation_id="mark_shopping_line_recurring",
    summary="Remettre un article à chaque fois",
    description=(
        "« Toujours » : coché, l'article revient à acheter 7 jours plus tard, tant qu'on ne l'enlève pas. "
        "Seul un article ajouté à la main l'accepte (`409 pas_a_la_main`). "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste. La valeur qu\'elle a déjà '
        "rend `200` `already_done` quelle que soit la version ; une version périmée ou une ligne qui n'est "
        "plus sur la liste : `409 ligne_changee` avec la liste à jour."
    ),
    response_model=RecurringLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": VERSION_HEADER},
        409: {
            "model": StaleLine,
            "description": "La ligne a changé (`ligne_changee`) ou n'est pas un article ajouté à la main "
            "(`pas_a_la_main`) ; la liste à jour dans `shopping_list`.",
        },
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def mark_shopping_line_recurring(
    request: Request, response: Response, member: PersonneDuFoyer, line_key: LineKey, change: RecurringChange
) -> RecurringLine:
    result = await _gesture(member, MARK_RECURRING, (line_key, change.recurring, exige_une_version(request)))
    response.headers["ETag"] = etag_de_version(result["version"])
    return RecurringLine(
        outcome="set" if result["status"] == "ok" else "already_done",
        shopping_list=await read_shopping_list(member),
    )


@router.post(
    "/{line_key}/at-home-outs",
    operation_id="report_at_home_out",
    summary="Dire « Je n'en ai plus » d'un article de « Déjà chez toi »",
    description=(
        "L'article quitte le placard, tous lieux confondus, et ce qui le disait couvert pour les sessions "
        "(« Je les ai déjà ») est levé : la ligne repasse à acheter, et une session prête redevient en "
        "courses. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Un article que le placard n'a déjà plus rend `200` `already_done` quelle que soit la version ; une "
        "version périmée ou une ligne qui n'est plus dans « Déjà chez toi » : `409 ligne_changee` avec la "
        "liste à jour."
    ),
    response_model=AtHomeOut,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        200: {"headers": VERSION_HEADER},
        409: {"model": StaleLine, "description": "La ligne a changé (`shopping_list`)."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def report_at_home_out(
    request: Request, response: Response, member: PersonneDuFoyer, line_key: LineKey
) -> AtHomeOut:
    result = await _gesture(member, TAKE_OUT, (line_key, exige_une_version(request)))
    response.headers["ETag"] = etag_de_version(result["version"])
    return AtHomeOut(
        outcome="taken_out" if result["status"] == "ok" else "already_done",
        line_key=line_key,
        version=result["version"],
    )


@router.post(
    "/{line_key}/not-found",
    operation_id="report_shopping_line_not_found",
    summary="Dire « Pas trouvé » d'une ligne à acheter",
    description=(
        "Pour les sessions que la ligne ne couvre pas encore. `replace` propose un aliment voisin (le même "
        "sous une autre présentation : surgelé, nature, bio, autant qu'il en fallait ; ou sec pour cuit, au "
        "rendement de cuisson : 200 g de riz cru pour 500 g de riz cuit, si la recette le pèse), qui "
        "respecte les allergies du foyer quand elles sont connues, et son régime végétarien ; il n'écrit "
        "rien. "
        "`later` (« Je repasserai ») "
        "marque la ligne « à reprendre » : la session ne devient pas prête. `without` (« On fait sans ») : "
        "un ingrédient qui compte (poids inconnu, ou au moins 5 % du poids du plat) rend `remove_recipe` "
        "et ces recettes, sans rien écrire ; un ingrédient mineur quitte la liste et la recette le note ; "
        "un article ajouté à la main est retiré. `without_anyway` (« Non, je le fais sans », après "
        "`remove_recipe`) : la ligne quitte la liste et chaque recette le note, quel que soit son poids, "
        "pour les sessions qu'elle retient et celles qui l'ont gardée pour plus tard ; sans aucune, "
        "`409 pas_une_recette`. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "`later` redit, ou `without` / `without_anyway` sur une ligne qui n'est plus sur la liste : "
        "`200` `already_done`, "
        "quelle que soit la version ; une version périmée ou une ligne qui n'est plus à acheter : "
        "`409 ligne_changee` avec la liste à jour."
    ),
    response_model=NotFoundLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        409: {"model": StaleLine, "description": "La ligne a changé (`shopping_list`)."},
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def report_shopping_line_not_found(
    request: Request, member: PersonneDuFoyer, line_key: LineKey, choice: NotFoundChoice
) -> NotFoundLine:
    result = await _gesture(member, NOT_FOUND, (line_key, choice.choice, exige_une_version(request)))
    return NotFoundLine(
        outcome=NOT_FOUND_OUTCOMES[choice.choice, result["status"]],
        proposal=result.get("proposal"),
        allergies_known=result.get("allergies_known"),
        recipes=result.get("recipes", []),
        ready_sessions=result.get("ready", []),
    )


@router.post(
    "/{line_key}/substitutions",
    operation_id="substitute_shopping_line",
    summary="Dire « D'accord » au remplaçant proposé",
    description=(
        "Chaque recette des sessions que la ligne ne couvre pas note le remplacement, à la quantité "
        "proposée ; la ligne de l'aliment laisse place à celle du remplaçant, dans son rayon, et le plan de "
        "ces sessions est à refaire. Remplacer un remplaçant garde l'aliment d'origine ; revenir à lui "
        "efface le remplacement. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Un aliment qui n'est pas, ou plus, un remplaçant sûr de la ligne : `409 remplacant_refuse` ; une "
        "version périmée ou une ligne qui n'est plus à acheter : `409 ligne_changee` ; les deux avec la "
        "liste à jour."
    ),
    response_model=SubstitutedLine,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        409: {
            "model": StaleLine,
            "description": "La ligne a changé (`ligne_changee`) ou l'aliment n'est pas un remplaçant sûr "
            "(`remplacant_refuse`) ; la liste à jour dans `shopping_list`.",
        },
        **reponses_erreur(400, 403, 422, 428),
    },
)
async def substitute_shopping_line(
    request: Request, member: PersonneDuFoyer, line_key: LineKey, choice: SubstitutionChoice
) -> SubstitutedLine:
    result = await _gesture(member, SUBSTITUTE, (line_key, choice.food_id, exige_une_version(request)))
    return SubstitutedLine(
        outcome="replaced", line_key=result["line_key"], ready_sessions=result.get("ready", [])
    )


class FoodReplacer(Protocol):
    async def name(
        self, question: Question, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> tuple[Suggestion, ...] | Unavailable:
        """Les remplaçants que le modèle nomme, le meilleur d'abord, ou ce qui l'empêche de les nommer.
        `member_names` : les prénoms du foyer, qui ne partent jamais au modèle. Le remplaceur tient son
        échéance sous le délai de la requête."""
        ...


@replacement_router.post(
    "/{line_key}/replacement-proposals",
    operation_id="propose_shopping_line_replacement",
    summary="« Remplacer » une ligne pas trouvée",
    description=(
        "Le remplaçant de « Pas trouvé » → « Remplacer », pour les sessions que la ligne ne couvre pas "
        "encore. La table des voisins décide d'abord, sans modèle, comme `not-found` avec `replace`. Pour un "
        "aliment qu'elle ne connaît pas, Popote nomme des remplaçants (sans les allergies du foyer, qui ne "
        "lui partent jamais) ; le serveur ne propose que le premier qu'il reconnaît et qui respecte les "
        "allergies du foyer quand elles sont connues, son régime végétarien et une seule unité, à une "
        "quantité qui ne change qu'en grammes. Il le garde une heure : redemander rend la même proposition "
        "sans redemander Popote, et `POST …/substitutions` l'accepte (« D'accord »). Sans remplaçant sûr, "
        "`proposal` est nul. "
        '`If-Match: "v<version>"` porte la `version` de la ligne lue sur la liste (`"v0"` : jamais écrite). '
        "Une version périmée ou une ligne qui n'est plus à acheter, avant ou pendant la recherche : `409 "
        "ligne_changee` avec la liste à jour. `429 limite_assistant` (avec `back_at` et `Retry-After`) quand "
        "la limite de Popote est atteinte ; `503 pas_encore_possible` quand aucun modèle admis ne sait "
        "chercher ; `503 assistant_indisponible` quand Popote ne peut pas chercher. "
        "Sans réponse gardée : `Idempotency-Key` n'est pas lue, la même demande rend la même proposition."
    ),
    response_model=ReplacementProposal,
    dependencies=[EN_TETES_CONDITIONNELS],
    responses={
        409: {"model": StaleLine, "description": "La ligne a changé (`shopping_list`)."},
        429: {
            "model": AssistantLimited,
            "description": "La limite de Popote est atteinte (`limite_assistant`).",
            "headers": {
                "Retry-After": {
                    "description": "Secondes jusqu'au retour de Popote.",
                    "schema": {"type": "integer"},
                }
            },
        },
        **reponses_erreur(400, 403, 422, 428, 503),
    },
)
async def propose_shopping_line_replacement(
    request: Request, person: PersonneDeLaSession, line_key: LineKey
) -> ReplacementProposal:
    version = exige_une_version(request)
    base: Base = request.app.state.base
    async with base.personne(person.id) as curseur:
        shown = await _played(curseur, NOT_FOUND, (line_key, "replace", version))
        if shown["proposal"] is not None:
            return _replacement(shown)
        asked = (await _played(curseur, QUESTION, (line_key, version)))["question"]
        if asked is None:
            return _replacement(shown)
        household_id, member_names = await _household(curseur)
        index = await FOOD_INDEXES.current(curseur)
    replacer: FoodReplacer | None = request.app.state.food_replacer
    if replacer is None:
        raise UNAVAILABLE
    question = Question(
        food=asked["food"],
        weighed=asked["weighed"],
        recipes=tuple(asked["recipes"]),
        tastes=Tastes(vegetarian=asked["vegetarian"], more_protein=asked["more_protein"]),
    )
    named = await replacer.name(
        question, household_id=household_id, person_id=person.id, member_names=member_names
    )
    async with base.personne(person.id) as curseur:
        if isinstance(named, Unavailable):
            raise await not_served(curseur, named, "assistant_indisponible", CANNOT_REPLACE)
        recognised = _recognised(named, index)
        if not recognised:
            return _replacement(shown)
        foods, ratios = zip(*recognised, strict=True)
        return _replacement(await _played(curseur, RETAIN, (line_key, version, list(foods), list(ratios))))


async def _household(curseur: Curseur) -> tuple[UUID, tuple[str, ...]]:
    await curseur.execute(HOUSEHOLD)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # `cuisiner_pas_trouve` a déjà refusé une personne sans foyer
    return row["household_id"], tuple(row["member_names"])


def _recognised(named: tuple[Suggestion, ...], index: FoodIndex) -> list[tuple[UUID, Decimal]]:
    """Chaque nom rattaché à l'aliment du référentiel qui lui ressemble le plus, une fois, dans l'ordre ; un
    nom que le référentiel ne reconnaît pas est passé."""
    recognised: dict[UUID, Decimal] = {}
    for suggestion in named:
        recognition = recognize(suggestion.name, index)
        if recognition is not None:
            recognised.setdefault(recognition.food_id, suggestion.ratio)
    return list(recognised.items())


def _replacement(result: dict[str, Any]) -> ReplacementProposal:
    return ReplacementProposal(proposal=result["proposal"], allergies_known=result["allergies_known"])


async def _gesture(member: MembreDuFoyer, query: LiteralString, params: tuple[object, ...]) -> dict[str, Any]:
    return await _played(member.personne.curseur, query, params)


async def _played(curseur: Curseur, query: LiteralString, params: tuple[object, ...]) -> dict[str, Any]:
    """Joue le geste en base ; rend son résultat s'il a eu lieu (`ok`, ou `replay` : le même geste renvoyé),
    l'était déjà (`already_done`) ou revient à retirer des recettes (`remove_recipe`).
    """
    await curseur.execute(query, params)
    row = await curseur.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    result: dict[str, Any] = row["result"]
    match result["status"]:
        case "ok" | "replay" | "already_done" | "remove_recipe":
            return result
        case "ligne_changee" | "pas_a_la_main" | "remplacant_refuse" | "pas_une_recette" as refusal:
            shopping_list = await shopping_list_in(curseur)
            raise Probleme(
                409,
                refusal,
                REFUSALS[refusal],
                extensions={"shopping_list": shopping_list.model_dump(mode="json", by_alias=True)},
            )
        case "identifiant_deja_utilise":
            raise Probleme(409, "identifiant_deja_utilise", ID_ALREADY_USED)
        case "aucun_foyer":
            raise Probleme(403, CODE_AUCUN_FOYER, AUCUN_FOYER)
        case status:
            msg = f"Statut inattendu de la base : {status}."
            raise RuntimeError(msg)
