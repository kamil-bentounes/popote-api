"""G24 (E-A6) : `DELETE /api/v1/me` efface les réglages de la personne même quand Auth est en panne.

Auth en panne, `auth.users` reste : la cascade de ses clés étrangères ne joue pas. Seul le crochet
`private.efface_les_donnees_reglages` vide alors les tables inscrites ; celles de Léa et le foyer restent.
Données inventées.
"""

# ruff: noqa: F811, F401

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg import sql
from test_reauthentification import Personne, fabrique_de_banc, moi, sans_coupe_circuit
from test_suppression_route import (
    AuthEnPanne,
    compte_auth,
    evenements_avant,
    foyer_de,
    foyer_existe,
    supprime,
)

pytestmark = pytest.mark.integration

# Les tables qu'inscrivent les migrations de ce plan, chacune avec sa colonne de personne.
TABLES_DE_LA_PERSONNE = (
    ("public", "person_setting"),
    ("public", "person_food_preference"),
    ("public", "person_allergy"),
    ("public", "goal_change"),
    ("public", "bug_report"),
    ("public", "bug_report_message"),
    ("private", "retenu_oubli"),
    ("private", "reglage_applique"),
)


def pose_les_reglages(moi: Personne, personne: UUID) -> None:
    admin = moi.banc.fabrique.admin
    admin.execute(
        "insert into public.person_setting (person_id, speak_replies) values (%s, true)", (personne,)
    )
    admin.execute(
        "insert into public.person_food_preference (person_id, vegetarian) values (%s, true)", (personne,)
    )
    admin.execute(
        "insert into public.person_allergy (person_id, allergens) values (%s, '{gluten}')", (personne,)
    )
    admin.execute(
        "insert into public.goal_change (id, person_id, effective_on, energy_kcal, protein_g)"
        " values (%s, %s, %s, 2000, 120)",
        (uuid4(), personne, date(2026, 11, 2)),
    )
    signalement = uuid4()
    admin.execute(
        "insert into public.bug_report"
        " (id, person_id, text, screen, app_version, device_os, device_browser, state_at, created_at)"
        " values (%s, %s, 'La liste reste vide', 'courses', '0.2.0', 'android', 'firefox', now(), now())",
        (signalement, personne),
    )
    admin.execute(
        "insert into public.bug_report_message (id, report_id, person_id, author, body)"
        " values (%s, %s, %s, 'person', 'Toujours vide ce matin')",
        (uuid4(), signalement, personne),
    )
    admin.execute(
        "insert into private.retenu_oubli (id, person_id, household_id, genre, payload)"
        " values (%s, %s, %s, 'aisle_order', '[]')",
        (uuid4(), personne, foyer_de(moi, personne)),
    )
    admin.execute(
        "insert into private.reglage_applique (op, person_id, action)"
        """ values (%s, %s, '{"kind": "set_color", "color_slot": 3}')""",
        (uuid4(), personne),
    )


def lignes_de(moi: Personne, personne: UUID) -> dict[tuple[str, str], int]:
    compte = sql.SQL("select count(*) from {} where person_id = %s")
    lignes = {}
    for table in TABLES_DE_LA_PERSONNE:
        ligne = moi.banc.fabrique.admin.execute(compte.format(sql.Identifier(*table)), (personne,)).fetchone()
        assert ligne is not None
        lignes[table] = int(ligne[0])  # type: ignore[call-overload]
    return lignes


async def test_auth_en_panne_les_reglages_de_la_personne_partent_et_ceux_de_l_autre_restent(
    moi: Personne, evenements_avant: Any
) -> None:
    foyer = foyer_de(moi)
    lea = moi.banc.fabrique.personne(foyer).id
    pose_les_reglages(moi, moi.id)
    pose_les_reglages(moi, lea)
    moi.banc.app.state.auth_admin = AuthEnPanne()

    reponse = await supprime(moi)

    assert reponse.status_code == 503
    assert reponse.json()["code"] == "suppression_incomplete"
    assert compte_auth(moi)  # la cascade n'a pas joué : seul le crochet a pu effacer
    assert lignes_de(moi, moi.id) == dict.fromkeys(TABLES_DE_LA_PERSONNE, 0)
    assert lignes_de(moi, lea) == dict.fromkeys(TABLES_DE_LA_PERSONNE, 1)
    assert foyer_existe(moi, foyer)
