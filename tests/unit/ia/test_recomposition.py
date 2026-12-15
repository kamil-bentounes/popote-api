"""Recomposer un récapitulatif sans modèle (plan 0.5 IA, I13b2) : une correction de la personne, le repas
qu'elle répond, ou le repas qui a changé depuis la composition.

Les lectures sont simulées ; la base réelle est dans `tests/integration/ia/test_blocs.py`. Données inventées.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from popote_api.ia.blocs import MealRecap, RecapLine, RecapQuantity, compose_recap
from popote_api.ia.graphes.etat import MealTarget
from popote_api.ia.rapprochement import (
    QUANTITY_QUESTION,
    VALUES_QUESTION,
    Correction,
    Found,
    HouseholdFood,
    PlannedDish,
    ReferenceFood,
    recompose,
)

PERSON = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER = UUID("00000000-0000-4000-8000-0000000000a2")
PORTION = UUID("00000000-0000-4000-8000-0000000000d4")
FOOD = UUID("00000000-0000-4000-8000-0000000000e5")
TODAY = date(2026, 11, 20)
LUNCH = MealTarget(day=TODAY, meal="lunch", portion_id=None)
LUNCH_WITH_DISH = MealTarget(day=TODAY, meal="lunch", portion_id=PORTION)
LASAGNA = PlannedDish("Lasagnes bolognaise", Decimal("612.5"), Decimal("31.25"), already_noted=False)
YOGURT = HouseholdFood(FOOD, Decimal("60"), Decimal("4"), Decimal("125"))
BREAD = ReferenceFood(Decimal("270"), Decimal("8.8"))


@dataclass
class Finder:
    """Les lectures sous la RLS, simulées ; `asked` : les noms qu'on a cherchés."""

    foods_by_label: dict[str, Found] = field(default_factory=dict)
    planned: PlannedDish | None = None
    asked: list[str] = field(default_factory=list)
    eaters: list[UUID] = field(default_factory=list)

    async def planned_dish(self, person: UUID, target: MealTarget, *, eater: UUID) -> PlannedDish | None:
        self.eaters.append(eater)
        return self.planned if target.portion_id is not None else None

    async def foods(self, person: UUID, labels: Sequence[str]) -> list[Found]:
        self.asked.extend(labels)
        return [self.foods_by_label.get(label, Found()) for label in labels]


def line(label: str, quantity: RecapQuantity | None, **fields: Any) -> RecapLine:
    values: dict[str, Any] = {
        "id": uuid4(),
        "mark": "compris",
        "label": label,
        "quantity": quantity,
        "kcal": None,
        "protein_g": None,
        "source": None,
        "food_id": None,
        "question": None,
        "already_noted": False,
    }
    return RecapLine.model_validate(values | fields)


def grams(value: float) -> RecapQuantity:
    return RecapQuantity(value=value, unit="g")


def yogurt_line(value: float = 125) -> RecapLine:
    return line("yaourt", grams(value), kcal=75, protein_g=5.0, source="foyer", food_id=FOOD)


def estimated_line(quantity: RecapQuantity | None = None) -> RecapLine:
    return line("tarte", quantity or grams(150), mark="estime", kcal=400, protein_g=6.0, source="modele")


def correction(
    quantity: RecapQuantity | None = None, kcal: int | None = None, protein_g: str | None = None
) -> Correction:
    return Correction(
        quantity=quantity, kcal=kcal, protein_g=None if protein_g is None else Decimal(protein_g)
    )


async def recomposed(
    finder: Finder,
    recap: MealRecap,
    target: MealTarget | None,
    corrections: dict[UUID, Correction] | None = None,
    *,
    everything: bool = False,
) -> MealRecap:
    return await recompose(
        finder,
        PERSON,
        recap.lines,
        target,
        corrections or {},
        everything=everything,
        person_id=recap.person_id,
    )


async def test_une_quantite_corrigee_recalcule_la_ligne_et_garde_son_identifiant() -> None:
    yogurt, pie = yogurt_line(), estimated_line()
    finder = Finder({"yaourt": Found(household=YOGURT)})

    recap = await recomposed(
        finder,
        compose_recap(LUNCH, [yogurt, pie]),
        LUNCH,
        {yogurt.id: correction(RecapQuantity(value=2, unit="piece"))},
    )

    first, second = recap.lines
    assert (first.id, first.mark, first.quantity, first.kcal, first.protein_g) == (
        yogurt.id,
        "compris",
        grams(250),
        150,
        10.0,
    )
    assert second == pie
    assert finder.asked == ["yaourt"]
    assert (recap.total.kcal, recap.can_validate) == (550, True)


async def test_les_valeurs_dites_dans_la_correction_font_foi() -> None:
    pie = estimated_line()

    recap = await recomposed(
        Finder(), compose_recap(LUNCH, [pie]), LUNCH, {pie.id: correction(kcal=350, protein_g="5")}
    )

    (corrected,) = recap.lines
    assert (corrected.mark, corrected.source, corrected.kcal, corrected.protein_g) == (
        "compris",
        "dit",
        350,
        5.0,
    )
    assert corrected.quantity == pie.quantity
    assert recap.total.estimated is False


async def test_sans_modele_une_estimation_suit_la_quantite_dans_la_meme_unite() -> None:
    pie = estimated_line()

    recap = await recomposed(Finder(), compose_recap(LUNCH, [pie]), LUNCH, {pie.id: correction(grams(300))})

    (corrected,) = recap.lines
    assert (corrected.mark, corrected.source, corrected.quantity) == ("estime", "modele", grams(300))
    assert (corrected.kcal, corrected.protein_g) == (800, 12.0)


async def test_une_ligne_recomposee_garde_ce_que_l_estimation_a_dit_de_son_emballage() -> None:
    homemade = estimated_line().model_copy(update={"packaged": False})

    recap = await recomposed(
        Finder(), compose_recap(LUNCH, [homemade]), LUNCH, {homemade.id: correction(grams(300))}
    )

    assert recap.lines[0].packaged is False


def test_une_ligne_enregistree_avant_l_emballage_garde_l_etiquette_proposee() -> None:
    saved = estimated_line().model_dump(mode="json")
    del saved["packaged"]

    assert RecapLine.model_validate(saved).packaged is True


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (grams(150), RecapQuantity(value=2, unit="piece")),
        (grams(1500), grams(4000)),
        (None, grams(100)),
    ],
    ids=["autre-unite", "au-dela-des-bornes", "aucune-valeur-avant"],
)
async def test_une_estimation_qui_ne_se_deduit_pas_demande_ses_calories(
    before: RecapQuantity | None, after: RecapQuantity
) -> None:
    if before is None:
        pie = line("tarte", None, mark="a_preciser", question=QUANTITY_QUESTION)
    else:
        pie = line("tarte", before, mark="estime", kcal=4000, protein_g=60.0, source="modele")

    recap = await recomposed(Finder(), compose_recap(LUNCH, [pie]), LUNCH, {pie.id: correction(after)})

    (corrected,) = recap.lines
    assert (corrected.mark, corrected.question, corrected.quantity) == ("a_preciser", VALUES_QUESTION, after)
    assert (corrected.kcal, corrected.protein_g, corrected.source) == (None, None, None)
    assert recap.can_validate is False


async def test_une_ligne_a_preciser_qui_recoit_sa_quantite_se_calcule() -> None:
    bread = line("pain", None, mark="a_preciser", question=QUANTITY_QUESTION)
    finder = Finder({"pain": Found(reference=BREAD)})

    recap = await recomposed(finder, compose_recap(LUNCH, [bread]), LUNCH, {bread.id: correction(grams(60))})

    (corrected,) = recap.lines
    assert (corrected.mark, corrected.source, corrected.kcal, corrected.protein_g) == (
        "compris",
        "ciqual",
        162,
        5.3,
    )
    assert (corrected.question, recap.can_validate) == (None, True)


async def test_des_chips_sans_marque_recoivent_une_poignee_et_une_estimation_du_referentiel() -> None:
    """« Une poignée » sur des chips, sans modèle : la moyenne des chips du référentiel, dite estimée."""
    chips = line("chips", None, mark="a_preciser", question=QUANTITY_QUESTION)
    finder = Finder(
        {"chips": Found(reference=ReferenceFood(Decimal("529.5"), Decimal("5.24"), averaged=True))}
    )

    recap = await recomposed(finder, compose_recap(LUNCH, [chips]), LUNCH, {chips.id: correction(grams(30))})

    (handful,) = recap.lines
    assert (handful.mark, handful.source, handful.kcal, handful.protein_g) == ("estime", "ciqual", 159, 1.6)
    assert (recap.total.estimated, recap.can_validate) == (True, True)


async def test_le_repas_repondu_rapproche_chaque_ligne_du_plat_prevu() -> None:
    lasagna = line("les lasagnes", None, mark="a_preciser", question=QUANTITY_QUESTION)
    yogurt = yogurt_line()
    finder = Finder({"yaourt": Found(household=YOGURT)}, planned=LASAGNA)

    recap = await recomposed(finder, compose_recap(None, [lasagna, yogurt]), LUNCH_WITH_DISH, everything=True)

    dish, kept = recap.lines
    assert (dish.id, dish.mark, dish.source, dish.kcal) == (lasagna.id, "compris", "plat_prevu", 613)
    assert (kept.id, kept.kcal, kept.source) == (yogurt.id, 75, "foyer")
    assert (recap.target, recap.question, recap.missing, recap.can_validate) == (
        LUNCH_WITH_DISH,
        None,
        0,
        True,
    )


async def test_la_part_partie_garde_les_valeurs_du_plat_mais_les_dit_estimees() -> None:
    dish = line(
        "les lasagnes", RecapQuantity(value=1, unit="portion"), kcal=613, protein_g=31.3, source="plat_prevu"
    )

    recap = await recomposed(Finder(), compose_recap(LUNCH_WITH_DISH, [dish]), LUNCH, everything=True)

    (again,) = recap.lines
    assert (again.mark, again.source, again.kcal, again.protein_g) == ("estime", "modele", 613, 31.3)
    assert (recap.total.estimated, recap.can_validate) == (True, True)


async def test_tout_rapprocher_de_nouveau_garde_ce_que_la_personne_avait_dit() -> None:
    said = line("tarte", grams(150), kcal=380, protein_g=5.0, source="dit")

    recap = await recomposed(Finder(), compose_recap(LUNCH, [said]), LUNCH_WITH_DISH, everything=True)

    (again,) = recap.lines
    assert (again.id, again.mark, again.source, again.kcal, again.protein_g) == (
        said.id,
        "compris",
        "dit",
        380,
        5.0,
    )


async def test_sans_repas_la_question_du_repas_revient_et_les_lignes_restent() -> None:
    yogurt = yogurt_line()
    finder = Finder()

    recap = await recomposed(finder, compose_recap(LUNCH, [yogurt]), None)

    assert recap.lines == [yogurt]
    assert (recap.target, recap.can_validate) == (None, False)
    assert recap.question is not None
    assert finder.asked == []


@pytest.mark.parametrize("target", [LUNCH_WITH_DISH, None], ids=["repas-repondu", "repas-perdu"])
async def test_le_repas_de_l_autre_le_reste_et_se_rapproche_de_sa_part(target: MealTarget | None) -> None:
    lasagna = line("les lasagnes", None, mark="a_preciser", question=QUANTITY_QUESTION)
    finder = Finder(planned=LASAGNA)

    recap = await recomposed(
        finder, compose_recap(LUNCH, [lasagna], person_id=OTHER), target, everything=True
    )

    assert recap.person_id == OTHER
    assert finder.eaters == ([] if target is None else [OTHER])
