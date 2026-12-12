"""Les statuts de `public.enregistre_une_habitude` (0241) qu'aucun banc d'intégration ne provoque.

`aucun_foyer` : la personne quitte son foyer entre la dépendance qui l'y a trouvée et l'appel ;
`donnees_invalides` : la base juge un corps que le modèle a laissé passer. La route les traduit quand même,
et un statut qu'elle ne connaît pas est une faute de programmation, jamais une réponse.
"""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import Response

from popote_api.api.habitudes import enregistre_une_habitude
from popote_api.errors import Probleme
from popote_api.schemas.habitudes import NewHabit


class CurseurFaux:
    def __init__(self, resultat: dict[str, Any]) -> None:
        self.resultat = resultat

    async def execute(self, requete: object, parametres: object = None) -> None:
        pass

    async def fetchone(self) -> dict[str, Any]:
        return {"resultat": self.resultat}


async def enregistre_avec_le_statut(statut: str) -> None:
    corps = NewHabit.model_validate(
        {"id": str(uuid4()), "name": "Mon yaourt", "items": [{"food_id": str(uuid4()), "usual_quantity": 1}]}
    )
    membre = SimpleNamespace(personne=SimpleNamespace(curseur=CurseurFaux({"status": statut})))
    await enregistre_une_habitude(corps, Response(), membre)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("statut", "attendu"),
    [("aucun_foyer", (403, "aucun_foyer")), ("donnees_invalides", (422, "donnees_invalides"))],
)
async def test_un_refus_de_la_base_que_le_modele_n_a_pas_vu_est_traduit(
    statut: str, attendu: tuple[int, str]
) -> None:
    with pytest.raises(Probleme) as refus:
        await enregistre_avec_le_statut(statut)

    assert (refus.value.status, refus.value.code) == attendu


async def test_un_statut_inconnu_est_une_faute_de_programmation() -> None:
    with pytest.raises(RuntimeError, match="statut_venu_d_ailleurs"):
        await enregistre_avec_le_statut("statut_venu_d_ailleurs")
