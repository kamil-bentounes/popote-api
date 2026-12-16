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
    ) == (
        expected["action"],
        expected["verbe"],
        expected["appareil"],
        _number(expected["duree"]),
        _ORIGINS.get(expected["source_duree"]),
        expected["temperature"],
        _NATURES.get(expected["charge"]),
    )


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
