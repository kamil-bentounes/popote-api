"""Les propositions et la baseline (migration 0166), jouées comme l'API. Sam, Léa, données inventées."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_foyers import Foyers, appelle, appelle_a, comme, version_du_plan
from _budget_mois import (
    ACCEPTE,
    LE_29_A_ZERO_HEURE,
    NOVEMBRE_20,
    VALIDE,
    pose_et_accepte,
    pose_le_budget,
    prepare,
    transferts,
)
from psycopg import errors

pytestmark = pytest.mark.integration

REVENU = "select public.budget_pose_un_revenu(%s, %s, %s)"
CHARGE = (
    "select public.budget_pose_une_charge(%s::uuid, %s, %s::uuid, %s, null::text, 1::smallint, %s::bigint,"
    " 'month', null::smallint, 'fixed')"
)
CORRIGE = "select public.budget_corrige_une_charge(%s, %s, %s::jsonb)"
RETIRE = "select public.budget_retire_une_charge(%s, %s)"
PARTAGE = "select public.budget_choisit_le_partage(%s, %s, %s)"
REPOND = "select public.budget_repond_a_une_proposition(%s, %s)"
RETIRE_PROPOSITION = "select public.budget_retire_une_proposition(%s)"
COURANTE = "select public.budget_proposition_courante()"
PREVUS = "select public.budget_virements_prevus(%s)"
DECEMBRE = "2026-12-01"
JANVIER = "2027-01-01"
LE_10_DECEMBRE = "2026-12-10 10:00:00+01"
JUILLET_1ER = "2027-07-01 10:00:00+02"


def baseline(duo: Foyers) -> dict[str, Any]:
    ligne = duo.admin.execute(
        "select snapshot from public.budget_plan_baseline where household_id = %s", (duo.a,)
    )
    resultat = ligne.fetchone()
    assert resultat is not None
    snapshot: dict[str, Any] = resultat[0]
    return snapshot


def revenu_de(duo: Foyers, place: UUID) -> int | None:
    ligne = duo.admin.execute(
        "select income_cents from public.budget_seat where id = %s", (place,)
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def propositions(duo: Foyers) -> list[tuple[Any, ...]]:
    return duo.admin.execute(
        "select kind, state, author_seat_id from public.budget_proposal"
        " where household_id = %s order by created_at",
        (duo.a,),
    ).fetchall()


def une_charge(duo: Foyers, libelle: str) -> tuple[UUID, int]:
    ligne = duo.admin.execute(
        "select id, version from public.budget_charge where household_id = %s and label = %s",
        (duo.a, libelle),
    ).fetchone()
    assert ligne is not None
    return ligne[0], ligne[1]


def lea_passe_a_zero(duo: Foyers) -> dict[str, Any]:
    resultat = appelle(duo.lea, REVENU, duo.place_lea, 0, version_du_plan(duo))
    assert resultat["status"] == "ok"
    return resultat


def montants(prevus: dict[str, Any]) -> list[int]:
    return [t["amount_cents"] for t in prevus["transfers"]]


# ── un revenu change : une proposition ────────────────────────────────────────────────────────────


def test_lea_declare_zero_euro_une_proposition_s_ouvre_et_le_virement_de_sam_reste_celui_de_la_baseline(
    duo: Foyers,
) -> None:
    pose_et_accepte(duo)
    resultat = lea_passe_a_zero(duo)
    assert resultat["proposal_id"] is not None
    assert revenu_de(duo, duo.place_lea) == 0
    assert baseline(duo)["seats"][1]["income_cents"] == 140000
    assert montants(appelle(duo.sam, PREVUS, DECEMBRE)) == [69100, 37200]
    courante = appelle(duo.sam, COURANTE)["proposal"]
    assert (courante["state"], courante["i_am_author"], courante["effective_month"]) == (
        "open",
        False,
        DECEMBRE,
    )
    assert [t["amount_cents"] for t in courante["current_transfers"]] == [69100, 37200]
    assert [t["amount_cents"] for t in courante["new_transfers"]] == [106300, 0]
    assert courante["changes"] == [
        {"type": "income", "seat_id": str(duo.place_lea), "before_cents": 140000, "after_cents": 0}
    ]
    assert appelle(duo.lea, COURANTE)["proposal"]["i_am_author"] is True


def test_sam_accepte_la_baseline_devient_le_plan_et_les_virements_suivent(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    assert appelle(duo.sam, REPOND, proposition, "accept") == {"status": "ok", "state": "accepted"}
    assert baseline(duo)["seats"][1]["income_cents"] == 0
    assert montants(appelle(duo.sam, PREVUS, DECEMBRE)) == [106300, 0]
    assert appelle(duo.sam, COURANTE)["proposal"] is None
    assert appelle(duo.lea, COURANTE)["last_answered"]["state"] == "accepted"


def test_sam_refuse_le_revenu_de_lea_revient_a_sa_valeur_acceptee(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    assert appelle(duo.sam, REPOND, proposition, "refuse") == {"status": "ok", "state": "refused"}
    assert revenu_de(duo, duo.place_lea) == 140000
    assert baseline(duo)["seats"][1]["income_cents"] == 140000
    derniere = appelle(duo.lea, COURANTE)["last_answered"]
    assert (derniere["state"], derniere["i_am_author"], derniere["author_name"] is not None) == (
        "refused",
        True,
        True,
    )
    assert propositions(duo) == [("plan", "refused", duo.place_lea)]


def test_un_second_changement_pendant_qu_elle_est_ouverte_est_refuse_sans_rien_ecrire(duo: Foyers) -> None:
    pose_et_accepte(duo)
    lea_passe_a_zero(duo)
    charge, version = une_charge(duo, "Charge 2")
    attendu = {"status": "proposition_en_cours"}
    assert appelle(duo.sam, CORRIGE, charge, version, '{"amount_cents": 6500}') == attendu
    assert appelle(duo.sam, RETIRE, charge, version) == attendu
    assert appelle(duo.sam, CHARGE, uuid4(), "shared", None, "Netflix", 1500) == attendu
    assert appelle(duo.sam, REVENU, duo.place_sam, 300000, version_du_plan(duo)) == attendu
    assert appelle(duo.sam, PARTAGE, version_du_plan(duo), "half", None) == attendu
    assert une_charge(duo, "Charge 2") == (charge, version)
    assert revenu_de(duo, duo.place_sam) == 260000
    assert len(propositions(duo)) == 1


def test_lea_la_retire_et_le_plan_revient_a_la_baseline_sam_ne_la_retire_pas(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    assert appelle(duo.sam, RETIRE_PROPOSITION, proposition) == {"status": "seul_l_auteur_retire"}
    assert appelle(duo.lea, RETIRE_PROPOSITION, proposition) == {"status": "ok", "state": "withdrawn"}
    assert appelle(duo.lea, RETIRE_PROPOSITION, proposition)["replayed"] is True
    assert revenu_de(duo, duo.place_lea) == 140000
    assert appelle(duo.sam, REPOND, proposition, "accept") == {
        "status": "proposition_close",
        "state": "withdrawn",
    }
    assert appelle(duo.sam, COURANTE)["last_answered"]["state"] == "withdrawn"


def test_l_auteur_ne_repond_pas_a_sa_propre_proposition_et_une_reponse_rejouee_ne_change_rien(
    duo: Foyers,
) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    assert appelle(duo.lea, REPOND, proposition, "accept") == {"status": "auteur_ne_repond_pas"}
    assert appelle(duo.sam, REPOND, proposition, "accept")["status"] == "ok"
    assert appelle(duo.sam, REPOND, proposition, "accept") == {
        "status": "ok",
        "state": "accepted",
        "replayed": True,
    }
    assert appelle(duo.sam, REPOND, proposition, "refuse") == {
        "status": "proposition_close",
        "state": "accepted",
    }
    assert appelle(duo.sam, REPOND, proposition, "peut-être") == {"status": "reponse_invalide"}
    assert appelle(duo.sam, REPOND, uuid4(), "accept") == {"status": "proposition_inconnue"}


def test_une_proposition_d_un_autre_foyer_est_inconnue(duo: Foyers, fabrique: Any) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    eve = fabrique.personne(fabrique.foyer()).id
    appelle(eve, "select public.budget_demarre()")
    assert appelle(eve, REPOND, proposition, "refuse") == {"status": "proposition_inconnue"}
    assert appelle(eve, RETIRE_PROPOSITION, proposition) == {"status": "proposition_inconnue"}
    assert appelle(eve, COURANTE) == {"status": "ok", "proposal": None, "last_answered": None}
    assert revenu_de(duo, duo.place_lea) == 0


# ── une charge à deux change : critère 22 ─────────────────────────────────────────────────────────


def test_l_electricite_passe_de_60_a_65_toi_694_lea_374_prevus(duo: Foyers) -> None:
    pose_et_accepte(duo)
    charge, version = une_charge(duo, "Charge 2")
    resultat = appelle(duo.sam, CORRIGE, charge, version, '{"amount_cents": 6500}')
    assert (resultat["status"], resultat["charge"]["amount_cents"]) == ("ok", 6500)
    courante = appelle(duo.lea, COURANTE)["proposal"]
    assert [t["amount_cents"] for t in courante["current_transfers"]] == [69100, 37200]
    assert [t["amount_cents"] for t in courante["new_transfers"]] == [69400, 37400]
    assert courante["new_shortfalls"] == []
    assert courante["changes"][0]["type"] == "charge_changed"
    assert courante["changes"][0]["before"]["amount_cents"] == 6000
    assert montants(appelle(duo.sam, PREVUS, DECEMBRE)) == [69100, 37200]
    appelle(duo.lea, REPOND, courante["id"], "accept")
    assert montants(appelle(duo.sam, PREVUS, DECEMBRE)) == [69400, 37400]


def test_refuser_remet_une_charge_corrigee_ajoutee_ou_retiree_comme_dans_la_baseline(duo: Foyers) -> None:
    pose_et_accepte(duo)
    avant = duo.admin.execute(
        "select id, label, amount_cents from public.budget_charge where household_id = %s order by label",
        (duo.a,),
    ).fetchall()
    gestes = {
        "corrige": lambda c, v: appelle(duo.sam, CORRIGE, c, v, '{"amount_cents": 6500, "label": "Courant"}'),
        "retire": lambda c, v: appelle(duo.sam, RETIRE, c, v),
        "ajoute": lambda c, v: appelle(duo.sam, CHARGE, uuid4(), "shared", None, "Netflix", 1500),
    }
    for geste in gestes.values():
        charge, version = une_charge(duo, "Charge 2")
        assert geste(charge, version)["status"] == "ok"
        identifiant = duo.admin.execute(
            "select id from public.budget_proposal where state = 'open' and household_id = %s", (duo.a,)
        ).fetchone()
        assert identifiant is not None
        assert appelle(duo.lea, REPOND, identifiant[0], "refuse")["state"] == "refused"
        apres = duo.admin.execute(
            "select id, label, amount_cents from public.budget_charge where household_id = %s order by label",
            (duo.a,),
        ).fetchall()
        assert apres == avant


def test_refuser_un_changement_de_regle_remet_la_regle_et_les_parts_d_autre(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = appelle(duo.sam, PARTAGE, version_du_plan(duo), "custom", 6000)["proposal_id"]
    assert baseline(duo)["share_rule"] == "income"
    ligne = duo.admin.execute(
        "select share_rule from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone()
    assert ligne == ("custom",)
    assert [t["amount_cents"] for t in appelle(duo.lea, COURANTE)["proposal"]["new_transfers"]] == [
        63800,
        42500,
    ]
    appelle(duo.lea, REPOND, proposition, "refuse")
    assert duo.admin.execute(
        "select share_rule from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == ("income",)
    assert duo.admin.execute(
        "select share_bps from public.budget_seat where household_id = %s order by slot", (duo.a,)
    ).fetchall() == [
        (None,),
        (None,),
    ]


# ── accepté d'office, sans proposition ────────────────────────────────────────────────────────────


def test_un_changement_qui_ne_touche_que_le_virement_de_son_auteur_est_accepte_d_office(duo: Foyers) -> None:
    pose_et_accepte(duo)
    duo.admin.execute("update public.budget_plan set share_rule = 'half' where household_id = %s", (duo.a,))
    duo.admin.execute("select private.budget_adopte_le_plan(%s)", (duo.a,))
    resultat = appelle(duo.sam, REVENU, duo.place_sam, 300000, version_du_plan(duo))
    assert (resultat["status"], resultat["proposal_id"]) == ("ok", None)
    assert baseline(duo)["seats"][0]["income_cents"] == 300000
    assert propositions(duo) == []


def test_renommer_une_charge_ne_change_aucun_virement_et_n_ouvre_rien(duo: Foyers) -> None:
    pose_et_accepte(duo)
    charge, version = une_charge(duo, "Charge 3")
    assert appelle(duo.sam, CORRIGE, charge, version, '{"label": "Eau"}')["proposal_id"] is None
    assert propositions(duo) == []
    assert "Eau" in [c["label"] for c in baseline(duo)["charges"]]


def test_une_charge_de_place_ne_cree_aucune_proposition(duo: Foyers) -> None:
    pose_et_accepte(duo)
    resultat = appelle(duo.sam, CHARGE, uuid4(), "seat", duo.place_lea, "Forfait de Léa", 1500)
    assert resultat["status"] == "ok"
    assert propositions(duo) == []
    lea_passe_a_zero(duo)
    assert appelle(duo.sam, CHARGE, uuid4(), "seat", duo.place_sam, "Salle", 3000)["status"] == "ok"
    refuse = duo.admin.execute(
        "select id from public.budget_proposal where household_id = %s", (duo.a,)
    ).fetchone()
    assert refuse is not None
    appelle(duo.sam, REPOND, refuse[0], "refuse")
    assert duo.admin.execute(
        "select count(*) from public.budget_charge where scope = 'seat' and household_id = %s", (duo.a,)
    ).fetchone() == (2,)


def test_celui_qui_a_pose_dit_le_revenu_de_l_autre_sans_proposition_tant_qu_elle_n_a_rien_confirme(
    duo: Foyers,
) -> None:
    pose_le_budget(duo)
    resultat = appelle(duo.sam, REVENU, duo.place_lea, 150000, version_du_plan(duo))
    assert (resultat["status"], resultat["proposal_id"]) == ("ok", None)
    assert baseline(duo)["seats"][1]["income_cents"] == 150000
    assert propositions(duo) == []
    appelle(duo.lea, ACCEPTE, version_du_plan(duo))
    assert appelle(duo.sam, REVENU, duo.place_lea, 90000, version_du_plan(duo)) == {
        "status": "revenu_de_l_autre"
    }


# ── la première fois : « Voir le détail » (A-4) ───────────────────────────────────────────────────


def test_lea_corrige_son_revenu_a_sa_premiere_ouverture_sam_accepte_le_budget_commence_apres_lui(
    duo: Foyers,
) -> None:
    version = pose_le_budget(duo)
    proposition = appelle_a(duo.lea, NOVEMBRE_20, REVENU, duo.place_lea, 120000, version)["proposal_id"]
    assert proposition is not None
    assert appelle_a(duo.lea, NOVEMBRE_20, ACCEPTE, version_du_plan(duo)) == {
        "status": "proposition_en_cours"
    }
    assert appelle_a(duo.sam, "2026-12-03 10:00:00+01", REPOND, proposition, "accept")["state"] == "accepted"
    ligne = duo.admin.execute(
        "select transfers_from::text, (select bool_and(income_confirmed_at is not null"
        " and share_accepted_at is not null) from public.budget_seat where household_id = %s)"
        " from public.budget_plan where household_id = %s",
        (duo.a, duo.a),
    ).fetchone()
    assert ligne == (JANVIER, True)
    assert baseline(duo)["seats"][1]["income_cents"] == 120000


def test_lea_refuse_par_sam_son_revenu_revient_a_celui_que_sam_avait_dit(duo: Foyers) -> None:
    version = pose_le_budget(duo)
    proposition = appelle_a(duo.lea, NOVEMBRE_20, REVENU, duo.place_lea, 120000, version)["proposal_id"]
    appelle_a(duo.sam, NOVEMBRE_20, REPOND, proposition, "refuse")
    assert revenu_de(duo, duo.place_lea) == 140000
    assert duo.admin.execute(
        "select income_confirmed_at is null from public.budget_seat where id = %s", (duo.place_lea,)
    ).fetchone() == (True,)


# ── le 29 ─────────────────────────────────────────────────────────────────────────────────────────


def test_une_proposition_ouverte_le_29_ne_change_pas_les_virements_prepares(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = appelle_a(
        duo.lea, "2026-11-25 10:00:00+01", REVENU, duo.place_lea, 0, version_du_plan(duo)
    )["proposal_id"]
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [69100, 37200]
    appelle_a(duo.sam, "2026-11-30 10:00:00+01", REPOND, proposition, "accept")
    assert [t[1] for t in transferts(duo, DECEMBRE)] == [69100, 37200]
    prepare(duo, JANVIER, "2026-12-29 00:00:00+01")
    assert [t[1] for t in transferts(duo, JANVIER)][:2] == [106300, 0]


def test_les_virements_proposes_disent_le_rattrapage_qu_ils_comprennent(duo: Foyers) -> None:
    # La copropriété (240 € par trimestre, échéance en janvier) n'a que décembre et janvier pour se garder :
    # les virements de janvier que la proposition donnerait comprennent ses 80 € qui manquent (budget § 4).
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    charge, version = une_charge(duo, "Charge 2")
    corrige = appelle_a(duo.sam, LE_10_DECEMBRE, CORRIGE, charge, version, '{"amount_cents": 6500}')
    assert corrige["status"] == "ok"
    courante = appelle_a(duo.lea, LE_10_DECEMBRE, COURANTE)["proposal"]
    assert courante["effective_month"] == JANVIER
    assert courante["new_shortfalls"] == [
        {"charge_id": str(une_charge(duo, "Charge 7")[0]), "label": "Charge 7", "amount_cents": 8000}
    ]
    appelle_a(duo.lea, LE_10_DECEMBRE, REPOND, courante["id"], "accept")
    assert appelle_a(duo.sam, LE_10_DECEMBRE, COURANTE)["last_answered"]["new_shortfalls"] == []


# ── les portes ────────────────────────────────────────────────────────────────────────────────────


def test_un_budget_en_pause_ne_se_change_pas_et_le_brouillon_garde_ses_gestes_directs(duo: Foyers) -> None:
    pose_et_accepte(duo)
    charge, version = une_charge(duo, "Charge 2")
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    attendu = {"status": "plan_non_modifiable", "state": "paused"}
    assert appelle(duo.sam, CORRIGE, charge, version, '{"amount_cents": 6500}') == attendu
    assert appelle(duo.sam, REVENU, duo.place_sam, 1, version_du_plan(duo)) == attendu
    assert appelle(duo.sam, PARTAGE, version_du_plan(duo), "half", None) == attendu
    assert appelle(duo.sam, RETIRE, charge, version) == attendu


def test_le_foyer_lit_ses_propositions_et_ne_les_ecrit_pas(duo: Foyers, fabrique: Any) -> None:
    pose_et_accepte(duo)
    lea_passe_a_zero(duo)
    eve = fabrique.personne(fabrique.foyer()).id
    with comme(duo.admin, duo.sam, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_proposal").fetchone() == (1,)
    with comme(duo.admin, eve, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_proposal").fetchone() == (0,)
    for ecriture in (
        "update public.budget_proposal set state = 'accepted'",
        "delete from public.budget_proposal",
    ):
        for role in ("authenticated", "service_role"):
            with pytest.raises(errors.InsufficientPrivilege), comme(duo.admin, duo.sam, role=role) as curseur:
                curseur.execute(ecriture)


def test_deux_propositions_de_plan_ne_s_ouvrent_pas_ensemble_mais_une_du_reste_le_peut(duo: Foyers) -> None:
    pose_et_accepte(duo)
    lea_passe_a_zero(duo)
    with pytest.raises(errors.UniqueViolation), comme(duo.admin, None) as curseur:
        curseur.execute(
            "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
            " values (%s, 'review', %s, 1, '[]')",
            (duo.a, duo.place_sam),
        )
    with comme(duo.admin, None) as curseur:
        curseur.execute(
            "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
            " values (%s, 'leftover', %s, 1, '[]')",
            (duo.a, duo.place_sam),
        )


def test_le_contenu_d_une_proposition_et_sa_reponse_ne_se_reecrivent_pas(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    for colonne in ("changes = '[]'", "kind = 'review'", "author_seat_id = %s"):
        with (
            pytest.raises(errors.CheckViolation, match="proposition_figee"),
            comme(duo.admin, None) as curseur,
        ):
            curseur.execute(
                f"update public.budget_proposal set {colonne} where id = %s",  # noqa: S608
                ((duo.place_sam, proposition) if "%s" in colonne else (proposition,)),
            )
    appelle(duo.sam, REPOND, proposition, "refuse")
    with pytest.raises(errors.CheckViolation, match="proposition_figee"), comme(duo.admin, None) as curseur:
        curseur.execute("update public.budget_proposal set state = 'accepted' where id = %s", (proposition,))


def test_l_export_de_la_personne_rend_les_propositions_de_son_foyer(duo: Foyers) -> None:
    pose_et_accepte(duo)
    lea_passe_a_zero(duo)
    with comme(duo.admin, duo.sam, role="authenticated") as curseur:
        ligne = curseur.execute("select public.export_my_data()").fetchone()
    assert ligne is not None
    assert [p["state"] for p in ligne[0]["budget_proposals"]] == ["open"]


# ── ce qu'une proposition ouverte ne laisse pas faire ─────────────────────────────────────────────


def test_celui_qui_a_pose_ne_dit_pas_le_revenu_de_l_autre_pendant_une_proposition(duo: Foyers) -> None:
    pose_le_budget(duo)
    charge, version = une_charge(duo, "Charge 2")
    appelle(duo.sam, CORRIGE, charge, version, '{"amount_cents": 6500}')
    avant = baseline(duo)
    assert appelle(duo.sam, REVENU, duo.place_lea, 150000, version_du_plan(duo)) == {
        "status": "proposition_en_cours"
    }
    assert baseline(duo) == avant
    assert revenu_de(duo, duo.place_lea) == 140000


def test_la_baseline_ne_s_ecrit_pas_pendant_une_proposition(duo: Foyers) -> None:
    pose_et_accepte(duo)
    lea_passe_a_zero(duo)
    with pytest.raises(errors.CheckViolation, match="proposition_ouverte"), comme(duo.admin, None) as curseur:
        curseur.execute("select private.budget_adopte_le_plan(%s)", (duo.a,))


def test_une_proposition_ne_se_regle_pas_sur_un_budget_en_pause(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    assert appelle(duo.sam, REPOND, proposition, "refuse") == {"status": "plan_non_pose"}
    assert appelle(duo.lea, RETIRE_PROPOSITION, proposition) == {"status": "plan_non_pose"}


def test_accepter_la_proposition_d_un_auteur_parti_ne_donne_aucun_accord_a_sa_place_vide(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    duo.admin.execute("update public.budget_seat set person_id = null where id = %s", (duo.place_lea,))
    appelle(duo.sam, REPOND, proposition, "accept")
    ligne = duo.admin.execute(
        "select income_confirmed_at is null, share_accepted_at is null from public.budget_seat where id = %s",
        (duo.place_lea,),
    ).fetchone()
    assert ligne == (True, True)


def test_un_refus_d_avant_la_derniere_pose_ne_se_redit_pas(duo: Foyers) -> None:
    """Le refus de Léa se dit à Sam tant que le plan vit, dans `last_answered` comme dans sa bulle ; en pause,
    puis une fois le budget reposé à deux, il ne parle plus du budget en cours (un départ refuse la
    proposition qui attendait la personne partie, 0225)."""

    def refus_a_lire() -> UUID | None:
        ligne = duo.admin.execute("select private.budget_refus_a_lire(%s, %s)", (duo.a, duo.sam)).fetchone()
        assert ligne is not None
        refus: UUID | None = ligne[0]
        return refus

    pose_et_accepte(duo)
    charge, version = une_charge(duo, "Charge 2")
    proposee = appelle_a(
        duo.sam, "2026-11-20 10:00:00+01", CORRIGE, charge, version, '{"amount_cents": 6500}'
    )
    appelle_a(duo.lea, "2026-11-20 11:00:00+01", REPOND, proposee["proposal_id"], "refuse")
    refus = appelle_a(duo.sam, "2026-11-20 12:00:00+01", COURANTE)["last_answered"]
    assert (refus["state"], refus["i_am_author"]) == ("refused", True)
    assert str(refus_a_lire()) == proposee["proposal_id"]

    duo.admin.execute("update public.budget_plan set state = 'paused' where household_id = %s", (duo.a,))
    assert appelle_a(duo.sam, "2026-12-01 10:00:00+01", COURANTE)["last_answered"] is None
    assert refus_a_lire() is None

    duo.admin.execute(
        "update public.budget_plan set state = 'drafting', share_rule = 'half' where household_id = %s",
        (duo.a,),
    )
    assert appelle_a(duo.lea, "2027-02-10 10:00:00+01", VALIDE, version_du_plan(duo))["status"] == "ok"
    assert appelle_a(duo.sam, "2027-02-10 11:00:00+01", COURANTE)["last_answered"] is None
    assert refus_a_lire() is None


def test_le_depart_efface_les_revenus_dans_les_propositions(duo: Foyers) -> None:
    pose_et_accepte(duo)
    lea_passe_a_zero(duo)
    duo.admin.execute("update public.budget_seat set person_id = null where id = %s", (duo.place_lea,))
    ligne = duo.admin.execute(
        "select changes from public.budget_proposal where household_id = %s", (duo.a,)
    ).fetchone()
    assert ligne == ([{"type": "income", "seat_id": str(duo.place_lea)}],)


# ── le mois d'effet, l'accord d'office, la première fois dans l'autre sens ────────────────────────


def test_le_mois_d_effet_est_le_premier_virement_pas_encore_prepare(duo: Foyers) -> None:
    pose_et_accepte(duo)
    prepare(duo, DECEMBRE, LE_29_A_ZERO_HEURE)
    charge, version = une_charge(duo, "Charge 2")
    appelle_a(duo.sam, "2026-11-30 10:00:00+01", CORRIGE, charge, version, '{"amount_cents": 6500}')
    courante = appelle_a(duo.lea, "2026-11-30 11:00:00+01", COURANTE)["proposal"]
    assert courante["effective_month"] == JANVIER


def test_avant_le_premier_accord_le_mois_d_effet_suit_le_mois_courant(duo: Foyers) -> None:
    version = pose_le_budget(duo)
    proposition = appelle_a(duo.lea, "2026-12-03 10:00:00+01", REVENU, duo.place_lea, 120000, version)[
        "proposal_id"
    ]
    courante = appelle_a(duo.sam, "2026-12-03 11:00:00+01", COURANTE)["proposal"]
    assert courante["effective_month"] == JANVIER
    appelle_a(duo.sam, "2026-12-03 12:00:00+01", REPOND, proposition, "accept")
    reponse = appelle_a(duo.lea, "2027-03-20 10:00:00+01", COURANTE)["last_answered"]
    assert reponse["effective_month"] == JANVIER


def test_un_changement_de_lea_qui_ne_touche_que_sa_part_est_accepte_d_office(duo: Foyers) -> None:
    pose_et_accepte(duo, regle="half")
    resultat = appelle(duo.lea, REVENU, duo.place_lea, 90000, version_du_plan(duo))
    assert (resultat["status"], resultat["proposal_id"]) == ("ok", None)
    assert baseline(duo)["seats"][1]["income_cents"] == 90000
    assert propositions(duo) == []


def test_sam_propose_avant_le_d_accord_de_lea_elle_accepte_et_donne_ainsi_le_sien(duo: Foyers) -> None:
    pose_le_budget(duo)
    charge, version = une_charge(duo, "Charge 2")
    appelle_a(duo.sam, NOVEMBRE_20, CORRIGE, charge, version, '{"amount_cents": 6500}')
    proposition = duo.admin.execute(
        "select id from public.budget_proposal where household_id = %s", (duo.a,)
    ).fetchone()
    assert proposition is not None
    appelle_a(duo.lea, "2026-12-02 10:00:00+01", REPOND, proposition[0], "accept")
    ligne = duo.admin.execute(
        "select bool_and(income_confirmed_at is not null and share_accepted_at is not null),"
        " max(p.transfers_from)::text"
        " from public.budget_seat s join public.budget_plan p on p.household_id = s.household_id"
        " where s.household_id = %s",
        (duo.a,),
    ).fetchone()
    assert ligne == (True, JANVIER)


def test_une_acceptation_ordinaire_ne_deplace_pas_le_debut_des_virements(duo: Foyers) -> None:
    pose_et_accepte(duo)
    charge, version = une_charge(duo, "Charge 2")
    proposition = appelle(duo.sam, CORRIGE, charge, version, '{"amount_cents": 6500}')["proposal_id"]
    appelle_a(duo.lea, "2027-02-10 10:00:00+01", REPOND, proposition, "accept")
    debut = duo.admin.execute(
        "select transfers_from::text from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone()
    assert debut == (DECEMBRE,)


def test_accepter_des_mois_apres_le_debut_ne_fige_pas_le_premier_mois_jamais_prepare(duo: Foyers) -> None:
    pose_et_accepte(duo)
    charge, version = une_charge(duo, "Charge 2")
    corrige = appelle_a(duo.sam, JUILLET_1ER, CORRIGE, charge, version, '{"amount_cents": 50000}')
    resultat = appelle_a(duo.lea, JUILLET_1ER, REPOND, corrige["proposal_id"], "accept")
    assert resultat == {"status": "ok", "state": "accepted"}
    mois = duo.admin.execute("select month from public.budget_month where household_id = %s", (duo.a,))
    assert mois.fetchall() == []
    assert transferts(duo, DECEMBRE) == []


def test_deux_revenus_a_zero_sous_selon_les_revenus_ne_se_posent_pas_sur_un_budget_pose(duo: Foyers) -> None:
    pose_et_accepte(duo)
    proposition = lea_passe_a_zero(duo)["proposal_id"]
    appelle(duo.sam, REPOND, proposition, "accept")
    assert appelle(duo.sam, REVENU, duo.place_sam, 0, version_du_plan(duo)) == {
        "status": "regle_indisponible"
    }
    assert revenu_de(duo, duo.place_sam) == 260000
