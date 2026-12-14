"""« Je l'ajoute à tes charges ? » et « C'était pour le foyer ? » (0218, spec Budget § 8.1, § 9 ; D43).

Le banc est celui de `_budget_perso`. Une suggestion naît d'une opération perso « Pas prévu » et ne garde que
le code du dictionnaire : le nom de la charge vient du catalogue ou de la personne, jamais du libellé de la
banque.
« Oui » à « pour le foyer » n'écrit rien : la validation du bloc d'avance, plus tard, note l'avance et range
l'opération dans la même transaction.
"""

import asyncio
import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_foyers import Foyers, appelle, pose
from _budget_perso import Perso, corrige, lis, rangee, version
from _course import course
from psycopg.types.json import Jsonb

from popote_api.domain.budget import catalogue
from popote_api.domain.budget.commercants import COMMERCANTS

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("pose un déclencheur sur budget_operation : verrou exclusif"),
]

PROPOSE = "select public.budget_propose_une_charge_perso(%s, %s)"
VALIDE = "select public.budget_valide_une_suggestion(%s, %s, %s, %s, %s, %s)"
ECARTE = "select public.budget_ecarte_une_suggestion(%s)"
REPOND = "select public.budget_repond_pour_le_foyer(%s, %s)"
NOTE = "select public.budget_note_une_avance(%s, %s, %s, %s, %s, %s)"
PHARMACIE = "PHARMACIE DU CENTRE"


def propose(p: Perso, qui: UUID, op: UUID, suggestion: UUID | None = None) -> Any:
    p.scene.moi(qui)
    return p.scene.appel(PROPOSE, suggestion or uuid4(), op)


def accepte(p: Perso, qui: UUID, suggestion: UUID, nom: str = "Pharmacie", centimes: int = 3000) -> Any:
    p.scene.moi(qui)
    return p.scene.appel(VALIDE, suggestion, nom, centimes, "month", 6, None)


def ecarte(p: Perso, qui: UUID, suggestion: UUID) -> Any:
    p.scene.moi(qui)
    return p.scene.appel(ECARTE, suggestion)


def repond(p: Perso, qui: UUID, op: UUID, reponse: str) -> Any:
    p.scene.moi(qui)
    return p.scene.appel(REPOND, op, reponse)


def note(
    p: Perso, qui: UUID, depuis: UUID | None, lignes: list[dict[str, Any]], bloc: UUID | None = None
) -> Any:
    p.scene.moi(qui)
    return p.scene.appel(
        NOTE, bloc or uuid4(), p.scene.f.place_sam, p.jour(1), Jsonb(lignes), "reimburse", depuis
    )


def suggestion_de(p: Perso, suggestion: UUID) -> tuple[Any, ...] | None:
    return p.scene.un(
        "select state, theme, suggested_code, charge_id from public.budget_personal_charge_suggestion"
        " where id = %s",
        suggestion,
    )


def charges_de_la_place(p: Perso, place: UUID) -> list[tuple[Any, ...]]:
    p.scene.cx.execute("reset role")
    return p.scene.cx.execute(
        "select label, code, theme, amount_cents, nature from public.budget_charge where owner_seat_id = %s"
        " order by label",
        (place,),
    ).fetchall()


def avances(p: Perso) -> list[tuple[Any, ...]]:
    p.scene.cx.execute("reset role")
    return p.scene.cx.execute(
        "select a.origin, a.total_cents, a.payer_seat_id, a.state from public.budget_advance a"
        " where a.household_id = %s order by a.created_at, a.id",
        (p.scene.f.a,),
    ).fetchall()


def le_foyer_vu_par(p: Perso, qui: UUID) -> dict[str, Any]:
    """Les agrégats du foyer, sans le compteur « à ranger » de son propre perso."""
    return {cle: valeur for cle, valeur in p.etat(qui).items() if cle != "personal_mine"}


def pharmacie(p: Perso, jour: int = 1) -> UUID:
    (op,) = lis(p, p.sam, (p.jour(jour), -1800, PHARMACIE))
    return op


def avances_ouvertes(p: Perso) -> None:
    """Le budget est posé et ses virements commencent ce mois : une avance peut se noter."""
    p.scene.cx.execute("reset role")
    p.scene.cx.execute(
        "update public.budget_plan set transfers_from = %s where household_id = %s", (p.mois, p.scene.f.a)
    )


# ── « Je l'ajoute à tes charges ? » ──────────────────────────────────────────────────────────────────────


def test_le_theme_d_une_enseigne_est_celui_de_sa_pastille_au_catalogue(perso: Perso) -> None:
    for code in COMMERCANTS:
        theme = perso.scene.un("select private.budget_theme_de_pastille(%s)", code)
        assert theme is not None
        assert catalogue.themes_de(code) == (theme[0],), code
    assert perso.scene.un("select private.budget_theme_de_pastille('inconnu')") == (None,)


def test_pharmacie_dix_huit_euros_suggere_le_theme_et_le_code_jamais_le_libelle(perso: Perso) -> None:
    f = perso.scene.f
    op = pharmacie(perso)
    assert rangee(perso, op) == ("proposed", "unplanned", None, True, None, perso.jour(1), 1)
    suggestion = uuid4()

    assert propose(perso, f.sam, op, suggestion) == {"status": "ok", "id": str(suggestion), "created": True}
    assert suggestion_de(perso, suggestion) == ("open", 6, "pharmacy", None)
    colonnes = perso.scene.cx.execute(
        "select string_agg(column_name, ',' order by column_name) from information_schema.columns"
        " where table_schema = 'public' and table_name = 'budget_personal_charge_suggestion'"
    ).fetchone()
    assert colonnes is not None
    assert "label" not in colonnes[0].split(",")
    # Rien d'autre n'est écrit avant « Valider ».
    assert charges_de_la_place(perso, f.place_sam) == [
        ("Mes restos", "restaurants", 4, 6000, "post"), ("Salle de sport Gymnase", None, 2, 2990, "fixed"),
    ]  # fmt: skip
    assert rangee(perso, op) == ("proposed", "unplanned", None, True, None, perso.jour(1), 1)


def test_une_enseigne_inconnue_suggere_sans_code_ni_theme(perso: Perso) -> None:
    (op,) = lis(perso, perso.sam, (perso.jour(1), -2500, "BOUTIQUE XYZ"))
    assert corrige(perso, perso.scene.f.sam, op, "unplanned", None)["status"] == "ok"
    suggestion = uuid4()
    assert propose(perso, perso.scene.f.sam, op, suggestion)["created"] is True
    assert suggestion_de(perso, suggestion) == ("open", None, None, None)


def test_proposer_rejoue_la_meme_suggestion_et_une_seule_par_operation(perso: Perso) -> None:
    f = perso.scene.f
    op, autre = pharmacie(perso), pharmacie(perso)
    suggestion = uuid4()
    assert propose(perso, f.sam, op, suggestion)["created"] is True
    assert propose(perso, f.sam, op, suggestion) == {"status": "ok", "id": str(suggestion), "created": False}
    # Une autre clé pour la même opération rend celle qui existe.
    assert propose(perso, f.sam, op) == {"status": "ok", "id": str(suggestion), "created": False}
    # La même clé pour une autre opération est un conflit.
    assert propose(perso, f.sam, autre, suggestion) == {"status": "conflit_de_cle"}


def test_seul_un_debit_pas_prevu_de_son_perso_se_suggere(perso: Perso) -> None:
    f = perso.scene.f
    resto, carrefour, avoir = lis(
        perso, perso.sam,
        (perso.jour(1), -3200, "BRASSERIE DU PORT"), (perso.jour(1), -4520, "CB CARREFOUR"),
        (perso.jour(1), 1800, PHARMACIE),
    )  # fmt: skip
    (joint,) = lis(perso, perso.joint, (perso.jour(1), -1800, PHARMACIE))
    (de_lea,) = lis(perso, perso.lea, (perso.jour(1), -1800, PHARMACIE))
    assert corrige(perso, f.sam, avoir, "unplanned", None)["status"] == "ok"
    for op in (resto, carrefour, avoir):
        assert propose(perso, f.sam, op) == {"status": "hors_pas_prevu"}, op
    assert propose(perso, f.sam, joint) == {"status": "introuvable"}
    assert propose(perso, f.sam, de_lea) == {"status": "compte_d_un_autre"}
    assert propose(perso, f.sam, uuid4()) == {"status": "introuvable"}
    assert perso.scene.un(
        "select count(*) from public.budget_personal_charge_suggestion where household_id = %s", f.a
    ) == (0,)


def test_valider_pose_la_charge_monte_le_prevu_et_range_l_operation_et_la_suivante(perso: Perso) -> None:
    f = perso.scene.f
    op = pharmacie(perso)
    suggestion = uuid4()
    propose(perso, f.sam, op, suggestion)
    avant = {qui: le_foyer_vu_par(perso, qui) for qui in (f.sam, f.lea)}
    prevu_avant = theme_6_prevu(perso)

    resultat = accepte(perso, f.sam, suggestion)

    assert resultat["status"] == "ok"
    charge = UUID(resultat["charge"]["id"])
    assert resultat["charge"] | {"id": None, "version": None} == {
        "id": None, "scope": "seat", "owner_seat_id": str(f.place_sam), "label": "Pharmacie",
        "code": "pharmacy", "theme": 6, "amount_cents": 3000, "monthly_cents": 3000, "period": "month",
        "due_month": None, "nature": "post", "version": None,
    }  # fmt: skip
    assert theme_6_prevu(perso) == prevu_avant + 3000
    assert suggestion_de(perso, suggestion) == ("validated", 6, "pharmacy", charge)
    assert rangee(perso, op) == ("validated", "post", charge, False, None, perso.jour(1), 2)
    regle = perso.scene.un(
        "select pattern, target_kind, charge_id, source, owner_person_id from public.budget_label_rule"
        " where owner_person_id = %s and pattern = 'pharmacie du centre'",
        f.sam,
    )
    assert regle == ("pharmacie du centre", "post", charge, "correction", f.sam)
    (suivante,) = lis(perso, perso.sam, (perso.jour(2), -2450, PHARMACIE))
    assert rangee(perso, suivante) == ("proposed", "post", charge, False, None, perso.jour(1), 1)
    # Rien du foyer n'a bougé.
    assert {qui: le_foyer_vu_par(perso, qui) for qui in (f.sam, f.lea)} == avant


def theme_6_prevu(p: Perso) -> int:
    p.scene.moi(p.scene.f.sam)
    compte = p.scene.appel("select public.budget_mon_compte(%s, %s)", p.scene.f.place_sam, p.mois)
    return next((t["planned"]["amount_cents"] for t in compte["themes"] if t["theme"] == 6), 0)


def test_valider_rejoue_et_ne_pose_qu_une_charge(perso: Perso) -> None:
    f = perso.scene.f
    op = pharmacie(perso)
    suggestion = uuid4()
    propose(perso, f.sam, op, suggestion)
    premier = accepte(perso, f.sam, suggestion)
    assert accepte(perso, f.sam, suggestion, nom="Autre chose", centimes=1) == premier
    assert [c[0] for c in charges_de_la_place(perso, f.place_sam)].count("Pharmacie") == 1
    assert version(perso, op) == 2


def test_valider_sur_une_charge_du_meme_nom_la_reprend_ou_dit_qu_elle_existe(perso: Perso) -> None:
    f = perso.scene.f
    perso.scene.cx.execute("reset role")
    existante = pose(
        f, label="Pharmacie", code="pharmacy", amount_cents=3000, natural_key="pharmacie", nature="post",
        theme=6, scope="seat", owner_seat_id=f.place_sam,
    )  # fmt: skip
    une, deux = (uuid4(), uuid4())
    # La charge existe : l'enseigne se range dessus. Une suggestion ne naît que d'un « Pas prévu » corrigé.
    for suggestion in (une, deux):
        op = pharmacie(perso)
        assert corrige(perso, f.sam, op, "unplanned", None)["status"] == "ok"
        propose(perso, f.sam, op, suggestion)
    assert accepte(perso, f.sam, une)["charge"]["id"] == str(existante)
    refus = accepte(perso, f.sam, deux, centimes=4500)
    assert (refus["status"], refus["charge"]["id"]) == ("charge_existe", str(existante))
    assert suggestion_de(perso, deux) == ("open", 6, "pharmacy", None)


def test_valider_refuse_ce_que_la_pose_d_une_charge_refuse(perso: Perso) -> None:
    f = perso.scene.f
    suggestion = uuid4()
    propose(perso, f.sam, pharmacie(perso), suggestion)
    perso.scene.moi(f.sam)
    assert perso.scene.appel(VALIDE, suggestion, " ", 3000, "month", 6, None) == {
        "status": "libelle_invalide"
    }
    assert perso.scene.appel(VALIDE, suggestion, "Pharmacie", 0, "month", 6, None) == {
        "status": "montant_invalide"
    }
    assert perso.scene.appel(VALIDE, suggestion, "Pharmacie", 3000, "year", 6, None) == {
        "status": "echeance_manquante"
    }
    assert perso.scene.appel(VALIDE, suggestion, "Pharmacie", 3000, "month", 9, None) == {
        "status": "theme_invalide"
    }
    assert suggestion_de(perso, suggestion) == ("open", 6, "pharmacy", None)


def test_un_autre_theme_que_celui_de_l_enseigne_pose_la_charge_sans_code(perso: Perso) -> None:
    f = perso.scene.f
    suggestion = uuid4()
    propose(perso, f.sam, pharmacie(perso), suggestion)
    perso.scene.moi(f.sam)
    resultat = perso.scene.appel(VALIDE, suggestion, "Santé", 3000, "month", 5, None)
    assert (resultat["charge"]["code"], resultat["charge"]["theme"]) == (None, 5)


def test_une_regle_de_trop_annule_toute_la_validation(perso: Perso) -> None:
    f = perso.scene.f
    op = pharmacie(perso)
    suggestion = uuid4()
    propose(perso, f.sam, op, suggestion)
    perso.scene.cx.execute("reset role")
    perso.scene.cx.execute(
        "insert into public.budget_label_rule (household_id, owner_person_id, pattern, target_kind, source)"
        " select %s, %s, 'motif ' || n, 'other', 'history' from generate_series(1, 500) n",
        (f.a, f.sam),
    )
    assert accepte(perso, f.sam, suggestion) == {"status": "trop_de_regles"}
    assert "Pharmacie" not in [c[0] for c in charges_de_la_place(perso, f.place_sam)]
    assert suggestion_de(perso, suggestion) == ("open", 6, "pharmacy", None)
    assert rangee(perso, op) == ("proposed", "unplanned", None, True, None, perso.jour(1), 1)


def test_non_juste_cette_fois_clot_la_suggestion_et_laisse_l_operation_pas_prevu(perso: Perso) -> None:
    f = perso.scene.f
    op = pharmacie(perso)
    suggestion = uuid4()
    propose(perso, f.sam, op, suggestion)

    assert ecarte(perso, f.sam, suggestion) == {"status": "ok"}
    assert ecarte(perso, f.sam, suggestion) == {"status": "ok"}

    assert suggestion_de(perso, suggestion) == ("dismissed", 6, "pharmacy", None)
    assert rangee(perso, op) == ("proposed", "unplanned", None, True, None, perso.jour(1), 1)
    assert accepte(perso, f.sam, suggestion) == {"status": "suggestion_close"}
    # La suivante du même libellé est de nouveau « Pas prévu », et se suggère de nouveau.
    (suivante,) = lis(perso, perso.sam, (perso.jour(2), -2450, PHARMACIE))
    assert rangee(perso, suivante) == ("proposed", "unplanned", None, True, None, perso.jour(1), 1)
    assert propose(perso, f.sam, suivante)["created"] is True
    # Une validée ne s'écarte plus.
    validee = uuid4()
    propose(perso, f.sam, pharmacie(perso), validee)
    accepte(perso, f.sam, validee)
    assert ecarte(perso, f.sam, validee) == {"status": "suggestion_close"}


def test_lea_lit_mais_ne_propose_ni_ne_valide_ni_n_ecarte_pour_sam(perso: Perso) -> None:
    f = perso.scene.f
    op = pharmacie(perso)
    suggestion = uuid4()
    propose(perso, f.sam, op, suggestion)
    assert propose(perso, f.lea, op) == {"status": "compte_d_un_autre"}
    assert accepte(perso, f.lea, suggestion) == {"status": "compte_d_un_autre"}
    assert ecarte(perso, f.lea, suggestion) == {"status": "compte_d_un_autre"}
    assert suggestion_de(perso, suggestion) == ("open", 6, "pharmacy", None)
    # Elle ne lit pas les suggestions de Sam : un code dit déjà « pharmacie ».
    perso.scene.moi(f.lea)
    assert perso.scene.cx.execute(
        "select count(*) from public.budget_personal_charge_suggestion"
    ).fetchone() == (0,)
    perso.scene.moi(f.sam)
    assert perso.scene.cx.execute(
        "select count(*) from public.budget_personal_charge_suggestion"
    ).fetchone() == (1,)


def test_une_suggestion_d_ailleurs_ou_inconnue_est_introuvable(perso: Perso) -> None:
    f = perso.scene.f
    suggestion = uuid4()
    propose(perso, f.sam, pharmacie(perso), suggestion)
    for geste in (lambda: accepte(perso, f.eve, suggestion), lambda: ecarte(perso, f.eve, suggestion)):
        assert geste() == {"status": "suggestion_introuvable"}
    assert accepte(perso, f.sam, uuid4()) == {"status": "suggestion_introuvable"}


def test_debrancher_apres_la_validation_garde_la_charge_sans_lien(perso: Perso) -> None:
    f = perso.scene.f
    op = pharmacie(perso)
    suggestion = uuid4()
    propose(perso, f.sam, op, suggestion)
    charge = accepte(perso, f.sam, suggestion)["charge"]["id"]
    perso.scene.cx.execute("reset role")
    perso.scene.cx.execute("select private.budget_efface_les_donnees_lues(%s, true)", (perso.sam[0],))
    assert rangee(perso, op) is None
    assert suggestion_de(perso, suggestion) is None
    assert perso.scene.un("select label from public.budget_charge where id = %s", charge) == ("Pharmacie",)


def test_partir_efface_ses_suggestions(perso: Perso) -> None:
    f = perso.scene.f
    suggestion = uuid4()
    propose(perso, f.sam, pharmacie(perso), suggestion)
    perso.scene.cx.execute("reset role")
    perso.scene.cx.execute("select private.budget_apres_un_depart(%s)", (f.sam,))
    assert suggestion_de(perso, suggestion) is None


# ── « C'était pour le foyer ? » ───────────────────────────────────────────────────────────────────────────


def test_oui_rend_le_brouillon_de_l_avance_et_n_ecrit_rien(perso: Perso) -> None:
    f = perso.scene.f
    (carrefour,) = lis(perso, perso.sam, (perso.jour(1), -4520, "CB CARREFOUR 30/11"))
    avant = rangee(perso, carrefour)
    foyer_avant = {qui: le_foyer_vu_par(perso, qui) for qui in (f.sam, f.lea)}

    assert repond(perso, f.sam, carrefour, "yes") == {
        "status": "ok",
        "advance_draft": {
            "charge_id": str(perso.courses), "kind": "post", "amount_cents": 4520,
            "incurred_on": perso.jour(1), "payer_seat_id": str(f.place_sam),
        },
    }  # fmt: skip
    assert rangee(perso, carrefour) == avant
    assert avances(perso) == []
    assert {qui: le_foyer_vu_par(perso, qui) for qui in (f.sam, f.lea)} == foyer_avant


def test_oui_sans_charge_du_foyer_reconnue_rend_un_brouillon_sans_charge(perso: Perso) -> None:
    f = perso.scene.f
    (op,) = lis(perso, perso.sam, (perso.jour(1), -2500, "BOUTIQUE XYZ"))
    assert repond(perso, f.sam, op, "yes")["advance_draft"] == {
        "charge_id": None, "kind": None, "amount_cents": 2500, "incurred_on": perso.jour(1),
        "payer_seat_id": str(f.place_sam),
    }  # fmt: skip


def test_non_range_l_operation_pas_prevu_ou_sur_une_charge_a_moi(perso: Perso) -> None:
    f = perso.scene.f
    carrefour, resto = lis(
        perso, perso.sam, (perso.jour(1), -4520, "CB CARREFOUR"), (perso.jour(1), -3200, "BRASSERIE DU PORT")
    )
    assert repond(perso, f.sam, carrefour, "no") == {"status": "ok", "version": 2}
    assert rangee(perso, carrefour) == ("proposed", "unplanned", None, False, None, perso.jour(1), 2)
    assert repond(perso, f.sam, resto, "no") == {"status": "ok", "version": 2}
    assert rangee(perso, resto) == ("proposed", "post", perso.restos, False, None, perso.jour(1), 2)


def test_seul_le_titulaire_repond_et_seulement_pour_un_debit(perso: Perso) -> None:
    f = perso.scene.f
    carrefour, avoir = lis(
        perso, perso.sam, (perso.jour(1), -4520, "CB CARREFOUR"), (perso.jour(1), 2000, "AVOIR")
    )
    (joint,) = lis(perso, perso.joint, (perso.jour(1), -4520, "CB CARREFOUR"))
    for reponse in ("yes", "no"):
        assert repond(perso, f.lea, carrefour, reponse) == {"status": "compte_d_un_autre"}
        assert repond(perso, f.sam, avoir, reponse) == {"status": "etiquette_hors_liste"}
        assert repond(perso, f.sam, joint, reponse) == {"status": "introuvable"}
    assert repond(perso, f.sam, carrefour, "peut-etre") == {"status": "parametre_invalide"}
    assert rangee(perso, carrefour) == ("to_tell", None, None, False, "for_household", perso.jour(1), 1)


def test_une_validee_d_un_mois_passe_ne_se_repond_plus(perso: Perso) -> None:
    f = perso.scene.f
    (op,) = lis(perso, perso.sam, (perso.jour(1), -4520, "CB CARREFOUR"))
    perso.scene.cx.execute("reset role")
    passe = (perso.mois - timedelta(days=1)).replace(day=1)
    perso.scene.cx.execute(
        "update public.budget_operation set state = 'validated', label_kind = 'unplanned',"
        " household_question = null, op_date = %s, counted_month = %s, validated_at = now(),"
        " validated_by = %s where id = %s",
        (passe, passe, f.sam, op),
    )
    assert repond(perso, f.sam, op, "no") == {"status": "mois_clos"}
    assert propose(perso, f.sam, op) == {"status": "mois_clos"}
    avances_ouvertes(perso)
    assert note(perso, f.sam, op, [ligne_courses(perso, 4520)]) == {"status": "mois_clos"}


# ── La validation du bloc depuis une opération ───────────────────────────────────────────────────────────


def ligne_courses(p: Perso, centimes: int) -> dict[str, Any]:
    return {"kind": "post", "charge_id": str(p.courses), "amount_cents": centimes}


def test_la_validation_du_bloc_note_l_avance_et_range_l_operation_ensemble(perso: Perso) -> None:
    f = perso.scene.f
    avances_ouvertes(perso)
    (carrefour,) = lis(perso, perso.sam, (perso.jour(1), -4520, "CB CARREFOUR"))
    bloc = uuid4()

    avance = note(perso, f.sam, carrefour, [ligne_courses(perso, 4520)], bloc)

    assert (avance["status"], avance["id"], avance["state"]) == ("ok", str(bloc), "confirmed")
    assert str(carrefour) not in str(avance)
    assert avances(perso) == [("personal_account", 4520, f.place_sam, "confirmed")]
    assert rangee(perso, carrefour) == ("validated", "for_household", None, False, None, perso.jour(1), 2)
    # Rejouée, la même avance ; un second bloc sur la même opération n'en fait pas deux.
    assert note(perso, f.sam, carrefour, [ligne_courses(perso, 4520)], bloc) == avance
    assert note(perso, f.sam, carrefour, [ligne_courses(perso, 4520)]) == {"status": "already_for_household"}
    assert len(avances(perso)) == 1
    # L'avance ne garde rien de l'opération : ni clé, ni libellé.
    colonnes = perso.scene.un(
        "select string_agg(column_name, ',') from information_schema.columns"
        " where table_schema = 'public' and table_name in ('budget_advance', 'budget_advance_line')"
    )
    assert colonnes is not None
    assert "operation" not in colonnes[0]
    assert perso.scene.un("select label from public.budget_advance_line where advance_id = %s", bloc) == (
        "Courses",
    )
    # Le foyer ne la répond plus.
    assert repond(perso, f.sam, carrefour, "yes") == {"status": "already_for_household"}


def test_une_erreur_apres_l_avance_annule_aussi_le_rangement(perso: Perso) -> None:
    f = perso.scene.f
    avances_ouvertes(perso)
    (carrefour,) = lis(perso, perso.sam, (perso.jour(1), -4520, "CB CARREFOUR"))
    perso.scene.cx.execute("reset role")
    perso.scene.cx.execute(
        "create function pg_temp.panne() returns trigger language plpgsql as"
        " $$ begin raise exception 'panne injectée'; end $$"
    )
    perso.scene.cx.execute(
        "create trigger panne before update of label_kind on public.budget_operation"
        " for each row when (new.label_kind = 'for_household') execute function pg_temp.panne()"
    )
    perso.scene.cx.execute("savepoint avant")
    with pytest.raises(psycopg.errors.RaiseException):
        note(perso, f.sam, carrefour, [ligne_courses(perso, 4520)])
    perso.scene.cx.execute("rollback to savepoint avant")
    perso.scene.cx.execute("reset role")
    perso.scene.cx.execute("drop trigger panne on public.budget_operation")
    assert avances(perso) == []
    assert rangee(perso, carrefour) == ("to_tell", None, None, False, "for_household", perso.jour(1), 1)


def test_une_suggestion_d_une_operation_deja_pour_le_foyer_ne_se_valide_plus(perso: Perso) -> None:
    f = perso.scene.f
    avances_ouvertes(perso)
    op = pharmacie(perso)
    suggestion = uuid4()
    propose(perso, f.sam, op, suggestion)
    assert note(perso, f.sam, op, [ligne_courses(perso, 1800)])["status"] == "ok"
    assert accepte(perso, f.sam, suggestion) == {"status": "already_for_household"}
    assert "Pharmacie" not in [c[0] for c in charges_de_la_place(perso, f.place_sam)]


def test_le_bloc_depuis_une_operation_est_celui_de_son_titulaire_et_de_son_montant(perso: Perso) -> None:
    f = perso.scene.f
    avances_ouvertes(perso)
    (carrefour,) = lis(perso, perso.sam, (perso.jour(1), -4520, "CB CARREFOUR"))
    (avoir,) = lis(perso, perso.sam, (perso.jour(1), 2000, "AVOIR CARREFOUR"))
    (de_lea,) = lis(perso, perso.lea, (perso.jour(1), -4520, "CB CARREFOUR"))
    (joint,) = lis(perso, perso.joint, (perso.jour(1), -4520, "CB CARREFOUR"))
    lignes = [ligne_courses(perso, 4520)]

    assert note(perso, f.lea, carrefour, lignes) == {"status": "compte_d_un_autre"}
    # Léa dit l'avance de Sam sans opération (§ 9) ; depuis la sienne, le payeur est sa place.
    assert note(perso, f.lea, de_lea, lignes) == {"status": "payeur_invalide"}
    assert note(perso, f.sam, avoir, lignes) == {"status": "etiquette_hors_liste"}
    assert note(perso, f.sam, joint, lignes) == {"status": "operation_introuvable"}
    assert note(perso, f.sam, uuid4(), lignes) == {"status": "operation_introuvable"}
    assert note(perso, f.sam, carrefour, [ligne_courses(perso, 4521)]) == {"status": "montant_au_dela"}
    assert avances(perso) == []
    # Moins que l'opération : une partie seulement était pour le foyer.
    assert note(perso, f.sam, carrefour, [ligne_courses(perso, 3000)])["status"] == "ok"


def test_pas_deux_fois_une_charge_fixe_deja_passee_sur_le_joint(perso: Perso) -> None:
    f = perso.scene.f
    avances_ouvertes(perso)
    (sur_le_joint,) = lis(perso, perso.joint, (perso.jour(1), -6900, "PRLV EDF ELECTRICITE"))
    assert rangee(perso, sur_le_joint)[:3] == ("proposed", "fixed", perso.edf)  # type: ignore[index]
    (edf,) = lis(perso, perso.sam, (perso.jour(1), -6900, "PRLV EDF ELECTRICITE"))
    brouillon = repond(perso, f.sam, edf, "yes")["advance_draft"]
    assert (brouillon["kind"], brouillon["charge_id"]) == ("fixed", str(perso.edf))

    refus = note(perso, f.sam, edf, [{"kind": "fixed", "charge_id": str(perso.edf), "amount_cents": 6900}])

    assert refus == {"status": "deja_passee", "line": 1, "op_date": perso.jour(1)}
    assert rangee(perso, edf) == ("to_tell", None, None, False, "for_household", perso.jour(1), 1)


def test_la_note_a_cinq_arguments_reste_celle_d_avant(perso: Perso) -> None:
    f = perso.scene.f
    avances_ouvertes(perso)
    perso.scene.moi(f.lea)
    avance = perso.scene.appel(
        "select public.budget_note_une_avance(%s, %s, %s, %s, %s)",
        uuid4(), f.place_sam, perso.jour(1), Jsonb([ligne_courses(perso, 1000)]), "reimburse",
    )  # fmt: skip
    assert (avance["status"], avance["state"]) == ("ok", "pending_confirmation")
    assert avances(perso) == [("said", 1000, f.place_sam, "pending_confirmation")]


def test_l_export_ne_rend_que_ses_propres_suggestions(perso: Perso) -> None:
    f = perso.scene.f
    a_sam = uuid4()
    propose(perso, f.sam, pharmacie(perso), a_sam)
    (de_lea,) = lis(perso, perso.lea, (perso.jour(1), -1800, PHARMACIE))
    propose(perso, f.lea, de_lea)
    perso.scene.moi(f.sam)
    exporte = perso.scene.cx.execute("select public.export_my_data()").fetchone()
    assert exporte is not None
    assert [s["id"] for s in exporte[0]["budget_personal_charge_suggestions"]] == [str(a_sam)]


# ── Concurrence ──────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("requete", "arguments"),
    [
        (PROPOSE, (uuid4(), uuid4())),
        (VALIDE, (uuid4(), "Pharmacie", 1800, "month", 6, None)),
        (ECARTE, (uuid4(),)),
        (REPOND, (uuid4(), "no")),
        (NOTE, (uuid4(), uuid4(), "2026-01-01", Jsonb([{"kind": "post", "charge_id": str(uuid4()),
                                                       "amount_cents": 100}]), "reimburse", uuid4())),
    ],
)  # fmt: skip
async def test_chaque_fonction_prend_le_verrou_du_foyer_avant_de_lire_l_operation(
    duo: Foyers, requete: str, arguments: tuple[object, ...]
) -> None:
    def verrouille(a: psycopg.Connection[tuple[object, ...]]) -> None:
        a.execute("select pg_advisory_xact_lock(hashtext('budget'), hashtext(%s))", (str(duo.a),))

    async def b() -> dict[str, Any]:
        return await asyncio.to_thread(appelle, duo.sam, requete, *arguments)

    resultat = await course(duo.admin, verrouille, b, "budget_")
    assert resultat["status"] != "ok"


async def test_deux_blocs_concurrents_sur_une_operation_ne_font_qu_une_avance(duo: Foyers) -> None:
    mois = duo.admin.execute("select public.budget_mois_courant()").fetchone()
    assert mois is not None
    duo.admin.execute(
        "update public.budget_plan set state = 'posed', posed_at = now(), tracking_from = %s,"
        " transfers_from = %s where household_id = %s",
        (mois[0], mois[0], duo.a),
    )
    courses = pose(duo, label="Courses", code="groceries", nature="post", theme=4, amount_cents=50000,
                   natural_key="courses")  # fmt: skip
    ligne = duo.admin.execute(
        "insert into public.budget_operation (household_id, scope, owner_person_id, op_date, amount_cents,"
        " label, dedupe_key, state, label_kind, counted_month) values (%s, 'personal', %s, %s, -4520,"
        " 'CB CARREFOUR', %s, 'proposed', 'unplanned', %s) returning id",
        (duo.a, duo.sam, mois[0], uuid4().bytes * 2, mois[0]),
    ).fetchone()
    assert ligne is not None
    operation = ligne[0]
    lignes = Jsonb([{"kind": "post", "charge_id": str(courses), "amount_cents": 4520}])
    premier, second = uuid4(), uuid4()

    def note_le_premier(a: psycopg.Connection[tuple[object, ...]]) -> None:
        a.execute("set local role authenticated")
        a.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(duo.sam), "role": "authenticated"}),),
        )
        a.execute(NOTE, (premier, duo.place_sam, mois[0], lignes, "reimburse", operation))

    async def note_le_second() -> dict[str, Any]:
        return await asyncio.to_thread(
            appelle, duo.sam, NOTE, second, duo.place_sam, mois[0], lignes, "reimburse", operation
        )

    assert await course(duo.admin, note_le_premier, note_le_second, "budget_note_une_avance") == {
        "status": "already_for_household"
    }
    notees = duo.admin.execute(
        "select id, total_cents from public.budget_advance where household_id = %s", (duo.a,)
    ).fetchall()
    assert notees == [(premier, 4520)]
    apres = duo.admin.execute(
        "select label_kind, state from public.budget_operation where id = %s", (operation,)
    ).fetchone()
    assert apres == ("for_household", "validated")
