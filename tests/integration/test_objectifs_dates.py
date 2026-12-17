"""Les objectifs datés en jours de Paris (G2, migration 0301, GM1 ; amendement A-A2).

Un objectif changé vaut le lendemain, le premier dès aujourd'hui, un second changement le même jour remplace
le premier, et un jour d'avant le premier n'est jugé contre rien. L'instant est celui de la base
(`public.maintenant()`), joué ici par `popote.maintenant` : la personne ne choisit pas sa date, elle la
confirme.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from time import sleep
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique
from _objectifs import (
    JOUR,
    LENDEMAIN,
    VEILLE,
    Foyer,
    a_paris,
    comme,
    deux_membres,
    en_proprietaire,
    quitte_le_foyer,
    regle,
)
from psycopg.rows import dict_row

from popote_api.domain.goals import start_of_paris_day
from popote_api.formats import PARIS

pytestmark = pytest.mark.integration


@pytest.fixture
def foyer(fabrique: Fabrique) -> Foyer:
    return deux_membres(fabrique)


def mes_objectifs(personne: UUID, instant: datetime) -> dict[str, Any] | None:
    with comme(personne, instant) as cx, cx.cursor(row_factory=dict_row) as curseur:
        lignes = curseur.execute("select * from public.mes_objectifs()").fetchall()
    assert len(lignes) <= 1
    return lignes[0] if lignes else None


def courante(personne: UUID, instant: datetime) -> tuple[Any, ...] | None:
    """Ce que lit l'ancienne appli : la vue, sous la RLS de la personne."""
    with comme(personne, instant) as cx:
        return cx.execute(
            "select kcal, protein_g from public.nutrition_target_courante where user_profile_id = %s",
            (personne,),
        ).fetchone()


def lignes_d_objectif(fabrique: Fabrique, personne: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select valid_from, kcal, protein_g, fiber_g, carb_g, fat_g from public.nutrition_target"
        " where user_profile_id = %s order by valid_from, id",
        (personne,),
    ).fetchall()


def ancienne_ligne(
    fabrique: Fabrique, personne: UUID, valid_from: datetime, kcal: int, proteines: int
) -> None:
    """Une ligne écrite par l'ancienne appli, qui garde l'API de données jusqu'à 0.7."""
    fabrique.admin.execute(
        "insert into public.nutrition_target (user_profile_id, kcal, protein_g, fiber_g, carb_g, fat_g,"
        " valid_from) values (%s, %s, %s, 31, 251, 71, %s)",
        (personne, kcal, proteines, valid_from),
    )


def objectif_du_jour(personne: UUID, lu_par: UUID, jour: date) -> list[tuple[Any, ...]]:
    with en_proprietaire(lu_par, a_paris(jour, 12)) as cx:
        return cx.execute(
            "select energy_kcal, protein_g from private.objectif_de(%s, %s)", (personne, jour)
        ).fetchall()


def jauges_du_jour(personne: UUID, jour: date) -> tuple[Any, ...] | None:
    with en_proprietaire(personne, a_paris(jour, 12)) as cx:
        return cx.execute(
            "select goals_set, energy_goal, protein_goal from private.journee_de(%s, %s)", (personne, jour)
        ).fetchone()


# ── Le jour d'effet ───────────────────────────────────────────────────────────────────────────────────────


def test_le_premier_objectif_vaut_des_aujourd_hui_a_minuit_de_paris(fabrique: Fabrique, foyer: Foyer) -> None:
    avant = mes_objectifs(foyer.sam, a_paris(JOUR, 15))
    assert avant is not None
    assert (avant["current_energy_kcal"], avant["pending_energy_kcal"]) == (None, None)
    assert (avant["first_time"], avant["effective_from_next"]) == (True, JOUR)

    assert regle(foyer.sam, a_paris(JOUR, 15), 2000, 120, JOUR) == ("ok", JOUR)

    assert lignes_d_objectif(fabrique, foyer.sam) == [(start_of_paris_day(JOUR), 2000, 120, 0, 0, 0)]
    apres = mes_objectifs(foyer.sam, a_paris(JOUR, 15, 1))
    assert apres is not None
    assert (apres["current_energy_kcal"], apres["current_protein_g"], apres["current_from"]) == (
        2000,
        120,
        JOUR,
    )
    assert apres["pending_energy_kcal"] is None
    assert (apres["first_time"], apres["effective_from_next"]) == (False, LENDEMAIN)
    assert courante(foyer.sam, a_paris(JOUR, 15, 1)) == (2000, 120)


def test_un_changement_a_23_h_58_vaut_le_lendemain_et_la_vue_rend_encore_l_ancien(foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)

    assert regle(foyer.sam, a_paris(JOUR, 23, 58), 2200, 130, LENDEMAIN) == ("ok", LENDEMAIN)

    assert courante(foyer.sam, a_paris(JOUR, 23, 59)) == (2000, 120)
    veille = mes_objectifs(foyer.sam, a_paris(JOUR, 23, 59))
    assert veille is not None
    assert (veille["current_energy_kcal"], veille["current_from"]) == (2000, JOUR)
    assert (veille["pending_energy_kcal"], veille["pending_protein_g"], veille["pending_from"]) == (
        2200,
        130,
        LENDEMAIN,
    )

    assert courante(foyer.sam, a_paris(LENDEMAIN, 0, 2)) == (2200, 130)
    lendemain = mes_objectifs(foyer.sam, a_paris(LENDEMAIN, 0, 2))
    assert lendemain is not None
    assert (lendemain["current_energy_kcal"], lendemain["current_from"]) == (2200, LENDEMAIN)
    assert lendemain["pending_energy_kcal"] is None


@pytest.mark.parametrize(
    ("change_le", "effet"),
    [
        (a_paris(date(2026, 10, 25), 23, 58), date(2026, 10, 26)),  # le jour de 25 heures
        (a_paris(date(2027, 3, 27), 23, 58), date(2027, 3, 28)),  # la veille du jour de 23 heures
        (a_paris(date(2027, 3, 28), 12), date(2027, 3, 29)),
        (a_paris(date(2027, 1, 31), 23, 59), date(2027, 2, 1)),
        (a_paris(date(2027, 12, 31), 23, 59), date(2028, 1, 1)),
        (a_paris(date(2028, 2, 28), 23, 59), date(2028, 2, 29)),
    ],
)
def test_le_jour_d_effet_suit_les_changements_d_heure_et_les_fins_de_mois(
    fabrique: Fabrique, foyer: Foyer, change_le: datetime, effet: date
) -> None:
    regle(foyer.sam, datetime.combine(change_le.date(), time(8), PARIS), 2000, 120, change_le.date())

    assert regle(foyer.sam, change_le, 2200, 130, effet) == ("ok", effet)

    assert [ligne[0] for ligne in lignes_d_objectif(fabrique, foyer.sam)] == [
        start_of_paris_day(change_le.date()),
        start_of_paris_day(effet),
    ]


def test_une_date_d_effet_perimee_rend_la_date_juste_sans_rien_ecrire(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    """Minuit passé entre l'aperçu et l'appui : l'appui de la veille disait « dès demain »."""
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)
    changement, surlendemain = uuid4(), LENDEMAIN + timedelta(days=1)

    assert regle(foyer.sam, a_paris(LENDEMAIN, 0, 1), 2200, 130, LENDEMAIN, changement) == (
        "date_d_effet_changee",
        surlendemain,
    )
    assert len(lignes_d_objectif(fabrique, foyer.sam)) == 1

    assert regle(foyer.sam, a_paris(LENDEMAIN, 0, 1), 2200, 130, surlendemain, changement) == (
        "ok",
        surlendemain,
    )


# ── Un seul changement en attente ──────────────────────────────────────────────────────────────────────────


def test_un_second_changement_le_meme_jour_remplace_le_premier(fabrique: Fabrique, foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)
    premier, second = uuid4(), uuid4()

    assert regle(foyer.sam, a_paris(JOUR, 10), 2200, 130, LENDEMAIN, premier) == ("ok", LENDEMAIN)
    assert regle(foyer.sam, a_paris(JOUR, 11), 2400, 140, LENDEMAIN, second) == ("ok", LENDEMAIN)

    assert [ligne[1:3] for ligne in lignes_d_objectif(fabrique, foyer.sam)] == [(2000, 120), (2400, 140)]
    remplacements = dict(
        fabrique.admin.execute(
            "select id, replaced_by from public.goal_change where person_id = %s", (foyer.sam,)
        ).fetchall()
    )
    assert (remplacements[premier], remplacements[second]) == (second, None)


def test_un_rejeu_rend_already_done_sans_reecrire_meme_remplace(fabrique: Fabrique, foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)
    premier, second = uuid4(), uuid4()
    regle(foyer.sam, a_paris(JOUR, 10), 2200, 130, LENDEMAIN, premier)
    regle(foyer.sam, a_paris(JOUR, 11), 2400, 140, LENDEMAIN, second)

    assert regle(foyer.sam, a_paris(JOUR, 12), 2200, 130, LENDEMAIN, premier) == ("already_done", LENDEMAIN)
    assert regle(foyer.sam, a_paris(JOUR, 12), 2400, 140, LENDEMAIN, second) == ("already_done", LENDEMAIN)

    assert [ligne[1:3] for ligne in lignes_d_objectif(fabrique, foyer.sam)] == [(2000, 120), (2400, 140)]


def test_un_identifiant_repris_autrement_ou_par_une_autre_personne_est_refuse(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    changement = uuid4()
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR, changement)

    refus = ("identifiant_deja_utilise", None)
    assert regle(foyer.sam, a_paris(JOUR, 9), 2050, 120, JOUR, changement) == refus
    assert regle(foyer.lea, a_paris(JOUR, 9), 2000, 120, JOUR, changement) == refus

    assert lignes_d_objectif(fabrique, foyer.lea) == []
    assert [ligne[1:3] for ligne in lignes_d_objectif(fabrique, foyer.sam)] == [(2000, 120)]


@pytest.mark.parametrize(
    ("energie", "proteines"),
    [
        (1150, 120),
        (4050, 120),
        (1225, 120),
        (2000, 255),
        (2000, 163),
        (2000, 35),
        (-(2**31), 120),
        (2000, -(2**31)),
    ],
)
def test_un_objectif_hors_des_bornes_ou_du_pas_est_refuse(
    fabrique: Fabrique, foyer: Foyer, energie: int, proteines: int
) -> None:
    assert regle(foyer.sam, a_paris(JOUR, 8), energie, proteines, JOUR) == ("hors_bornes", None)

    assert lignes_d_objectif(fabrique, foyer.sam) == []
    assert fabrique.admin.execute(
        "select count(*) from public.goal_change where person_id = %s", (foyer.sam,)
    ).fetchone() == (0,)


def test_une_personne_sans_foyer_n_ecrit_rien(fabrique: Fabrique) -> None:
    partie = fabrique.compte()

    assert regle(partie, a_paris(JOUR, 8), 2000, 120, JOUR) == ("aucun_foyer", None)

    assert fabrique.admin.execute(
        "select count(*) from public.goal_change where person_id = %s", (partie,)
    ).fetchone() == (0,)
    assert mes_objectifs(partie, a_paris(JOUR, 8)) is None


def test_deux_changements_simultanes_passent_l_un_apres_l_autre(fabrique: Fabrique, foyer: Foyer) -> None:
    """Sans le verrou de la personne, le second ne verrait pas la ligne du premier et en laisserait deux."""
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)
    premier, second = uuid4(), uuid4()

    with comme(foyer.sam, a_paris(JOUR, 10)) as tient:
        tient.execute("select public.regle_mes_objectifs(%s, %s, %s, %s)", (premier, 2200, 130, LENDEMAIN))
        with ThreadPoolExecutor(max_workers=1) as fil:
            attend = fil.submit(regle, foyer.sam, a_paris(JOUR, 10), 2400, 140, LENDEMAIN, second)
            attendu_par_le_verrou = False
            for _ in range(100):
                if fabrique.admin.execute(
                    "select exists (select 1 from pg_stat_activity"
                    " where wait_event_type = 'Lock' and wait_event = 'advisory')"
                ).fetchone() == (True,):
                    attendu_par_le_verrou = True
                    break
                sleep(0.05)
            assert attendu_par_le_verrou
            tient.commit()
            assert attend.result(timeout=10) == ("ok", LENDEMAIN)

    assert [ligne[1:3] for ligne in lignes_d_objectif(fabrique, foyer.sam)] == [(2000, 120), (2400, 140)]
    assert fabrique.admin.execute(
        "select replaced_by from public.goal_change where id = %s", (premier,)
    ).fetchone() == (second,)


# ── Ce que le changement écrit, et ce que l'ancienne appli a écrit ────────────────────────────────────────


def test_un_changement_copie_fibres_glucides_et_lipides_de_la_ligne_d_avant(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    ancienne_ligne(fabrique, foyer.sam, a_paris(JOUR - timedelta(days=10), 9), 1900, 100)

    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, LENDEMAIN)

    nouvelle = lignes_d_objectif(fabrique, foyer.sam)[-1]
    assert nouvelle == (start_of_paris_day(LENDEMAIN), 2000, 120, 31, 251, 71)


def test_toutes_les_lignes_futures_de_l_ancienne_appli_sont_remplacees(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    ancienne_ligne(fabrique, foyer.sam, a_paris(JOUR - timedelta(days=10), 9), 1900, 100)
    ancienne_ligne(fabrique, foyer.sam, a_paris(date(2099, 1, 1), 9), 50, 1)
    ancienne_ligne(fabrique, foyer.sam, a_paris(date(2099, 6, 1), 9), 60, 2)

    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, LENDEMAIN)

    assert [ligne[1:3] for ligne in lignes_d_objectif(fabrique, foyer.sam)] == [(1900, 100), (2000, 120)]


def test_une_ligne_de_l_ancienne_appli_vaut_tout_de_suite(fabrique: Fabrique, foyer: Foyer) -> None:
    ancienne_ligne(fabrique, foyer.sam, a_paris(JOUR, 15), 1900, 100)

    assert courante(foyer.sam, a_paris(JOUR, 15, 1)) == (1900, 100)
    lu = mes_objectifs(foyer.sam, a_paris(JOUR, 15, 1))
    assert lu is not None
    assert (lu["current_energy_kcal"], lu["current_from"], lu["first_time"]) == (1900, JOUR, False)
    assert jauges_du_jour(foyer.sam, JOUR) == (True, 1900, 100)


# ── Qui lit quoi ──────────────────────────────────────────────────────────────────────────────────────────


def test_l_objectif_d_un_jour_est_celui_qui_valait_ce_jour_la(foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)
    regle(foyer.sam, a_paris(JOUR, 12), 2200, 130, LENDEMAIN)

    assert objectif_du_jour(foyer.sam, foyer.sam, VEILLE) == []
    assert objectif_du_jour(foyer.sam, foyer.sam, JOUR) == [(2000, 120)]
    assert objectif_du_jour(foyer.sam, foyer.sam, LENDEMAIN) == [(2200, 130)]
    assert objectif_du_jour(foyer.sam, foyer.sam, LENDEMAIN + timedelta(days=30)) == [(2200, 130)]


def test_la_journee_juge_chaque_jour_contre_l_objectif_de_ce_jour(foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)
    regle(foyer.sam, a_paris(JOUR, 12), 2200, 130, LENDEMAIN)

    assert jauges_du_jour(foyer.sam, VEILLE) == (False, None, None)
    assert jauges_du_jour(foyer.sam, JOUR) == (True, 2000, 120)
    assert jauges_du_jour(foyer.sam, LENDEMAIN) == (True, 2200, 130)


def test_l_objectif_de_l_autre_ne_se_lit_jamais_par_le_lecteur_de_la_personne(foyer: Foyer) -> None:
    regle(foyer.lea, a_paris(JOUR, 8), 1800, 90, JOUR)

    assert objectif_du_jour(foyer.lea, foyer.sam, JOUR) == []
    assert objectif_du_jour(foyer.lea, foyer.lea, JOUR) == [(1800, 90)]


def test_mes_objectifs_ne_rend_que_les_siens(foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)

    lu = mes_objectifs(foyer.lea, a_paris(JOUR, 9))
    assert lu is not None
    assert (lu["current_energy_kcal"], lu["pending_energy_kcal"], lu["first_time"]) == (None, None, True)


def test_lea_ne_modifie_pas_une_ligne_de_sam(fabrique: Fabrique, foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)

    with comme(foyer.lea, a_paris(JOUR, 9)) as cx:
        assert (
            cx.execute(
                "update public.nutrition_target set kcal = 1 where user_profile_id = %s", (foyer.sam,)
            ).rowcount
            == 0
        )

    assert [ligne[1] for ligne in lignes_d_objectif(fabrique, foyer.sam)] == [2000]


def test_la_version_suit_l_objectif_courant_et_celui_en_attente(foyer: Foyer) -> None:
    def version(instant: datetime) -> str:
        lu = mes_objectifs(foyer.sam, instant)
        assert lu is not None
        return str(lu["version"])

    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR)
    premiere = version(a_paris(JOUR, 9))
    assert version(a_paris(JOUR, 9, 30)) == premiere

    regle(foyer.sam, a_paris(JOUR, 10), 2200, 130, LENDEMAIN)
    en_attente = version(a_paris(JOUR, 10, 1))
    regle(foyer.sam, a_paris(JOUR, 11), 2200, 135, LENDEMAIN)
    remplacee = version(a_paris(JOUR, 11, 1))
    echue = version(a_paris(LENDEMAIN, 0, 2))

    assert len({premiere, en_attente, remplacee, echue}) == 4


def test_le_journal_des_changements_part_avec_le_compte(fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select col from private.efface_registre where tab = 'public.goal_change'::regclass"
    ).fetchall() == [("person_id",)]


def changements_de(fabrique: Fabrique, personne: UUID) -> int:
    ligne = fabrique.admin.execute(
        "select count(*) from public.goal_change where person_id = %s", (personne,)
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])


def test_le_journal_des_changements_part_avec_le_depart_meme_si_elle_revient(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    """« Tes objectifs et tes repas notés disparaissent, même si tu reviens. »

    Seule la copie de son départ les garde.
    """
    regle(foyer.lea, a_paris(JOUR, 8), 2000, 120, JOUR)

    quitte_le_foyer(foyer.lea)

    assert changements_de(fabrique, foyer.lea) == 0
    assert fabrique.admin.execute(
        "select count(*) from public.account_departure_archive"
        " where person_id = %s and section = 'goal_change'",
        (foyer.lea,),
    ).fetchone() == (1,)

    fabrique.admin.execute(
        "insert into public.user_profile (id, household_id, display_name)"
        " select %s, household_id, 'Léa' from public.user_profile where id = %s",
        (foyer.lea, foyer.sam),
    )
    with comme(foyer.lea, a_paris(JOUR, 13)) as cx:
        export = cx.execute("select public.export_my_data()").fetchone()
    assert export is not None
    assert export[0]["goal_changes"] == []


def test_le_journal_des_changements_part_avec_un_retrait_et_seulement_le_sien(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2200, 160, JOUR)
    regle(foyer.lea, a_paris(JOUR, 8), 2000, 120, JOUR)
    preuve = fabrique.session(foyer.sam).empreinte

    with comme(foyer.sam, a_paris(JOUR, 12)) as cx:
        assert cx.execute(
            "select issue from public.retire_un_membre(%s, %s)", (preuve, foyer.lea)
        ).fetchone() == ("ok",)

    assert changements_de(fabrique, foyer.lea) == 0
    assert changements_de(fabrique, foyer.sam) == 1


def test_l_export_rend_ses_changements_et_seulement_les_siens(foyer: Foyer) -> None:
    premier, second = uuid4(), uuid4()
    regle(foyer.sam, a_paris(JOUR, 8), 2000, 120, JOUR, premier)
    regle(foyer.sam, a_paris(JOUR, 9), 2100, 125, LENDEMAIN, second)
    regle(foyer.lea, a_paris(JOUR, 8), 1800, 100, JOUR)

    with comme(foyer.sam, a_paris(JOUR, 10)) as cx:
        export = cx.execute("select public.export_my_data()").fetchone()
    assert export is not None
    assert [
        (c["id"], c["effective_on"], c["energy_kcal"], c["protein_g"], c["replaced_by"])
        for c in export[0]["goal_changes"]
    ] == [
        (str(premier), JOUR.isoformat(), 2000, 120, None),
        (str(second), LENDEMAIN.isoformat(), 2100, 125, None),
    ]
