"""Le plan du Budget (migration 0157) : machine d'états, version, dates figées."""

import pytest
from _budget_foyers import CHANGE_L_ETAT, Foyers, change_l_etat, comme, version_du_plan
from _fabrique import Fabrique
from psycopg import errors, sql

pytestmark = pytest.mark.integration


# ── le plan ───────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("de", "vers", "permis"),
    [
        ("drafting", "posed", True),
        ("posed", "paused", True),
        ("paused", "drafting", True),
        ("drafting", "paused", False),
        ("posed", "drafting", False),
        ("paused", "posed", False),
    ],
)
def test_le_plan_ne_suit_que_la_machine_d_etats(foyers: Foyers, de: str, vers: str, permis: bool) -> None:
    chemin = {"drafting": [], "posed": ["posed"], "paused": ["posed", "paused"]}[de]
    for etape in chemin:
        change_l_etat(foyers, etape)
    with comme(foyers.admin, None) as curseur:
        if permis:
            curseur.execute(
                CHANGE_L_ETAT,
                (vers, foyers.a),
            )
        else:
            with pytest.raises(errors.CheckViolation, match="plan_transition_interdite"):
                curseur.execute(
                    CHANGE_L_ETAT,
                    (vers, foyers.a),
                )


def test_un_plan_pose_a_toujours_une_date_de_pose_et_naît_brouillon(foyers: Foyers) -> None:
    with pytest.raises(errors.CheckViolation):
        foyers.admin.execute(
            "update public.budget_plan set state = 'posed' where household_id = %s", (foyers.a,)
        )
    with pytest.raises(errors.CheckViolation, match="plan_etat_initial"):
        foyers.admin.execute(
            "insert into public.budget_plan (household_id, state, posed_at) values (%s, 'posed', now())",
            (foyers.b,),
        )


def test_la_version_du_plan_n_avance_que_de_un_et_ne_recule_jamais(foyers: Foyers) -> None:
    for version in (3, 0):
        with pytest.raises(errors.DatabaseError):
            foyers.admin.execute(
                "update public.budget_plan set version = %s where household_id = %s", (version, foyers.a)
            )
    foyers.admin.execute("update public.budget_plan set version = 2 where household_id = %s", (foyers.a,))
    with pytest.raises(errors.CheckViolation, match="plan_version_interdite"):
        foyers.admin.execute("update public.budget_plan set version = 1 where household_id = %s", (foyers.a,))


def test_changer_la_regle_de_partage_avance_la_version_et_rien_d_autre_ne_le_fait(foyers: Foyers) -> None:
    avant = version_du_plan(foyers)
    foyers.admin.execute(
        "update public.budget_plan set draft_step = 'share', draft_theme = 3 where household_id = %s",
        (foyers.a,),
    )
    assert version_du_plan(foyers) == avant
    foyers.admin.execute(
        "update public.budget_plan set share_rule = 'half' where household_id = %s", (foyers.a,)
    )
    assert version_du_plan(foyers) == avant + 1
    foyers.admin.execute(
        "update public.budget_plan set share_rule = 'half' where household_id = %s", (foyers.a,)
    )
    assert version_du_plan(foyers) == avant + 1


def test_le_foyer_la_date_de_pose_et_le_suivi_se_figent(foyers: Foyers) -> None:
    change_l_etat(foyers, "posed")
    foyers.admin.execute(
        "update public.budget_plan set tracking_from = '2026-12-01' where household_id = %s", (foyers.a,)
    )
    for modification in (
        "household_id = gen_random_uuid()",
        "posed_at = null",
        "posed_at = '2000-01-01'",
        "tracking_from = '2027-01-01'",
        "tracking_from = null",
    ):
        with pytest.raises(errors.DatabaseError):
            foyers.admin.execute(
                sql.SQL("update public.budget_plan set {} where household_id = %s").format(
                    sql.SQL(modification)
                ),
                (foyers.a,),
            )
    foyers.admin.execute(
        "update public.budget_plan set transfers_from = '2027-01-01' where household_id = %s", (foyers.a,)
    )


@pytest.mark.parametrize(
    "colonne",
    [
        "version = 50",
        "accepted_version = 1",
        "posed_at = now()",
        "tracking_from = '2026-12-01'",
        "transfers_from = '2026-12-01'",
    ],
)
def test_un_plan_nait_brouillon_a_sa_premiere_version_et_sans_date(
    foyers: Foyers, fabrique: Fabrique, colonne: str
) -> None:
    nom, valeur = colonne.split(" = ")
    texte = sql.SQL("insert into public.budget_plan (household_id, {}) values (%s, {})").format(
        sql.Identifier(nom), sql.SQL(valeur)
    )
    with pytest.raises(errors.CheckViolation, match="plan_etat_initial"):
        foyers.admin.execute(texte, (fabrique.foyer(),))


def test_la_version_acceptee_est_monotone_et_ne_depasse_pas_la_version_du_plan(foyers: Foyers) -> None:
    foyers.admin.execute(
        "update public.budget_plan set share_rule = 'half' where household_id = %s", (foyers.a,)
    )
    foyers.admin.execute(
        "update public.budget_plan set accepted_version = 2 where household_id = %s", (foyers.a,)
    )
    for valeur in ("null", "1", "3"):
        with pytest.raises(errors.CheckViolation, match="plan_accord_de_version"):
            foyers.admin.execute(
                sql.SQL("update public.budget_plan set accepted_version = {} where household_id = %s").format(
                    sql.SQL(valeur)
                ),
                (foyers.a,),
            )
