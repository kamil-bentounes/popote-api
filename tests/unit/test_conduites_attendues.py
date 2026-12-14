"""La conduite aux heures calmes de chaque type, fixée d'avance pour tous les mondes (spec Foyer et réglages).

Un type pas encore livré figure au tableau et passe en le disant (`non_livre`) : la PR de chaque monde
n'a qu'à livrer son type, et aucun test ne reste rouge en attendant les autres mondes.
"""

import pytest

from popote_api.push.types import DEFINITIONS, Conduite

ATTENDUES: dict[str, Conduite] = {
    # Partent la nuit : la cuisine en cours, et l'essai qu'on vient de demander.
    "test": "passer",
    "cook_timer_rang": "passer",
    "cook_timer_forgotten": "passer",
    "cook_started": "passer",
    "cook_to_store": "passer",
    # Attendent 8 h : toujours vrais le matin.
    "budget_share_to_confirm": "differer",
    "budget_transfer_due": "differer",
    "budget_transfer_late": "differer",
    "budget_partner_transferred": "differer",
    "budget_transfer_nudge": "differer",
    "budget_bank_access": "differer",
    "budget_month_review": "differer",
    "budget_proposal": "differer",
    "household_member_joined": "differer",
    "report_fixed": "differer",
    "report_answered": "differer",
    "ai_weekly_report": "differer",
    "ai_balance_low": "differer",
    "ai_link_alert": "differer",
    # Abandonnés : le moment est passé le lendemain.
    "fridge_take_out": "abandonner",
    "fridge_last_day": "abandonner",
    "week_empty": "abandonner",
    "budget_to_sort": "abandonner",
    "day_reminder": "abandonner",
}
LIVRES = {type_.value: definition for type_, definition in DEFINITIONS.items()}


@pytest.mark.parametrize(
    "type_",
    sorted(ATTENDUES),
    ids=lambda type_: f"{type_}-{'livre' if type_ in LIVRES else 'non_livre'}",
)
def test_un_type_livre_a_la_conduite_du_tableau(type_: str) -> None:
    if type_ in LIVRES:
        assert LIVRES[type_].aux_heures_calmes == ATTENDUES[type_]


def test_tout_type_livre_figure_au_tableau() -> None:
    assert set(LIVRES) - set(ATTENDUES) == set()
