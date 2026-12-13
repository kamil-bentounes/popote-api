"""Chaque statut des gestes sur une avance (0212) a sa traduction HTTP : un statut ajouté sans elle échoue."""

import re
from pathlib import Path

import pytest

from popote_api.api.budget_avances import REFUS_DES_AVANCES, _refus

MIGRATION = Path(__file__).resolve().parents[2] / "supabase" / "migrations" / "0212_budget_avances.sql"
GESTES = (
    "budget_confirme_une_avance",
    "budget_annule_une_avance",
    "budget_rembourse_une_avance",
    "budget_regle_une_avance",
)
# `version_perimee` rend l'avance à jour (`412`) ; `parametre_invalide`, la route ne le laisse pas passer.
A_PART = frozenset({"version_perimee"})
IMPOSSIBLES = frozenset({"parametre_invalide"})


def statuts_des_gestes() -> set[str]:
    source = MIGRATION.read_text(encoding="utf-8")
    statuts: set[str] = set()
    for geste in GESTES:
        corps = re.search(rf"create function public\.{geste}\(.*?\nend \$\$;", source, re.DOTALL)
        assert corps is not None, geste
        statuts |= set(re.findall(r"'status', '([a-z_]+)'", corps.group(0)))
    return statuts


def test_l_analyse_trouve_les_statuts() -> None:
    assert {"aucun_foyer", "introuvable", "reserve_au_payeur", "version_perimee"} <= statuts_des_gestes()


def test_chaque_statut_des_gestes_a_sa_traduction() -> None:
    assert statuts_des_gestes() - A_PART - IMPOSSIBLES - REFUS_DES_AVANCES.keys() == set()


def test_une_traduction_ne_vise_aucun_statut_que_les_gestes_ne_rendent_pas() -> None:
    assert set(REFUS_DES_AVANCES) - statuts_des_gestes() == set()


@pytest.mark.parametrize("statut", sorted(REFUS_DES_AVANCES))
def test_chaque_refus_a_un_statut_http_un_code_stable_et_une_phrase(statut: str) -> None:
    http, code, detail = REFUS_DES_AVANCES[statut]
    assert 400 <= http < 500
    assert re.fullmatch(r"[a-z][a-z_]+", code)
    assert detail.endswith(".")
    assert _refus({"status": statut}).status == http


@pytest.mark.parametrize("statut", [*sorted(A_PART | IMPOSSIBLES), "inconnu"])
def test_un_statut_hors_de_la_table_est_une_faute_de_programmation(statut: str) -> None:
    with pytest.raises(RuntimeError):
        _refus({"status": statut})
