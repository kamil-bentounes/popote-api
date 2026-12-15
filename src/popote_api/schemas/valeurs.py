"""Les règles que plusieurs corps de requête partagent : un texte sans caractère de contrôle, la précision."""

import unicodedata
from dataclasses import dataclass
from typing import Any, Final

from pydantic import GetCoreSchemaHandler, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, core_schema

from popote_api.errors import ValeurRefusee

# Aucun caractère de contrôle (catégorie Unicode `Cc`, exactement ce que `[[:cntrl:]]` désigne dans la base).
SANS_CONTROLE: Final = r"^[^\x00-\x1f\x7f-\x9f]*$"


@dataclass(frozen=True, slots=True)
class Precision:
    """Au plus `decimales` chiffres après la virgule : refusé au-delà, et dit au contrat (`multipleOf`).

    À poser après les bornes du `Field` : une contrainte placée après un validateur sort du contrat.
    """

    decimales: int
    refus: str

    def verifie(self, valeur: float) -> float:
        if round(valeur, self.decimales) != valeur:
            raise ValeurRefusee(self.refus)
        return valeur

    def __get_pydantic_core_schema__(self, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        return core_schema.no_info_after_validator_function(self.verifie, handler(source))

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {**handler(schema), "multipleOf": 10.0**-self.decimales}


AU_DIXIEME: Final = Precision(1, "Une valeur se donne au dixième au plus.")
AU_MILLIEME: Final = Precision(3, "Une quantité se donne au millième au plus.")


def sans_controle(valeur: object) -> object:
    """Retire les caractères de contrôle, puis les blancs du bord ; une autre valeur passe telle quelle."""
    if not isinstance(valeur, str):
        return valeur
    return "".join(c for c in valeur if unicodedata.category(c) != "Cc").strip()
