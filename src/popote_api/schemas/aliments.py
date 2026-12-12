"""Les modèles de `/foods` : les aliments du foyer, et en apprendre un (plan « Aujourd'hui », P6).

`public.apprend_un_aliment` (0240) vérifie de nouveau les bornes de 0124 : la route refuse d'abord, pour qu'un
corps hors contrat soit un `422` qui pointe le champ en cause, jamais une erreur de la base. Les champs se
valident dans l'ordre où ils sont écrits : la base et la portion avant les valeurs, que 0124 borne une fois
ramenées à 100 g, exactement comme la base les ramène (au dixième, la moitié vers le haut).
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BeforeValidator, Field, ValidationInfo, field_validator, model_validator

from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.valeurs import au_dixieme, sans_controle

KCAL_MAX: Final = 900
GRAMMES_MAX: Final = 100
MACROS_MAX: Final = 105
PORTION_MIN: Final = 1
PORTION_MAX: Final = 5000

Base = Literal["per_100g", "per_portion"]
Valeur = Annotated[float, Field(ge=0, strict=True, allow_inf_nan=False), AfterValidator(au_dixieme)]
SOURCE_DE_LA_BASE: Final = {"main": "manual", "etiquette": "label", "code_barres": "barcode"}


def pour_100_g(valeur: float, base: Base, portion_g: float | None) -> Decimal:
    if base == "per_100g":
        return Decimal(str(valeur))
    assert portion_g is not None  # noqa: S101  # `per_portion` exige `portion_g`, validé avant
    return (Decimal(str(valeur)) * 100 / Decimal(str(portion_g))).quantize(Decimal("0.1"), ROUND_HALF_UP)


def _ramenee(valeur: float, info: ValidationInfo) -> Decimal | None:
    """`None` quand ce qui ramène à 100 g est déjà refusé : ce refus suffit, sans un second sur la valeur."""
    base = info.data.get("basis")
    if base is None or (base == "per_portion" and info.data.get("portion_g") is None):
        return None
    return pour_100_g(valeur, base, info.data.get("portion_g"))


class NewFood(Entree):
    id: UUID = Field(description="Créé par le client : le même `id` renvoyé n'apprend rien de plus.")
    name: Annotated[str, BeforeValidator(sans_controle)] = Field(
        min_length=1,
        max_length=80,
        description=(
            "1 à 80 caractères une fois retirés les caractères de contrôle et les espaces du bord ; gardé "
            "tel quel, comme une donnée. Unique dans le foyer, sans compter la casse, les accents ni les "
            "espaces."
        ),
    )
    basis: Base = Field(description="Des valeurs pour 100 g, ou pour une portion de `portion_g` grammes.")
    portion_g: (
        Annotated[
            float,
            Field(ge=PORTION_MIN, le=PORTION_MAX, strict=True, allow_inf_nan=False),
            AfterValidator(au_dixieme),
        ]
        | None
    ) = Field(
        None,
        validate_default=True,
        description=(
            f"Le poids d'une unité, de {PORTION_MIN} à {PORTION_MAX} g au dixième ; exigé par `per_portion`. "
            "Sans lui, l'aliment se compte au gramme."
        ),
    )
    unit: Annotated[str, BeforeValidator(sans_controle)] | None = Field(
        None,
        min_length=1,
        max_length=20,
        description=(
            "Ce qu'on mange (`pot`, `tranche`), qui pèse `portion_g` ; `portion` par défaut, jamais `g`. "
            "Sans `portion_g` : absente, ou `g`."
        ),
    )
    kcal: Valeur = Field(description=f"Au dixième ; au plus {KCAL_MAX} une fois ramenées à 100 g.")
    protein_g: Valeur = Field(description=f"Au dixième ; au plus {GRAMMES_MAX} g une fois ramenés à 100 g.")
    carb_g: Valeur | None = Field(None, description="Comme `protein_g` ; 0 si absent.")
    fat_g: Valeur | None = Field(None, description="Comme `protein_g` ; 0 si absent.")
    fiber_g: Valeur | None = Field(None, description="Comme `protein_g` ; 0 si absent.")
    source: Literal["manual", "label"] = Field(description="Tapées à la main, ou lues sur l'étiquette.")

    @field_validator("portion_g")
    @classmethod
    def _exigee_par_la_portion(cls, portion_g: float | None, info: ValidationInfo) -> float | None:
        if portion_g is None and info.data.get("basis") == "per_portion":
            raise ValeurRefusee("Des valeurs pour une portion exigent son poids.")
        return portion_g

    @field_validator("unit")
    @classmethod
    def _selon_la_portion(cls, unit: str | None, info: ValidationInfo) -> str | None:
        if unit is None or "portion_g" not in info.data:
            return unit
        au_gramme = unit.casefold() == "g"
        if info.data["portion_g"] is None and not au_gramme:
            raise ValeurRefusee("Une unité autre que le gramme exige son poids (`portion_g`).")
        if info.data["portion_g"] is not None and au_gramme:
            raise ValeurRefusee("Une unité qui pèse `portion_g` ne s'appelle pas « g ».")
        return unit

    @field_validator("kcal")
    @classmethod
    def _kcal_plausibles(cls, kcal: float, info: ValidationInfo) -> float:
        ramenees = _ramenee(kcal, info)
        if ramenees is not None and ramenees > KCAL_MAX:
            raise ValeurRefusee(f"Plus de {KCAL_MAX} kcal pour 100 g : une valeur lue en kJ ?")
        return kcal

    @field_validator("protein_g", "carb_g", "fat_g", "fiber_g")
    @classmethod
    def _grammes_plausibles(cls, grammes: float | None, info: ValidationInfo) -> float | None:
        ramenes = None if grammes is None else _ramenee(grammes, info)
        if ramenes is not None and ramenes > GRAMMES_MAX:
            raise ValeurRefusee(f"Plus de {GRAMMES_MAX} g pour 100 g.")
        return grammes

    @model_validator(mode="after")
    def _macros_plausibles(self) -> Self:
        macros = (self.protein_g, self.carb_g or 0, self.fat_g or 0)
        if sum(pour_100_g(g, self.basis, self.portion_g) for g in macros) > MACROS_MAX:
            raise ValeurRefusee(f"Protéines, glucides et lipides réunis dépassent {MACROS_MAX} g pour 100 g.")
        return self


class Per100g(Sortie):
    kcal: float
    protein_g: float


class HouseholdFood(Sortie):
    """Un aliment du foyer, ses valeurs pour 100 g ; `unit_g` est le poids d'une `unit` (1 pour `g`)."""

    id: UUID
    name: str
    per_100g: Per100g
    unit: str
    unit_g: float
    source: Literal["manual", "label", "barcode"]


def aliment_de_la_ligne(ligne: dict[str, object]) -> HouseholdFood:
    """Une ligne de `aliment` (0124), lue par la liste ou rendue par `apprend_un_aliment` (0240)."""
    return HouseholdFood.model_validate(
        {
            "id": ligne["id"],
            "name": ligne["label"],
            "per_100g": {"kcal": ligne["kcal_100g"], "protein_g": ligne["protein_100g"]},
            "unit": ligne["unite"],
            "unit_g": ligne["unite_g"],
            "source": SOURCE_DE_LA_BASE[str(ligne["source"])],
        }
    )


class FoodTaken(ProblemDetails, Sortie):
    """`aliment_existe` rend l'aliment du foyer qui porte déjà ce nom : le reprendre, ou changer de nom."""

    food: HouseholdFood | None = Field(None, description="Présent pour `aliment_existe` seulement.")
