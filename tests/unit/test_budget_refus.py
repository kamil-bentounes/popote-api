"""Chaque statut des fonctions SQL du Budget a sa traduction HTTP : un statut ajouté sans elle échoue ici."""

import re
from pathlib import Path

import pytest

from popote_api.api.budget_mise_en_place import IMPOSSIBLES, REFUS, _refuse
from popote_api.api.budget_point import REFUS_DU_POINT
from popote_api.api.budget_suggestions import REFUS_DES_SUGGESTIONS, _refus

MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"
FONCTIONS = (
    "0158_budget_mise_en_place_places.sql",
    "0159_budget_mise_en_place_charges.sql",
    "0162_budget_partage_et_validation.sql",
    "0166_budget_propositions.sql",
    "0170_budget_regles.sql",
    "0178_budget_annonces.sql",
    "0215_budget_point_decisions.sql",
    "0704_budget_bulle_du_refus.sql",
)
# Traités à part par les routes : rendent la ressource à jour, ou ne sont pas un refus.
A_PART = frozenset({"ok", "plan_perime", "charge_perimee", "point_perime"})


def statuts_de_la_base() -> set[str]:
    sources = "\n".join((MIGRATIONS / nom).read_text(encoding="utf-8") for nom in FONCTIONS)
    ecrits = set(re.findall(r"'status', '([a-z_]+)'", sources))
    ecrits |= set(re.findall(r"v_place is null then '([a-z_]+)'", sources))
    refus_de_charge = re.search(r"budget_refus_de_charge.*?end \$\$", sources, re.DOTALL)
    assert refus_de_charge is not None
    return ecrits | set(re.findall(r"then '([a-z_]+)'", refus_de_charge.group(0)))


def test_l_analyse_trouve_les_statuts() -> None:
    assert {
        "aucun_foyer",
        "plan_perime",
        "charge_existe",
        "echeance_manquante",
        "aucune_place",
    } <= statuts_de_la_base()


def test_chaque_statut_de_la_base_a_sa_traduction() -> None:
    sans_traduction = statuts_de_la_base() - A_PART - IMPOSSIBLES - REFUS.keys() - REFUS_DU_POINT.keys()
    assert sans_traduction == set()


def test_une_traduction_ne_vise_aucun_statut_que_la_base_ne_rend_pas() -> None:
    assert set(REFUS) - statuts_de_la_base() == set()


@pytest.mark.parametrize("statut", sorted(REFUS))
def test_chaque_refus_a_un_statut_http_un_code_stable_et_une_phrase(statut: str) -> None:
    http, code, detail = REFUS[statut]
    assert 400 <= http < 500
    assert re.fullmatch(r"[a-z][a-z_]+", code)
    assert detail.endswith(".")
    assert _refuse({"status": statut}).status == http


@pytest.mark.parametrize("statut", [*sorted(IMPOSSIBLES), "inconnu"])
def test_un_statut_que_les_routes_ne_peuvent_pas_provoquer_est_une_faute_de_programmation(
    statut: str,
) -> None:
    with pytest.raises(RuntimeError):
        _refuse({"status": statut})


# Les fonctions des quatre routes des suggestions ; `budget_note_une_avance` relève de la route des avances.
SUGGESTIONS = re.compile(
    r"create function public\.budget_(?:propose_une_charge_perso|valide_une_suggestion|ecarte_une_suggestion"
    r"|repond_pour_le_foyer)\(.*?end \$\$",
    re.DOTALL,
)
# Les routes ne passent jamais d'identifiant nul ni de réponse hors `yes`/`no` : une faute de programmation.
IMPOSSIBLES_DES_SUGGESTIONS = frozenset({"parametre_invalide"})


def statuts_des_suggestions() -> set[str]:
    source = (MIGRATIONS / "0218_budget_perso_suggestions.sql").read_text(encoding="utf-8")
    corps = SUGGESTIONS.findall(source)
    assert len(corps) == 4
    return set(re.findall(r"'status', '([a-z_]+)'", "\n".join(corps)))


def test_chaque_statut_des_suggestions_a_sa_traduction() -> None:
    connus = REFUS_DES_SUGGESTIONS.keys() | REFUS.keys() | {"ok"} | IMPOSSIBLES_DES_SUGGESTIONS
    assert statuts_des_suggestions() - connus == set()


def test_une_traduction_des_suggestions_vise_un_statut_de_la_base() -> None:
    assert set(REFUS_DES_SUGGESTIONS) - statuts_des_suggestions() == set()


@pytest.mark.parametrize("statut", sorted(IMPOSSIBLES_DES_SUGGESTIONS))
def test_un_parametre_invalide_des_suggestions_est_une_faute_de_programmation(statut: str) -> None:
    with pytest.raises(RuntimeError):
        _refus({"status": statut})
