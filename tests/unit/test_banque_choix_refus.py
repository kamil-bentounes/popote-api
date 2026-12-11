"""Chaque statut du choix des comptes et du débranchement a sa traduction HTTP (K4c)."""

import re
from pathlib import Path

import pytest

from popote_api.api.budget_banque_choix import A_PART, IMPOSSIBLES, REFUS, refus

MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"
FONCTIONS = {
    "0202_banque_choix.sql": ("budget_choisit_les_comptes",),
    "0175_banque_debranchement.sql": ("budget_debranche", "budget_debranche_un_perso"),
}


def statuts_de_la_base() -> set[str]:
    statuts: set[str] = set()
    for fichier, noms in FONCTIONS.items():
        source = (MIGRATIONS / fichier).read_text(encoding="utf-8")
        for nom in noms:
            definition = rf"create (?:or replace )?function public\.{nom}\(.*?end \$\$"
            corps = re.search(definition, source, re.DOTALL)
            assert corps is not None, nom
            statuts |= set(re.findall(r"'status', '([a-z_]+)'", corps.group(0)))
    return statuts


def test_l_analyse_trouve_les_statuts() -> None:
    assert {"compte_deja_branche", "confirmation_requise", "mauvais_usage", "version_perimee"} <= (
        statuts_de_la_base()
    )


def test_chaque_statut_de_la_base_a_sa_traduction() -> None:
    assert statuts_de_la_base() - A_PART - IMPOSSIBLES - REFUS.keys() == set()


def test_une_traduction_ne_vise_aucun_statut_que_la_base_ne_rend_pas() -> None:
    assert (REFUS.keys() | IMPOSSIBLES) - statuts_de_la_base() == set()


@pytest.mark.parametrize("statut", sorted(REFUS))
def test_chaque_refus_a_un_statut_http_un_code_stable_et_une_phrase(statut: str) -> None:
    http, code, detail = REFUS[statut]
    assert 400 <= http < 500
    assert re.fullmatch(r"[a-z][a-z_]+", code)
    assert detail.endswith(".")
    assert refus({"status": statut}).status == http


def test_la_confirmation_attendue_est_dite() -> None:
    probleme = refus({"status": "confirmation_requise", "expected": "confirm_joint"})
    assert probleme.extensions == {"expected": "confirm_joint"}


@pytest.mark.parametrize("statut", [*sorted(IMPOSSIBLES), "inconnu"])
def test_un_statut_que_la_route_ne_peut_pas_provoquer_est_une_faute_de_programmation(statut: str) -> None:
    with pytest.raises(RuntimeError):
        refus({"status": statut})
