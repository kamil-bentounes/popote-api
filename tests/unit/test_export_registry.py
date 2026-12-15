"""G20a : le registre de l'export classe chaque table, et `GET /me/data-contents` en tire ses trois listes.

La complétude face à la base (toute table de `public` classée, aucune table disparue) se vérifie contre la
pile locale : `tests/integration/test_export_registry_tables.py`.
"""

import re

import pytest

from popote_api.domain.export_registry import (
    EXPORT_REGISTRY,
    NEVER_FROM_THE_OTHER_MEMBER,
    PERSONAL_CONTENTS,
    HouseholdContent,
    NotExported,
    PersonalContent,
)


def test_chaque_source_porte_son_schema() -> None:
    assert [source for source in EXPORT_REGISTRY if not re.fullmatch(r"[a-z]+\.[a-z0-9_]+", source)] == []


def test_chaque_contenu_annonce_vient_d_une_table() -> None:
    used = set(EXPORT_REGISTRY.values())
    assert [content for content in PersonalContent if content not in used] == []
    assert [content for content in HouseholdContent if content not in used] == []


@pytest.mark.parametrize("reason", ["", "   "])
def test_une_exception_dit_pourquoi(reason: str) -> None:
    with pytest.raises(ValueError, match="raison"):
        NotExported(reason)


# E-A2 : ce que la personne lit dans l'appli, ses données et celles du foyer, Budget compris.
@pytest.mark.parametrize(
    ("table", "content"),
    [
        ("public.user_profile", PersonalContent.PROFILE),
        ("public.person_setting", PersonalContent.SETTINGS),
        ("public.person_food_preference", PersonalContent.FOOD_PREFERENCES),
        ("public.person_allergy", PersonalContent.FOOD_PREFERENCES),
        ("auth.users", PersonalContent.EMAIL_ADDRESS),
        ("storage.objects", PersonalContent.PHOTOS),
        ("public.meal_slot", HouseholdContent.MEALS),
        ("public.meal_extra", HouseholdContent.MEALS),
        ("public.nutrition_target", HouseholdContent.GOALS),
        ("public.stock_item", HouseholdContent.FRIDGE),
        ("public.portion", HouseholdContent.FRIDGE),
        ("public.aide_signalement", HouseholdContent.HELP_QUESTIONS),
        ("public.household_kitchen", HouseholdContent.KITCHEN),
        ("public.household_appliance", HouseholdContent.KITCHEN),
        ("public.foyer_ami", HouseholdContent.FRIEND_HOUSEHOLDS),
        ("public.revenu", HouseholdContent.BUDGET),
        ("public.depense_part", HouseholdContent.BUDGET),
        ("public.cook_session", HouseholdContent.COOKING),
        ("public.cook_pause", HouseholdContent.COOKING),
        ("public.shopping_line", HouseholdContent.SHOPPING),
        ("public.recipe_step_ingredient", HouseholdContent.RECIPES),
    ],
)
def test_les_tables_nommees_par_le_plan_sont_ou_il_les_range(table: str, content: object) -> None:
    assert EXPORT_REGISTRY[table] == content


def test_aucune_exception_ne_renvoie_a_export_my_data() -> None:
    """Le téléchargement ne lit pas `export_my_data` (0253) : ce qu'elle « sert » ne sort nulle part."""
    assert [
        table
        for table, source in EXPORT_REGISTRY.items()
        if isinstance(source, NotExported) and "export_my_data" in source.reason
    ] == []


def test_tout_le_budget_est_au_foyer_sauf_ses_secrets_et_le_perso() -> None:
    budget = {
        table: source for table, source in EXPORT_REGISTRY.items() if table.startswith("public.budget_")
    }
    assert {table for table, source in budget.items() if source != HouseholdContent.BUDGET} == {
        "public.budget_bank_authorization",
        "public.budget_bank_closure",
        "public.budget_bank_secret",
        "public.budget_personal_charge_suggestion",
    }


def test_de_l_autre_jamais_ce_qui_n_est_qu_a_elle() -> None:
    """Son adresse, ses réglages, ses appareils : jamais. Son profil, qu'on lit à l'écran, n'en est pas."""
    assert PersonalContent.EMAIL_ADDRESS in NEVER_FROM_THE_OTHER_MEMBER
    assert PersonalContent.SETTINGS in NEVER_FROM_THE_OTHER_MEMBER
    assert PersonalContent.SIGN_IN_SESSIONS in NEVER_FROM_THE_OTHER_MEMBER
    assert PersonalContent.PROFILE in PERSONAL_CONTENTS
    assert PersonalContent.PROFILE not in NEVER_FROM_THE_OTHER_MEMBER
    # Amendement 14 : chacun voit dans l'appli ce que l'autre mange, allergies comprises.
    assert PersonalContent.FOOD_PREFERENCES in PERSONAL_CONTENTS
    assert PersonalContent.FOOD_PREFERENCES not in NEVER_FROM_THE_OTHER_MEMBER
    assert set(NEVER_FROM_THE_OTHER_MEMBER) <= set(PERSONAL_CONTENTS)


def test_de_l_autre_jamais_ses_repas_notes_ses_habitudes_ni_ses_signalements() -> None:
    """Critère 29 : ses saisies, ses habitudes, ses signalements, l'historique de ses objectifs."""
    assert {
        EXPORT_REGISTRY[table]
        for table in (
            "public.meal_entry",
            "public.meal_entry_line",
            "public.day_not_noted",
            "public.habit",
            "public.habit_item",
            "public.bug_report",
            "public.bug_report_message",
            "public.goal_change",
        )
    } <= set(NEVER_FROM_THE_OTHER_MEMBER)


def test_ce_que_l_assistant_garde_de_la_personne_sort_avec_elle_et_jamais_chez_l_autre() -> None:
    """I11b et I14c : ses fils (et leurs points de contrôle), ses faits, ses appels, ses retours et ses
    phrases sorties vers le jeu privé, servis par `assistant_*`."""
    assistant = {
        "public.ia_fil",
        "public.ia_tour",
        "public.ia_bloc",
        "public.checkpoints",
        "public.checkpoint_blobs",
        "public.checkpoint_writes",
        "public.ia_fait",
        "public.ia_appel",
        "public.ia_retour",
        "public.ia_phrase_sortie",
    }
    assert {table for table, source in EXPORT_REGISTRY.items() if source == PersonalContent.ASSISTANT} == (
        assistant
    )
    assert PersonalContent.ASSISTANT in NEVER_FROM_THE_OTHER_MEMBER
