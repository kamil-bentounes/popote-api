"""`proposer_avance` (spec Budget § 9 ; migration 0604) : une dépense en liquide ou des charges à deux payées
de son propre compte, dites par la personne. Le modèle ne fait que nommer le genre, qui a payé (elle ou
l'autre), le jour, les charges par leur libellé et les montants ; le serveur trouve les charges, refuse ce
que le Budget refuserait et écrit le récapitulatif. Rien n'est noté avant « Valider »
(`public.ia_valide_le_bloc`).
"""

from datetime import date
from typing import Annotated, Any, Final, Literal, Self

from pydantic import Field, StrictBool, StringConstraints, field_validator, model_validator

from popote_api.ia.gabarits_argent import MoneyKind, compose_money, refusal_reply, summarize_money
from popote_api.ia.outils.outil import Arguments, Limits, Outcome, ToolContext, refuse
from popote_api.ia.outils.proposition import Proposed

MAX_LINES: Final = 10
_PAYERS: Final = {"moi": "me", "l_autre": "other"}
# Des mots, séparés d'une espace, d'une apostrophe ou d'un trait d'union : ni chiffre, ni ponctuation.
_WORDS: Final = r"^[^\W\d_]+(?:['\u2019 -][^\W\d_]+)*$"
_WAITING: Final = "Le récapitulatif est montré à la personne, qui le valide ou non."
# Ce que le modèle peut corriger en relisant le Budget ; le reste se dit à la personne.
_FOR_THE_MODEL: Final = {
    "charge_inconnue": "Aucune charge à deux de ce genre ne porte ce nom : lis le budget pour les nommer.",
    "charge_en_double": "La même charge est nommée deux fois.",
    "date_invalide": "Ce jour est hors du mois en cours, ou à venir.",
}


class MoneyLineArguments(Arguments):
    charge: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = Field(
        description="Le libellé de la charge ou du poste, tel que le budget le nomme."
    )
    montant_euros: Annotated[float, Field(strict=True, gt=0, lt=100_000)] = Field(
        description="Le montant payé, en euros, au centime près."
    )

    @field_validator("montant_euros")
    @classmethod
    def _to_the_cent(cls, value: float) -> float:
        if abs(value * 100 - round(value * 100)) > 1e-6:
            raise ValueError("au centime près")
        return value


class MoneyArguments(Arguments):
    genre: MoneyKind = Field(
        description="`depense` : un achat d'un poste (courses…) ; `avance` : des charges à deux payées de "
        "son propre compte au lieu du compte joint."
    )
    qui: Literal["moi", "l_autre"] = Field(
        description="Qui a payé : la personne qui parle, ou l'autre membre."
    )
    jour: date | None = Field(default=None, description="Le jour payé (AAAA-MM-JJ) ; absent : aujourd'hui.")
    lignes: list[MoneyLineArguments] = Field(
        min_length=1, max_length=MAX_LINES, description="Une seule pour une dépense ; une par charge avancée."
    )
    liquide: StrictBool = Field(default=False, description="Une dépense payée en espèces.")
    lieu: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=40, pattern=_WORDS),
        ]
        | None
    ) = Field(default=None, description="Où, pour une dépense, en quelques mots : « au marché ».")

    @model_validator(mode="after")
    def _shape_of_its_kind(self) -> Self:
        if self.genre == "depense" and len(self.lignes) != 1:
            raise ValueError("une dépense a une seule ligne")
        if self.genre == "avance" and (self.liquide or self.lieu is not None):
            raise ValueError("une avance n'est ni en liquide ni dans un lieu")
        return self

    def demand(self, today: date) -> dict[str, Any]:
        return {
            "genre": self.genre,
            "payer": _PAYERS[self.qui],
            "incurred_on": (self.jour or today).isoformat(),
            "lines": [
                {"label": line.charge, "amount_cents": round(line.montant_euros * 100)}
                for line in self.lignes
            ],
        }


class MoneyProposal:
    arguments = MoneyArguments

    async def run(self, context: ToolContext, arguments: MoneyArguments, limits: Limits) -> Outcome:
        recap = await summarize_money(context.base, context.person, arguments.demand(context.today))
        status = recap["status"]
        if status in _FOR_THE_MODEL:
            return refuse(_FOR_THE_MODEL[status])
        if status != "ok":
            said = refusal_reply(recap)
            return Outcome(Proposed(proposed=said).render(), reply=said)
        proposal = compose_money(arguments.genre, recap, cash=arguments.liquide, place=arguments.lieu)
        return Outcome(Proposed(proposed=_WAITING).render(), money=proposal)
