"""Les statuts de `public.enregistre_une_habitude` (0241), de `public.dosage_d_une_habitude` (0242), de
`public.corrige_une_habitude` et de `public.supprime_une_habitude` (0304) qu'aucun banc d'intégration ne
provoque.

`aucun_foyer` : la personne quitte son foyer entre la dépendance qui l'y a trouvée et l'appel ;
`donnees_invalides` : la base juge un corps que le modèle a laissé passer ; `popote_au_repos` : remplacer la
disponibilité de Popote dérangerait les autres bancs (la fonction est jouée par `tests/db`). La route les
traduit quand même, et un statut qu'elle ne connaît pas est une faute de programmation, jamais une réponse.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import Request, Response

from popote_api.api.habitudes import (
    corrige_une_habitude,
    dose_une_habitude,
    enregistre_une_habitude,
    supprime_une_habitude,
)
from popote_api.errors import Probleme
from popote_api.schemas.habitudes import HabitChange, NewHabit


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


def requete_en_version_1() -> Request:
    return Request({"type": "http", "method": "PATCH", "headers": [(b"if-match", b'"v1"')]})


async def corrige_avec_le_statut(statut: str) -> None:
    membre = SimpleNamespace(personne=SimpleNamespace(curseur=CurseurFaux({"status": statut})))
    corps = HabitChange.model_validate({"name": "Mon goûter"})
    await corrige_une_habitude(uuid4(), corps, requete_en_version_1(), Response(), membre)  # type: ignore[arg-type]


async def supprime_avec_le_statut(statut: str) -> None:
    membre = SimpleNamespace(personne=SimpleNamespace(curseur=CurseurFaux({"status": statut})))
    await supprime_une_habitude(uuid4(), requete_en_version_1(), membre)  # type: ignore[arg-type]


@pytest.mark.parametrize("ecriture", [corrige_avec_le_statut, supprime_avec_le_statut])
@pytest.mark.parametrize(
    ("statut", "attendu"),
    [("aucun_foyer", (403, "aucun_foyer")), ("donnees_invalides", (422, "donnees_invalides"))],
)
async def test_corriger_ou_supprimer_traduit_un_refus_que_le_modele_n_a_pas_vu(
    ecriture: Any, statut: str, attendu: tuple[int, str]
) -> None:
    with pytest.raises(Probleme) as refus:
        await ecriture(statut)

    assert (refus.value.status, refus.value.code) == attendu


@pytest.mark.parametrize("ecriture", [corrige_avec_le_statut, supprime_avec_le_statut])
async def test_un_statut_inconnu_d_une_correction_est_une_faute_de_programmation(ecriture: Any) -> None:
    with pytest.raises(RuntimeError, match="statut_venu_d_ailleurs"):
        await ecriture("statut_venu_d_ailleurs")


async def dose_avec_le_resultat(resultat: dict[str, Any]) -> None:
    requete = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(horloge=lambda: datetime.now(UTC))))
    membre = SimpleNamespace(personne=SimpleNamespace(curseur=CurseurFaux(resultat)))
    await dose_une_habitude(uuid4(), requete, membre)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("back_at", "attendu"), [("2027-03-11T05:00:00+00:00", "2027-03-11T05:00:00Z"), (None, None)]
)
async def test_popote_au_repos_refuse_le_dosage_et_dit_quand_elle_revient(
    back_at: str | None, attendu: str | None
) -> None:
    with pytest.raises(Probleme) as refus:
        await dose_avec_le_resultat({"status": "popote_au_repos", "back_at": back_at})

    assert (refus.value.status, refus.value.code) == (409, "popote_au_repos")
    assert refus.value.extensions == {"back_at": attendu}


async def test_le_dosage_sans_foyer_est_refuse() -> None:
    with pytest.raises(Probleme) as refus:
        await dose_avec_le_resultat({"status": "aucun_foyer"})

    assert (refus.value.status, refus.value.code) == (403, "aucun_foyer")


async def test_un_statut_inconnu_du_dosage_est_une_faute_de_programmation() -> None:
    with pytest.raises(RuntimeError, match="statut_venu_d_ailleurs"):
        await dose_avec_le_resultat({"status": "statut_venu_d_ailleurs"})
