"""Appliquer un réglage validé (G21, migration 0541, GM9 ; I-A1, I-A2).

`private.applique_un_reglage(op, action, de)` écrit l'une des quatre actions qu'un bloc de l'assistant
propose, sous la personne de `auth.uid()` et jamais une autre : l'identifiant du bloc rend le rejeu sûr, `de`
(ce que la personne a vu) refuse un réglage changé entre-temps. `private.recapitule_un_reglage` rend ce que le
bloc affiche : `de`, `a` et `effet`, en codes et en nombres. Les deux tournent sous leur propriétaire, comme
sous la validation du bloc. Données inventées.
"""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime
from time import sleep
from typing import Any, LiteralString
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _objectifs import JOUR, LENDEMAIN, Connexion, Foyer, a_paris, comme, deux_membres, identite, regle

from popote_api.push.types import Monde

pytestmark = pytest.mark.integration

MIDI = a_paris(JOUR, 12)
Action = dict[str, Any]


@pytest.fixture
def foyer(fabrique: Fabrique) -> Foyer:
    return deux_membres(fabrique)


@contextmanager
def en_proprietaire(personne: UUID, instant: datetime) -> Iterator[Connexion]:
    """Comme la validation d'un bloc : le propriétaire, sous l'identité de la personne ; validé en sortie."""
    with connecte(DSN_ADMIN) as cx:
        identite(cx, personne, instant)
        yield cx


def applique(
    personne: UUID, action: Action, de: Any, op: UUID | None = None, instant: datetime = MIDI
) -> str:
    with en_proprietaire(personne, instant) as cx:
        ligne = cx.execute(
            "select private.applique_un_reglage(%s, %s, %s)",
            (op or uuid4(), json.dumps(action), None if de is None else json.dumps(de)),
        ).fetchone()
    assert ligne is not None
    return str(ligne[0]["status"])


def recapitule(personne: UUID, action: Action, instant: datetime = MIDI) -> dict[str, Any]:
    with en_proprietaire(personne, instant) as cx:
        ligne = cx.execute(
            "select private.recapitule_un_reglage(%s, %s)", (personne, json.dumps(action))
        ).fetchone()
    assert ligne is not None
    recap: dict[str, Any] = ligne[0]
    return recap


def applique_ce_qui_est_affiche(personne: UUID, action: Action, op: UUID | None = None) -> str:
    return applique(personne, action, recapitule(personne, action)["de"], op)


def objectifs(energie: int, proteines: int, effet: date) -> Action:
    return {"kind": "set_goals", "energy_kcal": energie, "protein_g": proteines, "effective_from": str(effet)}


def sujet(monde: str, actif: bool) -> Action:
    return {"kind": "set_notification_subject", "subject": monde, "enabled": actif}


def repas(midi: bool, soir: bool) -> Action:
    return {"kind": "set_meals_to_fill", "lunch": midi, "dinner": soir}


def couleur(place: int) -> Action:
    return {"kind": "set_color", "color_slot": place}


def compte(fabrique: Fabrique, requete: LiteralString, *parametres: object) -> int:
    ligne = fabrique.admin.execute(requete, parametres).fetchone()
    assert ligne is not None
    return int(str(ligne[0]))


def reglages_appliques(fabrique: Fabrique, personne: UUID) -> int:
    return compte(fabrique, "select count(*) from private.reglage_applique where person_id = %s", personne)


def lignes_d_objectif(fabrique: Fabrique, personne: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select kcal, protein_g from public.nutrition_target where user_profile_id = %s"
        " order by valid_from, id",
        (personne,),
    ).fetchall()


def couleur_de(fabrique: Fabrique, personne: UUID) -> int:
    return compte(fabrique, "select color_slot from public.user_profile where id = %s", personne)


def libre(fabrique: Fabrique, foyer: Foyer) -> int:
    prises = {couleur_de(fabrique, foyer.sam), couleur_de(fabrique, foyer.lea)}
    return min(set(range(1, 7)) - prises)


def repas_a_remplir(fabrique: Fabrique, personne: UUID) -> tuple[Any, ...] | None:
    return fabrique.admin.execute(
        "select lunch, dinner from public.meal_fill_setting where person_id = %s", (personne,)
    ).fetchone()


def interrupteur(fabrique: Fabrique, personne: UUID, monde: str) -> tuple[Any, ...] | None:
    return fabrique.admin.execute(
        "select enabled from public.push_setting where person_id = %s and world = %s", (personne, monde)
    ).fetchone()


# ── Le récapitulatif : ce que le bloc affiche ─────────────────────────────────────────────────────────────


def test_le_premier_objectif_vaut_des_aujourd_hui_et_n_a_rien_avant_lui(foyer: Foyer) -> None:
    assert recapitule(foyer.sam, objectifs(2200, 130, JOUR)) == {
        "de": None,
        "a": {"energy_kcal": 2200, "protein_g": 130},
        "effet": {"effective_from": str(JOUR), "first_time": True},
    }


def test_un_objectif_change_vaut_demain_au_lieu_du_dernier_regle(foyer: Foyer) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2400, 140, JOUR)
    assert recapitule(foyer.sam, objectifs(2200, 130, LENDEMAIN))["effet"] == {
        "effective_from": str(LENDEMAIN),
        "first_time": False,
    }
    # Un changement déjà en attente est celui que le nouveau remplace.
    regle(foyer.sam, a_paris(JOUR, 9), 2300, 135, LENDEMAIN)
    assert recapitule(foyer.sam, objectifs(2200, 130, LENDEMAIN))["de"] == {
        "energy_kcal": 2300,
        "protein_g": 135,
    }


def test_les_autres_reglages_se_recapitulent_depuis_leur_valeur_par_defaut(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    assert recapitule(foyer.sam, sujet("budget", False)) == {
        "de": {"enabled": True},
        "a": {"enabled": False},
        "effet": None,
    }
    # Sans réglage, la semaine remplit les soirs (0273).
    assert recapitule(foyer.sam, repas(True, True)) == {
        "de": {"lunch": False, "dinner": True},
        "a": {"lunch": True, "dinner": True},
        "effet": None,
    }
    place = libre(fabrique, foyer)
    assert recapitule(foyer.sam, couleur(place)) == {
        "de": {"color_slot": couleur_de(fabrique, foyer.sam)},
        "a": {"color_slot": place},
        "effet": {"taken": False},
    }
    assert recapitule(foyer.sam, couleur(couleur_de(fabrique, foyer.lea)))["effet"] == {"taken": True}


# ── Appliquer ─────────────────────────────────────────────────────────────────────────────────────────────


def test_des_objectifs_valides_s_ecrivent_avec_l_identifiant_du_bloc(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    bloc = uuid4()

    assert applique_ce_qui_est_affiche(foyer.sam, objectifs(2200, 130, JOUR), bloc) == "ok"

    assert lignes_d_objectif(fabrique, foyer.sam) == [(2200, 130)]
    assert fabrique.admin.execute(
        "select person_id, effective_on from public.goal_change where id = %s", (bloc,)
    ).fetchone() == (foyer.sam, JOUR)
    assert fabrique.admin.execute(
        "select person_id, action ->> 'kind' from private.reglage_applique where op = %s", (bloc,)
    ).fetchone() == (foyer.sam, "set_goals")


@pytest.mark.parametrize("monde", [monde.value for monde in Monde])
def test_chaque_sujet_de_l_ecran_notifications_se_regle(fabrique: Fabrique, foyer: Foyer, monde: str) -> None:
    assert applique_ce_qui_est_affiche(foyer.sam, sujet(monde, False)) == "ok"
    assert interrupteur(fabrique, foyer.sam, monde) == (False,)


def test_les_repas_a_remplir_et_la_couleur_s_ecrivent(fabrique: Fabrique, foyer: Foyer) -> None:
    place = libre(fabrique, foyer)

    assert applique_ce_qui_est_affiche(foyer.sam, repas(True, False)) == "ok"
    assert applique_ce_qui_est_affiche(foyer.sam, couleur(place)) == "ok"

    assert repas_a_remplir(fabrique, foyer.sam) == (True, False)
    assert couleur_de(fabrique, foyer.sam) == place
    assert reglages_appliques(fabrique, foyer.sam) == 2


def test_un_rejeu_rend_deja_fait_sans_second_effet(fabrique: Fabrique, foyer: Foyer) -> None:
    bloc = uuid4()
    action = objectifs(2200, 130, JOUR)
    de = recapitule(foyer.sam, action)["de"]
    assert applique(foyer.sam, action, de, bloc) == "ok"

    # Le réglage a changé depuis (c'est l'effet du premier appui) : le rejeu ne le prend pas pour un conflit.
    assert applique(foyer.sam, action, de, bloc) == "already_done"

    assert lignes_d_objectif(fabrique, foyer.sam) == [(2200, 130)]
    assert compte(fabrique, "select count(*) from public.goal_change where person_id = %s", foyer.sam) == 1
    assert reglages_appliques(fabrique, foyer.sam) == 1


def test_un_identifiant_repris_pour_autre_chose_ou_par_l_autre_ne_s_applique_pas(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    bloc = uuid4()
    assert applique_ce_qui_est_affiche(foyer.sam, sujet("week", False), bloc) == "ok"

    assert applique_ce_qui_est_affiche(foyer.sam, sujet("week", True), bloc) == "identifiant_deja_utilise"
    # La même réponse pour l'identifiant d'un autre : rien de Sam ne fuit vers Léa.
    assert applique_ce_qui_est_affiche(foyer.lea, sujet("week", False), bloc) == "identifiant_deja_utilise"

    assert interrupteur(fabrique, foyer.sam, "week") == (False,)
    assert interrupteur(fabrique, foyer.lea, "week") is None
    assert reglages_appliques(fabrique, foyer.lea) == 0


def test_deux_appuis_simultanes_n_ecrivent_qu_une_fois(fabrique: Fabrique, foyer: Foyer) -> None:
    """Sans le verrou de la personne, le second ne verrait pas l'identifiant du premier."""
    bloc = uuid4()
    action = repas(True, True)
    de = recapitule(foyer.sam, action)["de"]

    with en_proprietaire(foyer.sam, MIDI) as tient:
        premier = tient.execute(
            "select private.applique_un_reglage(%s, %s, %s)", (bloc, json.dumps(action), json.dumps(de))
        ).fetchone()
        assert premier is not None
        assert premier[0]["status"] == "ok"
        with ThreadPoolExecutor(max_workers=1) as fil:
            second = fil.submit(applique, foyer.sam, action, de, bloc)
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
            assert second.result(timeout=10) == "already_done"

    assert reglages_appliques(fabrique, foyer.sam) == 1


# ── Ce qui ne s'applique pas ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("action", "change"),
    [
        (objectifs(2200, 130, LENDEMAIN), objectifs(2300, 135, LENDEMAIN)),
        (sujet("fridge", False), sujet("fridge", False)),
        (repas(True, True), repas(False, False)),
    ],
    ids=["objectifs", "notifications", "repas"],
)
def test_un_reglage_change_depuis_le_bloc_n_est_pas_ecrase(
    fabrique: Fabrique, foyer: Foyer, action: Action, change: Action
) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2400, 140, JOUR)
    de = recapitule(foyer.sam, action)["de"]
    assert applique_ce_qui_est_affiche(foyer.sam, change) == "ok"
    deja = reglages_appliques(fabrique, foyer.sam)
    objectifs_avant = lignes_d_objectif(fabrique, foyer.sam)
    repas_avant = repas_a_remplir(fabrique, foyer.sam)
    interrupteur_avant = interrupteur(fabrique, foyer.sam, "fridge")

    assert applique(foyer.sam, action, de) == "reglage_change"

    assert reglages_appliques(fabrique, foyer.sam) == deja
    assert lignes_d_objectif(fabrique, foyer.sam) == objectifs_avant
    assert repas_a_remplir(fabrique, foyer.sam) == repas_avant
    assert interrupteur(fabrique, foyer.sam, "fridge") == interrupteur_avant


def test_une_couleur_changee_depuis_le_bloc_n_est_pas_ecrasee(fabrique: Fabrique, foyer: Foyer) -> None:
    premiere = libre(fabrique, foyer)
    de = recapitule(foyer.sam, couleur(premiere))["de"]
    assert applique_ce_qui_est_affiche(foyer.sam, couleur(premiere)) == "ok"
    seconde = libre(fabrique, foyer)

    assert applique(foyer.sam, couleur(seconde), de) == "reglage_change"

    assert couleur_de(fabrique, foyer.sam) == premiere


def test_un_objectif_vu_avant_minuit_et_valide_apres_est_a_recomposer(
    fabrique: Fabrique, foyer: Foyer
) -> None:
    regle(foyer.sam, a_paris(JOUR, 8), 2400, 140, JOUR)
    action = objectifs(2200, 130, LENDEMAIN)
    de = recapitule(foyer.sam, action, a_paris(JOUR, 23, 59))["de"]

    assert applique(foyer.sam, action, de, instant=a_paris(LENDEMAIN, 0, 1)) == "reglage_change"

    assert lignes_d_objectif(fabrique, foyer.sam) == [(2400, 140)]


@pytest.mark.parametrize(
    "action",
    [
        {"kind": "set_household_name", "name": "Les Lilas"},
        {"kind": "set_appliance", "appliance": "oven", "enabled": False},
        {"kind": "set_email_fallback", "enabled": False},
        {"kind": "leave_household"},
        {"kind": "set_goals_of_other", "energy_kcal": 2000, "protein_g": 120, "effective_from": "2031-03-13"},
        {**objectifs(2200, 130, LENDEMAIN), "person_id": "00000000-0000-0000-0000-000000000001"},
        {"kind": "set_color", "color_slot": 3, "member_id": "00000000-0000-0000-0000-000000000001"},
        {"kind": "set_goals", "energy_kcal": 2200, "protein_g": 130},
        {"kind": "set_goals", "energy_kcal": "2200", "protein_g": 130, "effective_from": "2031-03-13"},
        {"kind": "set_goals", "energy_kcal": 2200.5, "protein_g": 130, "effective_from": "2031-03-13"},
        {"kind": "set_goals", "energy_kcal": 2200, "protein_g": 130, "effective_from": "tomorrow"},
        {"kind": "set_goals", "energy_kcal": 2200, "protein_g": 130, "effective_from": "2031-02-30"},
        {"kind": "set_goals", "energy_kcal": 1e12, "protein_g": 130, "effective_from": "2031-03-13"},
        {"kind": "set_notification_subject", "subject": "marketing", "enabled": False},
        {"kind": "set_notification_subject", "subject": "fridge", "enabled": "false"},
        {"kind": "set_meals_to_fill", "lunch": True, "dinner": None},
        {"kind": "set_color", "color_slot": "2"},
        {"kind": None},
        {},
        [],
        "set_color",
    ],
)
def test_une_action_hors_de_la_liste_fermee_ne_s_applique_pas(
    fabrique: Fabrique, foyer: Foyer, action: Any
) -> None:
    assert applique(foyer.sam, action, None) == "action_hors_liste"
    assert reglages_appliques(fabrique, foyer.sam) == 0


def test_la_couleur_de_l_autre_est_prise(fabrique: Fabrique, foyer: Foyer) -> None:
    sienne, la_mienne = couleur_de(fabrique, foyer.lea), couleur_de(fabrique, foyer.sam)

    assert applique_ce_qui_est_affiche(foyer.sam, couleur(sienne)) == "couleur_prise"

    assert (couleur_de(fabrique, foyer.sam), couleur_de(fabrique, foyer.lea)) == (la_mienne, sienne)
    assert reglages_appliques(fabrique, foyer.sam) == 0


@pytest.mark.parametrize(
    "action",
    [
        objectifs(1150, 130, JOUR),
        objectifs(4050, 130, JOUR),
        objectifs(2210, 130, JOUR),
        objectifs(2200, 255, JOUR),
        couleur(0),
        couleur(7),
    ],
)
def test_une_valeur_hors_bornes_ne_s_applique_pas(fabrique: Fabrique, foyer: Foyer, action: Action) -> None:
    assert applique_ce_qui_est_affiche(foyer.sam, action) == "hors_bornes"
    assert lignes_d_objectif(fabrique, foyer.sam) == []
    assert reglages_appliques(fabrique, foyer.sam) == 0


def test_sans_foyer_seules_les_notifications_se_reglent(fabrique: Fabrique) -> None:
    seule = fabrique.compte()

    for action in (objectifs(2200, 130, JOUR), repas(True, True), couleur(1)):
        assert applique_ce_qui_est_affiche(seule, action) == "aucun_foyer"
    assert applique_ce_qui_est_affiche(seule, sujet("household", False)) == "ok"

    assert interrupteur(fabrique, seule, "household") == (False,)
    assert reglages_appliques(fabrique, seule) == 1


def test_l_action_ne_touche_que_la_personne_qui_valide(fabrique: Fabrique, foyer: Foyer) -> None:
    assert regle(foyer.lea, a_paris(JOUR, 8), 2100, 100, JOUR) == ("ok", JOUR)
    sa_couleur = couleur_de(fabrique, foyer.lea)

    actions = (
        objectifs(2200, 130, JOUR),
        sujet("fridge", False),
        repas(True, True),
        couleur(libre(fabrique, foyer)),
    )
    for action in actions:
        assert applique_ce_qui_est_affiche(foyer.sam, action) == "ok"

    assert lignes_d_objectif(fabrique, foyer.lea) == [(2100, 100)]
    assert interrupteur(fabrique, foyer.lea, "fridge") is None
    assert repas_a_remplir(fabrique, foyer.lea) is None
    assert couleur_de(fabrique, foyer.lea) == sa_couleur


# ── Droits et effacement ──────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "appel",
    [
        "select private.applique_un_reglage(gen_random_uuid(), '{}', null)",
        "select private.recapitule_un_reglage(gen_random_uuid(), '{}')",
        "select count(*) from private.reglage_applique",
    ],
)
def test_une_route_n_y_touche_pas_directement(foyer: Foyer, appel: LiteralString) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege), comme(foyer.sam, MIDI) as cx:
        cx.execute(appel)


def test_le_journal_part_avec_la_personne(fabrique: Fabrique, foyer: Foyer) -> None:
    assert applique_ce_qui_est_affiche(foyer.sam, sujet("week", False)) == "ok"

    assert fabrique.admin.execute(
        "select col from private.efface_registre where tab = 'private.reglage_applique'::regclass"
    ).fetchone() == ("person_id",)
    fabrique.admin.execute("select private.efface_les_donnees_reglages(%s)", (foyer.sam,))
    assert reglages_appliques(fabrique, foyer.sam) == 0
