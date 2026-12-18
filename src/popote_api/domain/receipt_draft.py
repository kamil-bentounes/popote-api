"""Le brouillon d'un ticket lu (plan Cuisiner C8c) : ce que la personne relit avant « Enregistrer ».

Ses lignes sont celles de `Receipt`, déjà nettoyées. Chacune porte l'aliment du référentiel quand la
reconnaissance est sûre, et la ligne de la liste qui l'attend : celle de son aliment, sinon celle qui porte le
même nom (une ligne écrite à la main n'a pas d'aliment). Le rapprochement se refait ici après chaque
correction : jamais repris du client.
"""

import re
from collections.abc import Mapping
from typing import Annotated, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from popote_api.domain.receipt import QUANTITY_DECIMALS, QUANTITY_MIN, Receipt, ReceiptLine, needs_check
from popote_api.domain.recipes.food_recognition import Candidate, FoodIndex, recognize, stems
from popote_api.domain.recipes.ingredient_line import WrittenForm
from popote_api.domain.recipes.quantity import SURE_CONFIDENCE

# Les unités dont `tg_receipt_line_apprend` tire un prix au kilo ou au litre, celui que l'estimation de la
# liste ramène à ses grammes et ses centilitres ; toute autre unité donne un prix à l'unité.
LEARNED_UNITS: Final = frozenset({"g", "kg", "ml", "l"})
CENTILITRES_PER_LITRE: Final = 100
# Ce que le ticket imprime autour du nom (poids, volume, nombre, lot « 6X1L », initiales « V.E. », mentions
# de vente, calibre « extra fins », coupe « pavé ») : `recognize` le lisait comme des mots en trop, et
# « AUBERGINE VRAC » n'était plus sûre.
_PRINTED_NOISE: Final = re.compile(
    r"(?<!\S)(?:"
    r"(?:\d+x)?\d+(?:[.,]\d+)?(?:kg|gr?|mg|cl|ml|l|x)?|x\d+"
    r"|(?:[a-z]\.)+"
    r"|vrac|plein air|label rouge|ao[cp]|igp"
    r"|(?:extra|tr[eè]s) fins?|pav[eé]s?(?: de)?"
    r")(?!\S)"
)
# « CHOCOLAT NOIR DESSERT » est du chocolat à pâtisser, pas une crème dessert.
_BAKING_CHOCOLATE: Final = re.compile(r"(?<!\S)(chocolat(?: noir)?) dessert(?!\S)")
# La boîte et son format (« BTE 4/4 ») disent la conserve, que le nom de l'aliment ne dit pas.
_CAN: Final = re.compile(r"(?<!\S)(?:bte|bo[iî]te|conserve)(?: \d/\d)?(?!\S)")
_POTATOES: Final = re.compile(r"(?<!\S)pdt(?!\S)")
# Sans son « demi », « LAIT 1/2 ECREME » devenait sûrement du lait écrémé.
_HALF: Final = re.compile(r"(?<!\S)1/2(?!\S)")
# Un nom de la liste et celui du ticket se comparent sans la mesure écrite : « 25 cl », « T55 », « 5% ».
_MEASURE_WORDS: Final = frozenset({"g", "gr", "kg", "mg", "cl", "ml", "l", "x"})


class DraftLine(ReceiptLine):
    food_id: UUID | None
    # Celle de l'aliment retenu ; 0 sans aliment.
    confidence: Annotated[float, Field(ge=0, le=1)]
    # La clé de la ligne de la liste qui attend l'article : celle de son aliment, sinon celle du même nom.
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


def draft_of(receipt: Receipt, index: FoodIndex, on_the_list: Mapping[str, str]) -> DraftContent:
    """`on_the_list` : les lignes de la liste, leur clé et leur nom."""
    words_on_the_list = {key: _compared(name) for key, name in on_the_list.items()}
    return DraftContent(
        store=receipt.store,
        total_cents=receipt.total_cents,
        needs_check=needs_check(receipt),
        lines=[_matched(line, index, words_on_the_list) for line in receipt.lines],
    )


def _matched(
    line: ReceiptLine, index: FoodIndex, words_on_the_list: Mapping[str, tuple[str, ...]]
) -> DraftLine:
    food = _sure_food(line.label, index, words_on_the_list)
    food_key = None if food is None else f"food:{food.food_id}"
    words = _compared(line.label)
    line_key = (
        food_key
        if food_key in words_on_the_list
        else next((key for key, listed in words_on_the_list.items() if words and listed == words), None)
    )
    quantity, unit = _measure(line.quantity, line.unit)
    return DraftLine(
        label=line.label,
        quantity=quantity,
        unit=unit,
        price_cents=line.price_cents,
        food_id=None if food is None else food.food_id,
        confidence=0.0 if food is None else float(food.confidence),
        line_key=line_key,
        needs_check=(food is None and line_key is None) or line.price_cents is None,
    )


def _sure_food(label: str, index: FoodIndex, on_the_list: Mapping[str, object]) -> Candidate | None:
    """L'aliment sûr que la liste attend, sinon le premier sûr. Le ticket ne dit ni « cru » ni « d'élevage » :
    entre aliments aussi sûrs l'un que l'autre, la liste tranche."""
    name, forms = _food_name(label)
    recognition = recognize(name, index, forms)
    if recognition is None:
        return None
    sure = [candidate for candidate in recognition.candidates if candidate.confidence >= SURE_CONFIDENCE]
    listed = (candidate for candidate in sure if f"food:{candidate.food_id}" in on_the_list)
    return next(listed, sure[0] if sure else None)


def _compared(name: str) -> tuple[str, ...]:
    """Les mots d'un nom, pliés et sans pluriel, sans ce que le ticket imprime autour ni la mesure écrite."""
    return tuple(
        word
        for word in stems(_food_name(name)[0])
        if word not in _MEASURE_WORDS and not any(char.isdigit() for char in word)
    )


def _food_name(label: str) -> tuple[str, frozenset[WrittenForm]]:
    """Le nom de l'aliment dans le libellé imprimé, le libellé entier s'il n'est fait que de bruit, et l'état
    que le libellé en dit."""
    named, cans = _CAN.subn(" ", label.casefold())
    named = _BAKING_CHOCOLATE.sub(r"\1", _POTATOES.sub("pomme de terre", _HALF.sub("demi", named)))
    named = " ".join(_PRINTED_NOISE.sub(" ", named).split())
    return named or label, frozenset({WrittenForm.CANNED}) if cans else frozenset()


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
