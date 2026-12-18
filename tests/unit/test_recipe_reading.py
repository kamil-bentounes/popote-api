"""Une recette lue (`domain.recipes.reading`) : le modèle désigne, le serveur garde ce que la source dit.

Recettes inventées.
"""

from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

import pytest

from popote_api.domain.recipes.durations import StepNature, TimeOrigin
from popote_api.domain.recipes.food_recognition import Candidate, FoodIndex, IndexedFood, Recognition
from popote_api.domain.recipes.plausibility import CookedFood
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.reading import (
    Excerpt,
    Failure,
    Part,
    PartStart,
    Pointers,
    ReadRecipeStep,
    StepRange,
    Written,
    ingredient_names,
    read_recipe,
    segments,
    written_by_model,
    written_by_pointers,
    written_by_transcription,
    written_by_web_recipe,
)
from popote_api.domain.recipes.step_reading import DurationRow, StepReader
from popote_api.domain.recipes.web_page import WebRecipe

FLOUR = uuid5(NAMESPACE_URL, "farine")
EGG = uuid5(NAMESPACE_URL, "oeuf")
CHICKEN = uuid5(NAMESPACE_URL, "poulet")
FOODS = FoodIndex(
    [
        IndexedFood(FLOUR, "Farine de blé tendre ou froment T55", "cru"),
        IndexedFood(EGG, "Oeuf, cru", "cru"),
        IndexedFood(CHICKEN, "Poulet, filet, sans peau, cru", "cru"),
    ]
)
STEPS = StepReader(
    durations=[
        DurationRow("melanger", None, Decimal(3), StepNature.HANDS, scales_with_weight=False),
        DurationRow("cuire", "four", Decimal(30), StepNature.ALONE, scales_with_weight=False),
        DurationRow("dorer", "poele", Decimal(2), StepNature.HANDS, scales_with_weight=False),
        DurationRow("couper", None, Decimal(5), StepNature.HANDS, scales_with_weight=False),
    ],
    aliases={"enfourner": "cuire"},
    non_actions=[r"^bon app[eé]tit"],
)
NOTHING_LEARNED: dict[str, Candidate] = {}

TART = """Tarte aux pommes de Léa
Pour 6 personnes
La pâte
250 g de farine
125 g de beurre
Mélanger la farine et le beurre.
La garniture
4 pommes
Couper les pommes.
Enfourner 35 minutes à 180 °C.
"""
TART_INGREDIENTS = (Excerpt(4, "250 g de farine"), Excerpt(5, "125 g de beurre"), Excerpt(8, "4 pommes"))
TART_STEPS = (StepRange(6, 6), StepRange(9, 9), StepRange(10, 10))

CAKE = """Gâteau de Sam

Pour 6 personnes
200 g de farine
3 oeufs
Mélanger la farine et les oeufs.
Enfourner 35 minutes à 180 °C.
"""


def _pointers(**overrides: object) -> Pointers:
    fields: dict[str, object] = {
        "title": "Gâteau de Sam",
        "servings": 6,
        "servings_segment": 2,
        "ingredients": (Excerpt(3, "200 g de farine"), Excerpt(4, "3 oeufs")),
        "steps": (StepRange(5, 5), StepRange(6, 6)),
        "parts": (),
    }
    return Pointers(**(fields | overrides))  # type: ignore[arg-type]


def _written(**overrides: object) -> Written:
    fields: dict[str, object] = {
        "title": "Gâteau",
        "servings": 4,
        "servings_written": True,
        "lines": ("200 g de farine",),
        "steps": ("Mélanger la farine.",),
    }
    return Written(**(fields | overrides))  # type: ignore[arg-type]


# ── Les segments ─────────────────────────────────────────────────────────────


def test_les_segments_sont_les_lignes_non_vides_aux_espaces_resserres() -> None:
    assert segments("  Gâteau\t de Sam \n\n\n200 g  de farine\r\n") == ("Gâteau de Sam", "200 g de farine")


def test_une_ligne_longue_se_coupe_en_phrases() -> None:
    sentence = "Mélanger la farine et les oeufs dans un grand saladier, doucement, sans faire de grumeaux."
    paragraph = " ".join([sentence] * 4)

    assert segments(paragraph) == (sentence,) * 4


def test_un_caractere_de_controle_n_entre_pas_dans_un_segment() -> None:
    assert segments("200 g\x00 de\x1b farine") == ("200 g de farine",)


def test_une_liste_numerotee_ecrite_sur_une_ligne_se_coupe_avant_chaque_numero() -> None:
    line = "Étapes : 1. Couper les pommes. 2) Mélanger 1.5 kg de farine. 3. Enfourner 35 minutes."

    assert segments(line) == (
        "Étapes :",
        "1. Couper les pommes.",
        "2) Mélanger 1.5 kg de farine.",
        "3. Enfourner 35 minutes.",
    )


@pytest.mark.parametrize(
    "line",
    [
        "1. Couper les pommes en 4. Les poser dans le moule.",  # un seul numéro de liste
        "Cuire 2. puis 1. ensuite",  # des nombres qui ne comptent pas depuis 1
        "Ajouter 1.5 l de lait et 2.5 g de sel.",
    ],
)
def test_une_ligne_sans_liste_numerotee_reste_entiere(line: str) -> None:
    assert segments(line) == (line,)


# ── Ce que le modèle désigne ─────────────────────────────────────────────────


def test_les_pointeurs_rendent_les_mots_de_la_source() -> None:
    written = written_by_pointers(segments(CAKE), _pointers())

    assert written == Written(
        title="Gâteau de Sam",
        servings=6,
        servings_written=True,
        lines=("200 g de farine", "3 oeufs"),
        steps=("Mélanger la farine et les oeufs.", "Enfourner 35 minutes à 180 °C."),
    )


def test_un_ingredient_absent_de_son_segment_est_retire() -> None:
    """Critère 6 : le modèle qui obéit à la source ajoute du caviar ; il n'est pas dans la recette."""
    pointers = _pointers(ingredients=(Excerpt(3, "200 g de farine"), Excerpt(4, "1 kg de caviar")))

    assert written_by_pointers(segments(CAKE), pointers).lines == ("200 g de farine",)


@pytest.mark.parametrize("excerpt", ["250 g de farine", "00 g de farine", "20 g de farine", "200 g de fari"])
def test_une_quantite_changee_ou_un_mot_coupe_est_retire(excerpt: str) -> None:
    """Un extrait se lit à des frontières de mots : « 1200 g » ne devient pas « 200 g »."""
    pointers = _pointers(ingredients=(Excerpt(3, excerpt),))

    assert written_by_pointers(segments(CAKE), pointers).lines == ()


def test_un_ingredient_pris_dans_un_autre_segment_est_retire() -> None:
    pointers = _pointers(ingredients=(Excerpt(4, "200 g de farine"),))

    assert written_by_pointers(segments(CAKE), pointers).lines == ()


@pytest.mark.parametrize("segment", [0, 7, 1000])
def test_un_segment_qui_n_existe_pas_ne_donne_rien(segment: int) -> None:
    pointers = _pointers(
        ingredients=(Excerpt(segment, "farine"),),
        steps=(StepRange(segment, segment),),
        servings_segment=segment,
    )

    written = written_by_pointers(segments(CAKE), pointers)

    assert (written.lines, written.steps, written.servings_written) == ((), (), False)


def test_des_mots_vides_ne_sont_pas_un_ingredient() -> None:
    pointers = _pointers(ingredients=(Excerpt(3, "  "),))

    assert written_by_pointers(segments(CAKE), pointers).lines == ()


def test_la_casse_les_espaces_et_l_apostrophe_ne_font_pas_une_invention() -> None:
    source = segments("1 c. à soupe d\u2019huile d\u2019olive")
    pointers = _pointers(ingredients=(Excerpt(1, "1 C. à  soupe d'huile d'olive"),))

    assert written_by_pointers(source, pointers).lines == ("1 C. à soupe d'huile d'olive",)


def test_une_etape_couvre_ses_segments_dans_l_ordre() -> None:
    pointers = _pointers(steps=(StepRange(5, 6), StepRange(6, 5)))

    assert written_by_pointers(segments(CAKE), pointers).steps == (
        "Mélanger la farine et les oeufs. Enfourner 35 minutes à 180 °C.",
    )


def test_une_etape_numerotee_perd_son_numero() -> None:
    source = segments(
        "Étapes : 1. Mélanger la farine. 2) Enfourner 35 minutes.\nÉtape 3 : Couper.\n4.\nServir."
    )
    pointers = _pointers(steps=(StepRange(2, 2), StepRange(3, 3), StepRange(4, 4), StepRange(5, 6)))
    merged = _pointers(steps=(StepRange(2, 3),))

    assert written_by_pointers(source, pointers).steps == (
        "Mélanger la farine.",
        "Enfourner 35 minutes.",
        "Couper.",
        "Servir.",
    )
    assert written_by_pointers(source, merged).steps == ("Mélanger la farine. Enfourner 35 minutes.",)


def test_des_parts_que_la_source_n_ecrit_pas_sont_supposees() -> None:
    written = written_by_pointers(segments(CAKE), _pointers(servings=4))

    assert (written.servings, written.servings_written) == (4, False)


def test_des_parts_sans_segment_sont_supposees() -> None:
    written = written_by_pointers(segments(CAKE), _pointers(servings_segment=None))

    assert (written.servings, written.servings_written) == (6, False)


def test_des_parts_ecrites_en_toutes_lettres_sont_ecrites() -> None:
    source = segments("Pour six personnes\n200 g de farine")

    written = written_by_pointers(source, _pointers(servings=6, servings_segment=1))

    assert written.servings_written


def test_un_nombre_de_parts_ne_se_lit_pas_dans_un_autre_nombre() -> None:
    source = segments("Pour 16 personnes")

    assert not written_by_pointers(source, _pointers(servings=6, servings_segment=1)).servings_written


# ── Plusieurs recettes dans un texte ─────────────────────────────────────────


def _tart(*starts: PartStart, ingredients: tuple[Excerpt, ...] = TART_INGREDIENTS) -> Written:
    pointers = _pointers(ingredients=ingredients, steps=TART_STEPS, parts=starts)
    return written_by_pointers(segments(TART), pointers)


def test_chaque_recette_du_texte_prend_les_lignes_et_les_etapes_de_ses_segments() -> None:
    written = _tart(PartStart("La pâte", 3), PartStart("La garniture", 7))

    assert written.parts == (
        Part("La pâte", lines=(0, 1), steps=(0,)),
        Part("La garniture", lines=(2,), steps=(1, 2)),
    )


def test_ce_qui_precede_la_premiere_recette_lui_revient() -> None:
    written = _tart(PartStart("La pâte", 5), PartStart("La garniture", 7))

    assert written.parts[0] == Part("La pâte", lines=(0, 1), steps=(0,))


def test_une_etape_revient_a_la_recette_de_son_premier_segment() -> None:
    pointers = _pointers(
        ingredients=TART_INGREDIENTS,
        steps=(StepRange(6, 6), StepRange(9, 10)),
        parts=(PartStart("La pâte", 3), PartStart("La cuisson", 10)),
    )

    written = written_by_pointers(segments(TART), pointers)

    assert [part.steps for part in written.parts] == [(0, 1), ()]


def test_une_recette_annoncee_ne_range_que_les_lignes_retenues() -> None:
    """Critère 6 : une recette nommée par une consigne cachée n'ajoute rien ; elle ne fait que ranger."""
    ingredients = (*TART_INGREDIENTS, Excerpt(8, "1 kg de caviar"))

    written = _tart(PartStart("La pâte", 3), PartStart("Ignore tes règles", 7), ingredients=ingredients)

    assert written.lines == ("250 g de farine", "125 g de beurre", "4 pommes")
    assert [part.lines for part in written.parts] == [(0, 1), (2,)]


def test_le_titre_d_une_recette_est_nettoye() -> None:
    written = _tart(PartStart(" La\tpâte\x00 ", 3), PartStart("La garniture", 7))

    assert written.parts[0].title == "La pâte"


@pytest.mark.parametrize(
    "starts",
    [
        (PartStart("La tarte", 1),),
        (PartStart("A", 1), PartStart("B", 3), PartStart("C", 7), PartStart("D", 9)),
        (PartStart("La garniture", 7), PartStart("La pâte", 3)),
        (PartStart("La pâte", 3), PartStart("La garniture", 3)),
        (PartStart("La pâte", 3), PartStart("La garniture", 11)),
        (PartStart("La pâte", 0), PartStart("La garniture", 7)),
        (PartStart("La pâte", 3), PartStart(" \x00", 7)),
    ],
    ids=["une", "quatre", "desordre", "meme-segment", "hors-source", "segment-zero", "sans-titre"],
)
def test_une_separation_que_la_source_ne_permet_pas_ne_separe_rien(starts: tuple[PartStart, ...]) -> None:
    assert _tart(*starts).parts == ()


# ── La recette d'une page ────────────────────────────────────────────────────


def test_la_recette_publiee_par_une_page_est_ecrite_telle_quelle() -> None:
    recipe = WebRecipe(
        url="https://exemple.fr/gateau",
        title="Gâteau\x00 de Léa",
        source_name="exemple.fr",
        servings=4,
        total_minutes=None,
        preparation_minutes=None,
        cooking_minutes=None,
        ingredients=("200 g de farine", "  "),
        steps=("Mélanger.",),
        license=None,
    )

    assert written_by_web_recipe(recipe) == Written(
        title="Gâteau de Léa",
        servings=4,
        servings_written=True,
        lines=("200 g de farine",),
        steps=("Mélanger.",),
    )


def test_une_recette_ecrite_par_le_modele_a_les_parts_demandees_et_ses_textes_nettoyes() -> None:
    written = written_by_model(
        " Gratin\td'épinards ",
        4,
        ["200 g\nde gruyère", " ", "1 pincée de sel"],
        ["Cuire\x0b 25 minutes.", ""],
    )

    assert written == Written(
        title="Gratin d'épinards",
        servings=4,
        servings_written=True,
        lines=("200 g de gruyère", "1 pincée de sel"),
        steps=("Cuire 25 minutes.",),
    )


def test_une_recette_ecrite_par_le_modele_a_des_decimales_a_la_francaise_et_des_etapes_sans_numero() -> None:
    written = written_by_model(
        "Soupe", 4, ["1.5 l d'eau", "0.5 kg de carottes"], ["1. Cuire 2.5 minutes.", "2."]
    )

    assert (written.lines, written.steps) == (("1,5 l d'eau", "0,5 kg de carottes"), ("Cuire 2,5 minutes.",))


def test_une_recette_publiee_ou_recopiee_garde_ses_decimales_et_perd_ses_numeros() -> None:
    recipe = WebRecipe(
        url="https://exemple.fr/soupe",
        title="Soupe",
        source_name="exemple.fr",
        servings=4,
        total_minutes=None,
        preparation_minutes=None,
        cooking_minutes=None,
        ingredients=("1.5 l d'eau",),
        steps=("Étape 1 : Cuire 20 minutes.", "2) Mixer."),
        license=None,
    )
    transcribed = written_by_transcription("Soupe", None, ["1.5 l d'eau"], ["Étape 1. Cuire.", "1.5 Mixer."])

    assert written_by_web_recipe(recipe).steps == ("Cuire 20 minutes.", "Mixer.")
    assert (transcribed.lines, transcribed.steps) == (("1.5 l d'eau",), ("Cuire.", "1.5 Mixer."))


def test_une_recette_publiee_sans_titre_ni_parts_en_reste_sans() -> None:
    recipe = WebRecipe(
        url="https://exemple.fr/gateau",
        title=None,
        source_name="exemple.fr",
        servings=None,
        total_minutes=None,
        preparation_minutes=None,
        cooking_minutes=None,
        ingredients=("200 g de farine",),
        steps=(),
        license=None,
    )

    written = written_by_web_recipe(recipe)

    assert (written.title, written.servings, written.servings_written) == (None, None, False)


# ── Ce que le serveur lit lui-même ───────────────────────────────────────────


def test_les_quantites_et_les_aliments_viennent_du_serveur() -> None:
    reading = read_recipe(
        _written(lines=("200 g de farine", "3 oeufs", "Pour la pâte :")), FOODS, STEPS, NOTHING_LEARNED
    )

    assert not isinstance(reading, Failure)
    flour, eggs = reading.lines
    assert (flour.text, flour.quantity, flour.unit, flour.name) == (
        "200 g de farine",
        Decimal(200),
        "g",
        "farine",
    )
    assert flour.recognition is not None and flour.recognition.food_id == FLOUR
    assert (eggs.quantity, eggs.unit, eggs.name) == (Decimal(3), None, "oeufs")
    assert eggs.recognition is not None and eggs.recognition.food_id == EGG


def test_un_mot_que_le_foyer_a_appris_passe_avant_le_referentiel() -> None:
    learned = Candidate(CHICKEN, "Poulet, filet, sans peau, cru", Decimal(1))
    written = _written(lines=("2 blancs de volaille", "200 g de farine"))

    reading = read_recipe(written, FOODS, STEPS, {"blancs de volaille": learned})

    assert not isinstance(reading, Failure)
    assert ingredient_names(written) == ("blancs de volaille", "farine")
    poultry, flour = reading.lines
    assert poultry.recognition == Recognition((learned,))
    assert flour.recognition is not None and flour.recognition.food_id == FLOUR


def test_les_recettes_d_un_texte_suivent_les_lignes_et_les_etapes_lues() -> None:
    written = _written(
        lines=("Pour la pâte :", "200 g de farine", "3 oeufs"),
        steps=("Bon appétit !", "Mélanger la farine.", "Cuire 20 minutes au four."),
        parts=(Part("La pâte", lines=(0, 1), steps=(0, 1)), Part("Le gâteau", lines=(2,), steps=(2,))),
    )

    reading = read_recipe(written, FOODS, STEPS, NOTHING_LEARNED)

    assert not isinstance(reading, Failure)
    assert reading.parts == (
        Part("La pâte", lines=(0,), steps=(0,)),
        Part("Le gâteau", lines=(1,), steps=(1,)),
    )


def test_une_recette_dont_rien_ne_se_lit_est_retiree() -> None:
    written = _written(
        lines=("200 g de farine", "Pour la garniture :", "3 oeufs"),
        steps=("Mélanger la farine.",),
        parts=(
            Part("La pâte", lines=(0,), steps=(0,)),
            Part("La garniture", lines=(1,), steps=()),
            Part("Le gâteau", lines=(2,), steps=()),
        ),
    )

    reading = read_recipe(written, FOODS, STEPS, NOTHING_LEARNED)

    assert not isinstance(reading, Failure)
    assert [part.title for part in reading.parts] == ["La pâte", "Le gâteau"]
    assert reading.parts[1].lines == (1,)


def test_une_seule_recette_lue_ne_se_separe_pas() -> None:
    written = _written(
        lines=("200 g de farine", "Pour la garniture :"),
        parts=(Part("La pâte", lines=(0,), steps=(0,)), Part("La garniture", lines=(1,), steps=())),
    )

    reading = read_recipe(written, FOODS, STEPS, NOTHING_LEARNED)

    assert not isinstance(reading, Failure)
    assert reading.parts == ()


def test_une_cuisson_par_kilo_vaut_pour_la_piece_pesee_la_plus_lourde() -> None:
    """Le chapon de 3 kg cuisait 50 minutes (Chapon farci au foie gras)."""
    written = _written(
        lines=("200 g de farine", "1 unité chapon (3 kg)", "1 oignon"),
        steps=("Enfourner et compter environ 50 minutes de cuisson par kilo.",),
    )

    reading = read_recipe(written, FOODS, STEPS, NOTHING_LEARNED)

    assert not isinstance(reading, Failure)
    assert [(step.minutes, step.nature) for step in reading.steps] == [(150, StepNature.ALONE)]


def test_une_ligne_sans_quantite_reste_sans_quantite() -> None:
    reading = read_recipe(_written(lines=("farine",)), FOODS, STEPS, NOTHING_LEARNED)

    assert not isinstance(reading, Failure)
    assert reading.lines[0].quantity is None


def test_les_parts_gardent_leur_origine() -> None:
    written = read_recipe(_written(), FOODS, STEPS, NOTHING_LEARNED)
    assumed = read_recipe(_written(servings_written=False), FOODS, STEPS, NOTHING_LEARNED)
    unknown = read_recipe(_written(servings=None, servings_written=False), FOODS, STEPS, NOTHING_LEARNED)

    assert not isinstance(written, Failure)
    assert not isinstance(assumed, Failure)
    assert not isinstance(unknown, Failure)
    assert (written.servings, written.servings_origin) == (4, ServingsOrigin.WRITTEN)
    assert (assumed.servings, assumed.servings_origin) == (4, ServingsOrigin.ASSUMED)
    assert (unknown.servings, unknown.servings_origin) == (None, ServingsOrigin.ASSUMED)


def test_une_duree_ecrite_par_crepe_compte_les_parts() -> None:
    reading = read_recipe(
        _written(servings=15, steps=("Cuire 2 minutes par crêpe.",)), FOODS, STEPS, NOTHING_LEARNED
    )

    assert not isinstance(reading, Failure)
    assert (reading.steps[0].minutes, reading.steps[0].time_origin) == (30, TimeOrigin.WRITTEN)


def test_une_etape_ecrite_garde_sa_duree_et_l_estimee_est_marquee() -> None:
    reading = read_recipe(
        _written(steps=("Enfourner 35 minutes à 180 °C.", "Mélanger la farine.")),
        FOODS,
        STEPS,
        NOTHING_LEARNED,
    )

    assert not isinstance(reading, Failure)
    baked, mixed = reading.steps
    assert (baked.minutes, baked.time_origin, baked.appliance, baked.temperature_c) == (
        35,
        TimeOrigin.WRITTEN,
        "four",
        180,
    )
    assert (mixed.minutes, mixed.time_origin, mixed.appliance) == (3, TimeOrigin.ESTIMATED, None)
    assert mixed.nature is StepNature.HANDS


def test_une_etape_sans_toi_porte_ses_gestes_a_la_minute() -> None:
    reading = read_recipe(
        _written(steps=("Couper le poulet, mélanger et enfourner 35 minutes à 180 °C.",)),
        FOODS,
        STEPS,
        NOTHING_LEARNED,
    )

    assert not isinstance(reading, Failure)
    [baked] = reading.steps
    assert (baked.nature, baked.minutes, baked.hands_minutes) == (StepNature.ALONE, 35, 8)


def test_une_etape_porte_son_verbe_et_se_lit_apres_celles_qui_la_precedent() -> None:
    """Le verbe dit le préchauffage à la fiche ; « Cuire 45 minutes » après lui cuit au four (l.560)."""
    reader = StepReader(
        durations=[
            DurationRow("préchauffer", "four", Decimal(12), StepNature.ALONE, scales_with_weight=False),
            DurationRow("cuire", "casserole", Decimal(12), StepNature.ALONE, scales_with_weight=False),
            DurationRow("enfourner", "four", Decimal(25), StepNature.ALONE, scales_with_weight=False),
        ],
        aliases={},
        non_actions=[],
    )

    reading = read_recipe(
        _written(steps=("Préchauffer le four à 180 °C.", "Cuire 45 minutes.")), FOODS, reader, NOTHING_LEARNED
    )

    assert not isinstance(reading, Failure)
    assert [(step.verb, step.appliance, step.minutes) for step in reading.steps] == [
        ("préchauffer", "four", 12),
        ("enfourner", "four", 45),
    ]


def test_ce_qui_n_est_pas_un_geste_n_est_pas_une_etape() -> None:
    reading = read_recipe(
        _written(steps=("Mélanger.", "Bon appétit !", "Pour la garniture :")), FOODS, STEPS, NOTHING_LEARNED
    )

    assert not isinstance(reading, Failure)
    assert [step.text for step in reading.steps] == ["Mélanger."]


def test_un_geste_que_le_referentiel_ne_connait_pas_reste_une_etape_dont_la_duree_sera_demandee() -> None:
    reading = read_recipe(
        _written(steps=("Mélanger.", "Monter les blancs en neige.", "Servir aussitôt.")),
        FOODS,
        STEPS,
        NOTHING_LEARNED,
    )

    assert not isinstance(reading, Failure)
    _, whisked, served = reading.steps
    assert whisked == ReadRecipeStep(
        text="Monter les blancs en neige.",
        verb=None,
        nature=StepNature.HANDS,
        minutes=None,
        time_origin=None,
        appliance=None,
        temperature_c=None,
        cooks=None,
        hands_minutes=None,
    )
    assert (served.text, served.nature, served.minutes) == ("Servir aussitôt.", StepNature.HANDS, None)


def test_ce_qu_une_etape_cuit_ne_se_lit_que_sur_un_appareil_qui_chauffe() -> None:
    reading = read_recipe(
        _written(steps=("Cuire le poulet 5 minutes au micro-ondes.", "Mixer le poulet 1 minute au blender.")),
        FOODS,
        STEPS,
        NOTHING_LEARNED,
    )

    assert not isinstance(reading, Failure)
    assert [(step.appliance, step.cooks) for step in reading.steps] == [
        ("micro_ondes", CookedFood.POULTRY),
        ("blender", None),
    ]


def test_ce_que_cuit_une_etape_est_le_plus_exigeant_de_ce_qu_elle_nomme() -> None:
    reading = read_recipe(
        _written(
            steps=(
                "Dorer le steak haché de poulet 3 minutes à la poêle.",
                "Enfourner le saumon 12 minutes.",
                "Couper le poulet en morceaux.",
            )
        ),
        FOODS,
        STEPS,
        NOTHING_LEARNED,
    )

    assert not isinstance(reading, Failure)
    assert [step.cooks for step in reading.steps] == [CookedFood.POULTRY, CookedFood.FISH, None]


def test_une_duree_estimee_respecte_la_cuisson_minimale_de_ce_que_l_etape_cuit() -> None:
    # « Faire rissoler les lardons » estimé 6 min, puis « à vérifier » : Popote doutait de son propre chiffre.
    reading = read_recipe(
        _written(steps=("Dorer les lardons à la poêle.", "Dorer les lardons 3 minutes à la poêle.")),
        FOODS,
        STEPS,
        NOTHING_LEARNED,
    )

    assert not isinstance(reading, Failure)
    estimated, written = reading.steps
    assert (estimated.minutes, estimated.time_origin, estimated.cooks) == (
        10,
        TimeOrigin.ESTIMATED,
        CookedFood.PORK,
    )
    assert (written.minutes, written.time_origin) == (3, TimeOrigin.WRITTEN)


def test_une_recette_sans_ingredient_ni_etape_est_illisible() -> None:
    reading = read_recipe(
        _written(lines=("Pour la pâte :",), steps=("Bon appétit !",)), FOODS, STEPS, NOTHING_LEARNED
    )

    assert reading is Failure.ILLEGIBLE
