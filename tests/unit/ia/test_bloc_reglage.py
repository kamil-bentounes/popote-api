"""Régler en parlant (plan Foyer et réglages, G22 ; spec Foyer § 9.4) : ce que `proposer_reglage` accepte, et
le récapitulatif que le serveur écrit d'après `de`, `a` et `effet`, jamais d'après le modèle."""

from datetime import date
from typing import Any
from uuid import uuid4

import pytest
from test_faits import Reference, dislike
from test_repondre import Router, Turn, text_of

from popote_api.ia.adaptateurs.base import Reply, ToolCall
from popote_api.ia.charge import OTHER_MEMBER, Provenance, TurnAliases
from popote_api.ia.gabarits_reglage import SettingContent, compose_setting, recompose_setting
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.outils.outil import Limits, Outcome, ToolContext
from popote_api.ia.outils.proposition import SettingArguments
from popote_api.ia.outils.registre import Registry, load_registry
from popote_api.infra.db import Base

TOOL = "proposer_reglage"
GOALS_EFFECT = {"effective_from": "2031-03-11", "first_time": False}


@pytest.fixture(scope="module")
def registry() -> Registry:
    return load_registry(load_catalogue())


async def call(registry: Registry, arguments: Any) -> Outcome:
    """Sans pool : un appel qui irait en base lèverait `BaseIndisponibleError`."""
    viewer = Viewer(household=uuid4(), is_owner=True, other_member=uuid4())
    context = ToolContext(
        base=Base(None, None), person=uuid4(), viewer=viewer, today=date(2031, 3, 10), aliases=TurnAliases()
    )
    return await registry.run("repondre", ToolCall(TOOL, arguments), context)


def refused(outcome: Outcome) -> bool:
    return (
        outcome.content.startswith(f'<donnee origine="{Provenance.SYSTEM}">{{"refused":')
        and outcome.setting is None
        and outcome.reply is None
    )


def text(content: SettingContent) -> str:
    return "".join(segment["v"] for segment in content.summary)


def bold(content: SettingContent) -> list[str]:
    return [segment["v"] for segment in content.summary if segment["t"] == "gras"]


# --- Les arguments ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        # Hors de la liste fermée : le nom du foyer, les appareils, la banque, partir, l'objectif de l'autre.
        {"reglage": "nom_du_foyer", "nom": "Les Pins"},
        {"reglage": "appareils", "appareil": "autocuiseur"},
        {"reglage": "mail", "allumer": False},
        {"reglage": "quitter_le_foyer"},
        {"reglage": "objectifs", "energie_kcal": 2200, "personne": str(uuid4())},
        {"reglage": "objectifs", "energie_kcal": 2200, "qui": "l_autre"},
        # Un champ d'un autre réglage, même valide.
        {"reglage": "couleur", "couleur": "menthe", "energie_kcal": 2200},
        {"reglage": "notifications", "sujet": "budget", "allumer": False, "midi": True},
        # Rien à régler.
        {"reglage": "objectifs"},
        {"reglage": "repas_a_remplir"},
        {"reglage": "couleur"},
        {"reglage": "notifications", "sujet": "budget"},
        # Hors bornes ou hors pas (`domain/goals.py`), ou d'un autre type.
        {"reglage": "objectifs", "energie_kcal": 1150},
        {"reglage": "objectifs", "energie_kcal": 4050},
        {"reglage": "objectifs", "energie_kcal": 2210},
        {"reglage": "objectifs", "proteines_g": 35},
        {"reglage": "objectifs", "proteines_g": 162},
        {"reglage": "objectifs", "energie_kcal": "2200"},
        {"reglage": "notifications", "sujet": "budget", "allumer": "non"},
        {"reglage": "couleur", "couleur": "vert"},
        {"reglage": "couleur", "couleur": 2},
        {"reglage": "notifications", "sujet": "mail", "allumer": False},
        None,
        [],
    ],
)
async def test_tout_ce_qui_n_est_pas_l_un_des_quatre_reglages_est_refuse(
    registry: Registry, arguments: Any
) -> None:
    outcome = await call(registry, arguments)

    assert refused(outcome)
    assert "Les Pins" not in outcome.content and "autocuiseur" not in outcome.content


@pytest.mark.parametrize(
    ("arguments", "demand"),
    [
        ({"reglage": "objectifs", "energie_kcal": 2200}, {"kind": "set_goals", "energy_kcal": 2200}),
        (
            {"reglage": "objectifs", "energie_kcal": 1200, "proteines_g": 250},
            {"kind": "set_goals", "energy_kcal": 1200, "protein_g": 250},
        ),
        (
            {"reglage": "notifications", "sujet": "foyer", "allumer": False},
            {"kind": "set_notification_subject", "subject": "household", "enabled": False},
        ),
        ({"reglage": "repas_a_remplir", "midi": True}, {"kind": "set_meals_to_fill", "lunch": True}),
        ({"reglage": "couleur", "couleur": "menthe"}, {"kind": "set_color", "color_slot": 2}),
        ({"reglage": "couleur", "couleur": "lilas"}, {"kind": "set_color", "color_slot": 6}),
    ],
)
def test_les_arguments_deviennent_une_demande_typee(
    registry: Registry, arguments: dict[str, Any], demand: dict[str, Any]
) -> None:
    model: Any = registry.implementations[TOOL].arguments
    assert model.model_validate(arguments).demand() == demand


async def test_couper_les_notifications_sans_sujet_pose_la_question(registry: Registry) -> None:
    outcome = await call(registry, {"reglage": "notifications", "allumer": False})

    assert outcome.setting is None
    assert outcome.reply == "Lesquelles ? Frigo, Semaine, Budget, ou Popote et le foyer."


# --- Le récapitulatif ---------------------------------------------------------------------------------------


def goals(energy: int, protein: int) -> dict[str, Any]:
    return {"kind": "set_goals", "energy_kcal": energy, "protein_g": protein, "effective_from": "2031-03-11"}


def test_un_objectif_change_dit_l_ancien_et_le_jour_d_effet() -> None:
    content = compose_setting(
        {
            "action": goals(2200, 140),
            "de": {"energy_kcal": 2400, "protein_g": 140},
            "a": {"energy_kcal": 2200, "protein_g": 140},
            "effet": GOALS_EFFECT,
        }
    )

    assert isinstance(content, SettingContent)
    assert text(content) == "Énergie : 2\u202f200 kcal au lieu de 2\u202f400, à partir de demain."
    assert bold(content) == ["Énergie : 2\u202f200 kcal"]
    assert content.can_validate


def test_deux_objectifs_changes_se_disent_ensemble() -> None:
    content = compose_setting(
        {
            "action": goals(2200, 160),
            "de": {"energy_kcal": 2400, "protein_g": 140},
            "a": {"energy_kcal": 2200, "protein_g": 160},
            "effet": GOALS_EFFECT,
        }
    )

    assert isinstance(content, SettingContent)
    assert text(content) == (
        "Énergie : 2\u202f200 kcal au lieu de 2\u202f400, protéines : 160 g au lieu de 140, "
        "à partir de demain."
    )


def test_un_premier_objectif_vaut_des_aujourd_hui() -> None:
    content = compose_setting(
        {
            "action": goals(2200, 160),
            "de": None,
            "a": {"energy_kcal": 2200, "protein_g": 160},
            "effet": {"effective_from": "2031-03-10", "first_time": True},
        }
    )

    assert isinstance(content, SettingContent)
    assert text(content) == "Énergie : 2\u202f200 kcal, protéines : 160 g, dès aujourd'hui."


@pytest.mark.parametrize(
    ("subject", "enabled", "said"),
    [
        ("budget", False, "Notifications du budget : coupées."),
        ("fridge", True, "Notifications du frigo : allumées."),
        ("week", False, "Notifications de la semaine : coupées."),
        ("household", False, "Notifications de Popote et du foyer : coupées."),
    ],
)
def test_un_sujet_de_notification(subject: str, enabled: bool, said: str) -> None:
    content = compose_setting(
        {
            "action": {"kind": "set_notification_subject", "subject": subject, "enabled": enabled},
            "de": {"enabled": not enabled},
            "a": {"enabled": enabled},
            "effet": None,
        }
    )

    assert isinstance(content, SettingContent)
    assert text(content) == said


@pytest.mark.parametrize(
    ("lunch", "dinner", "said"),
    [
        (True, True, "Repas à remplir : le midi et le soir au lieu du soir."),
        (True, False, "Repas à remplir : le midi au lieu du soir."),
        (False, False, "Repas à remplir : aucun au lieu du soir."),
    ],
)
def test_les_repas_a_remplir(lunch: bool, dinner: bool, said: str) -> None:
    content = compose_setting(
        {
            "action": {"kind": "set_meals_to_fill", "lunch": lunch, "dinner": dinner},
            "de": {"lunch": False, "dinner": True},
            "a": {"lunch": lunch, "dinner": dinner},
            "effet": None,
        }
    )

    assert isinstance(content, SettingContent)
    assert text(content) == said


def test_une_couleur_libre() -> None:
    content = compose_setting(
        {
            "action": {"kind": "set_color", "color_slot": 2},
            "de": {"color_slot": 1},
            "a": {"color_slot": 2},
            "effet": {"taken": False},
        }
    )

    assert isinstance(content, SettingContent)
    assert text(content) == "Ta couleur : menthe au lieu de jaune."
    assert bold(content) == ["Ta couleur : menthe"]


def test_une_couleur_prise_ne_fait_pas_de_bloc_et_nomme_l_autre_par_son_marqueur() -> None:
    content = compose_setting(
        {
            "action": {"kind": "set_color", "color_slot": 2},
            "de": {"color_slot": 1},
            "a": {"color_slot": 2},
            "effet": {"taken": True},
        }
    )

    assert content == f"{OTHER_MEMBER} a déjà cette couleur. Choisis-en une autre."


def test_un_reglage_deja_en_place_ne_fait_pas_de_bloc() -> None:
    content = compose_setting(
        {
            "action": {"kind": "set_meals_to_fill", "lunch": False, "dinner": True},
            "de": {"lunch": False, "dinner": True},
            "a": {"lunch": False, "dinner": True},
            "effet": None,
        }
    )

    assert content == "C'est déjà réglé ainsi."


def test_recompose_une_couleur_prise_entre_temps_ne_se_valide_plus() -> None:
    content = recompose_setting(
        {
            "action": {"kind": "set_color", "color_slot": 2},
            "de": {"color_slot": 1},
            "a": {"color_slot": 2},
            "effet": {"taken": True},
        }
    )

    assert not content.can_validate
    assert text(content) == "Cette couleur vient d'être prise. Choisis-en une autre."


# --- Dans le tour -------------------------------------------------------------------------------------------


class _MintAvailable:
    """`proposer_reglage` sans base : la couleur menthe, libre."""

    arguments = SettingArguments

    async def run(self, context: ToolContext, arguments: SettingArguments, limits: Limits) -> Outcome:
        content = compose_setting(
            {
                "action": {"kind": "set_color", "color_slot": 2},
                "de": {"color_slot": 1},
                "a": {"color_slot": 2},
                "effet": {"taken": False},
            }
        )
        assert isinstance(content, SettingContent)
        return Outcome("Proposé.", setting=content)


async def test_un_reglage_l_emporte_sur_un_fait_propose_dans_le_meme_message() -> None:
    both = Reply((*dislike().blocks, ToolCall(TOOL, {"reglage": "couleur", "couleur": "menthe"})))
    playing = Turn(Router([both]), base=Reference(), tools={TOOL: _MintAvailable()})

    answer = await playing.play("Je n'aime pas les champignons, et mets-moi en menthe")

    assert text_of(answer) == "Ta couleur : menthe au lieu de jaune."
    assert playing.blocks.facts == []
    assert len(playing.blocks.settings) == 1
