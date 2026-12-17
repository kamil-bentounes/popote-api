"""Le partage et la validation du Budget (migration 0162), joués comme l'API. Données inventées."""

import asyncio
import json
from typing import Any
from uuid import uuid4

import pytest
from _budget_foyers import (
    Foyers,
    appelle,
    appelle_a,
    charges_du_vecteur,
    comme,
    pose,
    revenus,
    version_du_plan,
)
from _connexions import DSN_API, connecte
from _course import course
from psycopg import errors, sql

from popote_api.infra.mails_textes import prenom_valide

pytestmark = pytest.mark.integration

OPTIONS = "select public.budget_options_de_partage(%s)"
CHOISIT = "select public.budget_choisit_le_partage(%s, %s, %s)"
VALIDE = "select public.budget_valide_le_budget(%s)"
ACCEPTE = "select public.budget_accepte(%s)"
POSE_UNE_CHARGE = (
    "select public.budget_pose_une_charge(%s::uuid, 'shared', null::uuid, %s, null::text, 1::smallint,"
    " 4000::bigint, 'month', null::smallint, 'fixed')"
)
INSTANT_DE_NOVEMBRE = "2026-11-15 10:00:00+01"


def regle(options: dict[str, Any], nom: str) -> dict[str, Any]:
    trouvee: dict[str, Any] = next(r for r in options["rules"] if r["rule"] == nom)
    return trouvee


def parts(options: dict[str, Any], nom: str) -> list[int]:
    return [p["share_cents"] for p in regle(options, nom)["parts"]]


def pret(duo: Foyers) -> None:
    """Un budget complet : deux revenus, huit charges à deux (1 062,40 €), la règle « selon les revenus »."""
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    resultat = appelle(duo.sam, CHOISIT, version_du_plan(duo), "income", None)
    assert resultat["status"] == "ok"


def pose_le_budget(duo: Foyers, instant: str = INSTANT_DE_NOVEMBRE) -> dict[str, Any]:
    pret(duo)
    resultat = appelle_a(duo.sam, instant, VALIDE, version_du_plan(duo))
    assert resultat["status"] == "ok"
    return resultat


# ── les options de partage ────────────────────────────────────────────────────────────────────────


def test_les_vecteurs_de_la_spec_parts_691_et_372_moitie_532_et_autre_soixante_quarante(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    options = appelle(duo.sam, OPTIONS, 6000)
    assert options["total_cents"] == 106240
    assert options["custom_bps"] == 6000
    assert parts(options, "income") == [69100, 37200]
    assert regle(options, "income")["sum_cents"] == 106300
    assert [p["effort_percent"] for p in regle(options, "income")["parts"]] == [27, 27]
    assert parts(options, "half") == [53200, 53200]
    assert regle(options, "half")["sum_cents"] == 106400
    assert [p["effort_percent"] for p in regle(options, "half")["parts"]] == [20, 38]
    assert parts(options, "custom") == [63800, 42500]
    assert [r["rule"] for r in options["rules"]] == ["income", "half", "custom"]


def test_selon_les_revenus_chacun_dit_le_meme_effort_malgre_l_arrondi_des_parts(duo: Foyers) -> None:
    # 2 123,06 € sur 3 200 € et 1 800 € : 1 359 € (42,47 %) et 765 € (42,5 %) disaient 42 % et 43 %.
    revenus(duo, 320000, 180000)
    pose(duo, label="Loyer", natural_key="loyer", amount_cents=212306, period="month", due_month=None)
    options = appelle(duo.sam, OPTIONS, None)
    assert parts(options, "income") == [135900, 76500]
    assert [p["effort_percent"] for p in regle(options, "income")["parts"]] == [42, 42]
    assert [p["effort_percent"] for p in regle(options, "half")["parts"]] == [33, 59]


def test_autre_n_est_calculee_que_si_la_part_est_donnee(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    assert [r["rule"] for r in appelle(duo.sam, OPTIONS, None)["rules"]] == ["income", "half"]
    for bps in (0, 5000, 10000):
        assert regle(appelle(duo.sam, OPTIONS, bps), "custom")["available"] is True


@pytest.mark.parametrize("bps", [-1, 10001, 99999])
def test_une_part_d_autre_hors_des_bornes_est_refusee(duo: Foyers, bps: int) -> None:
    assert appelle(duo.sam, OPTIONS, bps) == {"status": "parts_invalides"}


def test_deux_revenus_a_zero_rendent_selon_les_revenus_indisponible(duo: Foyers) -> None:
    revenus(duo, 0, 0)
    charges_du_vecteur(duo)
    options = appelle(duo.sam, OPTIONS, None)
    assert regle(options, "income") == {"rule": "income", "available": False, "sum_cents": None, "parts": []}
    assert parts(options, "half") == [53200, 53200]


def test_un_seul_revenu_a_zero_met_tout_sur_l_autre(duo: Foyers) -> None:
    revenus(duo, 260000, 0)
    charges_du_vecteur(duo)
    options = appelle(duo.sam, OPTIONS, None)
    assert parts(options, "income") == [106300, 0]
    assert [p["effort_percent"] for p in regle(options, "income")["parts"]] == [41, None]


def test_les_options_sans_foyer_ni_plan(duo: Foyers) -> None:
    assert appelle(uuid4(), OPTIONS, None) == {"status": "aucun_foyer"}


def test_une_charge_de_place_ne_compte_pas_dans_le_total_a_deux(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    pose(duo, label="Internet", natural_key="internet", amount_cents=3000)
    pose(
        duo,
        scope="seat",
        owner_seat_id=duo.place_lea,
        label="Forfait",
        natural_key="forfait",
        amount_cents=900,
    )
    assert appelle(duo.sam, OPTIONS, None)["total_cents"] == 3000


# ── choisir la règle ──────────────────────────────────────────────────────────────────────────────


def lit_le_plan(duo: Foyers) -> tuple[Any, ...]:
    ligne = duo.admin.execute(
        "select share_rule, (select array_agg(share_bps order by slot) from public.budget_seat s"
        " where s.household_id = p.household_id), version from public.budget_plan p where household_id = %s",
        (duo.a,),
    ).fetchone()
    assert ligne is not None
    return ligne


def test_choisir_une_regle_l_ecrit_et_avance_la_version(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    avant = version_du_plan(duo)
    resultat = appelle(duo.sam, CHOISIT, avant, "half", None)
    assert resultat["status"] == "ok"
    assert resultat["share_rule"] == "half"
    assert resultat["plan_version"] == version_du_plan(duo) > avant
    assert lit_le_plan(duo)[:2] == ("half", [None, None])


def test_autre_garde_les_deux_parts_et_les_efface_en_changeant_de_regle(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    appelle(duo.sam, CHOISIT, version_du_plan(duo), "custom", 6000)
    assert lit_le_plan(duo)[:2] == ("custom", [6000, 4000])
    appelle(duo.lea, CHOISIT, version_du_plan(duo), "custom", 5000)
    assert lit_le_plan(duo)[:2] == ("custom", [5000, 5000])
    appelle(duo.lea, CHOISIT, version_du_plan(duo), "income", None)
    assert lit_le_plan(duo)[:2] == ("income", [None, None])


@pytest.mark.parametrize(
    ("regle_dite", "bps", "statut"),
    [
        ("custom", None, "parts_invalides"),
        ("custom", 10001, "parts_invalides"),
        ("custom", -1, "parts_invalides"),
        ("inconnue", None, "regle_invalide"),
        (None, None, "regle_invalide"),
    ],
)
def test_une_regle_ou_une_part_invalide_est_refusee(
    duo: Foyers, regle_dite: str | None, bps: int | None, statut: str
) -> None:
    revenus(duo, 260000, 140000)
    avant = lit_le_plan(duo)
    assert appelle(duo.sam, CHOISIT, version_du_plan(duo), regle_dite, bps)["status"] == statut
    assert lit_le_plan(duo) == avant


def test_selon_les_revenus_est_refusee_sans_revenu_et_jamais_preselectionnee(duo: Foyers) -> None:
    revenus(duo, 0, None)
    assert appelle(duo.sam, CHOISIT, version_du_plan(duo), "income", None)["status"] == "regle_indisponible"
    assert lit_le_plan(duo)[0] is None
    assert appelle(duo.sam, CHOISIT, version_du_plan(duo), "half", None)["status"] == "ok"


def test_une_version_perimee_ne_choisit_rien_et_rend_la_version_courante(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    perimee = version_du_plan(duo) - 1
    resultat = appelle(duo.sam, CHOISIT, perimee, "half", None)
    assert resultat == {"status": "plan_perime", "plan_version": version_du_plan(duo)}
    assert lit_le_plan(duo)[0] is None


def test_la_regle_d_un_plan_pose_est_une_proposition_et_celle_d_un_plan_en_pause_ne_change_pas(
    duo: Foyers,
) -> None:
    pose_le_budget(duo)
    assert appelle(duo.sam, CHOISIT, version_du_plan(duo), "half", None)["proposal_id"] is not None
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    assert appelle(duo.sam, CHOISIT, version_du_plan(duo), "income", None)["status"] == "plan_non_modifiable"
    assert appelle(uuid4(), CHOISIT, 1, "half", None) == {"status": "aucun_foyer"}


def test_changer_la_part_d_autre_fait_avancer_la_version_et_perime_le_recapitulatif(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    appelle(duo.sam, CHOISIT, version_du_plan(duo), "custom", 6000)
    affichee = version_du_plan(duo)
    appelle(duo.lea, CHOISIT, affichee, "custom", 5000)
    assert version_du_plan(duo) > affichee
    assert appelle(duo.sam, VALIDE, affichee) == {
        "status": "plan_perime",
        "plan_version": version_du_plan(duo),
    }


def test_un_budget_autre_se_pose_et_sa_baseline_garde_les_deux_parts(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    appelle(duo.sam, CHOISIT, version_du_plan(duo), "custom", 6000)
    assert appelle_a(duo.sam, INSTANT_DE_NOVEMBRE, VALIDE, version_du_plan(duo))["status"] == "ok"
    baseline = duo.admin.execute(
        "select snapshot from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchone()
    assert baseline is not None
    assert baseline[0]["share_rule"] == "custom"
    assert [seat["share_bps"] for seat in baseline[0]["seats"]] == [6000, 4000]


def test_une_place_seule_ne_choisit_pas_de_regle(fabrique: Any) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    version = fabrique.admin.execute(
        "select version from public.budget_plan where household_id = %s", (foyer,)
    )
    ligne = version.fetchone()
    assert ligne is not None
    assert appelle(sam, CHOISIT, ligne[0], "half", None) == {"status": "place_de_l_autre_manquante"}


# ── valider le budget ─────────────────────────────────────────────────────────────────────────────


def test_valider_pose_le_budget_les_dates_la_baseline_et_l_accord_de_celui_qui_pose(duo: Foyers) -> None:
    pret(duo)
    version = version_du_plan(duo)
    resultat = appelle_a(duo.sam, INSTANT_DE_NOVEMBRE, VALIDE, version)
    assert resultat == {
        "status": "ok", "replayed": False, "plan_version": version,
        "tracking_from": "2026-11-01", "transfers_from": "2026-12-01",
    }  # fmt: skip
    plan = duo.admin.execute(
        "select state, author_id, accepted_version, posed_at is not null"
        " from public.budget_plan where household_id = %s",
        (duo.a,),
    ).fetchone()
    assert plan == ("posed", duo.sam, version, True)
    accords = duo.admin.execute(
        "select slot, income_confirmed_at is not null, share_accepted_at is not null"
        " from public.budget_seat where household_id = %s order by slot",
        (duo.a,),
    ).fetchall()
    assert accords == [(1, True, True), (2, False, False)]
    baseline = duo.admin.execute(
        "select version, snapshot from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchone()
    assert baseline is not None
    assert baseline[0] == version
    assert baseline[1]["share_rule"] == "income"
    assert [s["income_cents"] for s in baseline[1]["seats"]] == [260000, 140000]
    assert len(baseline[1]["charges"]) == 8


def test_celui_qui_valide_devient_l_auteur_du_plan(duo: Foyers) -> None:
    pret(duo)
    assert appelle_a(duo.lea, INSTANT_DE_NOVEMBRE, VALIDE, version_du_plan(duo))["status"] == "ok"
    auteur = duo.admin.execute("select author_id from public.budget_plan where household_id = %s", (duo.a,))
    assert auteur.fetchone() == (duo.lea,)


def test_le_debut_suit_l_heure_de_paris_et_non_celle_de_la_base(duo: Foyers) -> None:
    pret(duo)
    resultat = appelle_a(duo.sam, "2026-11-30 23:30:00+00", VALIDE, version_du_plan(duo))
    assert (resultat["tracking_from"], resultat["transfers_from"]) == ("2026-12-01", "2027-01-01")


def test_rejouee_avec_la_version_posee_elle_ne_change_rien_une_autre_version_est_refusee(duo: Foyers) -> None:
    posee = pose_le_budget(duo)
    avant = duo.admin.execute(
        "select * from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchall()
    rejeu = appelle_a(duo.sam, "2026-11-20 10:00:00+01", VALIDE, posee["plan_version"])
    assert rejeu == posee | {"replayed": True}
    assert appelle(duo.lea, VALIDE, posee["plan_version"]) == rejeu
    assert (
        duo.admin.execute(
            "select * from public.budget_plan_baseline where household_id = %s", (duo.a,)
        ).fetchall()
        == avant
    )
    assert appelle(duo.sam, VALIDE, posee["plan_version"] + 1) == {"status": "budget_deja_pose"}


def test_une_version_perimee_ne_se_valide_pas(duo: Foyers) -> None:
    pret(duo)
    version = version_du_plan(duo)
    assert appelle(duo.sam, VALIDE, version - 1) == {"status": "plan_perime", "plan_version": version}
    assert appelle(duo.sam, VALIDE, None) == {"status": "plan_perime", "plan_version": version}
    assert duo.admin.execute(
        "select state from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == ("drafting",)


def incomplet(duo: Foyers, *raisons: str) -> None:
    resultat = appelle(duo.sam, VALIDE, version_du_plan(duo))
    assert resultat == {"status": "plan_incomplet", "reasons": list(raisons)}
    assert duo.admin.execute(
        "select state from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == ("drafting",)
    assert duo.admin.execute(
        "select count(*) from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchone() == (0,)


def test_un_budget_sans_revenu_sans_charge_a_deux_ou_sans_regle_n_est_pas_pose(duo: Foyers) -> None:
    revenus(duo, None, None)
    incomplet(duo, "revenu_manquant", "aucune_charge_a_deux", "regle_manquante")
    revenus(duo, 260000, None)
    charges_du_vecteur(duo)
    incomplet(duo, "revenu_manquant", "regle_manquante")
    revenus(duo, 260000, 140000)
    incomplet(duo, "regle_manquante")


def test_selon_les_revenus_avec_deux_revenus_a_zero_n_est_pas_pose(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    appelle(duo.sam, CHOISIT, version_du_plan(duo), "income", None)
    revenus(duo, 0, 0)
    incomplet(duo, "revenus_nuls")
    duo.admin.execute("update public.budget_plan set share_rule = 'half' where household_id = %s", (duo.a,))
    assert appelle(duo.sam, VALIDE, version_du_plan(duo))["status"] == "ok"


def test_une_charge_de_place_ne_compte_pas_comme_charge_a_deux(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    appelle(duo.sam, CHOISIT, version_du_plan(duo), "half", None)
    pose(duo, scope="seat", owner_seat_id=duo.place_sam, label="Forfait", natural_key="forfait")
    incomplet(duo, "aucune_charge_a_deux")


def test_autre_sans_ses_deux_parts_n_est_pas_posee(duo: Foyers) -> None:
    revenus(duo, 260000, 140000)
    charges_du_vecteur(duo)
    duo.admin.execute("update public.budget_plan set share_rule = 'custom' where household_id = %s", (duo.a,))
    incomplet(duo, "parts_manquantes")


def test_un_foyer_dont_l_autre_n_est_pas_nomme_ne_pose_pas_son_budget(fabrique: Any) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    with comme(fabrique.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_cents = 250000 where household_id = %s", (foyer,)
        )
    fabrique.admin.execute(
        "insert into public.budget_charge (id, household_id, scope, label, theme, amount_cents, period,"
        " nature, natural_key) values (gen_random_uuid(), %s, 'shared', 'Loyer', 1, 60000, 'month', 'fixed',"
        " 'loyer')",
        (foyer,),
    )
    version = fabrique.admin.execute(
        "select version from public.budget_plan where household_id = %s", (foyer,)
    )
    ligne = version.fetchone()
    assert ligne is not None
    assert appelle(sam, VALIDE, ligne[0]) == {
        "status": "plan_incomplet",
        "reasons": ["place_de_l_autre_manquante"],
    }


def test_sans_foyer_sans_plan_ni_place_rien_ne_se_valide(duo: Foyers, fabrique: Any) -> None:
    assert appelle(uuid4(), VALIDE, 1) == {"status": "aucun_foyer"}
    foyer = fabrique.foyer()
    seul = fabrique.personne(foyer).id
    assert appelle(seul, VALIDE, 1) == {"status": "sans_plan"}
    appelle(seul, "select public.budget_demarre()")
    fabrique.admin.execute("delete from public.budget_seat where household_id = %s", (foyer,))
    assert appelle(seul, VALIDE, 1) == {"status": "sans_place"}


def test_un_budget_en_pause_ne_se_valide_pas(duo: Foyers) -> None:
    pose_le_budget(duo)
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    assert appelle(duo.sam, VALIDE, version_du_plan(duo)) == {"status": "plan_en_pause"}


def test_reposer_apres_une_pause_garde_la_pose_et_le_suivi_et_recalcule_le_debut(duo: Foyers) -> None:
    pose_le_budget(duo)
    avant = duo.admin.execute(
        "select posed_at, tracking_from from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone()
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    duo.admin.execute(
        "update public.budget_plan set state = 'drafting', share_rule = 'half' where household_id = %s",
        (duo.a,),
    )
    resultat = appelle_a(duo.lea, "2027-02-10 10:00:00+01", VALIDE, version_du_plan(duo))
    assert (resultat["tracking_from"], resultat["transfers_from"]) == ("2026-11-01", "2027-03-01")
    assert (
        duo.admin.execute(
            "select posed_at, tracking_from from public.budget_plan where household_id = %s", (duo.a,)
        ).fetchone()
        == avant
    )
    baseline = duo.admin.execute(
        "select snapshot->>'share_rule' from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchone()
    assert baseline == ("half",)


def test_le_double_appui_n_a_qu_un_effet(duo: Foyers) -> None:
    pret(duo)
    version = version_du_plan(duo)

    async def seconde() -> dict[str, Any]:
        return await asyncio.to_thread(appelle, duo.lea, VALIDE, version)

    def ouvre(cx: Any) -> None:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(duo.sam), "role": "authenticated"}),),
        )
        assert cx.execute(VALIDE, (version,)).fetchone()[0]["replayed"] is False

    resultat = asyncio.run(course(duo.admin, ouvre, seconde, "budget_valide_le_budget"))
    assert resultat["status"] == "ok"
    assert resultat["replayed"] is True
    assert duo.admin.execute(
        "select count(*) from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchone() == (1,)
    assert duo.admin.execute(
        "select author_id from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == (duo.sam,)


# ── « D'accord » de l'autre ───────────────────────────────────────────────────────────────────────


def test_le_d_accord_de_l_autre_ecrit_la_baseline_et_recalcule_le_debut(duo: Foyers) -> None:
    posee = pose_le_budget(duo)
    resultat = appelle_a(duo.lea, "2026-11-25 10:00:00+01", ACCEPTE, posee["plan_version"])
    assert resultat == {"status": "ok", "already_accepted": False, "transfers_from": "2026-12-01"}
    ligne = duo.admin.execute(
        "select version, accepted_at from public.budget_plan_baseline where household_id = %s", (duo.a,)
    ).fetchone()
    assert ligne is not None
    assert ligne[0] == posee["plan_version"]
    assert appelle(duo.lea, ACCEPTE, posee["plan_version"])["already_accepted"] is True


def test_le_d_accord_tardif_decale_le_debut_au_mois_qui_suit_l_accord(duo: Foyers) -> None:
    posee = pose_le_budget(duo)
    resultat = appelle_a(duo.lea, "2027-01-20 10:00:00+01", ACCEPTE, posee["plan_version"])
    assert resultat["transfers_from"] == "2027-02-01"


# ── l'étape du brouillon après la pose ────────────────────────────────────────────────────────────


def test_l_etape_de_la_banque_s_ecrit_apres_la_pose_mais_pas_en_pause(duo: Foyers) -> None:
    posee = pose_le_budget(duo)
    brouillon = "select public.budget_avance_le_brouillon(%s, %s::jsonb)"
    assert appelle(duo.sam, brouillon, posee["plan_version"], '{"draft_step": "bank"}')["status"] == "ok"
    assert duo.admin.execute(
        "select draft_step from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == ("bank",)
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    assert appelle(duo.sam, brouillon, posee["plan_version"], '{"draft_step": "share"}')["status"] == (
        "plan_non_modifiable"
    )


# ── le prénom, filtré en base ─────────────────────────────────────────────────────────────────────

PRENOMS_VALIDES = [
    "Léa",
    "Jean-Pierre",
    "Anne Marie",
    "O'Neil",
    "O\u2019Neil",
    "Åsa",
    "Zoë",
    "लक्ष्मी",
    "Мария",
    "李雷",
    "ສົມຊາຍ",
    "မင်းမင်း",
    "សុខា",
    "x" * 30,
]
PRENOMS_INVALIDES = [
    "", "   ", "x" * 31, "Lé\x07a", "Léa1", "Léa!", "<img>", "Marc\u3164Support", "Marc\u200bSupport",
    "-", "'", "\u0301", "Léa\nMarie", "Léa\t", "\uff2c\uff25\uff21", "Léa@x", "a_b", "😀",
]  # fmt: skip


def prenom_valide_en_base(duo: Foyers, prenom: str) -> bool:
    with comme(duo.admin, None) as curseur:
        ligne = curseur.execute("select private.budget_prenom_valide(%s)", (prenom,)).fetchone()
    assert ligne is not None
    return bool(ligne[0])


@pytest.mark.parametrize("prenom", PRENOMS_VALIDES)
def test_un_prenom_presentable_passe_la_base(duo: Foyers, prenom: str) -> None:
    assert prenom_valide_en_base(duo, prenom)


@pytest.mark.parametrize("prenom", PRENOMS_INVALIDES)
def test_un_prenom_invisible_chiffre_ou_trop_long_est_refuse_par_la_base(duo: Foyers, prenom: str) -> None:
    assert not prenom_valide_en_base(duo, prenom)


@pytest.mark.parametrize("prenom", PRENOMS_VALIDES + PRENOMS_INVALIDES)
def test_la_base_ne_laisse_jamais_passer_ce_que_la_route_refuse(duo: Foyers, prenom: str) -> None:
    if prenom_valide(prenom) is None:
        assert not prenom_valide_en_base(duo, prenom)


def test_un_prenom_decompose_est_normalise_avant_d_etre_juge_et_garde(fabrique: Any) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    decompose = "e\u0301" * 29
    assert appelle(sam, "select public.budget_pose_une_place(%s, %s)", uuid4(), decompose)["status"] == "ok"
    nom = fabrique.admin.execute(
        "select display_name from public.budget_seat where household_id = %s and slot = 2", (foyer,)
    )
    ligne = nom.fetchone()
    assert ligne is not None
    assert ligne[0] == "\u00e9" * 29
    refus = appelle(sam, "select public.budget_pose_une_place(%s, %s)", uuid4(), "\u0301Léa")
    assert refus == {"status": "prenom_invalide"}


def test_poser_la_place_de_l_autre_refuse_un_prenom_que_seul_la_base_voit(fabrique: Any) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    for prenom in ("Marc\u3164Support", "Léa42", "x" * 31):
        assert appelle(sam, "select public.budget_pose_une_place(%s, %s)", uuid4(), prenom) == {
            "status": "prenom_invalide"
        }
    assert appelle(sam, "select public.budget_pose_une_place(%s, %s)", uuid4(), "Léa")["status"] == "ok"


# ── la clé naturelle d'une charge suit son nom ────────────────────────────────────────────────────


def test_la_cle_d_une_charge_sans_pastille_suit_son_renommage(duo: Foyers) -> None:
    identifiant = pose(duo, label="Salle de sport", natural_key="l:salle de sport")
    duo.admin.execute("update public.budget_charge set label = 'Club de gym' where id = %s", (identifiant,))
    cle = duo.admin.execute(
        "select natural_key from public.budget_charge where id = %s", (identifiant,)
    ).fetchone()
    assert cle == ("l:club de gym",)
    resultat = appelle(duo.sam, POSE_UNE_CHARGE, uuid4(), "Salle de sport")
    assert resultat["outcome"] == "created"


def test_la_cle_d_une_charge_a_pastille_ne_change_pas_et_nul_ne_la_change_a_la_main(duo: Foyers) -> None:
    avec_code = pose(duo, label="Internet", code="internet", natural_key="c:internet")
    duo.admin.execute("update public.budget_charge set label = 'Fibre' where id = %s", (avec_code,))
    cle = duo.admin.execute(
        "select natural_key from public.budget_charge where id = %s", (avec_code,)
    ).fetchone()
    assert cle == ("c:internet",)
    for identifiant in (avec_code, pose(duo, label="Cinéma", natural_key="l:cinema")):
        with pytest.raises(errors.CheckViolation, match="charge_immuable"):
            duo.admin.execute(
                "update public.budget_charge set natural_key = 'autre' where id = %s", (identifiant,)
            )


def test_renommer_une_charge_par_l_api_ne_la_confond_plus_avec_l_ancienne(duo: Foyers) -> None:
    posee = appelle(duo.sam, POSE_UNE_CHARGE, uuid4(), "Salle de sport")
    charge = posee["charge"]
    corrigee = appelle(duo.sam, "select public.budget_corrige_une_charge(%s, %s, %s::jsonb)", charge["id"],
                       charge["version"], '{"label": "Club de gym"}')  # fmt: skip
    assert corrigee["status"] == "ok"
    nouvelle = appelle(duo.sam, POSE_UNE_CHARGE, uuid4(), "Salle de sport")
    assert nouvelle["outcome"] == "created"
    encore = appelle(duo.sam, POSE_UNE_CHARGE, uuid4(), "Club de gym")
    assert encore["outcome"] == "already_exists"


# ── le revenu d'une place disparaît avec sa personne ──────────────────────────────────────────────


def place(duo: Foyers, identifiant: Any) -> tuple[Any, ...]:
    ligne = duo.admin.execute(
        "select person_id, display_name, income_cents, income_confirmed_at, share_accepted_at"
        " from public.budget_seat where id = %s",
        (identifiant,),
    ).fetchone()
    assert ligne is not None
    return ligne


def test_une_place_detachee_perd_revenu_nom_et_accords_meme_hors_pause(duo: Foyers) -> None:
    pose_le_budget(duo)
    appelle_a(duo.lea, "2026-11-25 10:00:00+01", ACCEPTE, version_du_plan(duo))
    duo.admin.execute("update public.budget_seat set display_name = 'Léa' where id = %s", (duo.place_lea,))
    assert place(duo, duo.place_lea)[2:] != (None, None, None)
    duo.admin.execute("update public.budget_seat set person_id = null where id = %s", (duo.place_lea,))
    assert place(duo, duo.place_lea) == (None, None, None, None, None)
    assert place(duo, duo.place_sam)[2] == 260000
    assert duo.admin.execute(
        "select state from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == ("posed",)


def revenu_de_lea_dans_la_baseline(duo: Foyers) -> object:
    ligne = duo.admin.execute(
        "select snapshot -> 'seats' -> 1 -> 'income_cents' from public.budget_plan_baseline"
        " where household_id = %s",
        (duo.a,),
    ).fetchone()
    assert ligne is not None
    return ligne[0]


def test_la_suppression_du_compte_efface_aussi_le_revenu_de_la_baseline(duo: Foyers) -> None:
    pose_le_budget(duo)
    assert revenu_de_lea_dans_la_baseline(duo) == 140000
    with duo.admin.transaction():
        duo.admin.execute("set local role authenticated")
        duo.admin.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(duo.lea), "role": "authenticated"}),),
        )
        duo.admin.execute("select public.efface_mes_donnees()")
    duo.admin.execute("delete from auth.users where id = %s", (duo.lea,))
    assert revenu_de_lea_dans_la_baseline(duo) is None
    ligne = duo.admin.execute(
        "select snapshot -> 'seats' -> 0 -> 'income_cents' from public.budget_plan_baseline"
        " where household_id = %s",
        (duo.a,),
    ).fetchone()
    assert ligne == (260000,)


def test_la_suppression_du_compte_efface_le_revenu_de_la_place(duo: Foyers) -> None:
    pose_le_budget(duo)
    with duo.admin.transaction():
        duo.admin.execute("set local role authenticated")
        duo.admin.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(duo.lea), "role": "authenticated"}),),
        )
        duo.admin.execute("select public.efface_mes_donnees()")
    duo.admin.execute("delete from auth.users where id = %s", (duo.lea,))
    assert place(duo, duo.place_lea) == (None, None, None, None, None)
    assert place(duo, duo.place_sam)[2] == 260000


# ── la baseline : table, droits, export ───────────────────────────────────────────────────────────


def test_la_baseline_se_lit_dans_son_foyer_et_ne_s_ecrit_pas(duo: Foyers) -> None:
    pose_le_budget(duo)
    with comme(duo.admin, duo.lea, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_plan_baseline").fetchone() == (1,)
    with comme(duo.admin, uuid4(), role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_plan_baseline").fetchone() == (0,)
    for ecriture in (
        "insert into public.budget_plan_baseline (household_id, version, snapshot, accepted_at)"
        " values (gen_random_uuid(), 1, '{}', now())",
        "update public.budget_plan_baseline set version = 9",
        "delete from public.budget_plan_baseline",
    ):
        for role in ("authenticated", "service_role"):
            with pytest.raises(errors.InsufficientPrivilege), comme(duo.admin, duo.sam, role=role) as curseur:
                curseur.execute(ecriture)
    with connecte(DSN_API) as cx, pytest.raises(errors.InsufficientPrivilege):
        cx.execute("select 1 from public.budget_plan_baseline")


def test_l_export_de_la_personne_rend_la_baseline_de_son_foyer(duo: Foyers) -> None:
    pose_le_budget(duo)
    with comme(duo.admin, duo.lea, role="authenticated") as curseur:
        ligne = curseur.execute("select public.export_my_data()").fetchone()
    assert ligne is not None
    assert [b["household_id"] for b in ligne[0]["budget_plan_baselines"]] == [str(duo.a)]
    assert ligne[0]["budget_plans"]


@pytest.mark.parametrize(
    "fonction",
    [
        "public.budget_options_de_partage(int)",
        "public.budget_choisit_le_partage(int, text, int)",
        "public.budget_valide_le_budget(int)",
        "public.budget_mois_courant()",
    ],
)
def test_les_fonctions_publiques_ne_sont_executables_que_par_authenticated(
    duo: Foyers, fonction: str
) -> None:
    for role in ("anon", "service_role", "popote_api", "popote_internal"):
        ligne = duo.admin.execute(
            sql.SQL("select has_function_privilege(%s, {}::regprocedure, 'execute')").format(
                sql.Literal(fonction)
            ),
            (role,),
        ).fetchone()
        assert ligne == (False,), f"{role} sur {fonction}"
