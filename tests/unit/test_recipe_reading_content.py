"""Une lecture devient le contenu d'un brouillon (`api.recipe_readings.draft_content`) : les bornes du
brouillon retirent ce qui ne s'y écrit pas, et refusent ce qui ne tiendrait qu'en tronquant.

Recettes inventées.
"""

from dataclasses import replace
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

import pytest

from popote_api.api.recipe_readings import draft_content
from popote_api.domain.recipes.durations import StepNature, TimeOrigin
from popote_api.domain.recipes.food_recognition import Candidate, Recognition
from popote_api.domain.recipes.plausibility import CookedFood
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.reading import Failure, Part, Reading, ReadLine, ReadRecipeStep
from popote_api.schemas.recipe_drafts import DraftContent

CHICKEN = uuid5(NAMESPACE_URL, "poulet")
TURKEY = uuid5(NAMESPACE_URL, "dinde")

LINE = ReadLine(
    text="400 g de poulet",
    quantity=Decimal(400),
    unit="g",
    name="poulet",
    recognition=Recognition(
        (Candidate(CHICKEN, "Poulet, cru", Decimal("0.9")), Candidate(TURKEY, "Dinde, crue", Decimal("0.4")))
    ),
)
STEP = ReadRecipeStep(
    text="Cuire le poulet 25 minutes au four à 200 °C.",
    verb="cuire",
    nature=StepNature.ALONE,
    minutes=25,
    time_origin=TimeOrigin.WRITTEN,
    appliance="four",
    temperature_c=200,
    cooks=CookedFood.POULTRY,
    hands_minutes=None,
)
READING = Reading(
    title="Poulet de Léa",
    servings=4,
    servings_origin=ServingsOrigin.WRITTEN,
    lines=(LINE,),
    steps=(STEP,),
)


def _content(reading: Reading) -> DraftContent:
    content = draft_content(reading)
    assert isinstance(content, DraftContent)
    return content


def test_une_lecture_s_ecrit_entiere_dans_le_brouillon() -> None:
    content = _content(READING)

    assert (content.title, content.servings, content.servings_origin) == (
        "Poulet de Léa",
        4,
        ServingsOrigin.WRITTEN,
    )
    [line] = content.ingredients
    assert (line.text, line.quantity, line.unit, line.name) == ("400 g de poulet", 400.0, "g", "poulet")
    assert (line.food_id, line.confidence, line.candidates) == (CHICKEN, 0.9, [CHICKEN, TURKEY])
    [step] = content.steps
    assert (step.text, step.nature, step.minutes, step.time_origin) == (
        STEP.text,
        StepNature.ALONE,
        25,
        TimeOrigin.WRITTEN,
    )
    assert (step.verb, step.appliance_type, step.temperature_c, step.cooks) == (
        "cuire",
        "four",
        200,
        CookedFood.POULTRY,
    )
    assert line.id != step.id
    assert DraftContent.model_validate(content.model_dump(mode="json")) == content


def test_une_ligne_non_reconnue_n_a_ni_aliment_ni_candidat() -> None:
    content = _content(replace(READING, lines=(replace(LINE, recognition=None),)))

    [line] = content.ingredients
    assert (line.food_id, line.confidence, line.candidates) == (None, 1.0, [])


def test_une_quantite_hors_borne_laisse_la_ligne_sans_quantite() -> None:
    content = _content(replace(READING, lines=(replace(LINE, quantity=Decimal(100_001)),)))

    [line] = content.ingredients
    assert (line.text, line.quantity, line.unit, line.food_id) == ("400 g de poulet", None, None, CHICKEN)


def test_un_nom_trop_long_n_est_pas_appris_mais_l_aliment_reste() -> None:
    content = _content(replace(READING, lines=(replace(LINE, name="p" * 121),)))

    [line] = content.ingredients
    assert (line.name, line.food_id) == (None, CHICKEN)


def test_une_duree_de_plus_de_deux_jours_est_demandee() -> None:
    marinated = replace(STEP, text="Laisser mariner 50 heures.", minutes=3000)

    content = _content(replace(READING, steps=(marinated,)))

    [step] = content.steps
    assert (step.minutes, step.time_origin) == (None, None)


def test_les_gestes_d_une_etape_sans_toi_s_ecrivent_dans_le_brouillon_dans_ses_bornes() -> None:
    gratin = replace(STEP, text="Couper le poulet et cuire 25 minutes au four.", hands_minutes=6)

    [step] = _content(replace(READING, steps=(gratin,))).steps
    [endless] = _content(replace(READING, steps=(replace(gratin, hands_minutes=3000),))).steps

    assert (step.hands_minutes, step.minutes) == (6, 25)
    assert (endless.hands_minutes, endless.minutes) == (None, 25)


def test_un_appareil_du_catalogue_est_garde() -> None:
    content = _content(replace(READING, steps=(replace(STEP, appliance="micro_ondes"),)))

    [step] = content.steps
    assert (step.appliance_type, step.cooks) == ("micro_ondes", CookedFood.POULTRY)


def test_un_appareil_hors_du_catalogue_n_est_pas_garde() -> None:
    content = _content(replace(READING, steps=(replace(STEP, appliance="barbecue"),)))

    [step] = content.steps
    assert (step.appliance_type, step.cooks) == (None, CookedFood.POULTRY)


def test_une_temperature_hors_borne_n_est_pas_gardee() -> None:
    content = _content(replace(READING, steps=(replace(STEP, temperature_c=1500),)))

    [step] = content.steps
    assert step.temperature_c is None


def test_des_parts_hors_borne_sont_supposees() -> None:
    content = _content(replace(READING, servings=50))

    assert (content.servings, content.servings_origin) == (None, ServingsOrigin.ASSUMED)


def test_les_recettes_d_un_texte_nomment_leurs_lignes_et_leurs_etapes() -> None:
    sauce = replace(LINE, text="20 cl de crème", name="crème", recognition=None)
    content = _content(
        replace(
            READING,
            lines=(LINE, sauce),
            parts=(Part("Le poulet", lines=(0,), steps=(0,)), Part("La sauce", lines=(1,), steps=())),
        )
    )

    chicken, cream = content.ingredients
    [step] = content.steps
    assert [(part.title, part.ingredient_ids, part.step_ids) for part in content.parts] == [
        ("Le poulet", [chicken.id], [step.id]),
        ("La sauce", [cream.id], []),
    ]


def test_une_seule_recette_n_a_pas_de_recettes() -> None:
    assert _content(READING).parts == []


@pytest.mark.parametrize(
    "reading",
    [
        replace(READING, title="T" * 121),
        replace(READING, lines=(LINE,) * 61),
        replace(READING, steps=(STEP,) * 41),
        replace(READING, lines=(replace(LINE, text="x" * 201),)),
        replace(READING, steps=(replace(STEP, text="x" * 601),)),
        replace(
            READING,
            lines=(LINE, LINE),
            parts=(Part("T" * 121, lines=(0,), steps=(0,)), Part("La sauce", lines=(1,), steps=())),
        ),
    ],
    ids=["titre", "lignes", "etapes", "ligne", "etape", "titre-d-une-recette"],
)
def test_ce_qui_ne_tiendrait_qu_en_tronquant_est_trop_grand(reading: Reading) -> None:
    assert draft_content(reading) is Failure.TOO_LARGE


def test_le_brouillon_tient_tout_juste_aux_bornes() -> None:
    content = _content(
        replace(
            READING,
            title="T" * 120,
            servings=20,
            lines=tuple(replace(LINE, text="x" * 200, quantity=Decimal(100_000)) for _ in range(60)),
            steps=tuple(replace(STEP, text="x" * 600, minutes=2880, temperature_c=1000) for _ in range(40)),
        )
    )

    assert (len(content.ingredients), len(content.steps), content.servings) == (60, 40, 20)
    assert content.ingredients[0].quantity == 100_000
    assert (content.steps[0].minutes, content.steps[0].temperature_c) == (2880, 1000)
    assert len({line.id for line in content.ingredients} | {step.id for step in content.steps}) == 100
