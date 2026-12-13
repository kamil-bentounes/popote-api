"""`calculer` (plan socle 0.5 IA, I6) : une somme, un écart ou une portion faits par le serveur, en décimal
exact, plutôt que par le modèle. Sans accès aux données.
"""

from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from functools import reduce
from operator import add, mul, sub, truediv
from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from popote_api.ia.charge import Projection, Provenance
from popote_api.ia.outils.outil import Arguments, Limits, Outcome, ToolContext, refuse

MAX_DIGITS: Final = 18
Number = Annotated[Decimal, Field(max_digits=MAX_DIGITS, allow_inf_nan=False)]
_OPERATORS: Final = {"somme": add, "difference": sub, "produit": mul, "quotient": truediv}
# Le produit de vingt nombres de 18 chiffres en a 360 : rien ne s'arrondit avant le résultat, hors quotient.
_CONTEXT: Final = Context(prec=400)


class CalculationArguments(Arguments):
    operation: Literal["somme", "difference", "produit", "quotient", "arrondi"] = Field(
        description="« difference » et « quotient » partent du premier nombre ; « arrondi » en prend un seul."
    )
    nombres: tuple[Number, ...] = Field(min_length=1, max_length=20)
    decimales: int = Field(default=2, ge=0, le=6, description="Les décimales du résultat.")

    @model_validator(mode="after")
    def _operands_fit_the_operation(self) -> Self:
        if self.operation == "arrondi" and len(self.nombres) != 1:
            raise ValueError("arrondi prend un seul nombre")
        if self.operation in ("difference", "quotient") and len(self.nombres) < 2:
            raise ValueError(f"{self.operation} prend au moins deux nombres")
        return self


class Calculation(Projection):
    provenance = Provenance.SYSTEM

    result: Decimal


class Calculator:
    arguments = CalculationArguments

    async def run(self, context: ToolContext, arguments: CalculationArguments, limits: Limits) -> Outcome:
        with localcontext(_CONTEXT):
            try:
                value = (
                    arguments.nombres[0]
                    if arguments.operation == "arrondi"
                    else reduce(_OPERATORS[arguments.operation], arguments.nombres)
                )
                result = value.quantize(Decimal(1).scaleb(-arguments.decimales), rounding=ROUND_HALF_UP)
            except ZeroDivisionError:
                return refuse("Division par zéro.")
        if result.adjusted() >= MAX_DIGITS:
            return refuse(f"Ce résultat dépasse {MAX_DIGITS} chiffres avant la virgule.")
        return Outcome(Calculation(result=result).render())
