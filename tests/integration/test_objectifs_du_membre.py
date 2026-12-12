"""Les objectifs et la journée de l'autre membre du foyer, en lecture seule (G2, migration 0302 ; critère 41).

Sam voit l'objectif courant de Léa, celui en attente et ses deux jauges du jour. Les lecteurs de l'autre sont
des fonctions distinctes, qui exigent le même foyer et un autre que soi : ceux de la personne
(`objectif_de`, `journee_de`) gardent leur interdit de lire l'autre.
"""

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique
from _objectifs import JOUR, LENDEMAIN, VEILLE, Foyer, a_paris, comme, deux_membres, en_proprietaire, regle
from psycopg import sql
from psycopg.rows import dict_row

pytestmark = pytest.mark.integration


def objectifs_de_l_autre(lecteur: UUID, membre: UUID, jour: date = JOUR) -> list[dict[str, Any]]:
    with comme(lecteur, a_paris(jour, 12)) as cx, cx.cursor(row_factory=dict_row) as curseur:
        return curseur.execute("select * from public.objectifs_de_l_autre(%s)", (membre,)).fetchall()


def objectif_du_membre(lecteur: UUID, membre: UUID, jour: date) -> list[tuple[Any, ...]]:
    with en_proprietaire(lecteur, a_paris(jour, 12)) as cx:
        return cx.execute(
            "select energy_kcal, protein_g from private.objectif_de_membre(%s, %s)", (membre, jour)
        ).fetchall()


def journee(fonction: str, lecteur: UUID, personne: UUID, jour: date) -> list[tuple[Any, ...]]:
    with en_proprietaire(lecteur, a_paris(jour, 12)) as cx:
        requete = sql.SQL(
            "select energy, protein, energy_exact, protein_exact, goals_set, energy_goal, protein_goal"
            " from {}(%s, %s)"
        ).format(sql.Identifier("private", fonction))
        return cx.execute(requete, (personne, jour)).fetchall()


def mange(fabrique: Fabrique, personne: UUID, jour: date, kcal: str, proteines: str) -> None:
    foyer_id = fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", (personne,)
    ).fetchone()
    assert foyer_id is not None
    case = fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at)"
        " values (%s, %s, %s, 'diner', 'mange', %s) returning id",
        (foyer_id[0], personne, jour, a_paris(jour, 20)),
    ).fetchone()
    assert case is not None
    fabrique.admin.execute(
        "insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g, fiber_g,"
        " carb_g, fat_g) values (%s, %s, 'Pomme', 150, %s, %s, 1, 1, 1)",
        (foyer_id[0], case[0], kcal, proteines),
    )


def quitte_le_foyer(personne: UUID) -> None:
    with comme(personne, a_paris(JOUR, 12)) as cx:
        assert cx.execute("select issue from public.quitte_le_foyer()").fetchone() == ("ok",)


@pytest.fixture
def foyer(fabrique: Fabrique) -> Foyer:
    return deux_membres(fabrique)


@pytest.fixture
def etrangere(fabrique: Fabrique) -> UUID:
    return fabrique.personne(fabrique.foyer()).id


def test_sam_voit_l_objectif_courant_et_en_attente_de_lea_et_ses_jauges_du_jour(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    regle(foyer.lea, a_paris(VEILLE, 8), 1800, 90, VEILLE)
    regle(foyer.lea, a_paris(JOUR, 9), 1900, 95, LENDEMAIN)
    mange(fabrique, foyer.lea, JOUR, "420.5", "12.5")

    assert objectifs_de_l_autre(foyer.sam, foyer.lea) == [
        {
            "day": JOUR,
            "current_energy_kcal": 1800,
            "current_protein_g": 90,
            "current_from": VEILLE,
            "pending_energy_kcal": 1900,
            "pending_protein_g": 95,
            "pending_from": LENDEMAIN,
            "today_energy": 421,
            "today_protein": 13,
        }
    ]


def test_un_membre_sans_objectif_rend_une_ligne_vide_et_non_introuvable(foyer: Foyer) -> None:
    assert objectifs_de_l_autre(foyer.sam, foyer.lea) == [
        {
            "day": JOUR,
            "current_energy_kcal": None,
            "current_protein_g": None,
            "current_from": None,
            "pending_energy_kcal": None,
            "pending_protein_g": None,
            "pending_from": None,
            "today_energy": 0,
            "today_protein": 0,
        }
    ]


def test_ni_soi_meme_ni_un_etranger_ni_un_inconnu_ne_se_lisent_comme_l_autre(
    fabrique: Fabrique, foyer: Foyer, etrangere: UUID
) -> None:
    for personne in (foyer.sam, etrangere):
        regle(personne, a_paris(JOUR, 8), 2000, 120, JOUR)
        mange(fabrique, personne, JOUR, "500", "20")

    for membre in (foyer.sam, etrangere, uuid4()):
        assert objectifs_de_l_autre(foyer.sam, membre) == []
        assert objectif_du_membre(foyer.sam, membre, JOUR) == []
        assert journee("journee_du_membre", foyer.sam, membre, JOUR) == []


def test_lea_partie_n_est_plus_visible(fabrique: Fabrique, foyer: Foyer) -> None:
    regle(foyer.lea, a_paris(JOUR, 8), 1800, 90, JOUR)
    mange(fabrique, foyer.lea, JOUR, "500", "20")
    quitte_le_foyer(foyer.lea)

    assert objectifs_de_l_autre(foyer.sam, foyer.lea) == []
    assert objectif_du_membre(foyer.sam, foyer.lea, JOUR) == []
    assert journee("journee_du_membre", foyer.sam, foyer.lea, JOUR) == []


def test_sans_foyer_on_ne_lit_personne(fabrique: Fabrique, foyer: Foyer) -> None:
    regle(foyer.lea, a_paris(JOUR, 8), 1800, 90, JOUR)

    assert objectifs_de_l_autre(fabrique.compte(), foyer.lea) == []


def test_l_objectif_de_lea_est_celui_qui_valait_chaque_jour(foyer: Foyer) -> None:
    regle(foyer.lea, a_paris(JOUR, 8), 1800, 90, JOUR)
    regle(foyer.lea, a_paris(JOUR, 9), 1900, 95, LENDEMAIN)

    assert objectif_du_membre(foyer.sam, foyer.lea, VEILLE) == []
    assert objectif_du_membre(foyer.sam, foyer.lea, JOUR) == [(1800, 90)]
    assert objectif_du_membre(foyer.sam, foyer.lea, LENDEMAIN) == [(1900, 95)]


def test_la_journee_de_lea_vue_par_sam_est_celle_que_lea_voit(fabrique: Fabrique, foyer: Foyer) -> None:
    regle(foyer.lea, a_paris(JOUR, 8), 1800, 90, JOUR)
    regle(foyer.lea, a_paris(JOUR, 9), 1900, 95, LENDEMAIN)
    for jour in (VEILLE, JOUR, LENDEMAIN):
        mange(fabrique, foyer.lea, jour, "612.5", "33.4")

    for jour in (VEILLE, JOUR, LENDEMAIN):
        vue_par_sam = journee("journee_du_membre", foyer.sam, foyer.lea, jour)
        assert vue_par_sam == journee("journee_de", foyer.lea, foyer.lea, jour)
        assert len(vue_par_sam) == 1
    assert journee("journee_du_membre", foyer.sam, foyer.lea, JOUR)[0][4:] == (True, 1800, 90)


def test_les_lecteurs_de_la_personne_ne_lisent_toujours_pas_l_autre(fabrique: Fabrique, foyer: Foyer) -> None:
    regle(foyer.lea, a_paris(JOUR, 8), 1800, 90, JOUR)
    mange(fabrique, foyer.lea, JOUR, "500", "20")

    assert journee("journee_de", foyer.sam, foyer.lea, JOUR) == []
    with en_proprietaire(foyer.sam, a_paris(JOUR, 12)) as cx:
        assert cx.execute("select * from private.objectif_de(%s, %s)", (foyer.lea, JOUR)).fetchall() == []
