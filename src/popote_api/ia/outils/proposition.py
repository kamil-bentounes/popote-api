"""Les propositions de l'assistant, qui n'écrivent rien : la personne choisit.

`proposer_navigation` (plan socle 0.5 IA, I6) : un écran, que l'interface ouvre si la personne le veut. Le
serveur choisit le libellé et les paramètres qui tiennent ; le modèle ne fait que nommer un écran du
catalogue. Un écran sensible (supprimer son compte, quitter le foyer, la banque…) n'est jamais proposé : le
modèle ne le voit pas dans le schéma, et le serveur le refuse quand même. On n'y va qu'en le demandant (graphe
`naviguer`).

`proposer_reglage` (plan Foyer et réglages, G22 ; spec Foyer § 9.4) : l'un des quatre réglages de la
personne qui parle, et rien d'autre (ni le nom du foyer, ni les appareils, ni l'autre membre : le schéma n'a
aucun champ pour eux). Le serveur relit le réglage du moment et écrit le récapitulatif ; la personne le valide
d'un toucher (`public.ia_valide_le_bloc`), jamais par un message.
"""

from collections.abc import Mapping
from typing import Any, Final, Literal, Self

from pydantic import Field, StrictBool, StrictInt, create_model, field_validator, model_validator

from popote_api.domain.goals import BOUNDS
from popote_api.ia.charge import Projection, Provenance
from popote_api.ia.gabarits_reglage import COLORS, WHICH_SUBJECTS, Color, Subject, compose_setting, summarize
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


SettingName = Literal["objectifs", "notifications", "repas_a_remplir", "couleur"]
SpokenSubject = Literal["frigo", "semaine", "budget", "foyer"]
_SUBJECTS: Final[Mapping[SpokenSubject, Subject]] = {
    "frigo": "fridge",
    "semaine": "week",
    "budget": "budget",
    "foyer": "household",
}
_FIELDS: Final[Mapping[SettingName, frozenset[str]]] = {
    "objectifs": frozenset({"energie_kcal", "proteines_g"}),
    "notifications": frozenset({"sujet", "allumer"}),
    "repas_a_remplir": frozenset({"midi", "soir"}),
    "couleur": frozenset({"couleur"}),
}
_FIELDS_OF_ALL: Final = frozenset().union(*_FIELDS.values())
# Un premier objectif, ou un objectif écrit avant les bornes d'aujourd'hui : rien à reprendre de lui.
_BOTH_GOALS: Final = "Cet objectif se règle avec l'énergie et les protéines ensemble."
_WAITING: Final = "Le réglage est montré à la personne, qui le valide ou non."


class SettingArguments(Arguments):
    reglage: SettingName = Field(description="Le réglage ; ses seuls champs suivent.")
    energie_kcal: StrictInt | None = Field(
        default=None, description="objectifs : l'énergie par jour, de 1 200 à 4 000 kcal, par pas de 50."
    )
    proteines_g: StrictInt | None = Field(
        default=None, description="objectifs : les protéines par jour, de 40 à 250 g, par pas de 5."
    )
    sujet: SpokenSubject | None = Field(
        default=None, description="notifications : le sujet ; absent si la personne ne l'a pas dit."
    )
    allumer: StrictBool | None = Field(default=None, description="notifications : allumer, ou couper.")
    midi: StrictBool | None = Field(default=None, description="repas_a_remplir : remplir le midi, ou non.")
    soir: StrictBool | None = Field(default=None, description="repas_a_remplir : remplir le soir, ou non.")
    couleur: Color | None = Field(
        default=None, description="couleur : la sienne. Vert se dit menthe, bleu ciel, violet lilas."
    )

    @field_validator("energie_kcal")
    @classmethod
    def _energy_in_bounds(cls, value: int | None) -> int | None:
        if value is not None and not BOUNDS["energy_kcal"].contains(value):
            raise ValueError("hors bornes")
        return value

    @field_validator("proteines_g")
    @classmethod
    def _protein_in_bounds(cls, value: int | None) -> int | None:
        if value is not None and not BOUNDS["protein_g"].contains(value):
            raise ValueError("hors bornes")
        return value

    @model_validator(mode="after")
    def _fields_of_the_setting(self) -> Self:
        given = {name for name in _FIELDS_OF_ALL if getattr(self, name) is not None}
        if not given <= _FIELDS[self.reglage]:
            raise ValueError("un champ d'un autre réglage")
        missing = self.allumer is None if self.reglage == "notifications" else not given
        if missing:
            raise ValueError("rien à régler")
        return self

    def demand(self) -> dict[str, Any]:
        """L'action de 0541, sans les valeurs que la personne n'a pas dites : la base les reprend du réglage
        du moment. Les notifications sans sujet n'en ont pas."""
        match self.reglage:
            case "objectifs":
                values = {"energy_kcal": self.energie_kcal, "protein_g": self.proteines_g}
                return {"kind": "set_goals"} | {
                    key: value for key, value in values.items() if value is not None
                }
            case "notifications":
                assert self.sujet is not None  # noqa: S101  # `run` pose la question avant
                return {
                    "kind": "set_notification_subject",
                    "subject": _SUBJECTS[self.sujet],
                    "enabled": self.allumer,
                }
            case "repas_a_remplir":
                values = {"lunch": self.midi, "dinner": self.soir}
                return {"kind": "set_meals_to_fill"} | {
                    key: value for key, value in values.items() if value is not None
                }
            case "couleur":
                assert self.couleur is not None  # noqa: S101  # le validateur l'exige
                return {"kind": "set_color", "color_slot": COLORS.index(self.couleur) + 1}


class SettingProposal:
    arguments = SettingArguments

    async def run(self, context: ToolContext, arguments: SettingArguments, limits: Limits) -> Outcome:
        if arguments.reglage == "notifications" and arguments.sujet is None:
            return Outcome(Proposed(proposed=WHICH_SUBJECTS).render(), reply=WHICH_SUBJECTS)
        recap = await summarize(context.base, context.person, arguments.demand())
        if recap is None:
            return refuse(_BOTH_GOALS)
        composed = compose_setting(recap)
        if isinstance(composed, str):
            return Outcome(Proposed(proposed=composed).render(), reply=composed)
        return Outcome(Proposed(proposed=_WAITING).render(), setting=composed)
