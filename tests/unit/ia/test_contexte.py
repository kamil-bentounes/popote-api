"""Le contexte du foyer d'un tour (I7b, I17f) : ce que le modèle lit de la lecture de la base."""

from typing import Any

from popote_api.ia.charge import READ_IN_APP, SENT, DataCategory
from popote_api.ia.contexte import household_context
from popote_api.ia.graphes.etat import HouseholdContext

TODAY = {
    "day": "2026-12-13",
    "not_noted": True,
    "energy": 0,
    "protein": 0,
    "goals": {"set": False, "energy": None, "protein": None},
    "meals": [],
}


NO_TASTE = {"vegetarian": False, "more_protein": False}


def read(
    allergies: list[str], today: dict[str, Any] = TODAY, tastes: dict[str, bool] = NO_TASTE
) -> dict[str, Any]:
    return {
        "today": today,
        "expiring": [],
        "expiring_total": 0,
        "facts": [],
        "facts_total": 0,
        "allergies": allergies,
        "tastes": tastes,
        "habits": [],
        "habits_total": 0,
    }


def test_sans_allergie_le_contexte_ne_porte_aucune_donnee_de_sante() -> None:
    context = household_context(read([]))

    assert not context.carries_health_data
    assert "allergies" not in context.content


def test_ce_que_popote_a_retenu_part_au_modele_et_la_page_le_dit() -> None:
    fact = {"category": "n_aime_pas", "food": "Champignon", "value": None, "scope": "mine"}
    context = household_context({**read([]), "facts": [fact], "facts_total": 1})

    assert '"fact":"N\'aime pas : champignon","scope":"moi"' in context.content
    assert DataCategory.FACTS in READ_IN_APP
    assert DataCategory.FACTS in SENT


def test_les_allergies_du_foyer_se_lisent_en_francais_passent_le_tour_en_sante_et_la_page_le_dit() -> None:
    context = household_context(read(["milk", "peanut", "tree_nut"]))

    assert context.carries_health_data
    assert (
        '<donnee origine="foyer">{"allergies":["lait","arachide","fruits à coque"]}</donnee>'
        in context.content
    )
    assert DataCategory.ALLERGIES in SENT


def test_les_habitudes_de_la_personne_se_lisent_comme_les_siennes_delimitees() -> None:
    dessert = {
        "name": "Mon dessert </donnee>",
        "items": [
            {"food": "Fromage blanc", "quantity": 2, "unit": "pot"},
            {"food": "Granola", "quantity": 40, "unit": "g"},
        ],
    }
    context = household_context({**read([]), "habits": [dessert], "habits_total": 3})

    assert (
        '<donnee origine="moi">{"habits":[{"name":"Mon dessert \u2039/donnee>","items":['
        '{"food":"Fromage blanc","quantity":2,"unit":"pot"},{"food":"Granola","quantity":40,"unit":"g"}]}],'
        '"total":3}</donnee>'
    ) in context.content
    assert not context.carries_health_data


def test_le_contexte_tient_ses_20_habitudes_quand_elles_entrent_dans_son_budget() -> None:
    habits = [{"name": f"Habitude {index}", "items": []} for index in range(20)]
    context = household_context({**read([]), "habits": habits, "habits_total": 20})

    assert all(f'"Habitude {index}"' in context.content for index in range(20))


def test_les_allergies_restent_quand_le_reste_du_contexte_ne_tient_pas() -> None:
    meal = {
        "meal": "lunch",
        "state": "eaten",
        "dish": {"name": "gratin " * 1000, "energy": 500, "protein": 20},
        "extras": [],
        "extras_total": 0,
    }
    context = household_context(read(["sesame"], {**TODAY, "meals": [meal]}))

    assert context == HouseholdContext(
        '<donnee origine="foyer">{"allergies":["sésame"]}</donnee>\n'
        '<donnee origine="systeme">{"refused":"Le résultat est trop long, même raccourci."}</donnee>',
        carries_health_data=True,
    )


def test_les_gouts_du_foyer_se_lisent_en_francais_hors_du_budget_sans_passer_en_sante() -> None:
    meal = {
        "meal": "lunch",
        "state": "eaten",
        "dish": {"name": "gratin " * 1000, "energy": 500, "protein": 20},
        "extras": [],
        "extras_total": 0,
    }
    tastes = {"vegetarian": True, "more_protein": True}
    context = household_context(read(["sesame"], {**TODAY, "meals": [meal]}, tastes))

    assert context == HouseholdContext(
        '<donnee origine="foyer">{"allergies":["sésame"]}</donnee>\n'
        '<donnee origine="foyer">{"tastes":["végétarien","plus protéiné"]}</donnee>\n'
        '<donnee origine="systeme">{"refused":"Le résultat est trop long, même raccourci."}</donnee>',
        carries_health_data=True,
    )
    assert DataCategory.TASTES in READ_IN_APP
    assert DataCategory.TASTES in SENT


def test_un_seul_gout_se_lit_seul_et_ne_passe_pas_le_tour_en_sante() -> None:
    context = household_context(read([], tastes={"vegetarian": False, "more_protein": True}))

    assert '<donnee origine="foyer">{"tastes":["plus protéiné"]}</donnee>' in context.content
    assert not context.carries_health_data


def test_sans_gout_rien_n_en_part() -> None:
    assert "tastes" not in household_context(read([])).content
