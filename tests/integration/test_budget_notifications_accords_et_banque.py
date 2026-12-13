"""Les autres notifications du Budget (C11a, C11e, C11f, C11g, C11i ; migration 0441).

La part à confirmer et la proposition partent d'un déclencheur, dans la transaction qui écrit ; les
opérations à ranger, du crochet qui suit le classement d'une lecture ; l'accès à la banque et le point du
mois, d'une passe planifiée. Les lectures, consentements et opérations des essais sont écrits dans la
transaction annulée (`essai`).
"""

from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_etat import VENDREDI_13
from _budget_foyers import Foyers, appelle_a, duo, version_du_plan  # noqa: F401
from _budget_mois import ACCEPTE, pose_le_budget
from _fabrique import Fabrique
from test_budget_notifications_virements import (
    abonne_les_deux,
    abonnes,  # noqa: F401
    duree_de_vie,
    lignes,
    vaut_encore,
)
from test_push_conditions import essai, valeur  # noqa: F401

from popote_api.push.types import DEFINITIONS, TypeDePush

pytestmark = pytest.mark.integration

A_CONFIRMER = "budget_share_to_confirm"
A_RANGER = "budget_to_sort"
ACCES = "budget_bank_access"
POINT = "budget_month_review"
PROPOSITION = "budget_proposal"
APRES_CLASSEMENT = "select private.budget_apres_classement(%s, %s, %s, %s)"
RAPPEL_ACCES = "select private.budget_rappel_acces_banque(%s)"
RAPPEL_POINT = "select private.budget_rappel_point_du_mois(%s)"
PROPOSITION_DE_REVENU = "select public.budget_pose_un_revenu(%s, 0, %s)"


@pytest.fixture
def abonnes_en_brouillon(fabrique: Fabrique, duo: Foyers) -> Foyers:  # noqa: F811
    """Le budget pas encore posé, Sam et Léa abonnés."""
    abonne_les_deux(fabrique, duo)
    return duo


def parametres(cx: psycopg.Connection[Any], kind: str, personne: UUID) -> Any:
    [ligne_id] = [
        ligne
        for (ligne,) in cx.execute(
            "select id from public.push_outbox where kind = %s and person_id = %s", (kind, personne)
        ).fetchall()
    ]
    return valeur(cx, "select public.push_parametres(%s)", ligne_id)


def connexion(
    cx: psycopg.Connection[Any],
    foyers: Foyers,
    par: UUID | None,
    *,
    usage: str = "joint",
    jusqu_au: str = "2027-03-01 12:00:00+01",
    etat: str = "connected",
) -> UUID:
    identifiant = uuid4()
    cx.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, valid_until, revoked_at)"
        " values (%s, %s, %s, %s, 'Banque d''exemple', 'FR', %s, %s,"
        " case when %s = 'revoked' then now() end)",
        (identifiant, foyers.a, par, usage, etat, jusqu_au, etat),
    )
    return identifiant


def lecture(
    cx: psycopg.Connection[Any], connexion: UUID, genre: str, finie_le: str, *, issue: str = "ok"
) -> UUID:
    identifiant = uuid4()
    cx.execute(
        "insert into public.budget_bank_read (id, connection_id, kind, with_psu, outcome, started_at,"
        " finished_at) values (%s, %s, %s, false, %s, %s::timestamptz - interval '5 minutes', %s)",
        (identifiant, connexion, genre, issue, finie_le, finie_le),
    )
    return identifiant


def operation(
    cx: psycopg.Connection[Any], foyers: Foyers, *, titulaire: UUID | None = None, etat: str = "to_tell"
) -> UUID:
    """Une dépense du joint (du perso de `titulaire`) du 13 novembre, dans l'état dit."""
    identifiant = uuid4()
    cx.execute(
        "insert into public.budget_operation (id, household_id, scope, owner_person_id, op_date,"
        " amount_cents, label, dedupe_key, state) values (%s, %s, %s, %s, '2026-11-13', -1250, 'CB', %s, %s)",
        (identifiant, foyers.a, "personal" if titulaire else "household", titulaire, uuid4().bytes * 2, etat),
    )
    return identifiant


def apres_le_classement(
    cx: psycopg.Connection[Any], foyers: Foyers, lu: UUID, genre: str, instant: str
) -> None:
    cx.execute(APRES_CLASSEMENT, (foyers.a, lu, genre, instant))


@pytest.mark.parametrize("kind", [A_CONFIRMER, A_RANGER, ACCES, POINT, PROPOSITION])
def test_chaque_notification_est_inscrite_avec_la_condition_de_son_registre(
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


# ── C11a : la part à confirmer ──────────────────────────────────────────────


def test_quand_sam_pose_le_budget_lea_seule_doit_confirmer_sa_part(
    abonnes_en_brouillon: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    version = pose_le_budget(abonnes_en_brouillon)

    assert lignes(essai, A_CONFIRMER, abonnes_en_brouillon.lea) == [
        f"{abonnes_en_brouillon.place_lea}:{version}"
    ]
    assert lignes(essai, A_CONFIRMER, abonnes_en_brouillon.sam) == []
    assert (
        duree_de_vie(essai, A_CONFIRMER, abonnes_en_brouillon.lea)
        == DEFINITIONS[TypeDePush(A_CONFIRMER)].ttl_s
    )
    assert parametres(essai, A_CONFIRMER, abonnes_en_brouillon.lea) == {"prenom": "Sam"}


def test_la_part_confirmee_avant_l_envoi_n_est_plus_a_confirmer(
    abonnes_en_brouillon: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    version = pose_le_budget(abonnes_en_brouillon)
    assert vaut_encore(essai, A_CONFIRMER, abonnes_en_brouillon.lea, "2026-11-15 10:05:00+01") is True

    assert appelle_a(abonnes_en_brouillon.lea, "2026-11-15 10:10:00+01", ACCEPTE, version)["status"] == "ok"

    assert vaut_encore(essai, A_CONFIRMER, abonnes_en_brouillon.lea, "2026-11-15 10:15:00+01") is False


def test_une_place_sans_personne_n_a_rien_a_confirmer(
    abonnes_en_brouillon: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    essai.execute("select set_config('popote.budget_accord', 'on', true)")
    essai.execute(
        "update public.budget_seat set person_id = null where id = %s", (abonnes_en_brouillon.place_lea,)
    )
    essai.execute(
        "update public.budget_plan set state = 'posed', posed_at = now(), author_id = %s"
        " where household_id = %s",
        (abonnes_en_brouillon.sam, abonnes_en_brouillon.a),
    )

    assert essai.execute(
        "select count(*) from public.push_outbox where kind = %s and person_id in (%s, %s)",
        (A_CONFIRMER, abonnes_en_brouillon.sam, abonnes_en_brouillon.lea),
    ).fetchone() == (0,)


def test_un_budget_deja_pose_qui_change_ne_redemande_pas_la_part(
    abonnes_en_brouillon: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    version = pose_le_budget(abonnes_en_brouillon)
    essai.execute(
        "update public.budget_plan set draft_theme = 3 where household_id = %s", (abonnes_en_brouillon.a,)
    )

    assert lignes(essai, A_CONFIRMER, abonnes_en_brouillon.lea) == [
        f"{abonnes_en_brouillon.place_lea}:{version}"
    ]


def test_un_budget_repose_apres_une_pause_redemande_la_part(
    abonnes_en_brouillon: Foyers,
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    premiere = pose_le_budget(abonnes_en_brouillon)
    for requete in (
        "update public.budget_plan set state = 'paused' where household_id = %s",
        "update public.budget_plan set state = 'drafting', version = version + 1 where household_id = %s",
        "update public.budget_plan set state = 'posed' where household_id = %s",
    ):
        essai.execute(requete, (abonnes_en_brouillon.a,))

    assert lignes(essai, A_CONFIRMER, abonnes_en_brouillon.lea) == sorted(
        [f"{abonnes_en_brouillon.place_lea}:{premiere}", f"{abonnes_en_brouillon.place_lea}:{premiere + 1}"]
    )


# ── C11e : les opérations à ranger, après la lecture du soir ────────────────


def test_la_lecture_du_soir_du_joint_previent_chaque_membre_qui_a_de_quoi_ranger(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    for _ in range(4):
        operation(essai, abonnes)

    apres_le_classement(essai, abonnes, lecture(essai, joint, "evening", "2026-11-13 21:10:00+01"), "evening",
                        "2026-11-13 21:10:00+01")  # fmt: skip

    assert lignes(essai, A_RANGER, abonnes.sam) == [f"{abonnes.sam}:2026-11-13"]
    assert lignes(essai, A_RANGER, abonnes.lea) == [f"{abonnes.lea}:2026-11-13"]
    assert duree_de_vie(essai, A_RANGER, abonnes.lea) == DEFINITIONS[TypeDePush(A_RANGER)].ttl_s
    assert parametres(essai, A_RANGER, abonnes.lea) == {}


def test_la_lecture_du_perso_de_sam_ne_previent_que_sam(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    perso = connexion(essai, abonnes, abonnes.sam, usage="personal")
    operation(essai, abonnes, titulaire=abonnes.sam)
    operation(essai, abonnes)

    apres_le_classement(essai, abonnes, lecture(essai, perso, "evening", "2026-11-13 21:10:00+01"), "evening",
                        "2026-11-13 21:10:00+01")  # fmt: skip

    assert lignes(essai, A_RANGER, abonnes.sam) == [f"{abonnes.sam}:2026-11-13"]
    assert lignes(essai, A_RANGER, abonnes.lea) == []


def test_le_perso_de_l_autre_ne_compte_jamais(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    operation(essai, abonnes, titulaire=abonnes.lea)
    operation(essai, abonnes, titulaire=abonnes.lea)

    apres_le_classement(essai, abonnes, lecture(essai, joint, "evening", "2026-11-13 21:10:00+01"), "evening",
                        "2026-11-13 21:10:00+01")  # fmt: skip

    assert lignes(essai, A_RANGER, abonnes.lea) == [f"{abonnes.lea}:2026-11-13"]
    assert lignes(essai, A_RANGER, abonnes.sam) == []


@pytest.mark.parametrize("etat", ["history", "validated"])
def test_rien_a_ranger_ne_previent_personne(
    etat: str,
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    operation(essai, abonnes, etat=etat)

    apres_le_classement(essai, abonnes, lecture(essai, joint, "evening", "2026-11-13 21:10:00+01"), "evening",
                        "2026-11-13 21:10:00+01")  # fmt: skip

    assert lignes(essai, A_RANGER, abonnes.sam) == []


@pytest.mark.parametrize(
    ("genre", "instant", "issue"),
    [
        ("morning", "2026-11-13 07:10:00+01", "ok"),
        ("user", "2026-11-13 21:30:00+01", "ok"),
        ("retry", "2026-11-13 08:30:00+01", "ok"),
        ("evening", "2026-11-13 21:10:00+01", "failed"),
    ],
    ids=["matin", "actualiser", "reprise_du_matin", "soir_echoue"],
)
def test_hors_d_une_lecture_du_soir_reussie_rien_n_est_a_ranger(
    genre: str,
    instant: str,
    issue: str,
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    operation(essai, abonnes)

    apres_le_classement(essai, abonnes, lecture(essai, joint, genre, instant, issue=issue), genre, instant)

    assert lignes(essai, A_RANGER, abonnes.sam) == []


def test_la_reprise_d_apres_minuit_compte_pour_le_soir_d_avant(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    operation(essai, abonnes)

    apres_le_classement(essai, abonnes, lecture(essai, joint, "retry", "2026-11-14 00:30:00+01"), "retry",
                        "2026-11-14 00:30:00+01")  # fmt: skip

    assert lignes(essai, A_RANGER, abonnes.sam) == [f"{abonnes.sam}:2026-11-13"]


def test_une_operation_rangee_avant_l_envoi_fait_tomber_la_notification(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    seule = operation(essai, abonnes)
    apres_le_classement(essai, abonnes, lecture(essai, joint, "evening", "2026-11-13 21:10:00+01"), "evening",
                        "2026-11-13 21:10:00+01")  # fmt: skip
    assert vaut_encore(essai, A_RANGER, abonnes.lea, "2026-11-13 21:15:00+01") is True

    essai.execute("update public.budget_operation set state = 'validated' where id = %s", (seule,))

    assert vaut_encore(essai, A_RANGER, abonnes.lea, "2026-11-13 21:20:00+01") is False


def test_le_debit_du_perso_qui_attend_son_credit_n_est_pas_encore_a_ranger(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    perso = connexion(essai, abonnes, abonnes.sam, usage="personal")
    debit = operation(essai, abonnes, titulaire=abonnes.sam)
    essai.execute("update public.budget_operation set link_state = 'waiting_credit' where id = %s", (debit,))
    essai.execute("select set_config('popote.maintenant', '2026-11-13 21:10:00+01', true)")

    apres_le_classement(essai, abonnes, lecture(essai, perso, "evening", "2026-11-13 21:10:00+01"), "evening",
                        "2026-11-13 21:10:00+01")  # fmt: skip

    assert lignes(essai, A_RANGER, abonnes.sam) == []


def test_le_crochet_suit_le_classement_de_chaque_lecture(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    nouvelle = operation(essai, abonnes)
    lu = lecture(essai, joint, "evening", "2026-11-13 21:10:00+01")
    essai.execute("select set_config('popote.maintenant', '2026-11-13 21:10:00+01', true)")

    essai.execute("select private.budget_apres_une_lecture(%s, %s, %s)", (abonnes.a, lu, [nouvelle]))

    assert lignes(essai, A_RANGER, abonnes.sam) == [f"{abonnes.sam}:2026-11-13"]


# ── C11f : l'accès à la banque à renouveler ─────────────────────────────────


@pytest.mark.parametrize(
    ("instant", "cle"),
    [("2026-12-02 09:00:00+01", "7j"), ("2026-12-09 09:00:00+01", "0j")],
    ids=["sept_jours_avant", "le_jour_meme"],
)
def test_celui_qui_a_donne_l_accord_est_prevenu_sept_jours_avant_et_le_jour_meme(
    instant: str,
    cle: str,
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam, jusqu_au="2026-12-09 15:00:00+01")

    valeur(essai, RAPPEL_ACCES, instant)

    assert lignes(essai, ACCES, abonnes.sam) == [f"{joint}:{cle}"]
    assert lignes(essai, ACCES, abonnes.lea) == []
    assert duree_de_vie(essai, ACCES, abonnes.sam) == DEFINITIONS[TypeDePush(ACCES)].ttl_s


@pytest.mark.parametrize(
    "instant",
    ["2026-12-02 08:00:00+01", "2026-12-02 10:00:00+01", "2026-12-03 09:00:00+01", "2026-12-10 09:00:00+01"],
    ids=["huit_heures", "dix_heures", "six_jours_avant", "le_lendemain"],
)
def test_hors_de_ces_deux_matins_personne_n_est_prevenu(
    instant: str,
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    connexion(essai, abonnes, abonnes.sam, jusqu_au="2026-12-09 15:00:00+01")

    valeur(essai, RAPPEL_ACCES, instant)

    assert lignes(essai, ACCES, abonnes.sam) == []


def test_un_accord_perso_ne_previent_que_son_titulaire_et_chaque_accord_a_sa_ligne(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    perso = connexion(essai, abonnes, abonnes.lea, usage="personal", jusqu_au="2026-12-09 15:00:00+01")
    joint = connexion(essai, abonnes, abonnes.lea, jusqu_au="2026-12-09 18:00:00+01")

    valeur(essai, RAPPEL_ACCES, "2026-12-02 09:00:00+01")

    assert lignes(essai, ACCES, abonnes.lea) == sorted([f"{perso}:7j", f"{joint}:7j"])
    assert lignes(essai, ACCES, abonnes.sam) == []


@pytest.mark.parametrize("etat", ["revoked", "expired", "choosing_account"])
def test_un_accord_qui_ne_vit_plus_ne_previent_personne(
    etat: str,
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    connexion(essai, abonnes, abonnes.sam, jusqu_au="2026-12-09 15:00:00+01", etat=etat)

    valeur(essai, RAPPEL_ACCES, "2026-12-02 09:00:00+01")

    assert lignes(essai, ACCES, abonnes.sam) == []


def test_un_accord_sans_donneur_ne_previent_personne(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    connexion(essai, abonnes, None, jusqu_au="2026-12-09 15:00:00+01")

    assert valeur(essai, RAPPEL_ACCES, "2026-12-02 09:00:00+01") == 0


def test_l_accord_renouvele_avant_l_envoi_fait_tomber_la_notification(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam, jusqu_au="2026-12-09 15:00:00+01")
    valeur(essai, RAPPEL_ACCES, "2026-12-02 09:00:00+01")
    assert vaut_encore(essai, ACCES, abonnes.sam, "2026-12-02 09:05:00+01") is True

    essai.execute(
        "update public.budget_bank_connection set valid_until = valid_until + interval '90 days'"
        " where id = %s",
        (joint,),
    )

    assert vaut_encore(essai, ACCES, abonnes.sam, "2026-12-02 09:10:00+01") is False


# ── C11g : le point du mois ─────────────────────────────────────────────────


def test_sans_banque_le_point_du_mois_est_a_faire_des_le_1er_a_minuit(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    valeur(essai, RAPPEL_POINT, "2026-12-01 00:30:00+01")

    assert lignes(essai, POINT, abonnes.sam) == [f"{abonnes.a}:2026-11"]
    assert lignes(essai, POINT, abonnes.lea) == [f"{abonnes.a}:2026-11"]
    assert duree_de_vie(essai, POINT, abonnes.lea) == DEFINITIONS[TypeDePush(POINT)].ttl_s


def test_avec_la_banque_le_point_attend_la_lecture_du_matin(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    joint = connexion(essai, abonnes, abonnes.sam)
    valeur(essai, RAPPEL_POINT, "2026-12-01 07:30:00+01")
    assert lignes(essai, POINT, abonnes.sam) == []

    lecture(essai, joint, "morning", "2026-12-01 07:10:00+01")
    valeur(essai, RAPPEL_POINT, "2026-12-01 07:30:00+01")

    assert lignes(essai, POINT, abonnes.sam) == [f"{abonnes.a}:2026-11"]


def test_sans_lecture_du_matin_le_point_est_a_faire_a_midi(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    connexion(essai, abonnes, abonnes.sam)

    valeur(essai, RAPPEL_POINT, "2026-12-01 12:30:00+01")

    assert lignes(essai, POINT, abonnes.lea) == [f"{abonnes.a}:2026-11"]


@pytest.mark.parametrize(
    "instant", ["2026-12-02 00:30:00+01", "2026-11-01 12:30:00+01"], ids=["le_2", "avant_les_virements"]
)
def test_hors_du_1er_ou_avant_le_premier_mois_il_n_y_a_pas_de_point(
    instant: str,
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    valeur(essai, RAPPEL_POINT, instant)

    assert lignes(essai, POINT, abonnes.sam) == []


def test_un_point_valide_n_est_plus_a_faire(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    valeur(essai, RAPPEL_POINT, "2026-12-01 00:30:00+01")
    assert vaut_encore(essai, POINT, abonnes.sam, "2026-12-01 08:00:00+01") is True

    essai.execute(
        "insert into public.budget_review"
        " (household_id, month, opened_at, validated_at, validated_by_seat_id)"
        " values (%s, '2026-11-01', now(), now(), %s)",
        (abonnes.a, abonnes.place_lea),
    )

    assert vaut_encore(essai, POINT, abonnes.sam, "2026-12-01 08:05:00+01") is False
    valeur(essai, RAPPEL_POINT, "2026-12-01 00:30:00+01")
    assert lignes(essai, POINT, abonnes.sam) == [f"{abonnes.a}:2026-11"]


# ── C11i : la proposition de l'autre ────────────────────────────────────────


def test_la_proposition_de_lea_previent_sam_et_dit_son_prenom(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    resultat = appelle_a(
        abonnes.lea, VENDREDI_13, PROPOSITION_DE_REVENU, abonnes.place_lea, version_du_plan(abonnes)
    )
    assert resultat["proposal_id"] is not None

    assert lignes(essai, PROPOSITION, abonnes.sam) == [f"{abonnes.place_sam}:{resultat['proposal_id']}"]
    assert lignes(essai, PROPOSITION, abonnes.lea) == []
    assert duree_de_vie(essai, PROPOSITION, abonnes.sam) == DEFINITIONS[TypeDePush(PROPOSITION)].ttl_s
    assert parametres(essai, PROPOSITION, abonnes.sam) == {"prenom": "Léa"}


def test_une_charge_de_sa_propre_place_ne_previent_personne(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    resultat = appelle_a(
        abonnes.sam, VENDREDI_13,
        "select public.budget_pose_une_charge(%s, 'seat', %s, 'Cinéma', null, 4::smallint, 1500, 'month',"
        " null, 'post')",
        uuid4(), abonnes.place_sam,
    )  # fmt: skip
    assert resultat["status"] == "ok", resultat

    assert lignes(essai, PROPOSITION, abonnes.lea) == []
    assert lignes(essai, PROPOSITION, abonnes.sam) == []


def test_deux_propositions_ouvertes_ensemble_font_deux_lignes(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    essai.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'plan', %s, 1, '[]'), (%s, 'leftover', %s, 1, '[]')",
        (abonnes.a, abonnes.place_sam, abonnes.a, abonnes.place_sam),
    )

    assert len(lignes(essai, PROPOSITION, abonnes.lea)) == 2
    assert lignes(essai, PROPOSITION, abonnes.sam) == []


def test_une_proposition_retiree_avant_l_envoi_fait_tomber_la_notification(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    [(proposition,)] = essai.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'review', %s, 1, '[]') returning id",
        (abonnes.a, abonnes.place_sam),
    ).fetchall()
    assert vaut_encore(essai, PROPOSITION, abonnes.lea, VENDREDI_13) is True

    essai.execute(
        "update public.budget_proposal set state = 'withdrawn', answered_at = now() where id = %s",
        (proposition,),
    )

    assert vaut_encore(essai, PROPOSITION, abonnes.lea, VENDREDI_13) is False


def test_une_proposition_n_a_personne_a_prevenir_quand_l_autre_place_est_vide(
    abonnes: Foyers,  # noqa: F811
    essai: psycopg.Connection[Any],  # noqa: F811
) -> None:
    essai.execute("select set_config('popote.budget_accord', 'on', true)")
    essai.execute("update public.budget_seat set person_id = null where id = %s", (abonnes.place_lea,))

    essai.execute(
        "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
        " values (%s, 'plan', %s, 1, '[]')",
        (abonnes.a, abonnes.place_sam),
    )

    assert lignes(essai, PROPOSITION, abonnes.lea) == []


def test_l_acces_et_le_point_sont_planifies_quand_pg_cron_est_la(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    if admin.execute("select 1 from pg_extension where extname = 'pg_cron'").fetchone() is None:
        pytest.skip("pg_cron absent : la migration passe sans planifier, et le dit en avertissement")

    jobs = admin.execute(
        "select jobname, schedule, command, active from cron.job"
        " where jobname in ('budget-acces-banque-a-renouveler', 'budget-point-du-mois') order by jobname"
    ).fetchall()

    assert jobs == [
        (
            "budget-acces-banque-a-renouveler",
            "0 * * * *",
            "select private.budget_rappel_acces_banque()",
            True,
        ),
        ("budget-point-du-mois", "30 * * * *", "select private.budget_rappel_point_du_mois()", True),
    ]
