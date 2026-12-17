"""Le brouillon d'un ticket lu (plan Cuisiner C8c) : ce que la personne relit avant « Enregistrer ».

Ses lignes sont celles de `Receipt`, déjà nettoyées. Chacune porte l'aliment du référentiel quand la
reconnaissance est sûre, et la ligne de la liste qui l'attend. Le rapprochement se refait ici après chaque
correction : jamais repris du client.
"""

import re
from typing import Annotated, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from popote_api.domain.receipt import QUANTITY_DECIMALS, QUANTITY_MIN, Receipt, ReceiptLine, needs_check
from popote_api.domain.recipes.food_recognition import FoodIndex, recognize
from popote_api.domain.recipes.quantity import SURE_CONFIDENCE

# Les unités dont `tg_receipt_line_apprend` tire un prix au kilo ou au litre, celui que l'estimation de la
# liste ramène à ses grammes et ses centilitres ; toute autre unité donne un prix à l'unité.
LEARNED_UNITS: Final = frozenset({"g", "kg", "ml", "l"})
CENTILITRES_PER_LITRE: Final = 100
# Ce que le ticket imprime autour du nom (poids, volume, nombre, lot « 6X1L », initiales « V.E. », mentions
# de vente) : `recognize` le lisait comme des mots en trop, et « AUBERGINE VRAC » n'était plus sûre.
_PRINTED_NOISE: Final = re.compile(
    r"(?<!\S)(?:"
    r"(?:\d+x)?\d+(?:[.,]\d+)?(?:kg|gr?|mg|cl|ml|l|x)?|x\d+"
    r"|(?:[a-z]\.)+"
    r"|vrac|plein air|label rouge|ao[cp]|igp"
    r")(?!\S)"
)
# Sans son « demi », « LAIT 1/2 ECREME » devenait sûrement du lait écrémé.
_HALF: Final = re.compile(r"(?<!\S)1/2(?!\S)")


class DraftLine(ReceiptLine):
    food_id: UUID | None
    # Celle de l'aliment retenu ; 0 sans aliment.
    confidence: Annotated[float, Field(ge=0, le=1)]
    # `food:<id>` de la liste à acheter, quand elle attend cet aliment.
    line_key: str | None
    needs_check: bool


class DraftContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store: str | None
    total_cents: int | None
    needs_check: bool
    lines: list[DraftLine]

    def receipt(self) -> Receipt:
        """Le ticket tel que la personne le corrige : sans ce que le rapprochement y a ajouté."""
        return Receipt(
            store=self.store,
            total_cents=self.total_cents,
            lines=[
                ReceiptLine.model_validate(line.model_dump(include=set(ReceiptLine.model_fields)))
                for line in self.lines
            ],
        )


def draft_of(receipt: Receipt, index: FoodIndex, list_keys: frozenset[str]) -> DraftContent:
    return DraftContent(
        store=receipt.store,
        total_cents=receipt.total_cents,
        needs_check=needs_check(receipt),
        lines=[_matched(line, index, list_keys) for line in receipt.lines],
    )


def _matched(line: ReceiptLine, index: FoodIndex, list_keys: frozenset[str]) -> DraftLine:
    recognition = recognize(_food_name(line.label), index)
    food_id = None
    confidence = 0.0
    if recognition is not None and recognition.confidence >= SURE_CONFIDENCE:
        food_id, confidence = recognition.food_id, float(recognition.confidence)
    key = None if food_id is None else f"food:{food_id}"
    quantity, unit = _measure(line.quantity, line.unit)
    return DraftLine(
        label=line.label,
        quantity=quantity,
        unit=unit,
        price_cents=line.price_cents,
        food_id=food_id,
        confidence=confidence,
        line_key=key if key in list_keys else None,
        needs_check=food_id is None or line.price_cents is None,
    )


def _food_name(label: str) -> str:
    """Le nom de l'aliment dans le libellé imprimé ; le libellé entier s'il n'est fait que de bruit."""
    named = _PRINTED_NOISE.sub(" ", _HALF.sub("demi", label.casefold()))
    return " ".join(named.split()) or label


def _measure(quantity: float | None, unit: str | None) -> tuple[float | None, str | None]:
    if unit is None:
        return quantity, None
    folded = unit.strip().casefold()
    if folded in LEARNED_UNITS:
        return quantity, folded
    # Sous un dixième de centilitre, le litre perdrait la quantité : l'unité reste telle quelle.
    if folded == "cl" and quantity is not None and quantity >= CENTILITRES_PER_LITRE * QUANTITY_MIN:
        return round(quantity / CENTILITRES_PER_LITRE, QUANTITY_DECIMALS), "l"
    return quantity, unit
