"""Les notifications des virements du Budget (C11b, C11c, C11d, C11h ; migration 0440).

Le budget commence en novembre 2026 (heures jouées) ; les passes reçoivent l'instant joué, mais mettent
en file pour maintenant : `met_en_file_push` refuse un envoi passé. Tout ce qu'une passe met en file l'est
dans une transaction annulée à la fin (`essai`) : elle parcourt toute la base partagée.
"""

from typing import Any
from uuid import UUID

import psycopg
import pytest
from _budget_etat import VENDREDI_13, annonce, commence_en_novembre, recoit
from _budget_foyers import Foyers, appelle_a, change_l_etat, duo  # noqa: F401
from _budget_mois import LE_29_A_ZERO_HEURE, admin_a, prepare
from _fabrique import Fabrique, Personne
from test_push_conditions import abonne, essai, ligne_en_file, valeur  # noqa: F401

from popote_api.push.types import DEFINITIONS, TypeDePush

pytestmark = pytest.mark.integration

A_PREPARER = "budget_transfer_due"
EN_RETARD = "budget_transfer_late"
RAPPEL = "budget_transfer_nudge"
L_AUTRE_A_VIRE = "budget_partner_transferred"
RAPPELLE = "select public.budget_rappelle_le_virement(%s)"
PASSES = {
    A_PREPARER: "private.budget_rappel_virement_a_preparer",
    EN_RETARD: "private.budget_rappel_virement_en_retard",
    L_AUTRE_A_VIRE: "private.budget_rappel_l_autre_a_vire",
}


def abonne_les_deux(fabrique: Fabrique, foyers: Foyers) -> None:
    """Sam et Léa abonnés, chacun sous son prénom."""
    for personne, prenom in ((foyers.sam, "Sam Martin"), (foyers.lea, "Léa")):
        abonne(fabrique, Personne(personne, foyers.a))
        foyers.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (prenom, personne)
        )


@pytest.fixture
def abonnes(fabrique: Fabrique, duo: Foyers) -> Foyers:  # noqa: F811
    """Le budget de novembre, Sam et Léa abonnés."""
    commence_en_novembre(duo)
    abonne_les_deux(fabrique, duo)
    return duo


@pytest.fixture
def decembre_prepare(abonnes: Foyers) -> Foyers:
    prepare(abonnes, "2026-12-01", LE_29_A_ZERO_HEURE)
    return abonnes


def passe(cx: psycopg.Connection[Any], kind: str, instant: str) -> int:
    return int(valeur(cx, f"select {PASSES[kind]}(%s)", instant))


def lignes(cx: psycopg.Connection[Any], kind: str, personne: UUID) -> list[str]:
    return [
        cle
        for (cle,) in cx.execute(
            "select dedupe_key from public.push_outbox where kind = %s and person_id = %s"
            " order by dedupe_key",
            (kind, personne),
        ).fetchall()
    ]


def vaut_encore(cx: psycopg.Connection[Any], kind: str, personne: UUID, instant: str) -> bool:
    """La condition de la ligne de la personne, revérifiée à l'heure jouée."""
    [ligne_id] = [
        ligne
        for (ligne,) in cx.execute(
            "select id from public.push_outbox where kind = %s and person_id = %s", (kind, personne)
        ).fetchall()
    ]
    cx.execute("select set_config('popote.maintenant', %s, true)", (instant,))
    return bool(valeur(cx, "select public.push_condition_vraie(%s)", ligne_id))


def duree_de_vie(cx: psycopg.Connection[Any], kind: str, personne: UUID) -> float:
    [(envoi, echeance)] = cx.execute(
        "select send_at, deadline_at from public.push_outbox where kind = %s and person_id = %s",
        (kind, personne),
    ).fetchall()
    return float((echeance - envoi).total_seconds())


def annonce_decembre(foyers: Foyers, slot: int) -> None:
    with admin_a(foyers, "2026-11-29 08:00:00+01") as curseur:
        curseur.execute("select private.budget_autorise('annonce', true)")
        curseur.execute(
            "update public.budget_transfer t set announced_at = now(), announced_source = 'declared'"
            " from public.budget_seat s where s.id = t.seat_id and s.slot = %s and t.household_id = %s"
            " and t.month = '2026-12-01'",
            (slot, foyers.a),
        )


def virement_de_lea(foyers: Foyers, mois: str) -> UUID:
    ligne = foyers.admin.execute(
        "select t.id from public.budget_transfer t join public.budget_seat s on s.id = t.seat_id"
        " where t.household_id = %s and t.month = %s and s.person_id = %s",
        (foyers.a, mois, foyers.lea),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


@pytest.mark.parametrize("kind", [A_PREPARER, EN_RETARD, RAPPEL, L_AUTRE_A_VIRE])
def test_chaque_rappel_de_virement_est_inscrit_avec_la_condition_de_son_registre(
    kind: str,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    definition = DEFINITIONS[TypeDePush(kind)]
    inscrit = essai.execute(
        "select condition_fn, parametres_fn from private.push_registre_sql where kind = %s", (kind,)
    ).fetchone()

    assert inscrit is not None
    assert inscrit[0] == f"private.push_condition_{definition.condition}"
    assert (inscrit[1] is not None) == ("{prenom}" in str(definition.texte))


# ── C11b : le virement à préparer, le 29 à 9 h ──────────────────────────────


def test_le_jour_de_preparation_a_neuf_heures_chacun_a_son_virement_a_preparer(
    decembre_prepare: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, A_PREPARER, "2026-11-29 09:00:00+01")

    assert lignes(essai, A_PREPARER, decembre_prepare.sam) == ["2026-12"]
    assert lignes(essai, A_PREPARER, decembre_prepare.lea) == ["2026-12"]
    assert duree_de_vie(essai, A_PREPARER, decembre_prepare.lea) == DEFINITIONS[TypeDePush(A_PREPARER)].ttl_s


@pytest.mark.parametrize(
    "instant",
    ["2026-11-29 08:59:59+01", "2026-11-29 10:00:00+01", "2026-11-28 09:00:00+01", "2026-12-01 09:00:00+01"],
    ids=["huit_heures", "dix_heures", "la_veille", "le_1er"],
)
def test_hors_du_jour_de_preparation_a_neuf_heures_rien_n_est_a_preparer(
    instant: str,
    decembre_prepare: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, A_PREPARER, instant)

    assert lignes(essai, A_PREPARER, decembre_prepare.lea) == []


def test_le_virement_a_preparer_part_une_fois_meme_si_la_passe_est_rejouee(
    decembre_prepare: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, A_PREPARER, "2026-11-29 09:00:00+01")
    passe(essai, A_PREPARER, "2026-11-29 09:30:00+01")

    assert lignes(essai, A_PREPARER, decembre_prepare.lea) == ["2026-12"]


def test_un_mois_qui_n_est_pas_prepare_n_a_rien_a_preparer(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, A_PREPARER, "2026-11-29 09:00:00+01")

    assert lignes(essai, A_PREPARER, abonnes.lea) == []


def test_un_virement_deja_annonce_ou_nul_n_est_pas_a_preparer(
    decembre_prepare: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce_decembre(decembre_prepare, 1)
    with admin_a(decembre_prepare, "2026-11-29 08:00:00+01") as curseur:
        curseur.execute("select private.budget_autorise('virement', true)")
        curseur.execute(
            "update public.budget_transfer"
            " set amount_cents = 0, advances_cents = advances_cents + amount_cents where id = %s",
            (virement_de_lea(decembre_prepare, "2026-12-01"),),
        )

    passe(essai, A_PREPARER, "2026-11-29 09:00:00+01")

    assert lignes(essai, A_PREPARER, decembre_prepare.sam) == []
    assert lignes(essai, A_PREPARER, decembre_prepare.lea) == []


def test_une_part_a_confirmer_n_a_pas_de_virement_a_preparer(
    decembre_prepare: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    essai.execute("select set_config('popote.budget_accord', 'on', true)")
    essai.execute(
        "update public.budget_seat set share_accepted_at = null where id = %s", (decembre_prepare.place_lea,)
    )

    passe(essai, A_PREPARER, "2026-11-29 09:00:00+01")

    assert lignes(essai, A_PREPARER, decembre_prepare.lea) == []


def test_le_virement_annonce_avant_l_envoi_n_est_plus_a_preparer(
    decembre_prepare: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, A_PREPARER, "2026-11-29 09:00:00+01")
    assert vaut_encore(essai, A_PREPARER, decembre_prepare.lea, "2026-11-29 09:00:00+01") is True

    essai.execute("select private.budget_autorise('annonce', true)")
    essai.execute(
        "update public.budget_transfer set announced_at = now(), announced_source = 'declared' where id = %s",
        (virement_de_lea(decembre_prepare, "2026-12-01"),),
    )

    assert vaut_encore(essai, A_PREPARER, decembre_prepare.lea, "2026-11-29 10:00:00+01") is False


# ── C11c : le virement en retard, le 6 à 9 h ────────────────────────────────


def test_le_6_a_neuf_heures_un_virement_ni_annonce_ni_recu_est_en_retard(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, EN_RETARD, "2026-11-06 09:00:00+01")

    assert lignes(essai, EN_RETARD, abonnes.sam) == ["2026-11"]
    assert lignes(essai, EN_RETARD, abonnes.lea) == ["2026-11"]
    assert duree_de_vie(essai, EN_RETARD, abonnes.sam) == DEFINITIONS[TypeDePush(EN_RETARD)].ttl_s


@pytest.mark.parametrize(
    "instant",
    ["2026-11-05 23:59:00+01", "2026-11-06 08:00:00+01", "2026-11-06 10:00:00+01", "2026-11-07 09:00:00+01"],
    ids=["le_5_au_soir", "le_6_a_huit_heures", "le_6_a_dix_heures", "le_7"],
)
def test_hors_du_6_a_neuf_heures_personne_n_est_relance(
    instant: str,
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, EN_RETARD, instant)

    assert lignes(essai, EN_RETARD, abonnes.sam) == []


def test_un_virement_annonce_ou_recu_en_partie_n_est_pas_relance(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(abonnes, 1)
    recoit(abonnes, 2, "2026-11-03", cents=10000)

    passe(essai, EN_RETARD, "2026-11-06 09:00:00+01")

    assert lignes(essai, EN_RETARD, abonnes.sam) == []
    assert lignes(essai, EN_RETARD, abonnes.lea) == []


def test_un_foyer_dont_le_budget_est_en_pause_n_est_pas_relance(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    change_l_etat(abonnes, "paused")

    passe(essai, EN_RETARD, "2026-11-06 09:00:00+01")

    assert lignes(essai, EN_RETARD, abonnes.sam) == []


def test_le_virement_recu_avant_l_envoi_n_est_plus_en_retard(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    passe(essai, EN_RETARD, "2026-11-06 09:00:00+01")
    assert vaut_encore(essai, EN_RETARD, abonnes.lea, "2026-11-06 09:00:00+01") is True

    essai.execute("select private.budget_autorise('reception', true)")
    essai.execute(
        "update public.budget_transfer set received_cents = amount_cents, received_on = '2026-11-06'"
        " where id = %s",
        (virement_de_lea(abonnes, "2026-11-01"),),
    )

    assert vaut_encore(essai, EN_RETARD, abonnes.lea, "2026-11-06 10:00:00+01") is False


# ── C11d : « Lui rappeler » ─────────────────────────────────────────────────


def test_le_rappel_met_en_file_une_notification_pour_l_autre_et_aucune_pour_le_demandeur(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    assert (
        appelle_a(abonnes.sam, VENDREDI_13, RAPPELLE, virement_de_lea(abonnes, "2026-11-01"))["status"]
        == "ok"
    )

    assert lignes(essai, RAPPEL, abonnes.lea) == ["jour:2026-11-13"]
    assert lignes(essai, RAPPEL, abonnes.sam) == []
    assert duree_de_vie(essai, RAPPEL, abonnes.lea) == DEFINITIONS[TypeDePush(RAPPEL)].ttl_s


def test_le_second_rappel_du_jour_ne_met_rien_en_file(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    virement = virement_de_lea(abonnes, "2026-11-01")
    appelle_a(abonnes.sam, VENDREDI_13, RAPPELLE, virement)

    assert appelle_a(abonnes.sam, VENDREDI_13, RAPPELLE, virement)["status"] == "rappel_deja_envoye"
    assert lignes(essai, RAPPEL, abonnes.lea) == ["jour:2026-11-13"]


def test_le_rappel_dit_le_prenom_du_demandeur(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    appelle_a(abonnes.sam, VENDREDI_13, RAPPELLE, virement_de_lea(abonnes, "2026-11-01"))
    [ligne_id] = [
        ligne
        for (ligne,) in essai.execute(
            "select id from public.push_outbox where kind = %s and person_id = %s", (RAPPEL, abonnes.lea)
        ).fetchall()
    ]

    assert valeur(essai, "select public.push_parametres(%s)", ligne_id) == {"prenom": "Sam"}


def test_le_virement_recu_apres_le_rappel_n_est_plus_a_rappeler(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    appelle_a(abonnes.sam, VENDREDI_13, RAPPELLE, virement_de_lea(abonnes, "2026-11-01"))
    assert vaut_encore(essai, RAPPEL, abonnes.lea, VENDREDI_13) is True

    recoit(abonnes, 2, "2026-11-13")

    assert vaut_encore(essai, RAPPEL, abonnes.lea, VENDREDI_13) is False


def test_le_rappel_ne_vaut_que_pour_le_jour_de_sa_cle(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    appelle_a(abonnes.sam, VENDREDI_13, RAPPELLE, virement_de_lea(abonnes, "2026-11-01"))
    ligne_id = ligne_en_file(essai, RAPPEL, Personne(abonnes.lea, abonnes.a), "jour:2026-11-12")

    assert valeur(essai, "select public.push_condition_vraie(%s)", ligne_id) is False


# ── C11h : l'autre a fait son virement ──────────────────────────────────────


def test_quand_lea_a_annonce_sam_est_prevenu_a_neuf_heures(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(abonnes, 2)

    passe(essai, L_AUTRE_A_VIRE, "2026-11-13 09:00:00+01")

    assert lignes(essai, L_AUTRE_A_VIRE, abonnes.sam) == [f"{abonnes.sam}:2026-11"]
    assert lignes(essai, L_AUTRE_A_VIRE, abonnes.lea) == []
    assert duree_de_vie(essai, L_AUTRE_A_VIRE, abonnes.sam) == DEFINITIONS[TypeDePush(L_AUTRE_A_VIRE)].ttl_s


def test_un_virement_recu_de_lea_previent_sam_aussi(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    recoit(abonnes, 2, "2026-11-03")

    passe(essai, L_AUTRE_A_VIRE, "2026-11-13 15:00:00+01")

    assert lignes(essai, L_AUTRE_A_VIRE, abonnes.sam) == [f"{abonnes.sam}:2026-11"]


@pytest.mark.parametrize(
    "instant", ["2026-11-13 08:59:59+01", "2026-11-13 22:00:00+01"], ids=["avant_neuf_heures", "apres_21_h"]
)
def test_hors_de_neuf_heures_a_vingt_et_une_heures_personne_n_est_prevenu(
    instant: str,
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(abonnes, 2)

    passe(essai, L_AUTRE_A_VIRE, instant)

    assert lignes(essai, L_AUTRE_A_VIRE, abonnes.sam) == []


def test_sam_qui_a_deja_annonce_n_est_pas_prevenu(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(abonnes, 1)
    annonce(abonnes, 2)

    passe(essai, L_AUTRE_A_VIRE, "2026-11-13 09:00:00+01")

    assert lignes(essai, L_AUTRE_A_VIRE, abonnes.sam) == []


def test_sam_n_est_prevenu_qu_une_fois_par_mois(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(abonnes, 2)

    passe(essai, L_AUTRE_A_VIRE, "2026-11-13 09:00:00+01")
    passe(essai, L_AUTRE_A_VIRE, "2026-11-14 09:00:00+01")

    assert lignes(essai, L_AUTRE_A_VIRE, abonnes.sam) == [f"{abonnes.sam}:2026-11"]


def test_des_le_jour_de_preparation_c_est_le_mois_suivant_qui_compte(
    decembre_prepare: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(decembre_prepare, 2)

    passe(essai, L_AUTRE_A_VIRE, "2026-11-29 10:00:00+01")
    assert lignes(essai, L_AUTRE_A_VIRE, decembre_prepare.sam) == []

    annonce_decembre(decembre_prepare, 2)
    passe(essai, L_AUTRE_A_VIRE, "2026-11-29 11:00:00+01")
    assert lignes(essai, L_AUTRE_A_VIRE, decembre_prepare.sam) == [f"{decembre_prepare.sam}:2026-12"]


def test_l_annonce_de_sam_avant_l_envoi_fait_tomber_la_notification(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(abonnes, 2)
    passe(essai, L_AUTRE_A_VIRE, "2026-11-13 09:00:00+01")
    assert vaut_encore(essai, L_AUTRE_A_VIRE, abonnes.sam, "2026-11-13 09:00:00+01") is True

    essai.execute("select private.budget_autorise('annonce', true)")
    essai.execute(
        "update public.budget_transfer t set announced_at = now(), announced_source = 'declared'"
        " from public.budget_seat s where s.id = t.seat_id and s.person_id = %s and t.month = '2026-11-01'",
        (abonnes.sam,),
    )

    assert vaut_encore(essai, L_AUTRE_A_VIRE, abonnes.sam, "2026-11-13 10:00:00+01") is False


def test_la_notification_dit_le_prenom_de_celle_qui_a_vire(
    abonnes: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    annonce(abonnes, 2)
    passe(essai, L_AUTRE_A_VIRE, "2026-11-13 09:00:00+01")
    [ligne_id] = [
        ligne
        for (ligne,) in essai.execute(
            "select id from public.push_outbox where kind = %s and person_id = %s",
            (L_AUTRE_A_VIRE, abonnes.sam),
        ).fetchall()
    ]

    assert valeur(essai, "select public.push_parametres(%s)", ligne_id) == {"prenom": "Léa"}


def test_les_rappels_de_virement_sont_planifies_a_chaque_heure_quand_pg_cron_est_la(
    fabrique: Fabrique,
) -> None:
    admin = fabrique.admin
    if admin.execute("select 1 from pg_extension where extname = 'pg_cron'").fetchone() is None:
        pytest.skip("pg_cron absent : la migration passe sans planifier, et le dit en avertissement")

    jobs = admin.execute(
        "select jobname, schedule, command, active from cron.job where jobname like 'budget-rappel-%%'"
        " order by jobname"
    ).fetchall()

    assert jobs == [
        ("budget-rappel-l-autre-a-vire", "0 * * * *", "select private.budget_rappel_l_autre_a_vire()", True),
        (
            "budget-rappel-virement-a-preparer",
            "0 * * * *",
            "select private.budget_rappel_virement_a_preparer()",
            True,
        ),
        (
            "budget-rappel-virement-en-retard",
            "0 * * * *",
            "select private.budget_rappel_virement_en_retard()",
            True,
        ),
    ]
