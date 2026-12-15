"""G24 (E-A6) : `DELETE /api/v1/me` efface les réglages de la personne même quand Auth est en panne.

Auth en panne, `auth.users` reste : la cascade de ses clés étrangères ne joue pas. Seul le crochet
`private.efface_les_donnees_reglages` vide alors les tables inscrites ; celles de Léa et le foyer restent.
Les faits « moi » et les habitudes, hors du registre, suivent le profil que l'effacement supprime.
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


def pose_un_fait_et_une_habitude(moi: Personne, personne: UUID) -> None:
    admin = moi.banc.fabrique.admin
    admin.execute(
        "insert into public.ia_fait (household_id, person_id, portee, categorie, valeur, revoir_le, cree_le,"
        " modifie_le) values (%s, %s, 'moi', 'rythme', 'cuisine_chaque_soir', now() + interval '90 days',"
        " now(), now())",
        (foyer_de(moi, personne), personne),
    )
    habitude = uuid4()
    admin.execute(
        "insert into public.habit (id, household_id, person_id, name) values (%s, %s, %s, 'Petit déjeuner')",
        (habitude, foyer_de(moi, personne), personne),
    )
    admin.execute(
        "insert into public.habit_item (habit_id, position, name, mode, unit_label, unit_g, usual_quantity)"
        " values (%s, 0, 'Flocons d''avoine', 'gram', 'g', 1, 40)",
        (habitude,),
    )


def faits_et_habitudes_de(moi: Personne, personne: UUID) -> tuple[int, int, int]:
    ligne = moi.banc.fabrique.admin.execute(
        "select (select count(*) from public.ia_fait where person_id = %(p)s),"
        " (select count(*) from public.habit where person_id = %(p)s),"
        " (select count(*) from public.habit_item i join public.habit h on h.id = i.habit_id"
        "   where h.person_id = %(p)s)",
        {"p": personne},
    ).fetchone()
    assert ligne is not None
    return int(ligne[0]), int(ligne[1]), int(ligne[2])  # type: ignore[call-overload]


async def test_auth_en_panne_les_faits_et_habitudes_de_la_personne_partent_ceux_du_foyer_restent(
    moi: Personne, evenements_avant: Any
) -> None:
    foyer = foyer_de(moi)
    lea = moi.banc.fabrique.personne(foyer).id
    pose_un_fait_et_une_habitude(moi, moi.id)
    pose_un_fait_et_une_habitude(moi, lea)
    moi.banc.fabrique.admin.execute(
        "insert into public.ia_fait (household_id, portee, categorie, valeur, revoir_le, cree_le, modifie_le)"
        " values (%s, 'foyer', 'materiel', 'four', now() + interval '90 days', now(), now())",
        (foyer,),
    )
    assert faits_et_habitudes_de(moi, moi.id) == (1, 1, 1)
    moi.banc.app.state.auth_admin = AuthEnPanne()

    reponse = await supprime(moi)

    assert reponse.status_code == 503
    assert compte_auth(moi)
    assert faits_et_habitudes_de(moi, moi.id) == (0, 0, 0)
    assert faits_et_habitudes_de(moi, lea) == (1, 1, 1)
    assert moi.banc.lignes(
        "select count(*) from public.ia_fait where household_id = %s and person_id is null", foyer
    ) == [(1,)]
