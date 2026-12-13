"""G19 : les preuves des lignes du registre de conservation que la suppression du compte borne.

Ce que la personne écrit pour elle (ses repas, ses objectifs, ses rappels) part avec son compte ; ce qu'elle a
écrit pour le foyer (recettes, frigo, budget commun) y reste. Les lignes de `domain/retention.py` renvoient
ici. Données inventées.
"""

from uuid import UUID

import psycopg
import pytest
from _fabrique import Fabrique
from _suppression import en_tant_que, nombre, seme_foyer

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]


def _efface(admin: psycopg.Connection[Ligne], personne: UUID) -> None:
    with admin.transaction():
        en_tant_que(admin, personne)
        admin.execute("select public.efface_mes_donnees()")
    admin.execute("delete from auth.users where id = %s", (personne,))


def _pose_ses_repas_et_reglages(admin: psycopg.Connection[Ligne], foyer: UUID, personne: UUID) -> None:
    admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal)"
        " values (%s, %s, '2026-12-01', 'dejeuner'), (%s, %s, '2026-12-01', 'diner')",
        (foyer, personne, foyer, personne),
    )
    admin.execute(
        "insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g,"
        " carb_g, fat_g, valid_from)"
        " values (%s, %s, 2000, 90, 30, 250, 70, '2026-01-01'),"
        " (%s, %s, 1900, 95, 30, 230, 65, '2026-06-01')",
        (personne, foyer, personne, foyer),
    )
    admin.execute(
        "insert into public.rappel_reglage (user_id, type, actif) values (%s, 'choisir_les_repas', true)",
        (personne,),
    )
    admin.execute(
        "insert into public.person_food_preference (person_id, vegetarian) values (%s, true)", (personne,)
    )
    admin.execute(
        "insert into public.person_allergy (person_id, allergens) values (%s, '{egg}')", (personne,)
    )


def _les_siens(admin: psycopg.Connection[Ligne], personne: UUID) -> dict[str, int]:
    return {
        "meal_slot": nombre(
            admin, "select count(*) from public.meal_slot where user_profile_id = %s", personne
        ),
        "nutrition_target": nombre(
            admin, "select count(*) from public.nutrition_target where user_profile_id = %s", personne
        ),
        "rappel_reglage": nombre(
            admin, "select count(*) from public.rappel_reglage where user_id = %s", personne
        ),
        "person_food_preference": nombre(
            admin, "select count(*) from public.person_food_preference where person_id = %s", personne
        ),
        "person_allergy": nombre(
            admin, "select count(*) from public.person_allergy where person_id = %s", personne
        ),
    }


def test_supprimer_son_compte_efface_ses_repas_ses_objectifs_et_ses_reglages(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True, cloture=False)
    assert graine.b is not None
    admin = fabrique.admin
    for personne in (graine.a, graine.b):
        _pose_ses_repas_et_reglages(admin, graine.foyer_id, personne.id)
    plein = {
        "meal_slot": 2,
        "nutrition_target": 2,
        "rappel_reglage": 1,
        "person_food_preference": 1,
        "person_allergy": 1,
    }
    assert _les_siens(admin, graine.a.id) == plein

    _efface(admin, graine.a.id)

    assert _les_siens(admin, graine.a.id) == dict.fromkeys(plein, 0)
    assert _les_siens(admin, graine.b.id) == plein


def test_ce_qu_elle_a_ecrit_pour_le_foyer_reste_au_foyer(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True, cloture=False)
    assert graine.b is not None
    admin = fabrique.admin
    recette = fabrique.recette(graine.foyer_id, auteur=graine.a.id)
    admin.execute(
        "insert into public.stock_item (household_id, label) values (%s, 'Carottes'), (%s, 'Riz')",
        (graine.foyer_id, graine.foyer_id),
    )
    communes = "select count(*) from public.charge where household_id = %s and commun"
    avant = nombre(admin, communes, graine.foyer_id)
    assert avant > 0

    _efface(admin, graine.a.id)

    assert nombre(admin, "select count(*) from public.recipe where id = %s", recette) == 1
    assert (
        nombre(admin, "select count(*) from public.stock_item where household_id = %s", graine.foyer_id) == 2
    )
    # Les charges propres à la personne partent avec elle ; celles du foyer restent.
    assert nombre(admin, communes, graine.foyer_id) == avant
