"""Les 120 phrases « à nous » (plan des évaluations, § 2 et E6) : écrites par nous dans six registres, 40 pour
l'aiguillage, 20 pour noter un repas et 60 pour l'écran, que `naviguer.v2` ajoute à `naviguer.v1`."""

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Final

from popote_api.ia.evals.__main__ import main
from popote_api.ia.evals.jeux import load_dataset

ROOT: Final = Path(__file__).parents[3]
DATASETS: Final = ROOT / "evals" / "ia" / "jeux"
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import phrases  # noqa: E402

LINK = "gemini_payant/gemini-3.5-flash-lite"
OURS: Final = "a_nous"


def test_le_jeu_naviguer_commis_est_celui_que_la_fabrique_rend() -> None:
    committed = DATASETS / "naviguer.v2.jsonl"

    assert committed.read_text(encoding="utf-8") == phrases.dataset(phrases.fabricate())


def test_naviguer_v2_garde_chaque_cas_de_la_v1() -> None:
    first = load_dataset(DATASETS / "naviguer.v1.jsonl").cases
    second = load_dataset(DATASETS / "naviguer.v2.jsonl").cases

    assert second[: len(first)] == first
    assert {case.tranche for case in second[len(first) :]} == {OURS}


def test_les_six_registres_ont_chacun_dix_phrases_pour_l_ecran() -> None:
    assert {register: len(cases) for register, cases in phrases.SCREEN_PHRASES.items()} == {
        "oral_familier": 10,
        "sms": 10,
        "fautes": 10,
        "deux_demandes": 10,
        "on_a": 10,
        "abreviations": 10,
    }


def test_les_phrases_a_nous_sont_cent_vingt_et_toutes_differentes() -> None:
    ours = [
        case.entree["demande"]
        for name in ("aiguillage.v2", "noter_repas.v1", "naviguer.v2")
        for case in load_dataset(DATASETS / f"{name}.jsonl").cases
        if case.tranche == OURS
    ]
    others = {
        case.entree["demande"]
        for name in ("aiguillage.v2", "noter_repas.v1", "naviguer.v2")
        for case in load_dataset(DATASETS / f"{name}.jsonl").cases
        if case.tranche != OURS
    }

    assert len(ours) == 120
    assert [phrase for phrase, count in Counter(ours).items() if count > 1] == []
    assert sorted(set(ours) & others) == []


def test_le_simule_mene_chaque_phrase_a_nous_a_son_ecran(tmp_path: Path) -> None:
    jeu = DATASETS / "naviguer.v2.jsonl"
    rapports = tmp_path / "rapports"

    assert main(["--jeu", str(jeu), "--maillon", LINK, "--simule", "--rapports", str(rapports)], {}) == 0

    (report,) = rapports.glob("*.json")
    rate = json.loads(report.read_text(encoding="utf-8"))["passes"][0]["tranches"][OURS]["action"]
    assert (rate["reussis"], rate["total"]) == (60, 60)
