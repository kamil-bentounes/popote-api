"""Le mois gelé (migration 0163) : préparation du 29, ouverture du 1er, gardes, lectures."""

import asyncio
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from _budget_foyers import Foyers, appelle, appelle_a, comme, revenus
from _budget_mois import (
    ACCEPTE,
    LE_29_A_ZERO_HEURE,
    NOVEMBRE_15,
    NOVEMBRE_20,
    admin_a,
    ouvre,
    pose_et_accepte,
    pose_le_budget,
    prepare,
    transferts,
)
from _connexions import DSN_ADMIN
from psycopg import errors, sql

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("remplace des fonctions communes et tourne le calendrier de tous les foyers"),
]

REVENU_DE_LEA = (
    "update public.budget_plan_baseline"
    " set snapshot = jsonb_set(snapshot, '{seats,1,income_cents}', %s::text::jsonb) where household_id = %s"
)
AVANT_LE_29 = "2026-11-28 23:59:59+01"
DECEMBRE = "2026-12-01"
JANVIER = "2027-01-01"
LE_29_DECEMBRE = "2026-12-29 00:00:00+01"


def modifie(table: str, affectation: str, suite: str = "") -> sql.Composed:
    return sql.SQL("update public.{} set {} {}").format(
        sql.Identifier(table), sql.SQL(affectation), sql.SQL(suite)
    )


def lignes_du_mois(duo: Foyers, mois: str) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select l.label, l.monthly_cents, l.reserve_cents, l.topup_cents from public.budget_month_line l"
        " join public.budget_month m on m.id = l.month_id"
        " where m.household_id = %s and m.month = %s order by l.label",
        (duo.a, mois),
    ).fetchall()


# ── la préparation du 29 ──────────────────────────────────────────────────────────────────────────


def test_les_virements_de_decembre_se_figent_le_29_novembre_a_zero_heure(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert prepare(duo, DECEMBRE, AVANT_LE_29) is None
    assert transferts(duo, DECEMBRE) == []
    assert prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE) is not None
    ligne = duo.admin.execute(
        "select prepared_at, opened_at, plan_snapshot is not null from public.budget_month"
        " where household_id = %s",
        (duo.a,),
    ).fetchone()
    assert ligne is not None
    assert ligne[1] is None
    assert ligne[2] is True
    assert [(t[0], t[1], t[6]) for t in transferts(duo, DECEMBRE)] == [(1, 69100, 69100), (2, 37200, 37200)]


def test_les_huit_lignes_du_mois_sont_celles_des_charges_a_deux(duo: Foyers) -> None:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    lignes = lignes_du_mois(duo, DECEMBRE)
    assert len(lignes) == 8
    assert sum(ligne[1] for ligne in lignes) == 106240
    assert [ligne[3] for ligne in lignes] == [0] * 8  # décembre n'est pas un mois d'échéance


def test_preparer_deux_fois_ne_change_rien(duo: Foyers) -> None:
    pose_et_accepte(duo)
    premier = prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    avant = duo.admin.execute(
        "select prepared_at from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone()
    assert prepare(duo, DECEMBRE, "2026-11-30 12:00:00+01") == premier
    assert (
        duo.admin.execute(
            "select prepared_at from public.budget_month where household_id = %s", (duo.a,)
        ).fetchone()
        == avant
    )
    assert len(transferts(duo, DECEMBRE)) == 2


@pytest.mark.parametrize(
    ("mois", "avant", "des"),
    [
        ("2027-03-01", "2027-02-27 23:59:59+01", "2027-02-28 00:00:00+01"),
        ("2027-02-01", "2027-01-28 23:59:59+01", "2027-01-29 00:00:00+01"),
        ("2028-03-01", "2028-02-28 23:59:59+01", "2028-02-29 00:00:00+01"),
    ],
)
def test_le_jour_de_preparation_est_le_29_ou_le_dernier_jour_du_mois(
    duo: Foyers, mois: str, avant: str, des: str
) -> None:
    pose_et_accepte(duo)
    assert prepare(duo, mois, avant) is None
    assert prepare(duo, mois, des) is not None


def test_on_ne_prepare_jamais_plus_d_un_mois_a_l_avance(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert prepare(duo, JANVIER, "2026-12-15 10:00:00+01") is None
    assert prepare(duo, JANVIER, "2026-12-28 23:59:59+01") is None
    assert prepare(duo, JANVIER, "2026-12-29 00:00:00+01") is not None


def test_un_changement_du_budget_accepte_avant_le_29_compte_apres_il_vaut_pour_le_mois_suivant(
    duo: Foyers,
) -> None:
    pose_et_accepte(duo)
    with admin_a(duo, "2026-11-28 23:59:00+01") as curseur:
        curseur.execute(REVENU_DE_LEA, ("100000", duo.a))
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [76800, 29600]
    with admin_a(duo, "2026-11-29 00:01:00+01") as curseur:
        curseur.execute(REVENU_DE_LEA, ("260000", duo.a))
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [76800, 29600]
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert [t[1] for t in transferts(duo, JANVIER)] == [53200, 53200]


def test_la_preparation_lit_la_baseline_et_non_le_plan_courant(duo: Foyers) -> None:
    pose_et_accepte(duo)
    revenus(duo, 260000, 0)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [69100, 37200]
    assert duo.admin.execute(
        "select plan_snapshot -> 'seats' -> 1 ->> 'income_cents' from public.budget_month"
        " where household_id = %s",
        (duo.a,),
    ).fetchone() == ("140000",)


def test_le_calcul_du_29_ne_depend_que_du_budget_accepte(fabrique: Any, duo: Foyers) -> None:
    pose_et_accepte(duo)
    autre = fabrique.foyer()
    ancien = duo.a
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    premier = transferts(duo, DECEMBRE)
    assert [ligne[2:6] for ligne in premier] == [(0, 0, 0, 0), (0, 0, 0, 0)]
    assert autre != ancien


def test_une_charge_a_echeance_prise_en_cours_de_cycle_manque_en_janvier(duo: Foyers) -> None:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    janvier = transferts(duo, JANVIER)
    # La copropriété (240 € par trimestre, échéance en janvier) n'est collectée que depuis décembre : 80 €.
    assert [(t[1], t[2], t[6]) for t in janvier] == [(69100, 5200, 74300), (37200, 2800, 40000)]
    assert [ligne[3] for ligne in lignes_du_mois(duo, JANVIER) if ligne[3]] == [8000]
    assert [t[2] for t in transferts(duo, DECEMBRE)] == [0, 0]
    prepare(duo, "2027-04-01", "2027-03-29 00:00:00+01")
    assert [t[2] for t in transferts(duo, "2027-04-01")] == [0, 0]


def test_un_virement_de_zero_euro_est_recu_d_office(duo: Foyers) -> None:
    pose_et_accepte(duo)
    with admin_a(duo, NOVEMBRE_20) as curseur:
        curseur.execute(REVENU_DE_LEA, ("0", duo.a))
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    lea = transferts(duo, DECEMBRE)[1]
    assert (lea[1], lea[6]) == (0, 0)
    assert str(lea[8]) == "2026-11-29"
    assert transferts(duo, DECEMBRE)[0][8] is None


# ── quand l'autre arrive ou n'a pas encore dit « D'accord » ───────────────────────────────────────


def test_tant_que_l_autre_n_a_pas_dit_d_accord_aucun_virement_n_est_prepare(duo: Foyers) -> None:
    pose_le_budget(duo)
    assert prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE) is None
    assert transferts(duo, DECEMBRE) == []


def test_un_accord_apres_le_29_prepare_le_premier_mois_tout_de_suite(duo: Foyers) -> None:
    version = pose_le_budget(duo)
    resultat = appelle_a(duo.lea, "2026-11-30 10:00:00+01", ACCEPTE, version)
    assert resultat["transfers_from"] == DECEMBRE
    assert [(t[0], t[1]) for t in transferts(duo, DECEMBRE)] == [(1, 69100), (2, 37200)]


def test_un_accord_avant_le_29_ne_prepare_rien(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert transferts(duo, DECEMBRE) == []


def test_une_pose_apres_le_29_sans_l_autre_prepare_aussi_tout_de_suite(fabrique: Any) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    place = appelle(sam, "select public.budget_pose_une_place(%s, %s)", uuid4(), "Léa")["seat_id"]
    with comme(fabrique.admin, None, accord=True, garde=True) as curseur:
        curseur.execute("update public.budget_seat set income_cents = 140000 where id = %s", (place,))
        curseur.execute(
            "update public.budget_seat set income_cents = 260000 where household_id = %s and slot = 1",
            (foyer,),
        )
    for i in range(3):
        fabrique.admin.execute(
            "insert into public.budget_charge (id, household_id, scope, label, theme, amount_cents, period,"
            " nature, natural_key)"
            " values (gen_random_uuid(), %s, 'shared', %s, 1, 40000, 'month', 'fixed', %s)",
            (foyer, f"Charge {i}", f"c{i}"),
        )
    version = fabrique.admin.execute(
        "select version from public.budget_plan where household_id = %s", (foyer,)
    ).fetchone()
    assert version is not None
    appelle_a(
        sam, "2026-11-30 09:00:00+01", "select public.budget_choisit_le_partage(%s, 'half', null)", version[0]
    )
    version = fabrique.admin.execute(
        "select version from public.budget_plan where household_id = %s", (foyer,)
    ).fetchone()
    assert version is not None
    assert (
        appelle_a(sam, "2026-11-30 09:30:00+01", "select public.budget_valide_le_budget(%s)", version[0])[
            "status"
        ]
        == "ok"
    )
    lignes = fabrique.admin.execute(
        "select s.slot, s.person_id is not null, t.amount_cents from public.budget_transfer t"
        " join public.budget_seat s on s.id = t.seat_id where t.household_id = %s order by s.slot",
        (foyer,),
    ).fetchall()
    assert lignes == [(1, True, 60000), (2, False, 60000)]


# ── les crochets : avances, déductions, report ────────────────────────────────────────────────────


def avec_des_avances(
    duo: Foyers, curseur: psycopg.Cursor[tuple[Any, ...]], par_place: dict[int, int]
) -> None:
    cas = " ".join(f"when {int(slot)} then {int(montant)}::bigint" for slot, montant in par_place.items())
    curseur.execute(
        sql.SQL(
            "create or replace function private.budget_applique_les_avances("
            "p_foyer uuid, p_place uuid, p_mois date)"
            " returns bigint language sql stable set search_path = '' as $$"
            " select case (select slot from public.budget_seat where id = p_place) {} else 0::bigint end $$"
        ).format(sql.SQL(cas))
    )


def test_les_avances_rattachees_baissent_le_virement_prepare(duo: Foyers) -> None:
    pose_et_accepte(duo)
    with admin_a(duo, LE_29_A_ZERO_HEURE, garde=False) as curseur:
        avec_des_avances(duo, curseur, {2: 5000})
        curseur.execute(
            "select private.budget_prepare_les_virements(%s, %s, %s)", (duo.a, DECEMBRE, LE_29_A_ZERO_HEURE)
        )
        lignes = curseur.execute(
            "select s.slot, t.share_cents, t.advances_cents, t.amount_cents from public.budget_transfer t"
            " join public.budget_seat s on s.id = t.seat_id where t.household_id = %s and t.month = %s"
            " order by s.slot",
            (duo.a, DECEMBRE),
        ).fetchall()
    assert lignes == [(1, 69100, 0, 69100), (2, 37200, 5000, 32200)]


def test_une_avance_plus_grande_que_le_virement_le_met_a_zero_et_le_reste_est_reporte(duo: Foyers) -> None:
    pose_et_accepte(duo)
    with admin_a(duo, LE_29_A_ZERO_HEURE, garde=False) as curseur:
        avec_des_avances(duo, curseur, {2: 50000})
        curseur.execute(
            "select private.budget_prepare_les_virements(%s, %s, %s)", (duo.a, DECEMBRE, LE_29_A_ZERO_HEURE)
        )
        curseur.execute(
            "select private.budget_prepare_les_virements(%s, %s, %s)", (duo.a, JANVIER, LE_29_DECEMBRE)
        )
        lignes = curseur.execute(
            "select t.month, t.carry_in_cents, t.amount_cents, t.carry_out_cents, t.received_on is not null"
            " from public.budget_transfer t join public.budget_seat s on s.id = t.seat_id"
            " where t.household_id = %s and s.slot = 2 order by t.month",
            (duo.a,),
        ).fetchall()
    # Décembre : 372 € - 500 € = 0 €, 128 € reportés. Janvier : 372 € + 28 € - 500 € - 128 €, 228 € reportés.
    assert [(str(m), entree, montant, sortie, recu) for m, entree, montant, sortie, recu in lignes] == [
        ("2026-12-01", 0, 0, 12800, True),
        ("2027-01-01", 12800, 0, 22800, True),
    ]


def test_les_deductions_du_reste_sont_consommees_par_la_premiere_preparation(duo: Foyers) -> None:
    pose_et_accepte(duo)
    place = duo.place_sam
    duo.admin.execute(
        "insert into public.budget_transfer_deduction (household_id, seat_id, amount_cents, sign)"
        " values (%s, %s, 3900, 'deduct')",
        (duo.a, place),
    )
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    assert [(t[0], t[3], t[6]) for t in transferts(duo, DECEMBRE)] == [(1, -3900, 65200), (2, 0, 37200)]
    consommee = duo.admin.execute(
        "select consumed_transfer_id is not null from public.budget_transfer_deduction"
        " where household_id = %s",
        (duo.a,),
    ).fetchone()
    assert consommee == (True,)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert [t[3] for t in transferts(duo, JANVIER)] == [0, 0]


# ── l'ouverture du 1er ────────────────────────────────────────────────────────────────────────────


def test_ouvrir_un_mois_rejoue_dix_fois_ne_fait_qu_un_mois(duo: Foyers) -> None:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    identifiants = {ouvre(duo, DECEMBRE, "2026-12-01 00:00:00+01") for _ in range(10)}
    assert len(identifiants) == 1
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (1,)
    assert len(lignes_du_mois(duo, DECEMBRE)) == 8
    assert len(transferts(duo, DECEMBRE)) == 2
    assert (
        duo.admin.execute(
            "select opened_at from public.budget_month where household_id = %s", (duo.a,)
        ).fetchone()
        is not None
    )


def test_l_ouverture_pose_opened_at_une_fois_et_ne_relit_pas_la_baseline(duo: Foyers) -> None:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    ouvre(duo, DECEMBRE, "2026-12-01 00:00:00+01")
    avant = duo.admin.execute(
        "select opened_at, plan_snapshot from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone()
    with admin_a(duo, "2026-12-01 08:00:00+01") as curseur:
        curseur.execute(REVENU_DE_LEA, ("100000", duo.a))
    ouvre(duo, DECEMBRE, "2026-12-01 09:00:00+01")
    assert (
        duo.admin.execute(
            "select opened_at, plan_snapshot from public.budget_month where household_id = %s", (duo.a,)
        ).fetchone()
        == avant
    )
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [69100, 37200]


def test_un_mois_futur_ou_avant_le_suivi_ne_s_ouvre_pas(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert ouvre(duo, DECEMBRE, "2026-11-30 23:59:59+01") is None
    assert ouvre(duo, "2026-10-01", "2026-12-01 00:00:00+01") is None
    assert ouvre(duo, "2026-12-15", "2026-12-01 00:00:00+01") is None
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (0,)


def test_le_mois_du_suivi_s_ouvre_sans_virement(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert ouvre(duo, "2026-11-01", "2026-11-16 10:00:00+01") is not None
    assert len(lignes_du_mois(duo, "2026-11-01")) == 8
    assert transferts(duo, "2026-11-01") == []
    assert duo.admin.execute(
        "select prepared_at is null from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (True,)


def test_si_le_calendrier_a_manque_le_29_l_ouverture_du_1er_prepare_les_virements(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert ouvre(duo, DECEMBRE, "2026-12-03 10:00:00+01") is not None
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [69100, 37200]
    ligne = duo.admin.execute(
        "select prepared_at, opened_at from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone()
    assert ligne is not None
    assert ligne[0] == ligne[1]


def test_un_mois_ouvert_sans_virement_se_prepare_plus_tard_sur_la_baseline_du_moment(duo: Foyers) -> None:
    version = pose_le_budget(duo)
    ouvre(duo, DECEMBRE, "2026-12-03 10:00:00+01")
    assert transferts(duo, DECEMBRE) == []
    assert appelle_a(duo.lea, "2026-12-04 10:00:00+01", ACCEPTE, version)["transfers_from"] == "2027-01-01"
    assert transferts(duo, DECEMBRE) == []


def test_deux_ouvertures_en_meme_temps_ne_font_qu_un_mois(duo: Foyers) -> None:
    pose_et_accepte(duo)

    def une_ouverture() -> object:
        with psycopg.connect(DSN_ADMIN) as cx:
            ligne = cx.execute(
                "select set_config('popote.maintenant', '2026-12-01 00:00:00+01', true), "
                "private.budget_ouvre_le_mois(%s, %s, null)",
                (duo.a, DECEMBRE),
            ).fetchone()
            cx.commit()
        assert ligne is not None
        return ligne[1]

    async def deux() -> list[object]:
        return list(await asyncio.gather(asyncio.to_thread(une_ouverture), asyncio.to_thread(une_ouverture)))

    identifiants = asyncio.run(deux())
    assert identifiants[0] == identifiants[1]
    assert duo.admin.execute(
        "select count(*) from public.budget_month where household_id = %s", (duo.a,)
    ).fetchone() == (1,)
    assert len(transferts(duo, DECEMBRE)) == 2


def test_un_budget_en_pause_ou_non_pose_n_ouvre_rien(duo: Foyers) -> None:
    assert ouvre(duo, "2026-11-01", "2026-11-16 10:00:00+01") is None
    pose_et_accepte(duo)
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    assert ouvre(duo, "2026-11-01", "2026-11-16 10:00:00+01") is None
    assert prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE) is None


# ── le calendrier ─────────────────────────────────────────────────────────────────────────────────


def calendrier(duo: Foyers, instant: str) -> dict[str, int]:
    with admin_a(duo, instant) as curseur:
        ligne = curseur.execute("select private.budget_tourne_le_calendrier(%s)", (instant,)).fetchone()
    assert ligne is not None
    resultat: dict[str, int] = ligne[0]
    return resultat


def test_le_calendrier_prepare_des_le_29_a_zero_heure_ouvre_le_1er_et_se_rattrape(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert calendrier(duo, "2026-11-28 23:59:00+01")["prepared"] == 0
    assert transferts(duo, DECEMBRE) == []
    assert calendrier(duo, "2026-11-29 00:00:00+01") == {
        "prepared": 1,
        "opened": 0,
        "reviews": 0,
        "failed": 0,
    }
    assert len(transferts(duo, DECEMBRE)) == 2
    assert calendrier(duo, "2026-11-29 05:00:00+01")["prepared"] == 0
    assert calendrier(duo, "2026-12-01 03:00:00+01")["opened"] == 1
    assert duo.admin.execute(
        "select opened_at is not null from public.budget_month where household_id = %s and month = %s",
        (duo.a, DECEMBRE),
    ).fetchone() == (True,)
    assert calendrier(duo, "2026-12-01 04:00:00+01")["opened"] == 0


def test_une_heure_manquee_est_reprise_a_la_suivante(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert calendrier(duo, "2026-11-29 07:00:00+01")["prepared"] == 1
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [69100, 37200]


def test_le_calendrier_passe_a_zero_heure_de_paris_et_non_d_utc(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert calendrier(duo, "2026-11-28 22:59:59+00")["prepared"] == 0
    assert calendrier(duo, "2026-11-28 23:00:00+00")["prepared"] == 1
    assert len(transferts(duo, DECEMBRE)) == 2


def test_un_foyer_en_echec_n_arrete_pas_les_autres_et_le_calendrier_le_dit(
    duo: Foyers, fabrique: Any
) -> None:
    pose_et_accepte(duo)
    autre = fabrique.foyer()
    sam, lea = fabrique.personne(autre).id, fabrique.personne(autre).id
    assert sam and lea
    en_panne = sql.SQL(
        "create or replace function private.budget_applique_les_avances("
        "p_foyer uuid, p_place uuid, p_mois date)"
        " returns bigint language plpgsql stable set search_path = '' as $$"
        " begin if p_foyer = {}::uuid then raise exception 'crochet en panne'; end if; return 0; end $$"
    ).format(sql.Literal(str(duo.a)))
    with admin_a(duo, LE_29_A_ZERO_HEURE, garde=False) as curseur:
        curseur.execute(en_panne)
        resultat = curseur.execute(
            "select private.budget_tourne_le_calendrier(%s)", (LE_29_A_ZERO_HEURE,)
        ).fetchone()
    assert resultat is not None
    assert resultat[0]["failed"] >= 1
    assert transferts(duo, DECEMBRE) == []


def test_le_job_du_calendrier_est_planifie_chaque_heure(duo: Foyers) -> None:
    ligne = duo.admin.execute(
        "select schedule, command from cron.job where jobname = 'budget-calendrier'"
    ).fetchone()
    assert ligne == ("0 * * * *", "select private.budget_tourne_le_calendrier()")


# ── les gardes ────────────────────────────────────────────────────────────────────────────────────


def un_virement(duo: Foyers) -> Any:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    ligne = duo.admin.execute(
        "select id from public.budget_transfer where household_id = %s and seat_id = %s",
        (duo.a, duo.place_lea),
    ).fetchone()
    assert ligne is not None
    return ligne[0]


@pytest.mark.parametrize(
    "colonne",
    ["share_cents = 1", "month = '2027-02-01'", "seat_id = gen_random_uuid()", "id = gen_random_uuid()"],
)
def test_la_part_le_mois_et_la_place_d_un_virement_ne_changent_jamais(duo: Foyers, colonne: str) -> None:
    identifiant = un_virement(duo)
    with pytest.raises(errors.DatabaseError), comme(duo.admin, None, accord=True) as curseur:
        curseur.execute(modifie("budget_transfer", colonne, "where id = %s"), (identifiant,))


@pytest.mark.parametrize(
    "colonne",
    [
        "amount_cents = 37300, carry_out_cents = 100",
        "advances_cents = 100, amount_cents = 37100",
        "adjustment_cents = -5, amount_cents = 37195",
        "topup_cents = 5, amount_cents = 37205",
        "carry_in_cents = 1, amount_cents = 37199",
    ],
)
def test_le_montant_d_un_virement_prepare_ne_change_que_sous_le_reglage_des_avances(
    duo: Foyers, colonne: str
) -> None:
    identifiant = un_virement(duo)
    with pytest.raises(errors.CheckViolation, match="virement_fige"), comme(duo.admin, None) as curseur:
        curseur.execute(modifie("budget_transfer", colonne, "where id = %s"), (identifiant,))
    with comme(duo.admin, None) as curseur:
        curseur.execute("select private.budget_autorise('virement', true)")
        curseur.execute(modifie("budget_transfer", colonne, "where id = %s"), (identifiant,))
        assert curseur.execute(
            "select version from public.budget_transfer where id = %s", (identifiant,)
        ).fetchone() == (2,)


def test_un_virement_annonce_ou_recu_ne_bouge_plus_meme_sous_le_reglage(duo: Foyers) -> None:
    identifiant = un_virement(duo)
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute("select private.budget_autorise('annonce', true)")
        curseur.execute(
            "update public.budget_transfer set announced_at = now(), announced_source = 'declared'"
            " where id = %s",
            (identifiant,),
        )
    with (
        pytest.raises(errors.CheckViolation, match="virement_annonce_ou_recu"),
        comme(duo.admin, None) as curseur,
    ):
        curseur.execute("select private.budget_autorise('virement', true)")
        curseur.execute(
            "update public.budget_transfer set advances_cents = 100, amount_cents = 36000 where id = %s",
            (identifiant,),
        )


def test_la_reception_et_l_annonce_ne_s_ecrivent_que_sous_leur_reglage(duo: Foyers) -> None:
    identifiant = un_virement(duo)
    for ecriture, motif in (
        ("received_cents = 37200, received_on = '2026-12-02'", "reception_reservee"),
        ("announced_at = now()", "annonce_reservee"),
    ):
        with pytest.raises(errors.CheckViolation, match=motif), comme(duo.admin, None) as curseur:
            curseur.execute(modifie("budget_transfer", ecriture, "where id = %s"), (identifiant,))
    with comme(duo.admin, None) as curseur:
        curseur.execute("select private.budget_autorise('reception', true)")
        curseur.execute(
            "update public.budget_transfer set received_cents = 37200, received_on = '2026-12-02'"
            " where id = %s",
            (identifiant,),
        )
    with comme(duo.admin, None) as curseur:
        curseur.execute(
            "update public.budget_transfer set nudged_on = '2026-12-06' where id = %s", (identifiant,)
        )


def test_un_reglage_inconnu_est_refuse(duo: Foyers) -> None:
    with pytest.raises(errors.InvalidParameterValue), comme(duo.admin, None) as curseur:
        curseur.execute("select private.budget_autorise('autre', true)")


def test_une_ligne_ne_change_que_par_sa_reserve_son_manque_et_l_operation_vue(duo: Foyers) -> None:
    un_virement(duo)
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute(
            "update public.budget_month_line set reserve_cents = 100, seen_operation_id = gen_random_uuid()"
            " where month_id in (select id from public.budget_month where household_id = %s)",
            (duo.a,),
        )
    for colonne in (
        "label = 'x'",
        "amount_cents = 1",
        "monthly_cents = 1",
        "nature = 'post'",
        "period = 'year'",
        "due_month = 5",
        "charge_id = gen_random_uuid()",
        "topup_cents = 7",
    ):
        with pytest.raises(errors.DatabaseError), comme(duo.admin, None) as curseur:
            curseur.execute(modifie("budget_month_line", colonne))


def test_un_mois_prepare_garde_son_instantane_et_sa_date(duo: Foyers) -> None:
    un_virement(duo)
    for colonne in (
        "prepared_at = now()",
        "plan_snapshot = '{}'",
        "month = '2027-02-01'",
        "household_id = gen_random_uuid()",
    ):
        with pytest.raises(errors.DatabaseError), comme(duo.admin, None) as curseur:
            curseur.execute(modifie("budget_month", colonne))
    ouvre(duo, DECEMBRE, "2026-12-01 00:00:00+01")
    with pytest.raises(errors.CheckViolation, match="mois_ouvert_fige"), comme(duo.admin, None) as curseur:
        curseur.execute("update public.budget_month set opened_at = now()")


def test_un_mois_ne_s_ouvre_jamais_avant_le_suivi(duo: Foyers) -> None:
    pose_et_accepte(duo)
    with pytest.raises(errors.CheckViolation, match="mois_avant_le_suivi"), comme(duo.admin, None) as curseur:
        curseur.execute(
            "insert into public.budget_month (household_id, month) values (%s, '2026-10-01')", (duo.a,)
        )
    with pytest.raises(errors.CheckViolation), comme(duo.admin, None) as curseur:
        curseur.execute(
            "insert into public.budget_month (household_id, month) values (%s, '2026-12-15')", (duo.a,)
        )


def test_une_charge_retiree_ne_change_pas_un_mois_prepare(duo: Foyers) -> None:
    un_virement(duo)
    duo.admin.execute("delete from public.budget_charge where household_id = %s", (duo.a,))
    assert len(lignes_du_mois(duo, DECEMBRE)) == 8


# ── les lectures : prévu, prochain virement ───────────────────────────────────────────────────────

PREVUS = "select public.budget_virements_prevus(%s)"
PROCHAIN = "select * from public.budget_prochain_virement(%s, %s)"


def parts_prevues(resultat: dict[str, Any]) -> list[int]:
    return [t["amount_cents"] for t in resultat["transfers"]]


def test_avant_le_29_le_mois_suivant_est_une_prevision_recalculee_apres_le_29_il_est_prepare(
    duo: Foyers,
) -> None:
    pose_et_accepte(duo)
    prevu = appelle_a(duo.sam, "2026-11-25 10:00:00+01", PREVUS, DECEMBRE)
    assert (prevu["forecast"], parts_prevues(prevu)) == (True, [69100, 37200])
    with admin_a(duo, "2026-11-26 10:00:00+01") as curseur:
        curseur.execute(REVENU_DE_LEA, ("100000", duo.a))
    assert parts_prevues(appelle_a(duo.lea, "2026-11-27 10:00:00+01", PREVUS, DECEMBRE)) == [76800, 29600]
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    pris = appelle_a(duo.sam, "2026-12-02 10:00:00+01", PREVUS, DECEMBRE)
    assert (pris["forecast"], parts_prevues(pris)) == (False, [76800, 29600])


def test_la_prevision_de_janvier_porte_le_manque_d_echeance(duo: Foyers) -> None:
    pose_et_accepte(duo)
    prevu = appelle_a(duo.sam, "2026-12-10 10:00:00+01", PREVUS, JANVIER)
    assert [(t["topup_cents"], t["amount_cents"]) for t in prevu["transfers"]] == [
        (5200, 74300),
        (2800, 40000),
    ]


def test_le_manque_d_echeance_s_arrondit_avec_la_part_du_mois(duo: Foyers) -> None:
    pose_et_accepte(duo)
    with admin_a(duo, NOVEMBRE_20) as curseur:
        curseur.execute(REVENU_DE_LEA, ("100000", duo.a))
    # 1 142,40 € (1 062,40 + 80 de copropriété) selon 2 600 et 1 000 € : 825,07 et 317,33 €, soit 826 et
    # 318 €. Arrondis chacun, la part et le manque de Léa feraient 296 + 23 = 319 € : un euro de trop.
    attendus = [(76800, 5800, 82600), (29600, 2200, 31800)]
    prevu = appelle_a(duo.sam, "2026-12-10 10:00:00+01", PREVUS, JANVIER)
    assert [(t["share_cents"], t["topup_cents"], t["amount_cents"]) for t in prevu["transfers"]] == attendus
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    prepare(duo, JANVIER, LE_29_DECEMBRE)
    assert [(t[1], t[2], t[6]) for t in transferts(duo, JANVIER)] == attendus


def test_rien_n_est_prevu_avant_le_debut_des_virements_ni_sans_budget(duo: Foyers) -> None:
    assert appelle(duo.sam, PREVUS, DECEMBRE) == {"status": "budget_non_pose"}
    pose_et_accepte(duo)
    avant = appelle(duo.sam, PREVUS, "2026-11-01")
    assert (avant["transfers"], avant["forecast"], avant["transfers_from"]) == ([], False, DECEMBRE)
    assert appelle(duo.sam, PREVUS, "2026-12-15") == {"status": "mois_invalide"}
    assert appelle(uuid4(), PREVUS, DECEMBRE) == {"status": "aucun_foyer"}


def prochain(personne: Any, place: Any, depuis: str) -> list[tuple[Any, ...]]:
    from _budget_foyers import appelle_lignes

    return appelle_lignes(personne, PROCHAIN, place, depuis)


def test_le_prochain_virement_est_le_premier_ni_annonce_ni_recu(duo: Foyers) -> None:
    pose_et_accepte(duo)
    assert [(str(m), t, p) for m, t, p in prochain(duo.sam, duo.place_sam, "2026-11-13")] == [
        (DECEMBRE, None, False)
    ]
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    decembre = prochain(duo.sam, duo.place_sam, DECEMBRE)
    assert [(str(m), p) for m, _, p in decembre] == [(DECEMBRE, True)]
    assert decembre[0][1] is not None
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute("select private.budget_autorise('annonce', true)")
        curseur.execute(
            "update public.budget_transfer set announced_at = now(), announced_source = 'declared'"
            " where id = %s",
            (decembre[0][1],),
        )
    assert [(str(m), t, p) for m, t, p in prochain(duo.sam, duo.place_sam, DECEMBRE)] == [
        (JANVIER, None, False)
    ]
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute("select private.budget_autorise('reception', true)")
        curseur.execute(
            "update public.budget_transfer set received_cents = 69100, received_on = '2026-12-02'"
            " where seat_id = %s",
            (duo.place_sam,),
        )
    assert [str(m) for m, _, _ in prochain(duo.lea, duo.place_lea, DECEMBRE)] == [DECEMBRE]


def test_le_prochain_virement_d_une_place_d_un_autre_foyer_ou_sans_budget_pose_est_vide(
    duo: Foyers, fabrique: Any
) -> None:
    pose_et_accepte(duo)
    eve = fabrique.personne(fabrique.foyer()).id
    appelle(eve, "select public.budget_demarre()")
    assert prochain(eve, duo.place_sam, DECEMBRE) == []
    assert prochain(eve, uuid4(), DECEMBRE) == []
    assert prochain(uuid4(), duo.place_sam, DECEMBRE) == []


# ── lecture, droits, export ───────────────────────────────────────────────────────────────────────


def test_le_foyer_lit_ses_mois_et_ses_virements_et_rien_d_un_autre(duo: Foyers, fabrique: Any) -> None:
    un_virement(duo)
    eve = fabrique.personne(fabrique.foyer()).id
    for table, attendu in (
        ("budget_month", 1),
        ("budget_month_line", 8),
        ("budget_transfer", 2),
        ("budget_transfer_deduction", 0),
    ):
        with comme(duo.admin, duo.lea, role="authenticated") as curseur:
            assert curseur.execute(
                sql.SQL("select count(*) from public.{}").format(sql.Identifier(table))
            ).fetchone() == (attendu,)
        with comme(duo.admin, eve, role="authenticated") as curseur:
            assert curseur.execute(
                sql.SQL("select count(*) from public.{}").format(sql.Identifier(table))
            ).fetchone() == (0,)


@pytest.mark.parametrize(
    "ecriture",
    [
        "insert into public.budget_month (household_id, month) values (gen_random_uuid(), '2026-12-01')",
        "update public.budget_month set opened_at = now()",
        "update public.budget_transfer set received_cents = 1",
        "delete from public.budget_transfer",
        "update public.budget_month_line set reserve_cents = 1",
        "insert into public.budget_transfer_deduction (household_id, seat_id, amount_cents, sign)"
        " values (gen_random_uuid(), gen_random_uuid(), 1, 'deduct')",
    ],
)
def test_aucune_ecriture_directe_pour_un_membre_ni_pour_le_service(duo: Foyers, ecriture: str) -> None:
    un_virement(duo)
    for role in ("authenticated", "service_role"):
        with pytest.raises(errors.InsufficientPrivilege), comme(duo.admin, duo.sam, role=role) as curseur:
            curseur.execute(ecriture)


def test_l_export_de_la_personne_rend_les_mois_et_les_virements_de_son_foyer(duo: Foyers) -> None:
    un_virement(duo)
    with comme(duo.admin, duo.lea, role="authenticated") as curseur:
        ligne = curseur.execute("select public.export_my_data()").fetchone()
    assert ligne is not None
    export = ligne[0]
    assert len(export["budget_months"]) == 1
    assert len(export["budget_month_lines"]) == 8
    assert len(export["budget_transfers"]) == 2
    assert export["budget_transfer_deductions"] == []
    assert export["budget_plan_baselines"]


# ── l'accord tardif, le départ ────────────────────────────────────────────────────────────────────


def test_un_accord_tardif_ne_decale_pas_le_debut_d_un_mois_deja_prepare(fabrique: Any) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    appelle(sam, "select public.budget_pose_une_place(%s, %s)", uuid4(), "Léa")
    with comme(fabrique.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_cents = 200000 where household_id = %s", (foyer,)
        )
    for rang in range(3):
        fabrique.admin.execute(
            "insert into public.budget_charge (id, household_id, scope, label, theme, amount_cents, period,"
            " nature, natural_key) values (gen_random_uuid(), %s, 'shared', %s, 1, 40000, 'month',"
            " 'fixed', %s)",
            (foyer, f"Charge {rang}", f"c{rang}"),
        )
    ligne = fabrique.admin.execute("select version from public.budget_plan where household_id = %s", (foyer,))
    version = ligne.fetchone()
    assert version is not None
    choix = appelle_a(
        sam, NOVEMBRE_15, "select public.budget_choisit_le_partage(%s, 'half', null)", version[0]
    )
    assert choix["status"] == "ok"
    pose = appelle_a(sam, NOVEMBRE_15, "select public.budget_valide_le_budget(%s)", choix["plan_version"])
    assert pose["transfers_from"] == DECEMBRE
    with comme(fabrique.admin, None, garde=True) as curseur:
        curseur.execute("select set_config('popote.maintenant', %s, true)", (LE_29_A_ZERO_HEURE,))
        ligne = curseur.execute(
            "select private.budget_prepare_les_virements(%s, %s, %s)", (foyer, DECEMBRE, LE_29_A_ZERO_HEURE)
        ).fetchone()
    assert ligne is not None and ligne[0] is not None
    lea = fabrique.personne(foyer).id
    assert appelle_a(lea, "2026-12-10 10:00:00+01", "select public.budget_lie_mon_siege()")["status"] == "ok"
    accord = appelle_a(lea, "2026-12-10 10:00:00+01", ACCEPTE, pose["plan_version"])
    assert accord["transfers_from"] == DECEMBRE


def test_apres_un_depart_la_baseline_sans_revenu_ne_prepare_plus_et_les_mois_perdent_ce_revenu(
    duo: Foyers,
) -> None:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    duo.admin.execute("update public.budget_seat set person_id = null where id = %s", (duo.place_lea,))
    assert prepare(duo, JANVIER, LE_29_DECEMBRE) is None
    revenus_du_mois = duo.admin.execute(
        "select snapshot ->> 'income_cents' from public.budget_month m,"
        " jsonb_array_elements(m.plan_snapshot -> 'seats') as snapshot where m.household_id = %s"
        " order by snapshot ->> 'slot'",
        (duo.a,),
    ).fetchall()
    assert revenus_du_mois == [("260000",), (None,)]
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [69100, 37200]


def test_apres_un_depart_rien_n_est_prevu_et_rien_ne_se_prepare(duo: Foyers) -> None:
    pose_et_accepte(duo)
    duo.admin.execute("update public.budget_seat set person_id = null where id = %s", (duo.place_lea,))
    prevu = appelle_a(duo.sam, "2026-12-10 10:00:00+01", PREVUS, JANVIER)
    assert (prevu["transfers"], prevu["forecast"]) == ([], False)
    assert calendrier(duo, LE_29_A_ZERO_HEURE)["prepared"] == 0
    assert transferts(duo, DECEMBRE) == []


def test_un_budget_en_pause_n_est_pas_touche_par_le_calendrier(duo: Foyers) -> None:
    pose_et_accepte(duo)
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    assert calendrier(duo, LE_29_A_ZERO_HEURE) == {"prepared": 0, "opened": 0, "reviews": 0, "failed": 0}


def test_une_deduction_de_signe_plus_s_ajoute_au_virement(duo: Foyers) -> None:
    pose_et_accepte(duo)
    duo.admin.execute(
        "insert into public.budget_transfer_deduction (household_id, seat_id, amount_cents, sign)"
        " values (%s, %s, 2500, 'add')",
        (duo.a, duo.place_lea),
    )
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    assert [(t[0], t[3], t[6]) for t in transferts(duo, DECEMBRE)] == [(1, 0, 69100), (2, 2500, 39700)]


def test_une_deduction_consommee_ne_redevient_pas_disponible(duo: Foyers) -> None:
    pose_et_accepte(duo)
    duo.admin.execute(
        "insert into public.budget_transfer_deduction (household_id, seat_id, amount_cents, sign)"
        " values (%s, %s, 3900, 'deduct')",
        (duo.a, duo.place_sam),
    )
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    with pytest.raises(errors.CheckViolation, match="deduction_consommee"), comme(duo.admin, None) as curseur:
        curseur.execute("update public.budget_transfer_deduction set consumed_transfer_id = null")


def test_un_report_de_virement_deja_pris_par_le_mois_suivant_ne_change_plus(duo: Foyers) -> None:
    pose_et_accepte(duo)
    with admin_a(duo, LE_29_A_ZERO_HEURE, garde=False) as curseur:
        avec_des_avances(duo, curseur, {2: 50000})
        curseur.execute(
            "select private.budget_prepare_les_virements(%s, %s, %s)", (duo.a, DECEMBRE, LE_29_A_ZERO_HEURE)
        )
        curseur.execute(
            "select private.budget_prepare_les_virements(%s, %s, %s)", (duo.a, JANVIER, LE_29_DECEMBRE)
        )
        curseur.execute("select private.budget_autorise('virement', true)")
        with pytest.raises(errors.CheckViolation, match="report_deja_pris"):
            curseur.execute(
                "update public.budget_transfer set advances_cents = 51000, carry_out_cents = 13800"
                " where month = %s and seat_id = %s",
                (DECEMBRE, duo.place_lea),
            )


def test_la_conservation_du_virement_est_garantie_par_la_table(duo: Foyers) -> None:
    identifiant = un_virement(duo)
    with (
        pytest.raises(errors.CheckViolation, match="budget_transfer_conservation"),
        comme(duo.admin, None) as curseur,
    ):
        curseur.execute("select private.budget_autorise('virement', true)")
        curseur.execute("update public.budget_transfer set amount_cents = 1 where id = %s", (identifiant,))
