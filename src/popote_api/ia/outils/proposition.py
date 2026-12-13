"""`proposer_navigation` (plan socle 0.5 IA, I6) : l'assistant propose un écran, l'interface l'ouvre si la
personne le veut. Le serveur choisit le libellé et les paramètres qui tiennent ; le modèle ne fait que nommer
un écran du catalogue.

Un écran sensible (supprimer son compte, quitter le foyer, la banque…) n'est jamais proposé : le modèle ne le
voit pas dans le schéma, et le serveur le refuse quand même. On n'y va qu'en le demandant (graphe `naviguer`).
"""

from typing import Any, Literal

from pydantic import Field, StrictInt, create_model

from popote_api.ia.charge import Projection, Provenance
from popote_api.ia.outils.ecrans import Catalogue, DateParam
from popote_api.ia.outils.outil import Arguments, Destination, Limits, Outcome, ToolContext, refuse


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
