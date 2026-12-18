"""Ce qu'un ticket de caisse lu garde (plan d'API Cuisiner C8, `nettoie` ; plan socle 0.6, J8).

D'un ticket ne restent que des libellés, des quantités et des prix : aucun numéro de carte, de fidélité ni
code-barres, que le modèle les ait recopiés ou non ; une remise de fidélité garde son montant, sans quoi le
total ne tomberait plus juste. Le nettoyage se fait à la validation de `Receipt` : une lecture n'existe que
nettoyée, et c'est elle que le cache de résultats garde et que la route rendra. Les nombres d'une ligne sont
bornés assez bas pour ne jamais porter un numéro de huit chiffres.
"""

import re
import unicodedata
from typing import Annotated, Final, Self

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from popote_api.schemas.valeurs import sans_controle

LABEL_MAX: Final = 80
UNIT_MAX: Final = 20
LINES_MAX: Final = 60
QUANTITY_MAX: Final = 1000
# Au millième (le gramme, le millilitre), une quantité tient en sept chiffres au plus.
QUANTITY_DECIMALS: Final = 3
QUANTITY_MIN: Final = 10**-QUANTITY_DECIMALS
# 999,99 € pour une ligne, 9 999,99 € pour le ticket : cinq et six chiffres.
LINE_PRICE_MAX: Final = 99_999
TOTAL_MAX: Final = 999_999
# Au-delà, la somme des lignes ne dit plus le total : une ligne a été mal lue, retirée ou oubliée.
TOLERANCE_PERCENT: Final = 2

# Huit chiffres ou plus, séparés ou non par une espace (insécable comprise), un point ou un tiret ; un chiffre
# masqué (•, *, X) compte comme un chiffre.
_LONG_NUMBER: Final = re.compile(r"[\d•*X](?:[\s.\-]?[\d•*X]){7,}")
_DIGIT_RUN: Final = re.compile(r"\d(?:[\s.\-]?\d)*")
# Sur le texte sans accents : « carte », « fidélité », « CB » et « n° » annoncent un numéro, lu ou non.
_IDENTIFIER_WORD: Final = re.compile(r"carte|fidelite|\bcb\b|\bn\s*[°º]")
_CARD_LENGTHS: Final = range(13, 20)
# EAN-8, UPC-A, EAN-13 et GTIN-14.
_BARCODE_LENGTHS: Final = frozenset({8, 12, 13, 14})
# Le libellé d'une remise qui nomme ou porte un identifiant : il n'en garde aucun fragment.
_DISCOUNT_LABEL: Final = "Remise"


Store = Annotated[str, BeforeValidator(sans_controle), Field(max_length=LABEL_MAX)]
TotalCents = Annotated[int, Field(ge=0, le=TOTAL_MAX)]


class ReceiptLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Annotated[str, BeforeValidator(sans_controle), Field(min_length=1, max_length=LABEL_MAX)]
    quantity: (
        Annotated[
            float,
            Field(ge=QUANTITY_MIN, le=QUANTITY_MAX, allow_inf_nan=False),
            AfterValidator(lambda quantity: round(quantity, QUANTITY_DECIMALS)),
        ]
        | None
    )
    unit: Annotated[str, BeforeValidator(sans_controle), Field(max_length=UNIT_MAX)] | None
    # Négatif pour une remise.
    price_cents: Annotated[int, Field(ge=-LINE_PRICE_MAX, le=LINE_PRICE_MAX)] | None


Lines = Annotated[list[ReceiptLine], Field(max_length=LINES_MAX)]


class Receipt(BaseModel):
    """La lecture d'un ticket, `TicketLu` du plan Cuisiner."""

    model_config = ConfigDict(extra="forbid")

    store: Store | None
    lines: Lines
    total_cents: TotalCents | None

    @model_validator(mode="after")
    def _keep_only_labels_quantities_and_prices(self) -> Self:
        """Une ligne qui nomme ou porte une carte, une fidélité ou un code-barres disparaît entière, sauf une
        remise, qui ne garde que son montant ; d'une autre, seuls les longs numéros partent. Rejouée sur une
        lecture gardée, elle n'y change rien."""
        self.store = None if self.store is None or _identifies(self.store) else _without_numbers(self.store)
        kept: list[ReceiptLine] = []
        for line in self.lines:
            if _identifies(line.label) or (line.unit is not None and _identifies(line.unit)):
                if line.price_cents is not None and line.price_cents < 0:
                    kept.append(
                        ReceiptLine(
                            label=_DISCOUNT_LABEL, quantity=None, unit=None, price_cents=line.price_cents
                        )
                    )
                continue
            label = _without_numbers(line.label)
            if label is None:
                continue
            unit = None if line.unit is None else _without_numbers(line.unit)
            kept.append(line.model_copy(update={"label": label, "unit": unit}))
        self.lines = kept
        return self


def needs_check(receipt: Receipt) -> bool:
    """« À vérifier » : la somme des lignes s'écarte du total de plus de 2 %, ou rien ne permet de la
    comparer (pas de total, pas de ligne, une ligne sans prix)."""
    prices = [line.price_cents for line in receipt.lines if line.price_cents is not None]
    if receipt.total_cents is None or not receipt.lines or len(prices) < len(receipt.lines):
        return True
    return abs(sum(prices) - receipt.total_cents) * 100 > receipt.total_cents * TOLERANCE_PERCENT


def _identifies(text: str) -> bool:
    if _IDENTIFIER_WORD.search(_folded(text)):
        return True
    for run in _DIGIT_RUN.finditer(text):
        digits = re.sub(r"\D", "", run.group())
        if (len(digits) in _CARD_LENGTHS and _luhn_valid(digits)) or (
            len(digits) in _BARCODE_LENGTHS and _gs1_valid(digits)
        ):
            return True
    return False


def _without_numbers(text: str) -> str | None:
    """Le texte sans ses longs numéros, ses blancs resserrés ; `None` s'il n'en reste rien."""
    return " ".join(_LONG_NUMBER.sub(" ", text).split()) or None


def _folded(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(character for character in decomposed if unicodedata.category(character) != "Mn")


def _luhn_valid(digits: str) -> bool:
    total = 0
    for rank, character in enumerate(reversed(digits)):
        value = int(character) * (2 if rank % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def _gs1_valid(digits: str) -> bool:
    weighted = (int(character) * (3 if rank % 2 else 1) for rank, character in enumerate(reversed(digits)))
    return sum(weighted) % 10 == 0
