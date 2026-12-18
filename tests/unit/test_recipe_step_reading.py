"""Ce qu'une étape écrite dit d'elle-même (plan R8b) : les réponses de `worker/src/etape.ts`, rejouées une à
une contre le référentiel du dépôt (`tests/fixtures/generees/etapes.json`), puis les écarts voulus du
portage."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import pytest

from popote_api.domain.recipes.durations import StepNature, TimeOrigin
from popote_api.domain.recipes.step_reading import DurationRow, StepReader, opens_meanwhile

_REPOSITORY = Path(__file__).resolve().parents[2]
_NATURES = {"actif": StepNature.HANDS, "bloquant": StepNature.WATCH, "passif": StepNature.ALONE}
_ORIGINS = {"declaree": TimeOrigin.WRITTEN, "defaut": TimeOrigin.ESTIMATED}
_EXPECTED = json.loads(
    (_REPOSITORY / "tests" / "fixtures" / "generees" / "etapes.json").read_text(encoding="utf-8")
)


def _reader() -> StepReader:
    seed = json.loads((_REPOSITORY / "seed" / "conversions.json").read_text(encoding="utf-8"))
    return StepReader(
        durations=[
            DurationRow(
                verb=row["verb"],
                appliance_type=row["appliance_type"],
                base_minutes=Decimal(str(row["base_minutes"])),
                nature=_NATURES[row["load_type"]],
                scales_with_weight=row["scaling"] == "lineaire_plafonne",
            )
            for row in seed["default_duration"]
        ],
        aliases=seed["verbe_alias"]["alias"],
        non_actions=seed["non_action"]["motifs"],
    )


@pytest.fixture(scope="module")
def reader() -> StepReader:
    return _reader()


def _number(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


# Les étapes du jeu où le portage s'écarte, voulu, de l'original (en tête de `step_reading.py`) : ce qu'il
# rend.
_DEVIATIONS: dict[str, tuple[object, ...]] = {
    "Patientez que la pâte ait durci au froid.": (
        True,
        "laisser reposer",
        None,
        Decimal(30),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.ALONE,
    ),
    "Laissez tremper les pois chiches une nuit.": (
        True,
        "laisser tremper",
        None,
        Decimal(480),
        TimeOrigin.WRITTEN,
        None,
        StepNature.ALONE,
    ),
    "Faites cuire 1 h 30 à 150 °C, puis 15 minutes à 200 °C.": (
        True,
        "enfourner",
        "four",
        Decimal(105),
        TimeOrigin.WRITTEN,
        150,
        StepNature.ALONE,
    ),
    "Recouvrez de papier sulfurisé et réservez une nuit au réfrigérateur.": (
        True,
        "couvrir",
        None,
        Decimal(480),
        TimeOrigin.WRITTEN,
        None,
        StepNature.ALONE,
    ),
    "Laissez reposer quelques minutes.": (
        True,
        "laisser reposer",
        None,
        Decimal(5),
        TimeOrigin.WRITTEN,
        None,
        StepNature.ALONE,
    ),
    # Chaque geste de main de l'étape compte, une fois par verbe.
    "Salez, poivrez et assaisonnez de piment d’Espelette.": (
        True,
        "saler",
        None,
        Decimal(2),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    "Salez et poivrez.": (
        True,
        "saler",
        None,
        Decimal(1),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    "Saler et poivrer.": (
        True,
        "saler",
        None,
        Decimal(1),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    "Avant de démouler, laissez refroidir.": (
        True,
        "refroidir",
        None,
        Decimal("20.0"),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.ALONE,
    ),
    "En remuant, versez le lait.": (
        True,
        "verser",
        None,
        Decimal("1.0"),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    # Ce qui se retourne cuit sa durée sur chaque face.
    "Faire dorer 3 et 4 minutes de chaque côté.": (
        True,
        "dorer",
        "plaques",
        Decimal(7),
        TimeOrigin.WRITTEN,
        None,
        StepNature.WATCH,
    ),
    "Saisir 2 minutes de chaque côté.": (
        True,
        "saisir",
        "plaques",
        Decimal(4),
        TimeOrigin.WRITTEN,
        None,
        StepNature.WATCH,
    ),
    "Épluchez les pommes de terre et coupez-les en cubes.": (
        True,
        "éplucher",
        None,
        Decimal(7),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    "Épluchez et émincez les oignons.": (
        True,
        "éplucher",
        None,
        Decimal(7),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    "Mélange le tout puis verse dans le moule.": (
        True,
        "mélanger",
        None,
        Decimal(2),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    "Ajoutez 1,5 kg de farine et pétrissez.": (
        True,
        "ajouter",
        None,
        Decimal(9),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    # « poivre », sans article après « et », se lit poivrer : une demi-minute de trop.
    "Dans la poêle, ajoute sel et poivre.": (
        True,
        "ajouter",
        "plaques",
        Decimal("1.5"),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    # Le geste qu'on ne fait pas n'est pas celui de l'étape.
    "Sans les éplucher, coupez les pommes.": (
        True,
        "couper",
        None,
        Decimal(3),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.HANDS,
    ),
    # La plaque qu'on enfourne est celle du four, pas les plaques de cuisson.
    "Enfourner la plaque.": (
        True,
        "enfourner",
        "four",
        Decimal(25),
        TimeOrigin.ESTIMATED,
        None,
        StepNature.ALONE,
    ),
}


@pytest.mark.parametrize("expected", _EXPECTED, ids=lambda expected: expected["etape"][:50] or "vide")
def test_rend_ce_que_rend_l_original(reader: StepReader, expected: dict[str, Any]) -> None:
    step = reader.read(expected["etape"])

    assert (
        step.is_action,
        step.verb,
        step.appliance,
        step.minutes,
        step.time_origin,
        step.temperature_c,
        step.nature,
    ) == _DEVIATIONS.get(
        expected["etape"],
        (
            expected["action"],
            expected["verbe"],
            expected["appareil"],
            _number(expected["duree"]),
            _ORIGINS.get(expected["source_duree"]),
            expected["temperature"],
            _NATURES.get(expected["charge"]),
        ),
    )


def test_chaque_ecart_voulu_est_une_etape_du_jeu() -> None:
    assert set(_DEVIATIONS) <= {expected["etape"] for expected in _EXPECTED}


def test_le_jeu_couvre_chaque_cas_de_l_original() -> None:
    sources = {expected["source_duree"] for expected in _EXPECTED}
    loads = {expected["charge"] for expected in _EXPECTED}
    appliances = {expected["appareil"] for expected in _EXPECTED}

    assert sources == {None, "declaree", "defaut"}
    assert loads == {None, "actif", "passif", "bloquant"}
    assert {"four", "plaques", "air_fryer", "micro_ondes", "blender", "autocuiseur"} <= appliances


def test_aucune_temperature_n_est_supposee() -> None:
    """L'original supposait une température quand son verbe portait le nom d'une préparation du référentiel
    (« gratin », « rôti ») : aucun verbe n'en porte, le portage ne garde que la température écrite."""
    assert {expected["source_temperature"] for expected in _EXPECTED} == {None, "declaree"}


# ── Les écarts voulus ─────────────────────────────────────────────────────────


def test_ne_lit_que_les_chiffres_arabes(reader: StepReader) -> None:
    """`\\d` de Python lit aussi les chiffres d'autres écritures ; une durée ne s'écrit pas en « ٣٠ »."""
    step = reader.read("Cuire ٣٠ minutes.")

    assert step.time_origin is TimeOrigin.ESTIMATED


def test_une_duree_ecrite_est_exacte(reader: StepReader) -> None:
    assert reader.read("Faites cuire 10 à 15 minutes.").minutes == Decimal("12.5")
    assert reader.read("Cuire 1,5 heure.").minutes == Decimal(90)
    assert reader.read("Mixez 90 secondes.").minutes == Decimal(2)


def test_la_duree_par_defaut_suit_la_quantite_citee_jusqu_au_triple(reader: StepReader) -> None:
    small = reader.read("Émincez 100 g d'oignons.").minutes
    large = reader.read("Émincez 3 kg d'oignons.").minutes

    assert small is not None
    assert large == small * 3


def test_un_motif_du_referentiel_est_une_donnee() -> None:
    """Un verbe du référentiel entre dans une expression : ses caractères spéciaux n'y sont pas des motifs."""
    tricky = StepReader(
        durations=[DurationRow("c.uire", None, Decimal(5), StepNature.HANDS, scales_with_weight=False)],
        aliases={},
        non_actions=[],
    )

    assert tricky.read("Cxuire les pâtes.").verb is None
    assert tricky.read("C.uire les pâtes.").verb == "c.uire"


def test_une_etape_vide_n_est_pas_une_action(reader: StepReader) -> None:
    for text in ("", "   ", "\n"):
        step = reader.read(text)
        assert (step.is_action, step.minutes, step.nature) == (False, None, None)


def test_un_verbe_en_er_ne_se_lit_pas_dans_le_nom_qui_porte_son_radical(reader: StepReader) -> None:
    """« gratin » est le plat, pas « gratiner » : verser dans un plat à gratin est un geste, sans four."""
    step = reader.read("Versez le tout dans un plat à gratin. Tassez.")

    assert (step.verb, step.appliance, step.nature) == ("verser", None, StepNature.HANDS)
    assert reader.read("Faites gratiner 10 min.").verb == "gratiner"


def test_le_verbe_de_tete_l_emporte_sur_un_participe_qui_le_suit(reader: StepReader) -> None:
    """« cuit » décrit le cabillaud, « Mixez » est le geste : deux verbes à appareil en tête de phrase, le
    premier écrit est l'impératif."""
    step = reader.read("Mixez le cabillaud cuit avec les pommes de terre.")

    assert (step.verb, step.appliance, step.nature, step.minutes) == (
        "mixer",
        "blender",
        StepNature.HANDS,
        Decimal(2),
    )
    assert reader.read("Faites cuire le riz mixé.").verb == "cuire"


@pytest.mark.parametrize(
    "text",
    [
        "Mettre dans des ramequins puis dans le frigo pendant au moins 2 heures.",
        "Mélanger délicatement et placer au frigo pendant au moins 2 heures.",
    ],
)
def test_ce_qui_attend_au_froid_n_est_pas_aux_mains(reader: StepReader, text: str) -> None:
    """« au frigo » sans « laisser » est une attente : la mousse « très rapide » ne compte pas deux heures de
    gestes (verif-monde-recettes, 16/12), ni l'étape écrite à la main (verif-banc, tour 3)."""
    step = reader.read(text)

    assert (step.minutes, step.time_origin, step.nature) == (
        Decimal(120),
        TimeOrigin.WRITTEN,
        StepNature.ALONE,
    )
    assert reader.read("Placez le moule au réfrigérateur pendant 2 h.").nature is StepNature.ALONE
    assert reader.read("Sortez le beurre du réfrigérateur et coupez-le en dés.").nature is StepNature.HANDS


def test_mettre_au_four_est_enfourner(reader: StepReader) -> None:
    """Le four cuit seul : une heure au four n'est pas une heure de « mélanger »."""
    step = reader.read("Bien mélanger puis mettre au four 1h")

    assert (step.verb, step.appliance, step.minutes, step.nature) == (
        "enfourner",
        "four",
        Decimal(60),
        StepNature.ALONE,
    )
    assert reader.read("Mettez le plat au four préchauffé 30 min.").nature is StepNature.ALONE


def test_ce_qui_cuit_a_la_poele_ou_au_gaufrier_se_surveille(reader: StepReader) -> None:
    """Une crêpe se retourne, une gaufre se sort à point ; ce qui mijote dans la casserole, non."""
    for text in (
        "Verser une petite louche dans une poêle chaude et faire cuire à feu moyen (on doit voir les bulles "
        "se former et éclater), comme une crêpe.",
        "Cuire des 2 côtés.",
        "Faites cuire dans le gaufrier.",
        "Laissez cuire 2 minutes de chaque côté.",
    ):
        assert reader.read(text).nature is StepNature.WATCH, text
    boiled = reader.read("Faites cuire les pâtes dans une casserole d'eau bouillante.")
    assert (boiled.appliance, boiled.nature) == ("plaques", StepNature.ALONE)


def test_un_participe_qui_dit_un_etat_n_est_pas_le_geste(reader: StepReader) -> None:
    """« Lorsque le rôti est cuit » dit quand le geste vient, pas une cuisson : le geste est de le servir."""
    served = reader.read(
        "Lorsque le rôti est cuit, le sortir du plat de cuisson et le mettre dans un plat de service."
    )
    drained = reader.read("Une fois cuites, égouttez les pâtes.")

    # Le sortir, puis le mettre dans le plat : deux gestes d'une minute.
    assert (served.verb, served.appliance, served.minutes) == ("mettre", None, Decimal(2))
    assert (drained.verb, drained.nature) == ("égoutter", StepNature.HANDS)
    assert reader.read("Faites cuire jusqu'à ce que le riz soit cuit.").verb == "cuire"


def test_ce_qui_se_retourne_a_la_poele_se_surveille_quel_que_soit_le_verbe(reader: StepReader) -> None:
    """« Faire chauffer une poêle… avant de la retourner » : chaque crêpe se retourne, la poêle n'est pas
    « sans toi » (verif-monde-recettes, 16/12)."""
    for text in (
        "Faites chauffer une poêle, versez une louche de pâte et retournez la crêpe.",
        "Faire chauffer une poêle légèrement huilée. Y verser une louche de pâte et laisser cuire 1 minute "
        "de chaque côté.",
    ):
        assert reader.read(text).nature is StepNature.WATCH, text
    assert reader.read("Faites chauffer l'huile dans une poêle.").nature is StepNature.ALONE
    assert reader.read("Enfournez 20 minutes en retournant à mi-cuisson.").nature is StepNature.ALONE


def test_une_duree_par_crepe_compte_chaque_crepe(reader: StepReader) -> None:
    """« Compter 2 minutes par crêpe » : la poêle ne cuit qu'une crêpe à la fois, l'étape dure autant de fois
    deux minutes que la recette fait de crêpes ; sans leur nombre, ce qui est écrit vaut pour une."""
    text = (
        "Faire chauffer une poêle. Y verser une louche de pâte, laisser cuire environ 1 minute de chaque "
        "côté avant de la retourner. Cuire ainsi toutes les crêpes à feu doux. Compter 2 minutes par crêpe."
    )

    assert (reader.read(text, pieces=15).minutes, reader.read(text, pieces=15).time_origin) == (
        Decimal(30),
        TimeOrigin.WRITTEN,
    )
    assert reader.read(text).minutes == Decimal(2)
    assert reader.read("Cuire les gaufres 3 min par gaufre.", pieces=8).minutes == Decimal(24)
    assert reader.read("Faites cuire 10 minutes.", pieces=8).minutes == Decimal(10)


def test_une_attente_entre_parentheses_ne_fait_pas_attendre_l_etape(reader: StepReader) -> None:
    """« (laisser le refroidir un peu avant de l'incorporer) » dit comment préparer le beurre : déposer reste
    un geste."""
    step = reader.read(
        "Y déposer les oeufs entiers, le sucre, l'huile et le beurre fondu (laisser le refroidir un peu "
        "avant de l'incorporer à la pâte)."
    )

    assert (step.verb, step.nature) == ("déposer", StepNature.HANDS)
    assert reader.read("Laisser refroidir 1 heure (au frais).").nature is StepNature.ALONE


def test_sortir_puis_decouper_est_un_geste(reader: StepReader) -> None:
    """« le sortir du plat et le découper » : découper est couper, aux mains, et compte « pour toi »."""
    for text in (
        "Lorsque le rôti est cuit, le sortir du plat de cuisson et le découper.",
        "Sortir le rôti du plat et le découper.",
    ):
        step = reader.read(text)
        assert (step.is_action, step.verb, step.nature, step.time_origin) == (
            True,
            "couper",
            StepNature.HANDS,
            TimeOrigin.ESTIMATED,
        ), text


@pytest.mark.parametrize(
    "text",
    [
        "Réserver 1 nuit au frais.",
        "Laisser reposer une nuit au réfrigérateur.",
        "Laisser mariner toute une nuit.",
        "Placer la bûche au frais pour la nuit.",
    ],
)
def test_une_nuit_est_une_longue_attente(reader: StepReader, text: str) -> None:
    """Une nuit dure plusieurs heures, sans toi : ni une minute de « réserver », ni la demi-heure estimée."""
    step = reader.read(text)

    assert (step.is_action, step.minutes, step.time_origin, step.nature) == (
        True,
        Decimal(480),
        TimeOrigin.WRITTEN,
        StepNature.ALONE,
    )


def test_le_air_fryer_s_ecrit_aussi_avec_un_trait_d_union(reader: StepReader) -> None:
    """L'écriture de Jow : « air-fryer ». Il cuit seul, ce n'est pas une poêle."""
    step = reader.read("Dans le panier du air-fryer, faites-les cuire 8 à 10 minutes à 190°C.")

    assert (step.appliance, step.minutes, step.nature) == ("air_fryer", Decimal(9), StepNature.ALONE)


def test_lancer_la_cuisson_du_robot_le_laisse_cuire_seul(reader: StepReader) -> None:
    """« Lancez la cuisson 25 min » : le Thermomix ou le Cookeo cuit sans toi, ce n'est pas 25 minutes
    d'« ajouter »."""
    thermomix = reader.read(
        "Ajoutez les pommes de terre et le lait dans le bol du Thermomix et lancez la cuisson 25 min / "
        "100°C / vitesse 1."
    )
    cookeo = reader.read("Ajoutez le reste et lancez la cuisson 20 minutes en mode 'sous pression'.")

    assert (thermomix.verb, thermomix.appliance, thermomix.minutes, thermomix.nature) == (
        "cuire",
        "robot_cuiseur",
        Decimal(25),
        StepNature.ALONE,
    )
    assert (cookeo.verb, cookeo.appliance, cookeo.minutes, cookeo.nature) == (
        "cuire",
        "autocuiseur",
        Decimal(20),
        StepNature.ALONE,
    )


def test_les_durees_d_une_etape_s_ajoutent_sans_celle_qui_date_l_etape(reader: StepReader) -> None:
    """« Au bout des 25 minutes » dit quand vient l'étape, pas ce qu'elle dure ; deux gestes minutés d'une
    même étape durent l'un puis l'autre."""
    mixed = reader.read("Au bout des 25 minutes, ajoutez le beurre et mixez 40 secondes.")
    risotto = reader.read(
        "Ajoutez le riz et laissez rissoler 3 min en remuant. Ajoutez le bouillon. "
        "Laissez cuire 15min /100°C."
    )
    assert (mixed.minutes, risotto.minutes) == (Decimal(1), Decimal(18))
    assert reader.read("Après 10 minutes, retirez le couvercle et laissez cuire 5 min.").minutes == Decimal(5)
    assert reader.read("Faites cuire 20 min en remuant toutes les 5 minutes.").minutes == Decimal(20)
    assert reader.read("Laissez reposer 30 min, ou 1 h si possible.").minutes == Decimal(30)
    assert reader.read("Faites cuire 20 ou 25 minutes.").minutes == Decimal("22.5")
    assert reader.read("Cuire 1 h 30.").minutes == Decimal(90)


def test_un_nom_qui_porte_le_radical_d_un_verbe_n_est_pas_ce_verbe(reader: StepReader) -> None:
    """« les tranches de pain » ne se tranchent pas : après un article, « tranche » est un nom ; « les
    trancher », un geste."""
    assert reader.read("Beurrez les tranches de pain de mie d'un seul côté.").verb == "beurrer"
    assert reader.read("Déposez les tranches de brioche dans le mélange.").verb == "déposer"
    assert reader.read("Découpez le rôti en tranches.").verb == "couper"
    assert reader.read("Prenez le pain et le trancher finement.").verb == "trancher"


def test_ce_qu_on_remue_sur_le_feu_se_surveille(reader: StepReader) -> None:
    """La truffade chauffe la poêle, puis on y remue les pommes de terre tout du long
    (verif-monde-recettes)."""
    step = reader.read(
        "Faites chauffer un filet d'huile dans une poêle. Ajoutez les pommes de terre. Faites-les rissoler "
        "8 à 10 minutes, en remuant, jusqu'à ce qu'elles soient bien dorées."
    )

    assert (step.nature, step.minutes) == (StepNature.WATCH, Decimal(9))
    assert reader.read("Faites chauffer l'huile dans une poêle.").nature is StepNature.ALONE


def test_l_etat_vise_n_est_pas_le_geste(reader: StepReader) -> None:
    """« jusqu'à ce que le mélange blanchisse » dit quand s'arrêter, pas qu'on blanchit des légumes."""
    step = reader.read("Fouettez les œufs et le sucre jusqu'à ce que le mélange blanchisse.")

    assert (step.verb, step.appliance, step.nature) == ("battre", None, StepNature.HANDS)


@pytest.mark.parametrize(
    "text",
    [
        "Disponible à la coupe chez vos fromagers préférés.",
        "Pour un vrai moment de gourmandise, on vous conseille d'ajouter des herbes de Provence.",
        "Si vous souhaitez réduire les quantités en sucre, vous pouvez éliminer jusqu'à ⅓ du sucre.",
    ],
    ids=["fromager", "conseil", "si-vous-souhaitez"],
)
def test_un_conseil_n_est_pas_une_etape(reader: StepReader, text: str) -> None:
    assert reader.says_no_gesture(text)


def test_un_geste_au_choix_reste_une_etape(reader: StepReader) -> None:
    assert not reader.says_no_gesture("Si vous aimez, ajoutez une pincée de sel.")


def test_une_vitesse_ou_le_sens_inverse_disent_le_robot_cuiseur(reader: StepReader) -> None:
    """Une recette Thermomix ne nomme pas l'appareil à chaque étape : « vitesse 1 » ou « sens inverse » sont
    ses réglages, et la température écrite est celle du bol, pas d'un feu."""
    cooked = reader.read("Ajoutez le riz et faites cuire 3 min / 120°C / sens inverse / vitesse 1.")
    simmered = reader.read("Cuire 18 min / 100°C / sens inverse / vitesse mijotage.")
    steamed = reader.read("Faites cuire 20 min / Varoma / vitesse 1.")
    mixed = reader.read("Mixez 15 sec / vitesse 6.")

    assert (cooked.appliance, cooked.temperature_c, cooked.minutes) == ("robot_cuiseur", 120, Decimal(3))
    assert simmered.appliance == "robot_cuiseur"
    assert steamed.appliance == "robot_cuiseur"
    assert mixed.appliance == "robot_cuiseur"


def test_l_appareil_nomme_passe_avant_la_vitesse(reader: StepReader) -> None:
    """Un blender ou un batteur a aussi des vitesses : nommé, c'est lui. Une vitesse sans chiffre ne dit
    rien."""
    assert reader.read("Mixez au blender à vitesse 6.").appliance == "blender"
    assert reader.read("Battez les blancs au batteur à vitesse 3.").appliance == "batteur"
    assert reader.read("Fouettez la crème à vitesse maximale.").appliance is None


# ── Les étapes du catalogue (verif-monde-recettes, tour 3) ────────────────────


@pytest.mark.parametrize(
    ("text", "verb"),
    [
        ("Mettez ensuite le lait et la crème fraiche.", "mettre"),
        ("Mettre dans la MAP programme pâte.", "mettre"),
        ("Montez les blancs en neige et laissez les sur le côté", "monter"),
        ("Monter les blancs en neige avec une pincée de sel, avec un batteur électrique à main.", "monter"),
        ("ensuite rajouter les 6 ingrédients suivants", "ajouter"),
        ("Une fois que l'eau bouillonne, rajouter une cuillère à soupe de curry.", "ajouter"),
        ("Remplir les moules à madeleines.", "remplir"),
        ("Et, de nouveau, recommencer avec le cookie, les morceaux de pêches et la crème.", "recommencer"),
        ("Lorsque les 8 verrines sont finies, égaliser avec le reste de crème.", "égaliser"),
        ("Séparez les banc des jaunes d'oeufs.", "séparer"),
        ("- Mettre les légumes dans le fond d'un plat à gratin, recouvrir de pâtes.", "mettre"),
        ("Faire tremper les cookies dans le sirop des pêches.", "imbiber"),
    ],
)
def test_un_geste_courant_a_sa_duree_estimee(reader: StepReader, text: str, verb: str) -> None:
    """Sept recettes du catalogue sur vingt-deux n'avaient aucun temps : une seule étape au verbe inconnu
    (« mettre », « monter », « rajouter »…) n'a pas de minutes, et la fiche, la carte et « Rapide » se
    taisent. Tremper un biscuit dans un sirop est un geste, pas deux heures de trempage."""
    step = reader.read(text)

    assert (step.verb, step.nature, step.time_origin) == (verb, StepNature.HANDS, TimeOrigin.ESTIMATED)
    assert step.minutes is not None and step.minutes <= 3


@pytest.mark.parametrize(
    ("text", "verb", "minutes"),
    [
        ("Laisser monter (ça va doubler de volume),", "laisser lever", Decimal(60)),
        (
            "Mélanger les 3 premiers ingrédients et verser dans la MAP, fermer le couvercle et "
            "attendre 1 h 00",
            "attendre",
            Decimal(60),
        ),
        (
            "Mélanger tous les ingrédients, puis laisser reposer 10 minutes au frais.",
            "laisser reposer",
            Decimal(10),
        ),
        (
            "Couvrez le saladier avec un torchon propre ou un film alimentaire, puis laissez reposer la "
            "pâte dans un endroit tiède. Pendant ce temps, elle va gonfler et devenir plus légère grâce à "
            "l'action de la levure. Comptez un repos suffisant pour qu'elle prenne du volume de façon "
            "visible.",
            "laisser reposer",
            Decimal(30),
        ),
        (
            "ajouter ensuite le vinaigre de vin blanc et placer au frai quelques heures.",
            "ajouter",
            Decimal(120),
        ),
        (
            "Ultime retour du cheesecake au frigo pour quelques heures avant le démoulage et la dégustation "
            "méritée !! (attention les gourmands : ne pas se jeter sur votre préparation : le démoulage ne "
            "sera réussi qu'avec un gâteau bien refroidi...)",
            "refroidir",
            Decimal(120),
        ),
        (
            "45 min au four à chaleur tournante à 180°. Tester sa fermeté pour vérifier sa cuisson..",
            "enfourner",
            Decimal(45),
        ),
        (
            "Enfournez le plat dans le four préchauffé à 210 °C et laissez gratiner pendant 20 minutes.",
            "enfourner",
            Decimal(20),
        ),
        (
            "Ajoutez la levure sèche, puis mélangez doucement. Laissez reposer quelques minutes pour que la "
            "levure se réhydrate.",
            "laisser reposer",
            Decimal(5),
        ),
    ],
)
def test_une_attente_ou_une_cuisson_se_fait_sans_toi(
    reader: StepReader, text: str, verb: str, minutes: Decimal
) -> None:
    """Le repos, le froid ou le four travaillent seuls, même après un geste de la même phrase : « mélanger…
    puis laisser reposer 10 minutes au frais » n'est pas dix minutes de gestes."""
    step = reader.read(text)

    assert (step.verb, step.nature, step.minutes) == (verb, StepNature.ALONE, minutes)


@pytest.mark.parametrize(
    ("text", "verb", "appliance"),
    [
        (
            "Coupez le veau en gros morceaux réguliers. Pelez les deux oignons puis piquez-les chacun avec "
            "un clou de girofle. Coupez les mini poireaux cuits en tronçons.",
            "couper",
            None,
        ),
        (
            "Répartissez la préparation de viande dans le fond d'un plat à gratin. Étalez-la en une couche "
            "régulière. Répartissez les 80 g de parmesan râpé sur toute la surface pour obtenir une croûte "
            "gratinée.",
            "répartir",
            None,
        ),
        (
            "Retirez, si vous le souhaitez, une partie de l'emballage du reblochon, puis coupez-le en deux "
            "dans l'épaisseur. Conservez bien la croûte, car elle permet au fromage de bien gratiner pendant "
            "la cuisson.",
            "couper",
            None,
        ),
        (
            "Déposez les gaufres cuites sur une grille pendant quelques instants. Servez-les tièdes.",
            "déposer",
            None,
        ),
        (
            "Préchauffez le Airfryer à 170 °C pendant 3 minutes, si votre appareil nécessite un "
            "préchauffage. Pendant ce temps, pelez la courge butternut avec précaution, puis retirez les "
            "graines.",
            "peler",
            "air_fryer",
        ),
        ("Dorer à l'oeuf", "badigeonner", None),
        ("Dorer à l’œuf", "badigeonner", None),
        (
            "Etaler cette mixture sur le fond du moule avec une cuillère et mettre le tout au frigo.",
            "étaler",
            None,
        ),
    ],
)
def test_un_aliment_cuit_ou_un_appareil_en_passant_ne_fait_pas_le_geste(
    reader: StepReader, text: str, verb: str, appliance: str | None
) -> None:
    """« les mini poireaux cuits », « une croûte gratinée » décrivent un aliment ; le préchauffage dit en
    passant laisse les gestes à faire pendant ce temps : ce sont tes gestes, ni un four ni des plaques."""
    step = reader.read(text)

    assert (step.verb, step.appliance, step.nature) == (verb, appliance, StepNature.HANDS)


@pytest.mark.parametrize(
    ("text", "verb"),
    [
        (
            "Fermez le couvercle du Cookeo puis lancez la cuisson sous pression pour 25 minutes.",
            "cuire sous pression",
        ),
        (
            "Poursuivez la cuisson sur feu doux pendant plusieurs minutes. Ne remuez pas trop vivement.",
            "cuire",
        ),
        (
            "Laissez-le tiédir à température ambiante. "
            "Placez-le ensuite au frais pendant au moins 12 heures.",
            "refroidir",
        ),
        (
            "Enfournez le plat dans le four préchauffé à 210 °C et laissez gratiner pendant 20 minutes. "
            "Sortez le hachis du four et laissez-le reposer quelques minutes avant de le servir.",
            "enfourner",
        ),
    ],
)
def test_le_geste_qui_occupe_un_appareil_ou_qui_attend_se_lit_en_entier(
    reader: StepReader, text: str, verb: str
) -> None:
    """« lancez la cuisson sous pression » occupe l'autocuiseur, pas des plaques ; « laissez-le tiédir »
    attend ; le four d'un plat enfourné compte plus que le repos qui le suit."""
    assert reader.read(text).verb == verb


def test_un_verbe_a_la_troisieme_personne_n_est_pas_le_geste(reader: StepReader) -> None:
    step = reader.read(
        "Il ne vous reste plus qu'à verser la préparation ainsi obtenue sur le fond du gâteau qui vous "
        "attend patiemment au frigo..."
    )

    assert step.verb == "verser"


@pytest.mark.parametrize(
    "text",
    [
        "Dans une casserole, faites fondre le reste du beurre sur feu doux sans le laisser colorer. Ajoutez "
        "la farine en une seule fois puis mélangez. Laissez cuire ce mélange pendant une à deux minutes tout "
        "en remuant.",
        "Reversez le tout dans la casserole. Faites épaissir sur feu moyen sans cesser de fouetter, en "
        "raclant le fond. Maintenez une petite ébullition pendant 1 minute, puis retirez du feu.",
        "- Attendre l'obtention des légumes plus ou moins confits en surveillant de très près la cuisson",
    ],
    ids=["roux", "creme-patissiere", "en-surveillant"],
)
def test_ce_qu_on_remue_sans_cesse_ou_qu_on_surveille_n_est_pas_sans_toi(
    reader: StepReader, text: str
) -> None:
    assert reader.read(text).nature is StepNature.WATCH


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        (
            "Couvrez partiellement la cocotte et laissez mijoter la viande. Comptez environ 1 h 15 à 1 h 30 "
            "selon la taille des morceaux.",
            Decimal("82.5"),
        ),
        ("Comptez 1 h à 1 h 30 de cuisson.", Decimal(75)),
        (
            "Laissez-le tiédir à température ambiante, sans dépasser 2 heures avant sa mise au "
            "réfrigérateur. "
            "Placez-le ensuite au frais pendant au moins 12 heures.",
            Decimal(720),
        ),
    ],
)
def test_une_fourchette_d_heures_en_vaut_le_milieu_et_une_borne_ne_compte_pas(
    reader: StepReader, text: str, minutes: Decimal
) -> None:
    assert reader.read(text).minutes == minutes


@pytest.mark.parametrize(
    ("text", "temperature"),
    [
        ("Faire cuire tout cela un peu plus de 30 mn au four 225 °.", 225),
        ("45 min au four à chaleur tournante à 180°. Tester sa fermeté.", 180),
        ("Enfournez à 180 c.", 180),
        ("Enfournez à 350 °F.", None),
        ("Versez 25 cl de lait.", None),
    ],
)
def test_une_temperature_s_ecrit_aussi_sans_le_c(
    reader: StepReader, text: str, temperature: int | None
) -> None:
    assert reader.read(text).temperature_c == temperature


@pytest.mark.parametrize(
    "text",
    [
        "C'est prêt",
        "C’est prêt !",
        "Se prépare en 2 temps",
        "Prévoir un moule rond de 25 cm de diamètre avec au mieux un tour démontable.",
        "Pour 8 verrines de 25 cl soit 8 verres à whisky.",
    ],
)
def test_une_phrase_sans_geste_n_est_pas_une_etape(reader: StepReader, text: str) -> None:
    assert reader.says_no_gesture(text)


def test_prevoir_un_geste_reste_une_etape(reader: StepReader) -> None:
    assert not reader.says_no_gesture(
        "Prévoyez de préparer la pâte la veille. Placez le beurre dans une casserole et faites-le fondre."
    )


# ── Les fiches relues au tour 4 (verif-monde-recettes, 17/12) ────────────────


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("Cuire 1/2 heure le pain.", Decimal(30)),
        ("Laisser reposer une demi-heure puis servir. Cuire 1/2 heure le pain.", Decimal(60)),
        (
            "Turbiner environ 20 minutes et mettre 1/2 heure au congélateur pour faire de belles quenelles.",
            Decimal(50),
        ),
        ("Laissez lever 3/4 d'heure.", Decimal(45)),
        ("Faites cuire ½ heure.", Decimal(30)),
        ("Laissez reposer 1/2 h.", Decimal(30)),
    ],
)
def test_une_fraction_d_heure_en_vaut_la_fraction(reader: StepReader, text: str, minutes: Decimal) -> None:
    """« 1/2 heure » se lisait « 2 heures » : le sorbet comptait 140 minutes au lieu de 50."""
    step = reader.read(text)

    assert (step.minutes, step.time_origin) == (minutes, TimeOrigin.WRITTEN)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("Mixer les pois chiches avec le tahin puis réfrigérer 1 heure.", Decimal(60)),
        (
            "Ajouter ensuite l’œuf, l'arôme d'amandes amères et malaxer jusqu'à formation d'une boule de "
            "pâte. Emballer dans un film étirable et réfrigérer 1 heure.",
            Decimal(60),
        ),
        (
            "Pendant ce temps, fouetter la ricotta puis l'incorporer très délicatement à la purée de "
            "framboises refroidie, à l'aide d'une maryse. Verser la préparation sur fond de tarte, puis "
            "réfrigérer 2 heures.",
            Decimal(120),
        ),
        ("Mariner 2 heures au frais.", Decimal(120)),
        (
            "Enrobez la viande de ce mélange et laissez mariner 1 heure. Dans une cocotte, faites dorer la "
            "viande sur toutes ses faces dans l'huile d'olive. Couvrez et laissez mijoter 30 minutes, en "
            "retournant la viande plusieurs fois et en ajoutant quelques cuillères d'eau si le jus "
            "caramélise trop vite.",
            Decimal(90),
        ),
        (
            "Lorsque le potiron est tendre, retirez-le du panier vapeur et laissez-le s’égoutter quelques "
            "minutes dans une passoire pour éliminer l’excédent d’humidité. Transférez-le dans un saladier, "
            "puis écrasez-le à la fourchette ou au presse-purée.",
            Decimal(5),
        ),
    ],
    ids=["refrigerer", "bavarois-pate", "bavarois-creme", "mariner", "filet-mignon", "egoutter"],
)
def test_le_froid_la_marinade_ou_l_egouttage_attendent_sans_laisser_ni_toi(
    reader: StepReader, text: str, minutes: Decimal
) -> None:
    """« réfrigérer 1 heure » ou « mariner » attendent comme « laisser reposer » : le houmous comptait une
    heure de gestes, le bavarois trois. Une marinade d'une heure pèse plus que la demi-heure de mijotage qui
    la suit : l'étape attend, elle ne compte pas une heure et demie à surveiller."""
    step = reader.read(text)

    assert (step.minutes, step.nature) == (minutes, StepNature.ALONE)


def test_le_mixeur_ne_reste_pas_pris_pendant_l_heure_au_frais(reader: StepReader) -> None:
    step = reader.read("Mixer les pois chiches avec le tahin puis réfrigérer 1 heure.")

    assert (step.verb, step.appliance) == ("réfrigérer", None)


def test_un_geste_minute_apres_une_courte_attente_reste_a_toi(reader: StepReader) -> None:
    """L'attente ne l'emporte que si elle dure au moins autant que les gestes écrits avec elle."""
    step = reader.read("Laissez reposer 5 minutes, puis pétrissez la pâte 10 minutes.")

    assert (step.minutes, step.nature) == (Decimal(15), StepNature.HANDS)


def test_ce_qui_sort_du_four_ne_le_prend_pas(reader: StepReader) -> None:
    """Le flan qui sort du four refroidit douze heures au frais : le four n'est pas pris douze heures."""
    flan = reader.read(
        "Sortez le flan du four et posez le moule sur une grille. Laissez-le tiédir à température ambiante, "
        "sans dépasser 2 heures avant sa mise au réfrigérateur. Placez-le ensuite au frais pendant au moins "
        "12 heures pour que la crème prenne."
    )

    assert (flan.appliance, flan.minutes, flan.nature) == (None, Decimal(720), StepNature.ALONE)
    assert reader.read("Retirez le plat du four et laissez reposer 10 minutes.").appliance is None
    assert reader.read("Remettez le plat au four 10 minutes.").appliance == "four"


@pytest.mark.parametrize(
    "text",
    [
        "Faire fondre les oignons et l'ail dans l'huile ou le beurre.",
        "Faites fondre l'échalote émincée dans le beurre.",
        "- Faire chauffer deux cuillères d'huile dans le wok et y rajouter l'oignon, l'ail, le curry et le "
        "piment",
    ],
    ids=["oignons", "echalote", "wok"],
)
def test_des_legumes_qui_fondent_ou_ce_qu_on_ajoute_a_la_poele_se_surveillent(
    reader: StepReader, text: str
) -> None:
    """Des oignons qui fondent se remuent, comme ce qu'on jette dans le wok chaud : ni l'un ni l'autre ne
    cuit sans toi (velouté, wok)."""
    assert reader.read(text).nature is StepNature.WATCH


def test_du_beurre_qui_fond_ou_de_l_huile_qui_chauffe_se_font_sans_toi(reader: StepReader) -> None:
    assert reader.read("Faites fondre le beurre dans une casserole.").nature is StepNature.ALONE
    assert reader.read("Faites chauffer l'huile dans une poêle.").nature is StepNature.ALONE


@pytest.mark.parametrize(
    ("text", "verb"),
    [
        (
            "Dans un autre récipient, délayez la crème de marron avec la cuillère de blanc en neige.",
            "mélanger",
        ),
        (
            "Dans un plat, tapissez de biscuits à la cuillère humidifiés avec un peu de lait parfumé d’une "
            "goutte d’Armagnac.",
            "garnir",
        ),
        ("On refait la manip encore 2 fois dont une juste avant de servir.", "recommencer"),
    ],
)
def test_les_gestes_du_tiramisu_et_du_granite_ont_leur_duree(
    reader: StepReader, text: str, verb: str
) -> None:
    """Une seule étape sans minutes et la fiche du tiramisu se tait, ni « pour toi » ni « en tout »."""
    step = reader.read(text)

    assert (step.verb, step.nature, step.time_origin) == (verb, StepNature.HANDS, TimeOrigin.ESTIMATED)


def test_replacer_au_congelateur_attend(reader: StepReader) -> None:
    step = reader.read("Replacer au congélateur.")

    assert (step.is_action, step.verb, step.nature) == (True, "mettre", StepNature.ALONE)


def test_une_duree_ecrite_qui_ne_compte_pas_se_voit(reader: StepReader) -> None:
    """« Au bout de 2h » écrit une durée, que l'étape ne dure pas : la relecture du catalogue le sait."""
    assert reader.writes_a_duration("Au bout de 2h gratter le mélange.")
    assert not reader.writes_a_duration("Gratter le mélange.")


# ── Les étapes du catalogue relu au banc (verif-monde-recettes, tour 5) ───────


@pytest.mark.parametrize(
    "text",
    [
        "Trempez successivement les crevettes dans la farine, puis dans l'œuf, et dans la chapelure.",
        "Trempez la base d'un gobelet dans du beurre fondu puis dans du sucre semoule.",
    ],
    ids=["crevettes", "gobelet"],
)
def test_tremper_sans_le_laisser_est_un_geste(reader: StepReader, text: str) -> None:
    """Passer des crevettes dans la panure comptait deux heures de trempage, sans toi."""
    step = reader.read(text)

    assert (step.verb, step.nature, step.time_origin) == ("tremper", StepNature.HANDS, TimeOrigin.ESTIMATED)
    assert step.minutes is not None and step.minutes <= 3


@pytest.mark.parametrize(
    "text", ["Faites tremper les pois chiches.", "Laissez tremper les champignons séchés dans l'eau."]
)
def test_faire_ou_laisser_tremper_attend(reader: StepReader, text: str) -> None:
    step = reader.read(text)

    assert (step.verb, step.nature, step.minutes) == ("laisser tremper", StepNature.ALONE, Decimal(120))


@pytest.mark.parametrize("alternative", ["voir", "voire"])
def test_une_duree_dite_voire_une_autre_ne_compte_que_la_premiere(
    reader: StepReader, alternative: str
) -> None:
    """« 1 heure, voir 1 heure 30 » est l'une ou l'autre, pas 2 h 30 (Cassoulet)."""
    step = reader.read(f"Couvrez et enfournez pendant 1 heure, {alternative} 1 heure 30 minutes.")

    assert (step.verb, step.minutes, step.nature) == ("enfourner", Decimal(60), StepNature.ALONE)


def test_mettre_au_four_se_lit_aussi_au_tutoiement(reader: StepReader) -> None:
    """« Mets au four th.7 pendant 15 min » : le four cuit sans toi (Pommes parmentières)."""
    step = reader.read(
        "Remplis les moitiés de pommes de terre avec le mélange. Mets au four th.7 (210°C) pendant 15 min."
    )

    assert (step.verb, step.appliance, step.minutes, step.nature) == (
        "enfourner",
        "four",
        Decimal(15),
        StepNature.ALONE,
    )
    assert reader.read("Bats les œufs en omelette.").verb == "battre"
    assert reader.read("Remets le plat au four 10 minutes.").verb == "enfourner"


def test_des_heures_avant_de_servir_sont_une_attente(reader: StepReader) -> None:
    """La bûche démoulée six heures avant d'être servie n'est pas six heures de gestes."""
    step = reader.read("6 heures avant de servir la bûche, démoulez-la sur un plat de service.")

    assert (step.verb, step.minutes, step.nature) == ("démouler", Decimal(360), StepNature.ALONE)
    cooked = reader.read("Faites cuire à la poêle 10 minutes avant de servir.")
    assert (cooked.minutes, cooked.nature) == (Decimal(10), StepNature.WATCH)


CRESSON: Final = (
    "Dans une grande casserole, mettre le beurre à chauffer. Lorsqu'il commence à grésiller (sans brûler), "
    "ajouter le cresson, les pommes de terre, l'échalote hachée grossièrement et le thym.",
    "Laisser le cresson ramollir et ajouter l'eau et le bouillon cube.",
    "Il faut que l'eau recouvre les légumes d'au moins 2 doigts.",
    "Arrêter la cuisson, lorsque les pommes de terre sont très tendres et s'écrasent avec une cuillère "
    "en bois.",
)


def test_arreter_la_cuisson_lorsque_c_est_cuit_est_la_cuisson_qu_aucune_etape_n_a_comptee(
    reader: StepReader,
) -> None:
    """La soupe de cresson ne disait nulle part combien cuisent les pommes de terre : la fiche comptait 20
    minutes en tout. L'étape qui arrête la cuisson à l'état visé est cette cuisson, sur le feu."""
    stopped = reader.read_in_order(CRESSON)[-1]

    assert (stopped.verb, stopped.appliance, stopped.nature, stopped.time_origin) == (
        "cuire",
        "plaques",
        StepNature.ALONE,
        TimeOrigin.ESTIMATED,
    )
    assert stopped.minutes is not None and stopped.minutes >= 10


@pytest.mark.parametrize(
    "before",
    [
        ("Faites cuire les pommes de terre 20 minutes à feu doux.",),
        ("Enfournez le gratin.",),
        ("Coupez les pommes de terre en cubes.",),
        CRESSON,
    ],
)
def test_arreter_la_cuisson_ne_recompte_pas_une_cuisson_ecrite_ou_deja_comptee_ni_celle_du_four(
    reader: StepReader, before: tuple[str, ...]
) -> None:
    stopped = reader.read_in_order((*before, "Arrêtez la cuisson lorsque les pommes de terre cèdent."))[-1]

    assert stopped.verb is None


def test_au_bout_de_ces_heures_ne_les_compte_pas_deux_fois(reader: StepReader) -> None:
    """« Au bout de ces 3 heures » parle de la cuisson de l'étape d'avant (Chapon)."""
    steps = reader.read_in_order(
        (
            "Faites cuire au four pendant 3 heures à 150°C.",
            "Au bout de ces 3 heures, découvrez (ou sortez du sac).",
        )
    )

    assert (steps[1].verb, steps[1].nature, steps[1].time_origin) == (
        "découvrir",
        StepNature.HANDS,
        TimeOrigin.ESTIMATED,
    )
    assert steps[1].minutes is not None and steps[1].minutes <= 1
    assert reader.read("Au bout de ces 3 heures, découvrez.") == steps[1]


def test_au_bout_d_une_attente_qu_aucune_etape_n_a_ecrite_elle_compte(reader: StepReader) -> None:
    """Le granité passe deux heures au congélateur avant d'être gratté : ces deux heures étaient perdues."""
    _, scraped = reader.read_in_order(
        (
            "Mélanger tout et placer dans un récipient style plat à gratin. Placer au congélateur.",
            "Au bout de 2h gratter le mélange à l'aide d'une fourchette afin de créer de grosses paillettes.",
        )
    )

    assert (scraped.minutes, scraped.time_origin, scraped.nature) == (
        Decimal(120),
        TimeOrigin.WRITTEN,
        StepNature.ALONE,
    )


def test_au_bout_d_une_cuisson_deja_ecrite_elle_ne_compte_pas(reader: StepReader) -> None:
    *_, spread, _ = reader.read_in_order(
        (
            "Enfournez-le 8 min au milieu du four ardent.",
            "Versez un filet d'huile d'olive par-dessus.",
            "Au bout de 8 min de cuisson du camembert, étalez le chutney sur le camembert.",
            "Enfournez les croûtons 10-12 min.",
        )
    )

    assert (spread.verb, spread.time_origin) == ("étaler", TimeOrigin.ESTIMATED)


@pytest.mark.parametrize(
    ("text", "verb"),
    [
        ("Juste avant de servir, coupez la salade en lanières.", "couper"),
        ("Juste avant de servir la bûche, saupoudrez-la avec le cacao.", "assaisonner"),
        ("Laissez refroidir avant de l'enfourner.", "refroidir"),
    ],
)
def test_ce_qui_vient_avant_de_servir_n_est_pas_le_geste(reader: StepReader, text: str, verb: str) -> None:
    assert reader.read(text).verb == verb


@pytest.mark.parametrize(
    ("text", "verb"),
    [
        ("Servez le bouillon bien chaud.", "servir"),
        ("Servir les tagliatelles par-dessus.", "servir"),
        ("Épongez les crevettes avec de l'essuie-tout.", "éponger"),
        ("Effeuillez la coriandre.", "effeuiller"),
        ("Entaillez la croûte du fromage en faisant une croix au centre.", "entailler"),
        ("Faites de petites incisions dans le rôti.", "entailler"),
        ("Incisez la peau du canard en croisillons.", "entailler"),
        ("Recouvrez une plaque de cuisson avec du papier cuisson.", "couvrir"),
        ("Emballez dans du film étirable.", "emballer"),
        ("Plantez les clous de girofle dans les bouts d'oignons.", "piquer"),
        ("Passez le tout au chinois.", "filtrer"),
        ("Démarrez la cuisson jusqu'à ébullition.", "cuire"),
        ("Dans une casserole, préparer un caramel avec le sucre et quelques gouttes d'eau.", "caraméliser"),
        ("Placez le beurre dans une poêle sur feu vif.", "mettre"),
        ("Pour le sorbet: Prélever le zeste de 4 oranges amères et recueillir le jus.", "zester"),
        ("Récupérez le bouillon.", "récupérer"),
        ("Remettez la viande dans le jus ainsi que quelques légumes.", "mettre"),
        ("Enduisez un moule à tarte de beurre, puis répartissez-y le mélange.", "badigeonner"),
        ("Entourez des pommes de terre et des morilles.", "disposer"),
        ("Répartissez les crevettes croustillantes dans les assiettes.", "répartir"),
        ("Retournez la bûche sur une assiette de service.", "retourner"),
        ("Préparer une béchamel avec le beurre et la farine. Ajouter le fromage.", "faire une béchamel"),
        ("Faites une béchamel bien épaisse.", "faire une béchamel"),
        ("Démarrez le robot.", "démarrer"),
        ("Démarrez.", "démarrer"),
        ("Retirez le couvercle.", "découvrir"),
        ("Enlevez le couvercle.", "découvrir"),
        ("Laissez à température ambiante.", "laisser reposer"),
    ],
)
def test_un_geste_courant_du_catalogue_relu_a_sa_duree(reader: StepReader, text: str, verb: str) -> None:
    """Onze recettes sur trente-sept n'avaient aucun temps : une étape au verbe inconnu n'a pas de minutes,
    et la fiche se tait."""
    step = reader.read(text)

    assert (step.is_action, step.verb, step.time_origin) == (True, verb, TimeOrigin.ESTIMATED)
    assert step.minutes is not None


def test_une_bechamel_se_surveille_sur_le_feu(reader: StepReader) -> None:
    """Lue sur son second verbe (« Ajouter le fromage »), la béchamel de la tourte durait une minute."""
    step = reader.read("Préparer une béchamel avec le beurre, la farine, le lait. Ajouter le fromage râpé.")

    assert (step.minutes, step.nature, step.appliance) == (Decimal(10), StepNature.WATCH, "plaques")


@pytest.mark.parametrize(
    "text",
    [
        "Veillez à bien respecter les quantités indiquées à gauche pour préparer votre recette !",
        "L'ASTUCE DU CHEF : Si vous êtes nombreux à table, panez les crevettes dans une boîte.",
        "L'ASTUCE DE DRESSEUR POKÉMON : Prolongez la cuisson du camembert si besoin.",
        "Servez accompagné d'une salade verte.",
        "Servir aussitôt.",
        "Pendant les deux dernières heures, laissez à découvert.",
        # verif-banc, tour 4 : chacune était une étape « tes gestes » d'une minute.
        "Pour la farce vous pouvez mettre du parmesan ou de la chair à saucisse à la place de la viande.",
        "A servir chaud.",
        "Pour plus de gourmandise, agrémentez le plat de piment d’Espelette & d’herbes de Provence.",
    ],
)
def test_ce_qui_ne_decrit_aucun_geste_n_est_pas_une_etape(reader: StepReader, text: str) -> None:
    """Gardées comme des gestes inconnus, sans durée, ces phrases effaçaient les temps de leur recette."""
    assert reader.says_no_gesture(text)


@pytest.mark.parametrize(
    "text",
    [
        "Pour la farce, mélangez la viande hachée et le chèvre.",
        "Pour finir, parsemez de ciboulette.",
        "Pour la sauce, mélangez la crème et le citron, vous pouvez ajouter du poivre.",
        "Pour plus de croustillant, passez le plat 5 minutes sous le gril.",
    ],
)
def test_un_geste_dit_pour_quoi_il_est_fait_reste_une_etape(reader: StepReader, text: str) -> None:
    assert not reader.says_no_gesture(text)


def test_cuire_a_decouvert_reste_une_etape(reader: StepReader) -> None:
    assert not reader.says_no_gesture("Laissez cuire à découvert 20 minutes.")
    assert not reader.says_no_gesture("Ajoutez la crème et laissez à découvert.")


QUICHE = (
    "Préchauffer le four à 180°C.",
    "Battre les œufs avec la crème et verser sur les lardons.",
    "Cuire 45 à 50 min.",
)


def test_cuire_dans_le_four_prechauffe_est_enfourner(reader: StepReader) -> None:
    """La quiche lue sur les plaques mettait son préchauffage en série avec la cuisson (l.560)."""
    baked = reader.read_in_order(QUICHE)[2]

    assert (baked.verb, baked.appliance, baked.nature, baked.minutes, baked.time_origin) == (
        "enfourner",
        "four",
        StepNature.ALONE,
        Decimal("47.5"),
        TimeOrigin.WRITTEN,
    )


@pytest.mark.parametrize(
    "cooked",
    [
        "Cuire les pâtes 10 minutes dans l'eau bouillante salée.",
        "Cuire les lardons 5 minutes à la poêle.",
        "Verser le tapioca et cuire à petit feu environ 6 à 8 minutes.",
    ],
    ids=["eau", "poele", "feu"],
)
def test_ce_qui_cuit_dans_l_eau_ou_dans_un_ustensile_nomme_reste_sur_le_feu(
    reader: StepReader, cooked: str
) -> None:
    step = reader.read_in_order(("Préchauffer le four à 200 °C.", cooked))[1]

    assert (step.verb, step.appliance) == ("cuire", "plaques")


ON_THE_HOB = "Faire revenir l'oignon dans l'huile à feu doux."
REHEATED = "Ajouter une boîte d'haricots rouges égouttés et réchauffer."


def test_rechauffer_apres_une_etape_sur_le_feu_reste_sur_le_feu(reader: StepReader) -> None:
    """« Purée de haricots rouges à la mexicaine » se réchauffait au micro-ondes au milieu de sa poêle
    (verif-banc, tour 4)."""
    steps = reader.read_in_order((ON_THE_HOB, REHEATED, "Couper le feu et écraser à la fourchette."))

    assert (steps[1].verb, steps[1].appliance, steps[1].time_origin) == (
        "réchauffer",
        "plaques",
        TimeOrigin.ESTIMATED,
    )


@pytest.mark.parametrize(
    "texts",
    [
        (REHEATED,),
        ("Écraser les haricots rouges à la fourchette.", "Réchauffer la purée."),
        (ON_THE_HOB, "Réchauffer la purée au micro-ondes."),
        (ON_THE_HOB, "Laisser refroidir 1 heure.", "Réchauffer la purée."),
    ],
    ids=["seule", "apres-un-geste-sans-feu", "micro-ondes-ecrit", "feu-coupe-depuis"],
)
def test_rechauffer_sans_poele_qui_chauffe_reste_au_micro_ondes(
    reader: StepReader, texts: tuple[str, ...]
) -> None:
    assert reader.read_in_order(texts)[-1].appliance == "micro_ondes"


def test_un_four_qui_a_servi_ne_cuit_plus_ce_qui_ne_le_nomme_pas(reader: StepReader) -> None:
    steps = reader.read_in_order(
        ("Préchauffer le four à 200 °C.", "Enfourner la pâte 10 minutes.", "Cuire la sauce 5 minutes.")
    )

    assert (steps[2].verb, steps[2].appliance) == ("cuire", "plaques")


def test_un_prechauffage_en_passant_chauffe_le_four_de_l_etape_suivante(reader: StepReader) -> None:
    steps = reader.read_in_order(("Préchauffer le four à 180 °C. Beurrer le moule.", "Cuire 30 minutes."))

    assert (steps[1].verb, steps[1].appliance) == ("enfourner", "four")


MADELEINES = (
    "Préchauffer le four à 220 °C. Remplir les alvéoles aux trois quarts. Enfourner.",
    "Faire cuire à 220 °C pendant 5 à 7 minutes, puis baisser à 180 °C et cuire 5 à 7 minutes. Au sortir "
    "du four, démouler.",
)


def test_une_cuisson_ecrite_a_l_etape_suivante_ne_se_compte_qu_une_fois(reader: StepReader) -> None:
    """« Enfourner. » estimé 25 min, puis « Faire cuire… » écrit : les madeleines cuisaient deux fois
    (l.564)."""
    filled, baked = reader.read_in_order(MADELEINES)

    assert (filled.verb, filled.nature, filled.time_origin) == (
        "remplir",
        StepNature.HANDS,
        TimeOrigin.ESTIMATED,
    )
    assert (baked.verb, baked.appliance, baked.minutes, baked.time_origin) == (
        "enfourner",
        "four",
        Decimal(12),
        TimeOrigin.WRITTEN,
    )


def test_enfourner_seul_reste_le_geste_de_son_etape(reader: StepReader) -> None:
    put_in, _ = reader.read_in_order(("Enfourner.", "Cuire 12 minutes."))

    assert put_in.verb == "enfourner"


def test_une_etape_sans_prechauffage_se_lit_comme_seule(reader: StepReader) -> None:
    texts = ("Couper les oignons.", "Cuire 10 minutes.", "Enfourner 20 minutes.", "Laisser reposer.")

    assert reader.read_in_order(texts) == tuple(reader.read(text) for text in texts)


# ── Le dernier geste et l'autre ustensile (verif-banc, tour 3) ───────────────


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        # Les sortir, puis les servir : deux gestes d'une minute.
        (
            "Une fois bien dorées, sortez les brioches perdues du air-fryer. Servez-les chaudes dans une"
            " assiette avec les rondelles de banane et un filet de caramel. C'est prêt !",
            2,
        ),
        ("Sortir le gratin du four.", 1),
        ("Sortez le plat de l'air fryer.", 1),
        ("Sortez les ramequins hors du micro-ondes.", 1),
    ],
)
def test_sortir_est_un_geste_d_une_minute_sans_appareil(reader: StepReader, text: str, minutes: int) -> None:
    """Sans durée, la dernière étape ôtait son temps à toute la fiche ; ce qu'on sort de l'air-fryer ne le
    prend pas. Servir, lui, n'est pas une étape (« Servir accompagné de riz »)."""
    step = reader.read(text)

    assert (step.minutes, step.time_origin, step.nature, step.appliance) == (
        Decimal(minutes),
        TimeOrigin.ESTIMATED,
        StepNature.HANDS,
        None,
    )


@pytest.mark.parametrize(
    ("text", "appliance"),
    [
        (
            "Faites fondre le chocolat et le beurre dans une casserole sur feu doux ou au micro-ondes.",
            "plaques",
        ),
        ("Faites fondre le chocolat sur feu doux ou au micro-ondes.", "plaques"),
        ("Faites fondre le beurre au micro-ondes.", "micro_ondes"),
        ("Cuire au four ou à l'air-fryer 12 minutes.", "four"),
    ],
)
def test_l_ustensile_donne_en_autre_choix_ne_fait_pas_le_geste(
    reader: StepReader, text: str, appliance: str
) -> None:
    """« ou au micro-ondes » dit un autre choix, comme « ou 1 h » : le Brownie fondait son chocolat au
    micro-ondes."""
    assert reader.read(text).appliance == appliance


def test_un_prechauffage_en_passant_laisse_fondre_sur_le_feu_puis_cuire_au_four(
    reader: StepReader,
) -> None:
    steps = reader.read_in_order(
        (
            "Préchauffez le four à 180°C. Faites fondre le chocolat et le beurre sur feu doux ou au"
            " micro-ondes.",
            "Cuire 25 minutes.",
        )
    )

    assert [(step.verb, step.appliance) for step in steps] == [
        ("faire fondre", "plaques"),
        ("enfourner", "four"),
    ]


# ── Les gestes courants du catalogue relu au banc (verif-banc, tour 3) ───────


@pytest.mark.parametrize(
    ("text", "verb", "minutes"),
    [
        ("Cassez les œufs dans un saladier.", "casser", Decimal(1)),
        ("Parfumer de rhum.", "parfumer", Decimal(1)),
        # « casser » ne se lit pas dans le participe d'un autre verbe.
        ("Ajoutez les noix concassées et une pincée de sel.", "ajouter", Decimal(1)),
    ],
)
def test_un_geste_courant_du_catalogue_a_sa_duree_estimee(
    reader: StepReader, text: str, verb: str, minutes: Decimal
) -> None:
    """Une étape sans minutes efface le temps de toute la fiche : le Brownie et la Pâte à crêpes n'en
    avaient plus."""
    step = reader.read(text)

    assert (step.verb, step.minutes, step.time_origin, step.nature) == (
        verb,
        minutes,
        TimeOrigin.ESTIMATED,
        StepNature.HANDS,
    )


def test_le_renvoi_d_un_site_vers_ses_astuces_n_est_pas_une_etape(reader: StepReader) -> None:
    assert reader.says_no_gesture("*Consultez nos tips pour cette étape")


def test_une_etape_sans_toi_garde_a_tes_mains_les_gestes_ecrits_avant_son_attente(reader: StepReader) -> None:
    """Couper, mettre dans le plat, saler, poivrer et verser avant d'enfourner : 6 minutes de gestes, puis 40
    sans toi ; la cuisson ne les efface plus (verif-monde-recettes, 17/12)."""
    gratin = reader.read(
        "Coupez les courgettes en rondelles, mettez-les dans un plat à gratin beurré, salez, poivrez, versez "
        "la crème et enfournez 40 min à 180 °C."
    )

    assert (gratin.nature, gratin.minutes, gratin.hands_minutes) == (
        StepNature.ALONE,
        Decimal(40),
        Decimal(6),
    )
    # Une durée écrite pour un geste est à tes mains, et n'est plus comptée dans l'attente.
    dough = reader.read("Pétrissez 10 min puis laissez reposer 1 h.")
    assert (dough.nature, dough.minutes, dough.hands_minutes) == (StepNature.ALONE, Decimal(60), Decimal(10))
    # Le geste qui part au froid compte le sien ; l'heure au frais reste l'attente.
    tart = reader.read("Étalez la pâte, couvrez et mettez 1 h au frais.")
    assert (tart.nature, tart.minutes, tart.hands_minutes) == (StepNature.ALONE, Decimal(60), Decimal("5.5"))


def test_une_etape_sans_autre_geste_que_son_attente_n_a_pas_de_gestes(reader: StepReader) -> None:
    assert reader.read("Enfournez 40 min.").hands_minutes is None
    assert reader.read("Laissez mijoter 30 min.").hands_minutes is None
    # Aux mains ou à surveiller, l'étape compte déjà ses gestes dans sa durée.
    assert reader.read("Coupez les courgettes en rondelles.").hands_minutes is None
    assert reader.read("Coupez les oignons et faites-les revenir 10 min.").hands_minutes is None


def test_un_geste_qui_prendrait_toute_l_attente_la_laisse_entiere(reader: StepReader) -> None:
    """« Pétrissez 10 min et enfournez » n'écrit pas la cuisson : sans reste pour l'attente, l'étape ne se
    coupe pas en deux."""
    step = reader.read("Pétrissez 10 min et enfournez.")

    assert (step.nature, step.minutes, step.hands_minutes) == (StepNature.ALONE, Decimal(10), None)


def test_au_bout_d_une_attente_sans_virgule_le_geste_qui_suit_la_porte(reader: StepReader) -> None:
    """« Au bout de 2h gratter… afin de mélanger » : le granité se gratte, cinq minutes, après ses deux heures
    au congélateur ; le geste lu était « mélanger », le but du grattage (verif-monde-recettes, tour 6)."""
    _, scraped = reader.read_in_order(
        (
            "Mélanger tout et placer dans un récipient style plat à gratin. Placer au congélateur.",
            "Au bout de 2h gratter le mélange à l' aide d' une fourchette afin de créer de grosse paillettes "
            "givrées et de mélanger le gelé avec le pas encore gelé.",
        )
    )

    assert (scraped.verb, scraped.nature, scraped.minutes, scraped.hands_minutes) == (
        "gratter",
        StepNature.ALONE,
        Decimal(120),
        Decimal(5),
    )


def test_des_heures_avant_de_servir_qu_une_etape_suivante_ecrit_ne_comptent_qu_une_fois(
    reader: StepReader,
) -> None:
    """La bûche se démoule six heures avant d'être servie, puis passe ces six heures au frais : l'attente est
    celle de l'étape qui suit, la bûche les comptait deux fois (verif-monde-recettes, tour 6)."""
    unmoulded, chilled = reader.read_in_order(
        (
            "6 heures avant de servir la bûche, démoulez-la sur un plat de service.",
            "Réservez au frais pendant au moins 6 heures.",
        )
    )

    assert (unmoulded.verb, unmoulded.nature, unmoulded.time_origin) == (
        "démouler",
        StepNature.HANDS,
        TimeOrigin.ESTIMATED,
    )
    assert (chilled.nature, chilled.minutes) == (StepNature.ALONE, Decimal(360))


@pytest.mark.parametrize(
    "note",
    [
        "Le bouillon de ramen restant se conserve 3 jours au réfrigérateur. Réchauffé avec de nouveaux oeufs "
        "pochés et des légumes pour potage, c'est un deuxième repas complet en 10 minutes.",
        "Délicieux sur du pain grillé. Se conserve 2 semaines au réfrigérateur.",
        "Se conservent 3 jours dans une boîte hermétique.",
    ],
    ids=["conservation", "suggestion", "pluriel"],
)
def test_une_note_de_conservation_ou_de_service_n_est_pas_une_etape(reader: StepReader, note: str) -> None:
    """Ces notes gonflaient « en tout » d'une heure sans toi (verif-monde-recettes, tour 6)."""
    assert reader.says_no_gesture(note)


def test_un_geste_suivi_d_une_note_de_conservation_reste_une_etape(reader: StepReader) -> None:
    assert not reader.says_no_gesture("Versez dans des bocaux stérilisés. La confiture se conserve 1 an.")


@pytest.mark.parametrize(
    ("text", "verb"),
    [
        ("Disposez les croûtons sur une plaque recouverte de papier sulfurisé.", "disposer"),
        ("Recouvrez une plaque de cuisson avec du papier cuisson.", "couvrir"),
        ("Etaler 1 disque de pâte sur une plaque ou dans un moule.", "étaler"),
    ],
)
def test_la_plaque_du_four_n_est_pas_les_plaques_de_cuisson(reader: StepReader, text: str, verb: str) -> None:
    """La plaque garnie de papier sulfurisé va au four : elle ne prend pas les feux (verif-monde-recettes,
    tour 6)."""
    step = reader.read(text)

    assert (step.verb, step.appliance) == (verb, None)


def test_la_plaque_a_induction_est_bien_sur_le_feu(reader: StepReader) -> None:
    assert reader.read("Faites chauffer l'huile sur la plaque à induction.").appliance == "plaques"


def test_la_temperature_d_un_prechauffage_en_passant_va_au_four(reader: StepReader) -> None:
    """« Faites revenir… dans une casserole. Préchauffez le four à 150 °C » : les 150 °C sont ceux du four de
    l'étape qui l'occupe, pas des plaques (Cassoulet, verif-monde-recettes, tour 6)."""
    browned, baked = reader.read_in_order(
        (
            "Faites revenir la poitrine de porc dans une casserole chaude. Préchauffez le four à 150°C.",
            "Enfournez pour 3 heures.",
        )
    )

    assert (browned.appliance, browned.temperature_c) == ("plaques", None)
    assert (baked.appliance, baked.temperature_c) == ("four", 150)


def test_un_plat_allant_au_four_laisse_la_temperature_a_la_cuisson(reader: StepReader) -> None:
    """Rôti de veau (verif-banc, tour 4) : l'étape des incisions ne comptait que le préchauffage, et « un plat
    allant au four » prenait ses 210 °C à la cuisson."""
    larded, filled, baked = reader.read_in_order(
        (
            "Faire de petites incisions dans le rôti en y mettant des lamelles d'ail.Préchauffer le four "
            "10 min à 210°C (thermostat 7).",
            "Verser dans un plat allant au four les champignons et le jus, poser le rôti et entourer de "
            "petits morceaux d'ail. Verser un filet d'huile de tournesol autour du rôti.",
            "Ajouter 10 cl d'eau et mettre au four 1 h 30 (30 min par livre) en le retournant à mi-cuisson.",
        )
    )

    assert (larded.verb, larded.nature) == ("entailler", StepNature.HANDS)
    assert (filled.verb, filled.appliance, filled.temperature_c) == ("verser", None, None)
    assert (baked.verb, baked.appliance, baked.temperature_c) == ("enfourner", "four", 210)


@pytest.mark.parametrize(
    "text",
    [
        "Préchauffez le four à 180°C (ou 160°C chaleur tournante) si vous n’avez pas de micro-ondes.",
        "Préchauffe le four à 180 °C si tu n'as pas de micro-ondes.",
        "Préchauffez le four à 180 °C, à défaut de micro-ondes.",
    ],
)
def test_l_appareil_qui_manque_n_est_pas_celui_de_l_etape(reader: StepReader, text: str) -> None:
    """« Si vous n'avez pas de micro-ondes » dit l'appareil qui manque : l'étape chauffe le four, à 180 °C
    (Burrito, verif-monde-recettes, tour 7)."""
    step = reader.read(text)

    assert (step.appliance, step.temperature_c) == ("four", 180)


@pytest.mark.parametrize(
    "text",
    [
        "Au robot culinaire, réduire en purée lisse les pruneaux avec le sucre.",
        "Réduisez en purée au robot ménager.",
    ],
)
def test_reduire_en_puree_au_robot_est_mixer(reader: StepReader, text: str) -> None:
    """« Réduire en purée » au robot culinaire (au Québec, le robot ménager) se mixe, à la main : ce n'est pas
    réduire une sauce sur le feu (Prunetella, verif-monde-recettes, tour 7)."""
    step = reader.read(text)

    assert (step.verb, step.appliance, step.nature) == ("mixer", "blender", StepNature.HANDS)


# ── Le bœuf braisé et les Saint-Jacques (verif-monde-recettes, tour 8) ──────


def test_une_cuisson_au_four_apres_des_gestes_sur_le_feu_est_l_attente_de_l_etape(reader: StepReader) -> None:
    """« Attendrir » n'est pas « attendre », et l'heure et demie au four, écrite après « couvrir », cuit sans
    toi : l'étape comptait 93 minutes de gestes et 6 de four (Bœuf braisé en croûte)."""
    step = reader.read(
        "Dans la même cocotte à feu moyen, attendrir les oignons, les carottes et l’ail dans le beurre "
        "3 minutes. Ajouter la pâte de tomates et la farine. Cuire 1 minute en remuant. Déglacer avec le vin "
        "et laisser réduire 2 minutes. Ajouter le bouillon, les épices, les cèpes et l’eau de trempage. "
        "Remettre les cubes de boeuf dans la cocotte et mélanger. Porter à ébullition. Couvrir et cuire au "
        "four 1 h 30."
    )

    # Attendrir et cuire en remuant, 4 minutes sur le feu, puis ajouter, remettre, mélanger et couvrir sont à
    # tes mains ; le vin réduit seul, avant l'heure et demie au four.
    assert (step.appliance, step.nature, step.minutes, step.hands_minutes) == (
        "four",
        StepNature.ALONE,
        Decimal(92),
        Decimal("7.5"),
    )


def test_le_four_monte_a_220_sans_l_heure_au_frigo_laissee_au_choix(reader: StepReader) -> None:
    """La cocotte sort du four, qui monte à 220 °C pour cuire la croûte : ni les plaques, ni une heure au
    frigo que la recette laisse au choix (Bœuf braisé en croûte)."""
    taken_out, baked = reader.read_in_order(
        (
            "Retirer la cocotte du four. Rectifier l’assaisonnement. Réfrigérer à cette étape, si désiré "
            "(voir note). Augmenter la température du four à 220 °C (425 °F).",
            "Cuire au four 30 minutes ou jusqu’à ce que la pâte soit dorée.",
        )
    )

    assert (taken_out.verb, taken_out.appliance, taken_out.temperature_c, taken_out.nature) == (
        "sortir",
        "four",
        220,
        StepNature.HANDS,
    )
    assert (baked.appliance, baked.temperature_c) == ("four", 220)


@pytest.mark.parametrize(
    ("text", "verb"),
    [
        ("Si désiré, réfrigérer 1 heure. Servir.", "servir"),
        ("Saupoudrer de cannelle, si vous le souhaitez, puis enfourner 20 min.", "enfourner"),
        ("Réfrigérer 2 heures, si désiré.", None),
    ],
)
def test_un_geste_laisse_au_choix_n_est_pas_de_l_etape(
    reader: StepReader, text: str, verb: str | None
) -> None:
    step = reader.read(text)

    assert (step.verb, step.hands_minutes) == (verb, None)


def test_le_couvercle_d_une_cocotte_n_est_pas_sur_le_feu(reader: StepReader) -> None:
    """Le couvercle sert de gabarit pour découper l'abaisse (Bœuf braisé en croûte)."""
    step = reader.read(
        "Sur un plan de travail fariné, superposer les deux abaisses de pâte feuilletée. À l’aide d’un "
        "rouleau à pâtisserie, abaisser la pâte en un carré d’environ 32,5 cm (13 po) de côté et de 3 mm "
        "(1/8 po) d’épaisseur. Placer le couvercle d’une cocotte de 30 cm (12 po) de diamètre et d’au moins "
        "10 cm (4 po) de hauteur au centre de la pâte. À l’aide d’un petit couteau, découper la pâte autour "
        "du couvercle."
    )

    assert (step.verb, step.appliance) == ("étaler", None)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        (
            "Déposez les noix de Saint-Jacques sans les superposer et faites-les dorer à feu vif pendant 1 à "
            "2 minutes sur chaque face, selon leur épaisseur.",
            Decimal(3),
        ),
        (
            "Dans une autre poêle, faites fondre 10 g de beurre et saisissez les noix de Saint-Jacques "
            "pendant 1 minute sur chaque face.",
            Decimal(2),
        ),
        ("Faites dorer les tranches de pain 2 minutes de chaque côté.", Decimal(4)),
    ],
    ids=["sur chaque face", "une minute", "de chaque côté"],
)
def test_une_duree_par_face_compte_les_deux(reader: StepReader, text: str, minutes: Decimal) -> None:
    """Retournées, les noix dorent une seconde fois (Saint-Jacques poêlées)."""
    step = reader.read(text)

    assert (step.nature, step.minutes) == (StepNature.WATCH, minutes)


def test_ce_qu_on_arrose_sur_le_feu_se_surveille(reader: StepReader) -> None:
    """Le beurre fondu s'arrose à la cuillère pendant la cuisson : l'étape n'est pas en partie sans toi
    (Saint-Jacques poêlées)."""
    step = reader.read(
        "Baissez le feu, ajoutez le reste du beurre et l'ail haché. Poursuivez la cuisson pendant 1 minute "
        "environ en arrosant régulièrement les Saint-Jacques de beurre fondu. Incorporez le persil en fin de "
        "cuisson, salez et poivrez."
    )

    assert (step.appliance, step.nature, step.hands_minutes) == ("plaques", StepNature.WATCH, None)


def test_le_choix_ne_porte_que_sur_sa_proposition(reader: StepReader) -> None:
    """« Réfrigérer 2 heures… ou congeler à cette étape, si désiré » : seule la congélation est au choix."""
    step = reader.read(
        "Retirer la pâte du robot et façonner un disque avec les mains. Envelopper de pellicule plastique et "
        "réfrigérer 2 heures ou jusqu’à ce qu’elle soit bien froide ou congeler à cette étape, si désiré "
        "(voir note)."
    )

    assert (step.verb, step.minutes, step.nature) == ("réfrigérer", Decimal(120), StepNature.ALONE)


def test_une_duree_sans_geste_connu_hors_du_feu_n_est_pas_a_tes_mains(reader: StepReader) -> None:
    """Hors du feu, « prolongez la cuisson de 3 minutes » laisse cuire : sortir et servir sont aux mains."""
    step = reader.read(
        "Si nécessaire, prolongez la cuisson par tranches de 3 minutes. Sortez les ramequins avec des gants "
        "de cuisine, laissez reposer 5 minutes, puis servez."
    )

    assert (step.minutes, step.nature, step.hands_minutes) == (Decimal(8), StepNature.ALONE, Decimal(2))


def test_ce_qu_on_remue_a_mi_cuisson_dans_l_air_fryer_cuit_sans_toi(reader: StepReader) -> None:
    """Remuer une fois à mi-cuisson ne met pas les 20 à 25 minutes à tes mains."""
    step = reader.read(
        "Déposez les dés de butternut dans un plat compatible avec le Airfryer. Ajoutez 5 g de beurre et "
        "mélangez. Faites cuire à 170 °C pendant 20 à 25 minutes, en remuant à mi-cuisson."
    )

    assert (step.appliance, step.minutes, step.nature) == ("air_fryer", Decimal("22.5"), StepNature.ALONE)
    assert step.hands_minutes is not None and step.hands_minutes < Decimal("22.5")


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("Couvrez et laissez reposer la pâte entre 30 min et 1 h.", Decimal(45)),
        ("Laissez lever de 45 min à 1 h 30.", Decimal("67.5")),
        ("Laissez reposer 1 heure et 30 minutes.", Decimal(90)),
    ],
    ids=["entre … et …", "de … à …", "une somme"],
)
def test_une_fourchette_ecrite_en_deux_unites_en_vaut_le_milieu(
    reader: StepReader, text: str, minutes: Decimal
) -> None:
    """« entre 30 min et 1 h » se lisait 90 minutes, la somme des deux bornes (Raviolis maison) ; sans
    « entre », « et » ajoute toujours."""
    step = reader.read(text)

    assert (step.minutes, step.nature) == (minutes, StepNature.ALONE)


def test_une_duree_par_livre_est_une_regle_pas_la_cuisson(reader: StepReader) -> None:
    """« 1 h 30 (30 min par livre) » cuisait deux heures (Rôti de veau au four)."""
    step = reader.read(
        "Ajouter 10 cl d'eau et mettre au four 1 h 30 (30 min par livre) en le retournant à mi-cuisson. "
        "Vérifier qu'il ne manque pas de jus sinon ajouter un peu d'eau."
    )

    assert (step.verb, step.minutes, step.time_origin) == ("enfourner", Decimal(90), TimeOrigin.WRITTEN)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("Faites bouillir, couvrez et laissez cuire 1 bonne heure.", Decimal(60)),
        ("Laissez cuire 2 bonnes heures.", Decimal(120)),
        ("Laissez mijoter une bonne heure.", Decimal(60)),
        ("Laissez reposer une petite demi-heure.", Decimal(30)),
        ("Laissez cuire un bon quart d'heure.", Decimal(15)),
    ],
)
def test_un_adjectif_entre_le_nombre_et_l_unite_n_efface_pas_la_duree(
    reader: StepReader, text: str, minutes: Decimal
) -> None:
    """« 1 bonne heure » n'était pas lue : la soupe cuisait les 12 minutes du référentiel (Soupe poireaux -
    pommes de terre)."""
    step = reader.read(text)

    assert (step.minutes, step.time_origin, step.nature) == (minutes, TimeOrigin.WRITTEN, StepNature.ALONE)


def test_ce_qui_repose_four_eteint_attend_sans_toi(reader: StepReader) -> None:
    """Le rôti qui repose « four éteint » comptait dix minutes de gestes (Rôti de veau au four)."""
    step = reader.read(
        "A la fin de la cuisson laisser le rôti 10 min four éteint dans une assiette, la viande sera"
        " beaucoup plus tendre."
    )

    assert (step.minutes, step.nature, step.hands_minutes) == (Decimal(10), StepNature.ALONE, None)


@pytest.mark.parametrize(
    ("text", "verb", "nature"),
    [
        (
            "Faire bouillir 3 litres d'eau. Y jeter les légumes coupés, assaisonner, puis baisser le feu"
            " pour faire cuire à feu doux.",
            "cuire",
            StepNature.ALONE,
        ),
        (
            "La cuisson : Faites frire à feu moyen jusqu'à ce qu'ils soient bien dorés. Vous pouvez ajouter "
            "deux gousses d'ail dans l'huile de friture, ça donne un parfum très doux aux nems.",
            "frire",
            StepNature.WATCH,
        ),
        (
            "Mettre à chauffer le lait. Lorsque le lait est tiède (au bout de 3-4 min) ajouter le mélange "
            "oeufs/farine/sucre/lait et la gousse de vanille fendue et grattée avec ses graines.",
            "faire chauffer",
            StepNature.ALONE,
        ),
        ("Mélanger au fouet jusqu'à ébullition.", "porter à ébullition", StepNature.WATCH),
        (
            "Lorsque le vin 'frétille', versez le fromage (en plusieurs fois) sans cesser de remuer (avec"
            " une spatule en bois) sur feu doux/moyen.",
            "cuire",
            StepNature.WATCH,
        ),
    ],
    ids=["pour faire cuire", "frire", "mettre à chauffer", "jusqu'à ébullition", "sur feu doux"],
)
def test_une_cuisson_sans_duree_ecrite_est_estimee_sur_le_feu(
    reader: StepReader, text: str, verb: str, nature: StepNature
) -> None:
    """Une cuisson sans durée écrite comptait une minute de gestes, sans appareil (Soupe de régime au chou,
    nems, crème pâtissière, fondue savoyarde)."""
    step = reader.read(text)

    assert (step.verb, step.appliance, step.time_origin, step.nature) == (
        verb,
        "plaques",
        TimeOrigin.ESTIMATED,
        nature,
    )
    assert step.minutes is not None and step.minutes >= 3


def test_le_four_qu_on_fait_chauffer_donne_sa_temperature_a_la_cuisson(reader: StepReader) -> None:
    """« Faire chauffer le four Th 7/8 » préchauffe : le gigot enfourné plus loin cuit à 210 °C, pas à une
    température inconnue (Gigot d'agneau)."""
    heated, *_, baked = reader.read_in_order(
        (
            "Faire chauffer le four Th 7/8. Préparer le gigot en enlevant, à l'aide d'un couteau, le gras"
            " de la viande de façon à ce que la chair soit à vif.",
            "Faire une pommade avec la graisse, l'ail écrasé, le romarin effeuillé et le gros sel.",
            "Mettre au four et arroser tous les 1/4 d'heure avec un mélange d'eau chaude et de graisse.",
        )
    )

    assert (heated.verb, heated.appliance, heated.temperature_c) == ("préchauffer", "four", 210)
    assert (baked.verb, baked.appliance, baked.temperature_c) == ("enfourner", "four", 210)


@pytest.mark.parametrize(
    "text", ["- sauce bolognaise", "- tomate/champignons", "• parmesan/basilic/poivrons"]
)
def test_une_puce_sans_geste_est_une_note(reader: StepReader, text: str) -> None:
    """Les sauces proposées en fin de recette, en liste, comptaient chacune une étape (Raviolis maison)."""
    assert reader.says_no_gesture(text)


@pytest.mark.parametrize(
    "text", ["- Former un puits au centre.", "- Couper les légumes.", "- 10 min au four"]
)
def test_une_puce_qui_dit_un_geste_reste_une_etape(reader: StepReader, text: str) -> None:
    assert not reader.says_no_gesture(text)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        # laver 2, éplucher 4, couper 3
        ("Laver, éplucher tous les légumes, et les couper en morceaux assez gros.", Decimal(9)),
        # éponger 1, peler 5, hacher 3, laver 2, ciseler 3
        (
            "Épongez soigneusement les noix de Saint-Jacques avec du papier absorbant pour éliminer "
            "l'excédent d'humidité. Pelez et hachez finement l'ail. Lavez, séchez et ciselez le persil.",
            Decimal(14),
        ),
        # déposer 1, rouler 6
        (
            "Déposez une cuillère à soupe de farce sur un bord et rouler la galette. Secret de grand mère : "
            "il ne faut pas trop serrer le nem sinon il éclate lors de la cuisson).",
            Decimal(7),
        ),
        # émincer 3 fois 2 (500 g), saler 0,5 : un verbe compte une fois
        ("Émincez 500 g d'oignons, salez, puis émincez l'ail.", Decimal("6.5")),
    ],
    ids=["pot-au-feu", "saint-jacques", "nems", "une fois par verbe"],
)
def test_chaque_geste_de_l_etape_compte_pour_toi(reader: StepReader, text: str, minutes: Decimal) -> None:
    """Le temps d'une étape aux mains était celui de son premier geste : laver, éplucher et couper les
    légumes d'un pot-au-feu prenaient deux minutes."""
    step = reader.read(text)

    assert (step.nature, step.time_origin, step.minutes) == (StepNature.HANDS, TimeOrigin.ESTIMATED, minutes)


@pytest.mark.parametrize(
    ("text", "opens"),
    [
        ("Pendant ce temps, lavez puis coupez les tomates cerises en deux.", True),
        ("En attendant, préparez la sauce.", True),
        ("Faites cuire le riz. Pendant ce temps, coupez le concombre.", False),
        ("Pendant 10 minutes, remuez.", False),
    ],
)
def test_only_a_step_opening_with_meanwhile_runs_during_the_one_before(text: str, opens: bool) -> None:
    assert opens_meanwhile(text) is opens


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("Placez au réfrigérateur pendant 1 heure et 30 minutes minimum, au mieux une nuit.", Decimal(90)),
        ("Réservez au frais 2 heures, idéalement une nuit.", Decimal(120)),
        ("Laissez reposer 4 heures, de préférence 24 h.", Decimal(240)),
        ("Réservez au frais, idéalement une nuit.", Decimal(480)),
    ],
    ids=["au mieux", "idéalement", "de préférence", "seul conseil"],
)
def test_une_duree_conseillee_ne_s_ajoute_pas_a_la_duree_ecrite(
    reader: StepReader, text: str, minutes: Decimal
) -> None:
    """« 1 heure et 30 minutes minimum, au mieux une nuit » attendait 9 h 30 (Beurre aromatisé au miso) : la
    nuit n'est qu'un conseil, qui ne compte que si l'étape n'écrit rien d'autre."""
    step = reader.read(text)

    assert (step.minutes, step.time_origin, step.nature) == (minutes, TimeOrigin.WRITTEN, StepNature.ALONE)


@pytest.mark.parametrize(
    ("text", "minutes", "temperature"),
    [
        ("Faites cuire 7 heures à 170°C.", Decimal(420), 170),
        (
            "Verser la préparation dans un moule rectangulaire beurré et laisser cuire 25 minutes à 150 °C.",
            Decimal(25),
            150,
        ),
        ("Faites cuire 40 min th. 6.", Decimal(40), 180),
    ],
    ids=["gigot de sept heures", "brownies", "thermostat"],
)
def test_une_cuisson_a_une_temperature_du_four_est_au_four(
    reader: StepReader, text: str, minutes: Decimal, temperature: int
) -> None:
    """« Faites cuire 7 heures à 170 °C » cuisait sur les plaques, à 170 °C (Le gigot de sept heures)."""
    step = reader.read(text)

    assert (step.verb, step.appliance, step.minutes, step.temperature_c, step.nature) == (
        "enfourner",
        "four",
        minutes,
        temperature,
        StepNature.ALONE,
    )


@pytest.mark.parametrize(
    "text",
    [
        "Faites cuire le sucre à 118 °C.",
        "Faites cuire les beignets dans l'huile à 170 °C.",
        "Faites cuire la viande jusqu'à 65 °C à cœur.",
        "Faites cuire les pâtes 10 minutes dans l'eau à 100 °C.",
    ],
    ids=["sucre", "friture", "à cœur", "eau"],
)
def test_une_temperature_qui_n_est_pas_celle_d_un_four_laisse_la_cuisson_sur_le_feu(
    reader: StepReader, text: str
) -> None:
    assert reader.read(text).appliance == "plaques"


@pytest.mark.parametrize(
    ("text", "temperature"),
    [
        ("Préchauffez le four 180 (Th7).", 180),
        ("Préchauffez le four à 200 (th. 6-7).", 200),
        ("Préchauffez votre four à 200.", 200),
    ],
)
def test_les_degres_ecrits_sans_unite_apres_le_four_passent_avant_le_thermostat(
    reader: StepReader, text: str, temperature: int
) -> None:
    """« Préchauffez le four 180 (Th7) » chauffait à 210 °C."""
    step = reader.read(text)

    assert (step.verb, step.appliance, step.temperature_c) == ("préchauffer", "four", temperature)


def test_un_nombre_apres_le_four_qui_n_est_pas_une_temperature_ne_l_est_pas(reader: StepReader) -> None:
    assert reader.read("Laissez le plat au four 150 minutes.").temperature_c is None


def test_le_four_prechauffe_en_passant_ne_prend_pas_l_ebullition(reader: StepReader) -> None:
    """« Préchauffez le four à 180 degrés. Portez le bouillon à ébullition. » ne lisait que le four, à
    180 °C : les plaques semblaient libres. Le préchauffage va à l'étape qui enfourne."""
    boiled, baked = reader.read_in_order(
        ("Préchauffez le four à 180 degrés. Portez le bouillon à ébullition.", "Enfournez 20 minutes.")
    )

    assert (boiled.verb, boiled.appliance, boiled.temperature_c) == ("porter à ébullition", "plaques", None)
    assert (baked.appliance, baked.temperature_c) == ("four", 180)


@pytest.mark.parametrize(
    "text",
    [
        "Une fois la feta dorée et les figues cuites, sortez-les du air fryer.",
        "Une fois la feta dorée, sortez-la du air fryer.",
        "Une fois bien dorée et cuite à cœur, sortez la tresse feuilletée du four.",
        "Une fois réchauffé, sortez le plat du micro-ondes.",
    ],
    ids=["air fryer", "une seule", "four", "micro-ondes"],
)
def test_sortir_un_plat_cuit_est_un_geste(reader: StepReader, text: str) -> None:
    """« Une fois la feta dorée, sortez-la du air fryer » cuisait encore 18 minutes sans toi (Feta & figues
    rôties au air-fryer) : la cuisson est à l'étape d'avant."""
    step = reader.read(text)

    assert (step.verb, step.appliance, step.minutes, step.nature) == (
        "sortir",
        None,
        Decimal(1),
        StepNature.HANDS,
    )


def test_un_risotto_qui_absorbe_son_bouillon_cuit_sur_le_feu(reader: StepReader) -> None:
    """« Ajouter petit à petit le bouillon jusqu'à ce que le riz ait tout absorbé » comptait une minute de
    gestes, sans appareil (Risotto haricots verts)."""
    step = reader.read("Ajouter petit à petit le bouillon jusqu'à ce que le riz ait tout absorbé le liquide.")

    assert (step.verb, step.appliance, step.time_origin, step.nature) == (
        "cuire",
        "plaques",
        TimeOrigin.ESTIMATED,
        StepNature.WATCH,
    )
    assert step.minutes is not None and step.minutes >= 12


def test_une_semoule_qui_gonfle_hors_du_feu_n_y_cuit_pas(reader: StepReader) -> None:
    assert reader.read("Couvrez et laissez gonfler la semoule jusqu'à absorption de l'eau.").appliance is None


@pytest.mark.parametrize(
    "text",
    [
        "Mettez le couscous dans un saladier, couvrez-le d'eau froide. Laissez ainsi une demi-heure en"
        " soulevant de temps en temps les graines à la fourchette pour aérer le couscous.",
        "Couvrez la pâte et laissez-la telle quelle 30 minutes.",
    ],
    ids=["taboulé", "telle quelle"],
)
def test_laisser_ainsi_est_une_attente(reader: StepReader, text: str) -> None:
    """« Laissez ainsi une demi-heure » comptait trente minutes de gestes (Taboulé)."""
    step = reader.read(text)

    assert (step.minutes, step.time_origin, step.nature) == (
        Decimal(30),
        TimeOrigin.WRITTEN,
        StepNature.ALONE,
    )
