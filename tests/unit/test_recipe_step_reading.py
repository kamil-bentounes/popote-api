"""Ce qu'une étape écrite dit d'elle-même (plan R8b) : les réponses de `worker/src/etape.ts`, rejouées une à
une contre le référentiel du dépôt (`tests/fixtures/generees/etapes.json`), puis les écarts voulus du
portage."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from popote_api.domain.recipes.durations import StepNature, TimeOrigin
from popote_api.domain.recipes.step_reading import DurationRow, StepReader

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
    "Laissez tremper les pois chiches une nuit.": (
        True,
        "tremper",
        None,
        Decimal(480),
        TimeOrigin.WRITTEN,
        None,
        StepNature.ALONE,
    ),
    "Faites cuire 1 h 30 à 150 °C, puis 15 minutes à 200 °C.": (
        True,
        "cuire",
        "plaques",
        Decimal(105),
        TimeOrigin.WRITTEN,
        150,
        StepNature.ALONE,
    ),
    "Recouvrez de papier sulfurisé et réservez une nuit au réfrigérateur.": (
        True,
        "réfrigérer",
        None,
        Decimal(480),
        TimeOrigin.WRITTEN,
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


def test_ce_qui_attend_au_froid_n_est_pas_aux_mains(reader: StepReader) -> None:
    """« au frigo » sans « laisser » est une attente : la mousse « très rapide » ne compte pas deux heures de
    gestes (verif-monde-recettes, 16/12)."""
    step = reader.read("Mettre dans des ramequins puis dans le frigo pendant au moins 2 heures.")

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
    """« Lorsque le rôti est cuit » dit quand le geste vient, pas une cuisson : le geste est de le sortir."""
    served = reader.read(
        "Lorsque le rôti est cuit, le sortir du plat de cuisson et le mettre dans un plat de service."
    )
    drained = reader.read("Une fois cuites, égouttez les pâtes.")

    assert (served.verb, served.appliance, served.minutes) == (None, None, None)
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
