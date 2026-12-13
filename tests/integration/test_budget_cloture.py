"""La clôture du mois et le coussin (migration 0165) : arrondi, trop-versé, registre. Données inventées."""

from typing import Any
from uuid import uuid4

import pytest
from _budget_foyers import Foyers, comme
from _budget_mois import LE_29_A_ZERO_HEURE, admin_a, ouvre, pose_et_accepte, prepare, transferts
from psycopg import errors

pytestmark = pytest.mark.integration

DECEMBRE = "2026-12-01"
JANVIER = "2027-01-01"
LE_29_DECEMBRE = "2026-12-29 00:00:00+01"
LE_1ER_JANVIER = "2027-01-01 00:00:00+01"
LE_31_DECEMBRE = "2026-12-31 23:59:59+01"


def cloture(duo: Foyers, mois: str, instant: str) -> None:
    with admin_a(duo, instant) as curseur:
        curseur.execute("select private.budget_clot_le_mois(%s, %s, %s)", (duo.a, mois, instant))


def coussin(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select month::text, kind, delta_cents from public.budget_cushion"
        " where household_id = %s order by month, kind",
        (duo.a,),
    ).fetchall()


def decembre_prepare(duo: Foyers) -> None:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)


def recoit(duo: Foyers, place: Any, montant: int) -> None:
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute("select private.budget_autorise('reception', true)")
        curseur.execute(
            "update public.budget_transfer set received_cents = %s, received_on = '2026-12-02'"
            " where seat_id = %s",
            (montant, place),
        )


def test_le_mois_se_clot_a_minuit_et_l_ecart_d_arrondi_entre_au_coussin(duo: Foyers) -> None:
    decembre_prepare(duo)
    cloture(duo, DECEMBRE, LE_31_DECEMBRE)
    assert coussin(duo) == []
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    # 691 € + 372 € = 1 063 € versés pour 1 062,40 € : 0,60 € vont au coussin.
    assert coussin(duo) == [("2026-12-01", "rounding", 60)]
    assert duo.admin.execute(
        "select closed_at is not null from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (True,)


def test_clore_deux_fois_n_ecrit_rien_de_plus_et_ne_touche_a_aucun_virement(duo: Foyers) -> None:
    decembre_prepare(duo)
    avant = transferts(duo, DECEMBRE)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    ferme = duo.admin.execute(
        "select closed_at from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone()
    cloture(duo, DECEMBRE, "2027-01-05 10:00:00+01")
    assert (
        duo.admin.execute(
            "select closed_at from public.budget_month where household_id = %s", (duo.a,)
        ).fetchone()
        == ferme
    )
    assert coussin(duo) == [("2026-12-01", "rounding", 60)]
    assert transferts(duo, DECEMBRE) == avant


def test_le_virement_verse_en_trop_entre_au_coussin(duo: Foyers) -> None:
    decembre_prepare(duo)
    recoit(duo, duo.place_lea, 40000)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    assert coussin(duo) == [("2026-12-01", "overpayment", 2800), ("2026-12-01", "rounding", 60)]


def test_un_virement_pas_encore_recu_ne_donne_rien(duo: Foyers) -> None:
    decembre_prepare(duo)
    recoit(duo, duo.place_lea, 10000)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    assert [ligne[1] for ligne in coussin(duo)] == ["rounding"]


def test_le_mois_du_mois_de_l_echeance_compte_son_manque_dans_l_arrondi(duo: Foyers) -> None:
    decembre_prepare(duo)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    cloture(duo, JANVIER, "2027-02-01 00:00:00+01")
    # Janvier : parts 1 063 € et manque 80 € pour 1 062,40 € de lignes et 80 € de manque : 0,60 €.
    # Décembre, resté ouvert, se clôt aussi.
    assert coussin(duo) == [("2026-12-01", "rounding", 60), ("2027-01-01", "rounding", 60)]


def test_l_ouverture_du_mois_suivant_clot_le_precedent(duo: Foyers) -> None:
    decembre_prepare(duo)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert ouvre(duo, DECEMBRE, "2026-12-01 00:00:00+01") is not None
    assert duo.admin.execute(
        "select count(*) from public.budget_cushion where household_id = %s", (duo.a,)
    ).fetchone() == (0,)
    ouvre(duo, JANVIER, LE_1ER_JANVIER)
    assert coussin(duo) == [("2026-12-01", "rounding", 60)]
    assert duo.admin.execute(
        "select month::text, closed_at is not null from public.budget_month"
        " where household_id = %s order by month",
        (duo.a,),
    ).fetchall() == [("2026-12-01", True), ("2027-01-01", False)]


def test_un_mois_sans_virement_se_clot_sans_coussin(duo: Foyers) -> None:
    pose_et_accepte(duo)
    ouvre(duo, "2026-11-01", "2026-11-16 10:00:00+01")
    cloture(duo, "2026-11-01", "2026-12-01 00:00:00+01")
    assert coussin(duo) == []
    assert duo.admin.execute(
        "select closed_at is not null from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (True,)


def test_un_mois_inconnu_ne_se_clot_pas(duo: Foyers) -> None:
    pose_et_accepte(duo)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (0,)


# ── le registre ───────────────────────────────────────────────────────────────────────────────────


NOVEMBRE = "2026-11-01"


def ecrit(
    duo: Foyers, kind: str, delta: int, mois: str = NOVEMBRE, *, garde: bool = False, ref: Any = None
) -> None:
    with comme(duo.admin, None, garde=garde) as curseur:
        curseur.execute(
            "insert into public.budget_cushion (household_id, month, kind, delta_cents, ref)"
            " values (%s, %s, %s, %s, %s)",
            (duo.a, mois, kind, delta, ref),
        )


def novembre_ouvert(duo: Foyers) -> None:
    pose_et_accepte(duo)
    ouvre(duo, NOVEMBRE, "2026-11-16 10:00:00+01")


def test_le_coussin_ne_devient_jamais_negatif(duo: Foyers) -> None:
    novembre_ouvert(duo)
    ecrit(duo, "leftover", 500, garde=True)
    ecrit(duo, "drawn", -500, garde=True)
    with pytest.raises(errors.CheckViolation, match="coussin_insuffisant"):
        ecrit(duo, "drawn", -1)


@pytest.mark.parametrize(("kind", "delta"), [("drawn", 100), ("leftover", -1), ("leftover", 0), ("drawn", 0)])
def test_chaque_type_a_son_sens_et_aucune_ligne_n_est_nulle(duo: Foyers, kind: str, delta: int) -> None:
    novembre_ouvert(duo)
    with pytest.raises(errors.CheckViolation):
        ecrit(duo, kind, delta)


def test_le_registre_ne_se_reecrit_pas(duo: Foyers) -> None:
    decembre_prepare(duo)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    with pytest.raises(errors.CheckViolation, match="coussin_registre"), comme(duo.admin, None) as curseur:
        curseur.execute("update public.budget_cushion set delta_cents = 1 where household_id = %s", (duo.a,))


def test_le_registre_ne_porte_que_des_mois_connus_et_clos_pour_l_arrondi_et_le_trop_verse(
    duo: Foyers,
) -> None:
    novembre_ouvert(duo)
    with pytest.raises(errors.CheckViolation, match="coussin_sans_mois"):
        ecrit(duo, "leftover", 10, "2030-01-01")
    for kind in ("rounding", "overpayment"):
        with pytest.raises(errors.CheckViolation, match="coussin_mois_non_clos"):
            ecrit(duo, kind, 10)


def test_un_mois_n_a_qu_un_arrondi_et_un_trop_verse(duo: Foyers) -> None:
    decembre_prepare(duo)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    with pytest.raises(errors.UniqueViolation):
        ecrit(duo, "rounding", 10, DECEMBRE)
    ecrit(duo, "overpayment", 10, DECEMBRE, garde=True)
    with pytest.raises(errors.UniqueViolation):
        ecrit(duo, "overpayment", 5, DECEMBRE)


def test_une_ecriture_rejouee_avec_la_meme_cle_ne_s_ecrit_qu_une_fois(duo: Foyers) -> None:
    novembre_ouvert(duo)
    cle = uuid4()
    ecrit(duo, "leftover", 10, garde=True, ref=cle)
    with pytest.raises(errors.UniqueViolation):
        ecrit(duo, "leftover", 10, ref=cle)
    ecrit(duo, "leftover", 10, garde=True, ref=uuid4())
    ecrit(duo, "leftover", 10, garde=True)
    ecrit(duo, "leftover", 10, garde=True)


def test_closed_at_ne_s_ecrit_qu_une_fois(duo: Foyers) -> None:
    decembre_prepare(duo)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    with pytest.raises(errors.CheckViolation, match="mois_clos_fige"), comme(duo.admin, None) as curseur:
        curseur.execute("update public.budget_month set closed_at = now() where household_id = %s", (duo.a,))


def test_le_foyer_lit_son_coussin_et_rien_d_un_autre_et_ne_l_ecrit_pas(duo: Foyers, fabrique: Any) -> None:
    decembre_prepare(duo)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    autre = fabrique.personne(fabrique.foyer()).id
    with comme(duo.admin, duo.lea, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_cushion").fetchone() == (1,)
    with comme(duo.admin, autre, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_cushion").fetchone() == (0,)
    for role in ("authenticated", "service_role"):
        with pytest.raises(errors.InsufficientPrivilege), comme(duo.admin, duo.sam, role=role) as curseur:
            curseur.execute("delete from public.budget_cushion")


def test_l_export_de_la_personne_rend_le_coussin_de_son_foyer(duo: Foyers) -> None:
    decembre_prepare(duo)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    with comme(duo.admin, duo.lea, role="authenticated") as curseur:
        ligne = curseur.execute("select public.export_my_data()").fetchone()
    assert ligne is not None
    assert [(c["kind"], c["delta_cents"]) for c in ligne[0]["budget_cushions"]] == [("rounding", 60)]


def test_les_mois_sautes_se_closent_tous_a_la_prochaine_cloture(duo: Foyers) -> None:
    decembre_prepare(duo)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    cloture(duo, JANVIER, "2027-02-01 00:00:00+01")
    assert [(m, k) for m, k, _ in coussin(duo)] == [("2026-12-01", "rounding"), ("2027-01-01", "rounding")]
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s and closed_at is null", (duo.a,)
    ).fetchone() == (0,)


def test_en_ete_le_mois_se_clot_a_minuit_heure_de_paris(duo: Foyers) -> None:
    pose_et_accepte(duo, "2027-06-10 10:00:00+02", "2027-06-12 10:00:00+02")
    prepare(duo, "2027-07-01", "2027-06-29 00:00:00+02")
    cloture(duo, "2027-07-01", "2027-07-31 23:59:59+02")
    assert coussin(duo) == []
    cloture(duo, "2027-07-01", "2027-08-01 00:00:00+02")
    assert coussin(duo) == [("2027-07-01", "rounding", 60)]


def test_un_trop_verse_et_un_moins_verse_dans_le_meme_mois_ne_se_compensent_pas(duo: Foyers) -> None:
    decembre_prepare(duo)
    recoit(duo, duo.place_lea, 40000)
    recoit(duo, duo.place_sam, 60000)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    assert ("2026-12-01", "overpayment", 2800) in coussin(duo)


def test_le_coussin_d_un_autre_foyer_ne_compte_pas_dans_la_garde_du_negatif(
    duo: Foyers, fabrique: Any
) -> None:
    novembre_ouvert(duo)
    autre = fabrique.foyer()
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute("set local session_replication_role = replica")
        curseur.execute(
            "insert into public.budget_cushion (household_id, month, kind, delta_cents)"
            " values (%s, '2026-11-01', 'leftover', 9999)",
            (autre,),
        )
    with pytest.raises(errors.CheckViolation, match="coussin_insuffisant"):
        ecrit(duo, "drawn", -1)


def test_une_reception_corrigee_apres_la_cloture_ne_defait_pas_le_trop_verse_du_coussin(duo: Foyers) -> None:
    decembre_prepare(duo)
    recoit(duo, duo.place_lea, 40000)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    with pytest.raises(errors.CheckViolation, match="mois_clos_fige"):
        recoit(duo, duo.place_lea, 37200)
    recoit(duo, duo.place_sam, 30000)


def test_un_virement_d_un_mois_clos_ne_change_plus_de_montant(duo: Foyers) -> None:
    decembre_prepare(duo)
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    with pytest.raises(errors.CheckViolation, match="mois_clos_fige"), comme(duo.admin, None) as curseur:
        curseur.execute("select private.budget_autorise('virement', true)")
        curseur.execute(
            "update public.budget_transfer set advances_cents = 100, amount_cents = 37100 where seat_id = %s",
            (duo.place_lea,),
        )


def test_un_mois_clos_ne_se_prepare_plus(duo: Foyers) -> None:
    pose_et_accepte(duo)
    ouvre(duo, DECEMBRE, "2026-12-03 10:00:00+01")
    cloture(duo, DECEMBRE, LE_1ER_JANVIER)
    assert prepare(duo, DECEMBRE, "2027-01-02 10:00:00+01") is None


def test_une_ligne_d_un_mois_prepare_ne_change_plus_de_manque(duo: Foyers) -> None:
    decembre_prepare(duo)
    with pytest.raises(errors.CheckViolation, match="ligne_figee"), comme(duo.admin, None) as curseur:
        curseur.execute(
            "update public.budget_month_line set topup_cents = 7"
            " where month_id in (select id from public.budget_month where household_id = %s)",
            (duo.a,),
        )


def test_seul_select_est_accorde_sur_le_coussin_aux_roles_applicatifs(duo: Foyers) -> None:
    lignes = duo.admin.execute(
        """select r.rolname, p.privilege,
                  has_table_privilege(r.oid, 'public.budget_cushion'::regclass, p.privilege)
             from pg_roles r cross join (values ('select'), ('insert'), ('update'), ('delete'), ('truncate'),
                                                ('references'), ('trigger')) as p (privilege)
            where r.rolname in ('authenticated', 'service_role', 'popote_api', 'popote_internal', 'anon')"""
    ).fetchall()
    assert {(role, droit) for role, droit, accorde in lignes if accorde} == {("authenticated", "select")}
