"""Les propositions de l'assistant : rien ne s'y écrit, la personne choisit.

`proposer_navigation` (plan socle 0.5 IA, I6) : l'assistant propose un écran, l'interface l'ouvre si la
personne le veut. Le serveur choisit le libellé et les paramètres qui tiennent ; le modèle ne fait que nommer
un écran du catalogue. Un écran sensible (supprimer son compte, quitter le foyer, la banque…) n'est jamais
proposé : le modèle ne le voit pas dans le schéma, et le serveur le refuse quand même. On n'y va qu'en le
demandant (graphe `naviguer`).

`proposer_fait` (I11d) : l'assistant propose de retenir un fait, que la personne valide dans un bloc. Le
schéma n'a que les catégories et les valeurs fermées de `faits.py` : un soin, un régime ou une croyance n'a
aucune case où entrer. Un aliment est cherché dans la table de référence, sous la session de la personne ; le
fait porte cette référence, jamais le nom que le modèle a écrit.
"""

from collections.abc import Mapping
from typing import Annotated, Any, Final, Literal, Self

from psycopg.errors import InvalidParameterValue
from pydantic import Field, StrictInt, StringConstraints, create_model, model_validator

from popote_api.ia.charge import Projection, Provenance
from popote_api.ia.faits import (
    FOOD_CATEGORIES,
    MAX_FACTS,
    VALUES,
    Category,
    FactContent,
    FactObject,
    ProposedFact,
    Scope,
    Value,
    label,
)
from popote_api.ia.outils.ecrans import Catalogue, DateParam
from popote_api.ia.outils.outil import Arguments, Destination, Limits, Outcome, ToolContext, refuse

FOOD: Final = "select public.ia_lit_aliment(%s) as result"
# Ce que la portée tient déjà, sous la session : les faits `moi` de la personne ou ceux du foyer.
HELD: Final = "select public.ia_lit_le_fait(%s, %s, %s, %s) as result"
_NO_FOOD: Final = "Aucun aliment de la table de référence ne porte ce nom : ce goût ne se retient pas."
_KNOWN: Final = "Ce fait est déjà retenu."
_FULL: Final = "Popote retient déjà 60 faits ici : la personne doit en retirer un dans ses réglages."


class Proposed(Projection):
    provenance = Provenance.SYSTEM

    proposed: str


class NavigationArguments(Arguments):
    ecran: str
    parametres: Arguments


class NavigationProposal:
    def __init__(self, catalogue: Catalogue) -> None:
        self._catalogue = catalogue
        offered = tuple(
            screen.id for screen in catalogue.screens if screen.available and not screen.sensitive
        )
        # Une valeur hors bornes est écartée (`settle_params`), pas refusée : l'écran s'ouvre quand même.
        parameters: dict[str, Any] = {
            param.name: (
                (str | None, Field(default=None, max_length=10, description=_date_description(param)))
                if isinstance(param, DateParam)
                else (
                    StrictInt | None,
                    Field(default=None, description=f"Un entier de {param.minimum} à {param.maximum}."),
                )
            )
            for param in catalogue.model_params
        }
        screens: Any = Literal[offered]  # un `Literal` construit à l'exécution, que mypy ne peut pas lire
        parameters_model = create_model("NavigationParameters", __base__=Arguments, **parameters)
        self.arguments: type[NavigationArguments] = create_model(
            "NavigationArguments",
            __base__=NavigationArguments,
            ecran=(screens, Field(description="L'écran proposé, tel que le catalogue le nomme.")),
            parametres=(parameters_model, Field(default_factory=parameters_model)),
        )

    async def run(self, context: ToolContext, arguments: NavigationArguments, limits: Limits) -> Outcome:
        screen = self._catalogue.screen(arguments.ecran)
        if not screen.opens_for(context.viewer):
            return refuse("Cet écran ne se propose pas d'ici.")
        params = screen.settle_params(arguments.parametres.model_dump(), context.viewer, context.today)
        return Outcome(Proposed(proposed=screen.title).render(), Destination(screen.id, screen.title, params))


def _date_description(param: DateParam) -> str:
    return f"Un jour (AAAA-MM-JJ), d'aujourd'hui à {param.max_days_ahead} jours."


class FactArguments(Arguments):
    categorie: Category = Field(
        description="`aime`, `n_aime_pas`, `evite_par_gout` : un goût, avec `aliment` ; les autres, avec "
        "`valeur`."
    )
    portee: Scope = Field(description="`moi` : la personne qui parle ; `foyer` : tout le foyer.")
    aliment: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = (
        Field(default=None, description="Le nom de l'aliment, pour un goût.")
    )
    valeur: Value | None = Field(
        default=None, description="La valeur, pour une habitude, le matériel ou le rythme."
    )

    @model_validator(mode="after")
    def _one_object_of_its_category(self) -> Self:
        if self.categorie in FOOD_CATEGORIES:
            valid = self.aliment is not None and self.valeur is None
        else:
            valid = self.aliment is None and self.valeur in VALUES[self.categorie]
        if not valid:
            raise ValueError("un aliment pour un goût, une valeur de sa catégorie sinon")
        return self


class FactProposal:
    arguments = FactArguments

    async def run(self, context: ToolContext, arguments: FactArguments, limits: Limits) -> Outcome:
        try:
            async with context.base.personne(context.person) as cursor:
                food: Mapping[str, Any] | None = None
                if arguments.aliment is not None:
                    await cursor.execute(FOOD, (arguments.aliment,))
                    found = await cursor.fetchone()
                    references = [] if found is None else found["result"]["reference"]
                    if not references:
                        return refuse(_NO_FOOD)
                    food = references[0]
                fact_object = FactObject(
                    food_id=None if food is None else food["id"], valeur=arguments.valeur
                )
                await cursor.execute(
                    HELD, (arguments.categorie, arguments.portee, fact_object.food_id, fact_object.valeur)
                )
                held = await cursor.fetchone()
        except InvalidParameterValue as error:
            # Une recherche sans lettre ni chiffre : aucun aliment ne s'y trouve.
            if error.diag.message_primary != "ia_recherche_invalide":
                raise
            return refuse(_NO_FOOD)
        if held is None:
            raise RuntimeError("une lecture de l'assistant rend toujours une ligne")
        if held["result"]["known"]:
            return refuse(_KNOWN)
        if held["result"]["held"] >= MAX_FACTS:
            return refuse(_FULL)
        food_name = None if food is None else str(food["name"])
        fact_label = label(arguments.categorie, food_name or str(arguments.valeur))
        content = FactContent(categorie=arguments.categorie, portee=arguments.portee, objet=fact_object)
        return Outcome(
            Proposed(proposed=fact_label).render(),
            fact=ProposedFact(content=content, label=fact_label, food_name=food_name),
        )
