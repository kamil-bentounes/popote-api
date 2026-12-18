"""« Ajouter un article » : la quantité dite se garde comme la liste l'écrit, au dixième, à partir de 0,1."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from popote_api.schemas.shopping_list import NewItem


def _item(amount: float, unit: str = "g") -> dict[str, object]:
    return {"id": str(uuid4()), "name": "Safran", "quantity": {"amount": amount, "unit": unit}}


@pytest.mark.parametrize(("amount", "unit"), [(0.1, "g"), (12.5, "cl"), (100_000, "g")])
def test_un_article_dit_au_dixieme_est_garde_tel_quel(amount: float, unit: str) -> None:
    item = NewItem.model_validate(_item(amount, unit))

    assert item.quantity is not None
    assert item.quantity.amount == amount


@pytest.mark.parametrize("amount", [0.0001, 0.05])
def test_un_article_sous_le_dixieme_est_refuse(amount: float) -> None:
    # Banc (l.947) : « Sel 0,0001 g » entrait dans la liste, qui l'écrivait « Sel 0 g ».
    with pytest.raises(ValidationError, match=r"greater than or equal to 0\.1"):
        NewItem.model_validate(_item(amount))


def test_un_article_plus_fin_que_le_dixieme_est_refuse() -> None:
    with pytest.raises(ValidationError, match="au dixième au plus"):
        NewItem.model_validate(_item(12.34))
