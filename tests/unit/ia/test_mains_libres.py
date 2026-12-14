"""L'essai des mains libres (plan socle 0.6, J5) : la décision tirée des mesures des deux téléphones."""

import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops"))

import ia_mains_libres as mains_libres

PAGE = Path(__file__).resolve().parents[3] / "evals" / "ia" / "voix" / "mains-libres" / "essai.js"


def _measures(phone: str = "premier", **changes: Any) -> dict[str, Any]:
    measures = {
        "version": 1,
        "telephone": phone,
        "plateforme": "android" if phone == "premier" else "ios",
        "voix": "synthetique",
        "annulation_echo": True,
        "coupures_ms": [180, 210, 240, 260, 300],
        "auto_declenchements": 0,
        "ecoute_secondes": 600,
        "trous": 0,
        "micro_muet": 0,
        "ecran_allume": True,
        "reprise": True,
    }
    return measures | changes


def _block(measures: dict[str, Any]) -> str:
    return mains_libres.RESULT_MARK + json.dumps(measures)


def _decide(*measures: dict[str, Any]) -> mains_libres.Decision:
    return mains_libres.decide(mains_libres.read_results("\n".join(_block(item) for item in measures)))


def test_les_mains_libres_sont_livres_quand_les_deux_telephones_passent() -> None:
    decision = _decide(_measures("premier"), _measures("second"))

    assert decision.hands_free
    assert all(not failures for failures in decision.failures.values())


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"coupures_ms": [180, 210, 240, 260, 301]}, "301 ms"),
        ({"coupures_ms": [180, 210, 240, 260]}, "coupures mesurées : 4 sur 5"),
        ({"auto_declenchements": 1}, "sa propre voix"),
        ({"ecoute_secondes": 599}, "9 min 59 s"),
        ({"trous": 2}, "2 trous"),
        ({"micro_muet": 1}, "muet"),
        ({"ecran_allume": False}, "écran"),
        ({"reprise": False}, "arrière-plan"),
        ({"reprise": None}, "arrière-plan"),
        ({"annulation_echo": False}, "écho"),
    ],
)
def test_un_seul_critere_manque_et_seul_maintenir_pour_parler_est_livre(
    changes: dict[str, Any], reason: str
) -> None:
    decision = _decide(_measures("premier"), _measures("second", **changes))

    assert not decision.hands_free
    assert decision.failures["premier"] == []
    assert any(reason in failure for failure in decision.failures["second"])


def test_un_telephone_qui_manque_ne_livre_pas_les_mains_libres() -> None:
    decision = _decide(_measures("premier"))

    assert not decision.hands_free
    assert decision.failures["second"] == ["pas essayé"]


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (_block(_measures("premier")) + "\n" + _block(_measures("premier")), "deux résultats"),
        (mains_libres.RESULT_MARK + "{pas du json", "illisible"),
        (_block(_measures("troisieme")), "illisible"),
        (_block(_measures(coupures_ms=[-5])), "illisible"),
    ],
)
def test_un_resultat_douteux_est_refuse(text: str, reason: str) -> None:
    with pytest.raises(mains_libres.ResultError, match=reason):
        mains_libres.read_results(text)


def test_la_page_et_l_outil_parlent_le_meme_bloc_et_les_memes_seuils() -> None:
    source = PAGE.read_text(encoding="utf-8")

    def constant(name: str) -> str:
        found = re.search(rf"export const {name} = (.+)", source)
        assert found is not None, name
        return found.group(1).strip()

    assert constant("RESULT_MARK") == repr(mains_libres.RESULT_MARK)
    assert int(constant("CUT_LIMIT_MS")) == mains_libres.CUT_LIMIT_MS
    assert int(constant("CUT_ROUNDS")) == mains_libres.CUT_ROUNDS
    assert int(constant("ENDURANCE_SECONDS")) == mains_libres.ENDURANCE_SECONDS


def test_le_rapport_dit_la_decision_au_proprietaire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(mains_libres, "today", lambda: date(2026, 12, 20))
    results = tmp_path / "resultats.txt"
    results.write_text(
        "Le premier :\n"
        + _block(_measures("premier"))
        + "\nLe second :\n"
        + _block(_measures("second", ecran_allume=False)),
        encoding="utf-8",
    )

    code = mains_libres.main(["--resultats", str(results), "--report-dir", str(tmp_path)])

    assert code == 0
    report = (tmp_path / "mains-libres-2026-12-20.md").read_text(encoding="utf-8")
    assert "« maintenir pour parler » seul" in report
    assert "second (ios)" in report
    assert "l'écran s'est éteint" in report
    assert "mains-libres-2026-12-20.md" in capsys.readouterr().out


def test_un_fichier_de_resultats_sans_bloc_est_refuse(tmp_path: Path) -> None:
    results = tmp_path / "resultats.txt"
    results.write_text("rien à lire", encoding="utf-8")

    assert mains_libres.main(["--resultats", str(results), "--report-dir", str(tmp_path)]) == 1
    assert not list(tmp_path.glob("*.md"))
