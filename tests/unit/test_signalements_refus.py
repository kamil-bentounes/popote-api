"""Chaque statut des signalements (0299, 0300, 0305) a sa traduction HTTP : un statut ajouté sans elle échoue."""

import re
from pathlib import Path

import pytest

from popote_api.api.signalements import REFUS_DES_SIGNALEMENTS, refus

MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"
FONCTIONS = {
    "0299_signalements.sql": "cree_un_signalement",
    "0300_signalements_garde.sql": "ajoute_un_mot",
    "0305_image_de_signalement.sql": "joint_une_image",
}
# Les succès, et deux refus à en-tête : `Retry-After` jusqu'à minuit, le défi d'authentification.
A_PART = frozenset({"done", "already_done", "quota_signalements", "session_inconnue"})


def statuts_des_fonctions() -> set[str]:
    statuts: set[str] = set()
    for fichier, fonction in FONCTIONS.items():
        source = (MIGRATIONS / fichier).read_text(encoding="utf-8")
        corps = re.search(rf"create function public\.{fonction}\(.*?\nend \$\$;", source, re.DOTALL)
        assert corps is not None, fonction
        statuts |= set(re.findall(r"return query select '([a-z_]+)'::text", corps.group(0)))
    return statuts


def test_l_analyse_trouve_les_statuts() -> None:
    assert {
        "done",
        "quota_signalements",
        "signalement_introuvable",
        "trop_de_mots",
    } <= statuts_des_fonctions()


def test_chaque_statut_a_sa_traduction() -> None:
    assert statuts_des_fonctions() - A_PART - REFUS_DES_SIGNALEMENTS.keys() == set()


def test_une_traduction_ne_vise_aucun_statut_que_les_fonctions_ne_rendent_pas() -> None:
    assert set(REFUS_DES_SIGNALEMENTS) - statuts_des_fonctions() == set()


@pytest.mark.parametrize("statut", sorted(REFUS_DES_SIGNALEMENTS))
def test_chaque_refus_a_un_statut_http_un_code_stable_et_une_phrase(statut: str) -> None:
    http, code, detail = REFUS_DES_SIGNALEMENTS[statut]
    assert http in {404, 409}
    assert re.fullmatch(r"[a-z][a-z_]+", code)
    assert detail.endswith(".")
    assert refus(statut).status == http


@pytest.mark.parametrize("statut", [*sorted(A_PART), "inconnu"])
def test_un_statut_hors_de_la_table_est_une_faute_de_programmation(statut: str) -> None:
    with pytest.raises(RuntimeError):
        refus(statut)
