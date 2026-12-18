"""La liste de courses telle que l'écran la lit, et les gestes sur une ligne (spec Cuisiner § 9.2, § 13)."""

from datetime import datetime
from typing import Annotated, Final, Literal, Self, get_args
from uuid import UUID

from pydantic import AfterValidator, Field, model_validator

from popote_api.domain.shown_text import HIDDEN_CHARACTER
from popote_api.errors import ProblemDetails
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.valeurs import AU_DIXIEME

Aisle = Literal[
    "produce",
    "butcher_fish",
    "chilled",
    "frozen",
    "dry_savory",
    "dry_sweet",
    "drinks",
    "cleaning",
    "hygiene",
    "other",
]
# Les mesures de la liste, puis les contenants sans poids connu qu'elle compte tels quels
# (`private.cuisiner_contenants()`, 1171).
ListUnit = Literal["g", "cl", "piece", "pot", "boîte", "conserve", "sachet", "paquet", "bouteille", "bocal"]
LINE_KEY_PATTERN: Final = (
    r"^(food:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|label:[a-z0-9-]{1,80})$"
)
# Au-delà, une faute de frappe : 100 kg, 100 l, mille pièces ou contenants (les mêmes bornes en base, 0374).
TAKEN_LIMITS: Final[dict[str, int]] = {
    unit: {"g": 100_000, "cl": 10_000}.get(unit, 1_000) for unit in get_args(ListUnit)
}
ITEM_NAME_MAX_LENGTH: Final = 80


class Quantity(Sortie):
    amount: float
    unit: ListUnit


class SessionNeed(Sortie):
    """Ce qu'une session demande de l'article, avant le placard."""

    session_id: UUID
    amount: float
    unit: ListUnit


class LineRecipe(Sortie):
    recipe_id: UUID
    title: str | None = Field(description="Le titre que la session a copié ; nul s'il ne l'a pas été.")


class LinePurpose(Sortie):
    recipes: list[LineRecipe] = Field(description="Les recettes des sessions qui demandent l'article.")
    manual: bool = Field(
        description="Un article ajouté à la main (`label:<nom>`), même gardé par « Je repasserai » ; "
        "faux pour ce qu'un menu a demandé."
    )


class ShoppingLine(Sortie):
    line_key: str = Field(
        description="`food:<aliment>` ou `label:<nom>` : ce que vise un geste sur la ligne."
    )
    name: str = Field(
        description="Un aliment, sous son nom courant (« Courgette ») ; sous son nom entier si un autre "
        "aliment de la liste a le même. Une ligne de recette à confirmer, sous le nom que la recette écrit, "
        "sans sa quantité (« Colin »). Un article ajouté, tel qu'il a été dit."
    )
    state: Literal["to_buy", "to_resume", "partly", "checked", "at_home"] = Field(
        description="`partly` : prise, mais le besoin a monté depuis ; `to_buy` dit la différence. "
        "`to_resume` : gardée pour plus tard (« Je repasserai »), même prise en partie."
    )
    to_buy: list[Quantity] = Field(
        description="Ce qui reste à acheter, en g, cl, pièces puis contenants ; vide : rien."
    )
    taken: list[Quantity] | None = Field(
        description="La quantité prise en cochant ; nulle sans coche qui compte."
    )
    at_home: list[Quantity] = Field(description="Ce que le placard couvre (« tu en as 300 g »).")
    at_home_unknown: bool = Field(description="Un article du placard sans quantité comparable (« un pot »).")
    checked_by: UUID | None = Field(description="La personne qui l'a cochée ; son nom est dans `checked_by`.")
    added_by: UUID | None = Field(
        description="La personne qui l'a ajoutée à la main ; son nom est dans `added_by`. Nulle pour une "
        "ligne d'une recette ou gardée par « Je repasserai »."
    )
    needs: list[SessionNeed] = Field(
        description="Les sessions que la ligne retient encore ; une session qu'elle couvre déjà (cochée, au "
        "placard, « Je les ai déjà », « Je repasserai ») n'y est plus."
    )
    needed: list[Quantity] = Field(
        description="Ce qu'en demandent les menus, en g, cl puis pièces, arrondi au-dessus ; une session qui "
        "fait sans n'y compte pas. « Il t'en faut 60 g » d'un article déjà chez soi ; en pièces quand le "
        "placard n'en a qu'en pièces et que la pièce a un poids (« il t'en faut 1, tu en as 4 »)."
    )
    for_: LinePurpose = Field(alias="for", description="Pour quoi l'article est là.")
    recurring: bool = Field(description="« Le remettre à chaque fois ».")
    last_price_age_days: int | None = Field(
        description="L'âge, en jours de Paris, du dernier prix du foyer pour l'aliment (moins de 12 mois) ; "
        "nul sans prix, ou pour une ligne sans aliment."
    )
    version: int = Field(
        description='À rendre dans `If-Match: "v<version>"` pour un geste sur la ligne ; 0 : jamais écrite.'
    )


class AisleLines(Sortie):
    aisle: Aisle
    lines: list[ShoppingLine] = Field(description="Les lignes cochées en bas, puis par nom.")


class Counts(Sortie):
    done: int = Field(description="Les lignes cochées de cette liste.")
    total: int = Field(
        description="Les lignes de cette liste dans les rayons, cochées comprises ; une coche gardée "
        "un jour après que sa session est rangée n'en est plus."
    )


class CheckingPerson(Sortie):
    name: str


class LastAisleOfOther(Sortie):
    """Où est l'autre : le rayon où était la dernière ligne cochée par une autre personne que soi."""

    person_id: UUID
    aisle: Aisle
    checked_at: datetime


class ShoppingList(Sortie):
    aisles: list[AisleLines] = Field(
        description="Dans l'ordre où le foyer parcourt son magasin, appris de ses cochages ; un rayon jamais "
        "coché à son rang dans l'ordre par défaut. Un rayon vide n'y est pas."
    )
    at_home: list[ShoppingLine] = Field(
        description="« Déjà chez toi » : ce que le placard couvre entièrement."
    )
    counts: Counts
    estimate_cents: int | None = Field(
        description="Ce que coûteront les articles à acheter, d'après les derniers prix du foyer (moins de "
        "12 mois) ; nulle dès qu'un article alimentaire n'a pas de prix."
    )
    checked_by: dict[UUID, CheckingPerson] = Field(
        description="Le nom de chaque personne qui a coché une ligne."
    )
    added_by: dict[UUID, CheckingPerson] = Field(
        description="Le nom de chaque personne qui a ajouté une ligne à la main."
    )
    last_aisle_of_other: LastAisleOfOther | None = Field(
        description="Le rayon de la dernière coche d'une autre personne sur cette liste, si elle a moins "
        "d'un quart d'heure à l'heure du serveur ; nul sinon. L'écran n'a pas d'heure à comparer."
    )


class TakenQuantity(Entree):
    amount: float = Field(gt=0, strict=True, allow_inf_nan=False)
    unit: ListUnit

    @model_validator(mode="after")
    def _within_limit(self) -> Self:
        if self.amount > TAKEN_LIMITS[self.unit]:
            msg = f"Au plus {TAKEN_LIMITS[self.unit]} {self.unit}."
            raise ValueError(msg)
        return self


class AddedQuantity(TakenQuantity):
    """Ce qu'on dit en ajoutant un article : au dixième, comme la liste l'écrit.

    « 0,0001 g » s'y lirait « 0 g ». Ce qu'on a pris (`taken`) reprend la quantité calculée de la ligne :
    elle n'est pas bornée ainsi.
    """

    amount: Annotated[float, Field(ge=0.1, strict=True, allow_inf_nan=False), AU_DIXIEME]


class TakenChange(Entree):
    taken: list[TakenQuantity] = Field(
        max_length=2,
        description="Ce que la personne a pris, tel qu'elle l'avait sous les yeux : une ou deux quantités "
        "d'unités distinctes (« Courgettes 300 g + 2 »), au plus 100 000 g, 10 000 cl, 1 000 pièces ou "
        "contenants ; vide pour une ligne qui ne dit pas combien acheter. Pour une ligne `partly`, le reste "
        "`to_buy`.",
    )

    @model_validator(mode="after")
    def _distinct_units(self) -> Self:
        if len({quantity.unit for quantity in self.taken}) < len(self.taken):
            msg = "Une unité par quantité."
            raise ValueError(msg)
        return self


def _list_name(name: str) -> str:
    """Le nom tel que la base le range : espaces resserrés (les blancs de son `\\s`), de 1 à 80 caractères."""
    squeezed = " ".join(name.split())
    if not 1 <= len(squeezed) <= ITEM_NAME_MAX_LENGTH:
        msg = f"De 1 à {ITEM_NAME_MAX_LENGTH} caractères, espaces resserrés."
        raise ValueError(msg)
    # L'autre membre lit ce nom : une marque bidi le retournerait, un invisible y couperait un mot.
    if HIDDEN_CHARACTER.search(squeezed):
        msg = "Sans caractère invisible ni de contrôle."
        raise ValueError(msg)
    return squeezed


class NewItem(Entree):
    id: UUID = Field(
        description="L'identifiant du geste, choisi par l'écran : renvoyé avec le même nom et la même "
        "quantité, il n'ajoute rien de plus ; avec un autre contenu, `409 identifiant_deja_utilise`."
    )
    name: Annotated[str, AfterValidator(_list_name)] = Field(
        description="Le nom dit, gardé tel quel une fois ses espaces resserrés, avec une majuscule s'il n'en "
        "porte aucune : de 1 à 80 caractères, sans caractère de contrôle, marque de sens d'écriture ni "
        "caractère invisible."
    )
    quantity: AddedQuantity | None = Field(
        default=None,
        description="Au dixième, à partir de 0,1 (« Safran 0,1 g »), au plus 100 000 g, 10 000 cl, "
        "1 000 pièces ou contenants. Sans quantité dite, la ligne n'en porte pas (« du sopalin »).",
    )


class AddedLine(Sortie):
    outcome: Literal["added", "already_on_list"] = Field(
        description="`already_on_list` : l'article était déjà à acheter, sous ce nom ou un autre qui donne "
        "la même ligne (« sopalin » et « Essuie-tout »), au singulier comme au pluriel, qu'un menu le "
        "demande (« courgettes » : « Courgette ») ou qu'il ait été ajouté à la main ; rien n'a changé."
    )
    line_key: str = Field(
        description="La ligne de l'article : `label:<nom sans accent ni ponctuation>`, ou celle de l'aliment "
        "que le menu demande (`food:<aliment>`)."
    )
    version: int


class AisleChange(Entree):
    aisle: Aisle


class CheckedLine(Sortie):
    outcome: Literal["checked", "already_done"] = Field(
        description="`already_done` : la ligne l'était déjà, de la même quantité ; rien n'a changé."
    )
    ready_sessions: list[UUID] = Field(
        description="Les sessions que ce cochage a rendues prêtes : tout ce qu'elles demandent est là."
    )
    shopping_list: ShoppingList


class UncheckedLine(Sortie):
    outcome: Literal["unchecked", "already_done"] = Field(
        description="`already_done` : la ligne n'était pas cochée ; rien n'a changé."
    )
    removed: list[Quantity] = Field(
        description="Ce qui est sorti du placard, par unité de la quantité prise."
    )
    kept: list[Quantity] = Field(
        description="Ce que le placard n'avait plus (déjà utilisé), par unité de la quantité prise : rien "
        "n'en sort. L'entretien et l'hygiène, jamais entrés au placard, n'ont ni l'un ni l'autre."
    )
    shopping_list: ShoppingList


class MovedLine(Sortie):
    outcome: Literal["moved", "already_done"] = Field(
        description="`already_done` : la ligne était déjà dans ce rayon ; rien n'a changé."
    )
    shopping_list: ShoppingList


class StaleLine(ProblemDetails, Sortie):
    """Le `409` d'un geste refusé sur une ligne (`ligne_changee`, `pas_a_la_main`), la liste à jour dans
    `shopping_list`.
    """

    shopping_list: ShoppingList


class RecipeToRemove(Sortie):
    session_id: UUID
    recipe_id: UUID
    title: str | None = Field(description="Le titre que la session a copié ; nul s'il ne l'a pas été.")


Removal = Literal["removed", "already_done", "remove_recipe"]


class RemovedLine(Sortie):
    outcome: Removal = Field(
        description="`already_done` : la ligne n'était plus sur la liste ; `remove_recipe` : des recettes du "
        "menu demandent l'article, c'est elles qu'il faut retirer ; rien n'a changé dans ces deux cas."
    )
    recipes: list[RecipeToRemove] = Field(
        description="Pour `remove_recipe`, les recettes qui demandent l'article ; vide sinon."
    )
    shopping_list: ShoppingList


class RecurringChange(Entree):
    recurring: bool = Field(strict=True, description="« Le remettre à chaque fois » posé ou enlevé.")


class RecurringLine(Sortie):
    outcome: Literal["set", "already_done"] = Field(
        description="`already_done` : la ligne l'était déjà, ou ne l'était pas ; rien n'a changé."
    )
    shopping_list: ShoppingList


class AtHomeOut(Sortie):
    outcome: Literal["taken_out", "already_done"] = Field(
        description="`already_done` : le placard n'avait déjà plus l'article ; rien n'a changé."
    )
    line_key: str
    version: int = Field(description="La version de la ligne, que le geste n'écrit pas.")


class NotFoundChoice(Entree):
    choice: Literal["replace", "later", "without", "without_anyway"] = Field(
        description="`replace` : un remplaçant ; `later` : « Je repasserai » ; "
        "`without` : « On fait sans » ; "
        "`without_anyway` : « Non, je le fais sans », la recette gardée sans l'ingrédient qui compte."
    )


class Proposal(Sortie):
    food_id: UUID = Field(description="À rendre à `POST …/substitutions` pour dire « D'accord ».")
    name: str
    aisle: Aisle
    quantities: list[Quantity] = Field(
        description="Ce que les recettes en demanderont, en g, cl puis pièces : autant que l'aliment "
        "remplacé, ou son poids au rendement de cuisson pour le sec et le cuit."
    )


NotFoundOutcome = Literal["proposed", "resume_later", "removed", "remove_recipe", "already_done"]


class NotFoundLine(Sortie):
    outcome: NotFoundOutcome = Field(
        description="`proposed` : la réponse à `replace`, rien n'a changé ; `resume_later` : la ligne "
        "est « à reprendre » ; `removed` : la ligne a quitté la liste ; `remove_recipe` : l'article "
        "compte dans des recettes, c'est elles qu'il faut retirer, rien n'a changé ; `already_done` : "
        "c'était déjà fait."
    )
    proposal: Proposal | None = Field(
        description="Pour `proposed`, le remplaçant sûr ; nul sans voisin sûr (« Je n'ai pas de remplaçant "
        "sûr ») et hors de `replace`."
    )
    allergies_known: bool | None = Field(
        description="Pour `proposed` : `false` tant que le foyer n'a pas dit ses allergies, le remplaçant "
        "n'a pas pu en tenir compte ; nul hors de `replace`."
    )
    recipes: list[RecipeToRemove] = Field(
        description="Pour `remove_recipe`, les recettes où l'article compte ; vide sinon."
    )
    ready_sessions: list[UUID] = Field(
        description="Pour `removed`, les sessions que « On fait sans » a rendues prêtes ; vide sinon."
    )


class ReplacementProposal(Sortie):
    proposal: Proposal | None = Field(
        description="Le remplaçant sûr ; nul sans remplaçant sûr (« Je n'ai pas de remplaçant sûr »)."
    )
    allergies_known: bool = Field(
        description="`false` tant que le foyer n'a pas dit ses allergies : le remplaçant n'a pas pu en tenir "
        "compte."
    )


class SubstitutionChoice(Entree):
    food_id: UUID = Field(description="Le remplaçant proposé par `not-found` ou `replacement-proposals`.")


class SubstitutedLine(Sortie):
    outcome: Literal["replaced"]
    line_key: str = Field(description="La ligne du remplaçant, qui prend la place de l'article.")
    ready_sessions: list[UUID] = Field(
        description="Les sessions que le remplaçant, déjà au placard, a rendues prêtes."
    )


class AtHomeLine(Sortie):
    outcome: Literal["at_home", "already_done"] = Field(
        description="`already_done` : la ligne était déjà dans « Déjà chez toi » ; rien n'a changé."
    )
    ready_sessions: list[UUID] = Field(description="Les sessions que ce geste a rendues prêtes.")
    shopping_list: ShoppingList


class ShoppingCompletion(Entree):
    mode: Literal["have_them", "keep_them", "remove"] = Field(
        description="Pour les articles qui restent à la session : `have_them` « Je les ai déjà », "
        "`keep_them` « Je repasserai », `remove` « Enlève-les »."
    )


class FinishedShopping(Sortie):
    state: Literal["menu", "shopping", "ready"] = Field(description="L'état de la session après le choix.")
    blocking: list[str] = Field(
        description="Les lignes qui retiennent encore la session : un ingrédient qui compte (ou, pour "
        "`keep_them`, une ligne déjà prise en partie). L'écran pose pour chacune la question de « Pas "
        "trouvé »."
    )
