"""Les baselines inscrites d'après un rapport réel et la matrice de l'admission (plan 0.5 IA, I16 ; plan des
évaluations, § 1). Rapports inventés, aucun appel."""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from popote_api.ia.evals.__main__ import main as evaluate
from popote_api.ia.evals.baselines import admission_errors, main
from popote_api.ia.evals.rapport import read_baselines
from popote_api.ia.llm_config import LlmConfig, load_llm_config

LINK: Final = "gemini_payant/gemini-3.5-flash-lite"
STRONG: Final = "gemini_payant/gemini-4-hydrogen"
REPORTS: Final = Path(__file__).parents[3] / "evals" / "ia" / "rapports"
HEADER: Final = "| date | jeu | tranche | mesure | taux | rapport |\n|---|---|---|---|---|---|\n"


def _counts(passed: int, total: int, failed: Sequence[str] = ()) -> dict[str, Any]:
    return {"reussis": passed, "total": total, "rates": list(failed)}


def _report(
    failed: Sequence[str] = (), cases: int = 40, link: str = LINK, **overrides: Any
) -> dict[str, Any]:
    route = _counts(cases - len(failed), cases, failed)
    report: dict[str, Any] = {
        "date": "2027-01-04T09:00:00+00:00",
        "jeu": {"nom": "aiguillage", "version": 1, "empreinte": "e" * 64, "cas": cases},
        "etage": 1,
        "tranches": None,
        "tache": "aiguillage",
        "maillon": link,
        "reflexion": "low",
        "mode": "reel",
        "arret": None,
        "cout_microusd": 400 * cases,
        "passes": [
            {
                "prompt": 1,
                "cas_joues": cases,
                "cout_microusd": 400 * cases,
                "latence_ms": {"p50": 300, "p95": 700},
                "tranches": {"ensemble": {"route": route}, "phrases": {"route": route}},
            }
        ],
        "verdict": {"accepte": True, "motifs": []},
    }
    report.update(overrides)
    return report


def _write(path: Path, content: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


def _baselines(tmp_path: Path, after: str = "\n## Matrice\n") -> Path:
    path = tmp_path / "baselines.md"
    path.write_text(f"# Baselines\n\n{HEADER}{after}", encoding="utf-8")
    return path


# Inscrire une baseline


def test_un_rapport_reel_accepte_inscrit_chaque_tranche_avec_son_empreinte(tmp_path: Path) -> None:
    baselines = _baselines(tmp_path)
    report = _write(tmp_path / "r.json", _report(failed=["aig-007"], prive=_private(97, 100)))

    assert main(["ajouter", str(report), "--baselines", str(baselines)]) == 0

    sha256 = hashlib.sha256(report.read_bytes()).hexdigest()
    content = baselines.read_text(encoding="utf-8")
    assert f"| 2027-01-04 | aiguillage | phrases | route | 97.5 | {sha256} |" in content
    # Les lignes entrent dans le tableau, pas après la section qui le suit.
    assert content.index(sha256) < content.index("## Matrice")
    assert read_baselines(baselines, "aiguillage") == {
        ("ensemble", "route"): 97.5,
        ("phrases", "route"): 97.5,
        ("prive", "route"): 97.0,
    }


def _private(passed: int, total: int) -> dict[str, Any]:
    return {
        "cas": total,
        "cas_joues": total,
        "arret": None,
        "bloquant": total >= 100,
        "mesures": {"route": {"reussis": passed, "total": total}},
    }


def test_la_derniere_baseline_inscrite_l_emporte(tmp_path: Path) -> None:
    baselines = _baselines(tmp_path)
    first = _write(tmp_path / "a.json", _report(failed=["aig-001", "aig-002"]))
    second = _write(tmp_path / "b.json", _report(failed=["aig-001"], date="2027-01-05T09:00:00+00:00"))

    assert main(["ajouter", str(first), str(second), "--baselines", str(baselines)]) == 0

    assert read_baselines(baselines, "aiguillage")["ensemble", "route"] == 97.5


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"mode": "simule"}, "simulé"),
        ({"etage": 2}, "étage 1"),
        ({"arret": "plafond"}, "interrompu"),
        ({"prive": {**_private(100, 100), "arret": "estimation_depassee"}}, "interrompu"),
        ({"verdict": {"accepte": False, "motifs": ["régression"]}}, "refusé"),
    ],
)
def test_un_rapport_qui_ne_mesure_pas_le_jeu_entier_n_inscrit_rien(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], overrides: dict[str, Any], reason: str
) -> None:
    baselines = _baselines(tmp_path)
    good = _write(tmp_path / "bon.json", _report())
    bad = _write(tmp_path / "mauvais.json", _report(**overrides))

    assert main(["ajouter", str(good), str(bad), "--baselines", str(baselines)]) == 2

    assert reason in capsys.readouterr().err
    # Rien n'est écrit, même pour le bon rapport passé avant.
    assert read_baselines(baselines, "aiguillage") == {}


def test_un_rapport_deja_inscrit_ne_l_est_pas_deux_fois(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baselines = _baselines(tmp_path)
    report = _write(tmp_path / "r.json", _report())
    assert main(["ajouter", str(report), "--baselines", str(baselines)]) == 0
    before = baselines.read_text(encoding="utf-8")

    assert main(["ajouter", str(report), "--baselines", str(baselines)]) == 2

    assert "déjà inscrit" in capsys.readouterr().err
    assert baselines.read_text(encoding="utf-8") == before


def test_un_fichier_sans_tableau_de_baselines_est_refuse(tmp_path: Path) -> None:
    baselines = tmp_path / "baselines.md"
    baselines.write_text("# Baselines\n", encoding="utf-8")
    report = _write(tmp_path / "r.json", _report())

    assert main(["ajouter", str(report), "--baselines", str(baselines)]) == 2
    assert baselines.read_text(encoding="utf-8") == "# Baselines\n"


def test_le_rapport_que_l_executeur_ecrit_s_inscrit_tel_quel(tmp_path: Path) -> None:
    """Le format lu est celui qu'écrit l'exécuteur ; seul le mode change : le simulé ne mesure rien."""
    jeu = tmp_path / "jeux" / "aiguillage.v1.jsonl"
    jeu.parent.mkdir()
    jeu.write_text(
        "".join(
            json.dumps(
                {
                    "id": f"aig-{index:03d}",
                    "tranche": "phrases",
                    "entree": {"demande": f"montre-moi le budget {index}"},
                    "attendu": {"route": "naviguer"},
                }
            )
            + "\n"
            for index in range(3)
        ),
        encoding="utf-8",
    )
    reports = tmp_path / "rapports"
    arguments = ["--jeu", str(jeu), "--maillon", LINK, "--simule", "--rapports", str(reports)]
    assert evaluate([*arguments, "--baselines", str(tmp_path / "absente.md")], {}) == 0
    (written,) = reports.glob("*.json")
    report = _write(written, {**json.loads(written.read_text(encoding="utf-8")), "mode": "reel"})
    baselines = _baselines(tmp_path)

    assert main(["ajouter", str(report), "--baselines", str(baselines)]) == 0

    assert read_baselines(baselines, "aiguillage")["ensemble", "route"] == 100.0


def test_le_fichier_du_depot_garde_ses_baselines_et_en_recoit_d_autres(tmp_path: Path) -> None:
    repository = Path(__file__).parents[3] / "evals" / "ia" / "baselines.md"
    assert read_baselines(repository, "aiguillage")
    baselines = tmp_path / "baselines.md"
    baselines.write_bytes(repository.read_bytes())
    report = _write(tmp_path / "r.json", _report(date="2099-01-04T09:00:00+00:00"))

    assert main(["ajouter", str(report), "--baselines", str(baselines)]) == 0

    assert read_baselines(baselines, "aiguillage")["ensemble", "route"] == 100.0


# Ce qu'une admission cite


def _admitting(sha256: str, link: str = LINK, task: str = "aiguillage") -> LlmConfig:
    """La configuration livrée sans aucune admission, sauf `link` dans la chaîne de `task` (`aiguillage` :
    réflexion `minimal`), qui cite le rapport `sha256`."""
    data = load_llm_config().model_dump(mode="json", exclude_none=True)
    for chain in data["chains"].values():
        for entry in chain:
            entry.pop("admission", None)
    entry = next(entry for entry in data["chains"][task] if entry["link"] == link)
    entry["admission"] = {"report": sha256, "level": "equivalent", "date": "2027-01-04"}
    return LlmConfig.model_validate(data)


def _cited(tmp_path: Path, **overrides: Any) -> tuple[LlmConfig, Path]:
    report = _write(tmp_path / "rapports" / "r.json", _report(**{"reflexion": "minimal", **overrides}))
    return _admitting(hashlib.sha256(report.read_bytes()).hexdigest()), report.parent


def test_une_admission_cite_un_rapport_reel_accepte_du_maillon_a_sa_reflexion(tmp_path: Path) -> None:
    assert admission_errors(*_cited(tmp_path)) == []


def test_une_admission_dont_le_rapport_est_absent_est_relevee(tmp_path: Path) -> None:
    config, directory = _cited(tmp_path)
    (directory / "r.json").write_text("{}", encoding="utf-8")

    assert admission_errors(config, directory) == [f"aiguillage : {LINK} cite un rapport absent"]
    assert admission_errors(config, tmp_path / "absent") == [f"aiguillage : {LINK} cite un rapport absent"]


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"mode": "simule"}, "un rapport simulé ne mesure aucun modèle"),
        ({"etage": 3, "tranches": ["phrases"]}, "seul l'étage 1 passe le jeu entier"),
        ({"arret": "plafond"}, "une passe interrompue"),
        ({"verdict": {"accepte": False, "motifs": ["tranche bloquante ratée"]}}, "un rapport refusé"),
        ({"tache": "aider"}, "le rapport mesure la tâche aider"),
        ({"maillon": STRONG}, f"le rapport mesure {STRONG}"),
        ({"reflexion": "low"}, "le rapport mesure la réflexion low, la chaîne appelle minimal"),
    ],
)
def test_une_admission_ne_cite_qu_un_rapport_qui_la_prouve(
    tmp_path: Path, overrides: dict[str, Any], reason: str
) -> None:
    assert admission_errors(*_cited(tmp_path, **overrides)) == [f"aiguillage : {LINK} : {reason}"]


@pytest.mark.parametrize("task", ["repondre_directe", "repondre_outils"])
def test_le_rapport_du_jeu_repondre_prouve_les_deux_niveaux_du_graphe(tmp_path: Path, task: str) -> None:
    report = _write(tmp_path / "r.json", _report(tache="repondre_outils"))

    config = _admitting(hashlib.sha256(report.read_bytes()).hexdigest(), task=task)

    assert admission_errors(config, tmp_path) == []


def test_le_rapport_du_jeu_repondre_ne_prouve_pas_une_autre_tache(tmp_path: Path) -> None:
    report = _write(tmp_path / "r.json", _report(tache="repondre_outils"))

    config = _admitting(hashlib.sha256(report.read_bytes()).hexdigest(), task="aider")

    reason = "le rapport mesure la tâche repondre_outils"
    assert admission_errors(config, tmp_path) == [f"aider : {LINK} : {reason}"]


def test_chaque_admission_du_fichier_livre_cite_un_rapport_qui_la_prouve() -> None:
    assert admission_errors(load_llm_config(), REPORTS) == []


# La matrice


def _costs(tmp_path: Path, *reports: dict[str, Any], private: bool = False) -> Path:
    directory = tmp_path / "rapports"
    passes = []
    for index, report in enumerate(reports):
        name = f"r{index}.json"
        _write(directory / name, report)
        played = {
            "jeu": report["jeu"]["nom"],
            "prive": False,
            "maillon": report["maillon"],
            "reflexion": report["reflexion"],
            "rapport": name,
        }
        # Le jeu privé a sa ligne de coût, et son compte dans le rapport du jeu public.
        passes += [played, {**played, "prive": True}] if private else [played]
    return _write(directory / "couts" / "couts-20270104T090000Z.json", {"passes": passes})


def _matrix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *reports: dict[str, Any], private: bool = False
) -> str:
    assert main(["matrice", str(_costs(tmp_path, *reports, private=private))]) == 0
    return capsys.readouterr().out


def test_la_matrice_garde_le_petit_a_un_point_au_plus_du_fort(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    small = _report(failed=["aig-001", "aig-002"], cases=120)
    strong = _report(failed=["aig-001"], cases=120, link=STRONG)

    output = _matrix(tmp_path, capsys, small, strong, private=True)

    assert output.count(f"| {LINK} | low | 120 | route 98.3 | 400 µ$ | 300 / 700 ms | accepté |") == 1
    assert f"{LINK}:low face à {STRONG}:low : route +0.8 points" in output
    assert "le premier est gardé" in output


def test_la_matrice_ne_garde_pas_le_petit_a_plus_d_un_point_du_fort(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Le fort gagne trois cas sur deux cents et n'en perd aucun : l'intervalle reste sous 4 points.
    small = _report(failed=["aig-001", "aig-002", "aig-003"], cases=200)
    strong = _report(cases=200, link=STRONG)

    output = _matrix(tmp_path, capsys, small, strong)

    assert "+1.5 points" in output
    assert "le premier n'est pas gardé" in output


def _measured(link: str, lines_failed: Sequence[str]) -> dict[str, Any]:
    """120 routes, toutes justes ; 20 cas seulement attendent des lignes."""
    overall = {"route": _counts(120, 120), "lignes": _counts(20 - len(lines_failed), 20, lines_failed)}
    played = {**_report(cases=120)["passes"][0], "tranches": {"ensemble": overall}}
    return _report(cases=120, link=link, passes=[played])


def test_la_matrice_juge_le_petit_sur_chaque_mesure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Un cas raté sur 120 ferait 0,8 point ; sur les 20 cas qui attendent des lignes, il en fait 5.
    output = _matrix(tmp_path, capsys, _measured(LINK, ["aig-001"]), _measured(STRONG, []))

    assert "lignes +5.0 points" in output
    assert "route +0.0 point" in output
    assert "le premier n'est pas gardé" in output


def test_la_matrice_ne_garde_pas_le_petit_quand_la_borne_haute_passe_quatre_points(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Trois cas gagnés et trois perdus par le fort : l'écart est nul, l'intervalle large.
    small = _report(failed=["aig-001", "aig-002", "aig-003"], cases=60)
    strong = _report(failed=["aig-004", "aig-005", "aig-006"], cases=60, link=STRONG)

    output = _matrix(tmp_path, capsys, small, strong)

    assert "+0.0 point" in output
    assert "le premier n'est pas gardé" in output


def test_la_matrice_ne_garde_pas_un_petit_refuse(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    small = _report(cases=120, verdict={"accepte": False, "motifs": ["tranche bloquante ratée"]})
    strong = _report(cases=120, link=STRONG)

    assert "le premier n'est pas gardé" in _matrix(tmp_path, capsys, small, strong)


@pytest.mark.parametrize(
    "strong",
    [
        _report(link=STRONG, jeu={"nom": "aiguillage", "version": 1, "empreinte": "f" * 64, "cas": 40}),
        _report(link=STRONG, etage=2),
        _report(link=STRONG, arret="plafond"),
        _report(link=STRONG, cases=39),
    ],
)
def test_la_matrice_ne_compare_que_les_memes_cas_joues_en_entier(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], strong: dict[str, Any]
) -> None:
    assert "non comparables" in _matrix(tmp_path, capsys, _report(), strong)


def test_la_matrice_signale_un_cout_au_dela_de_1_3_fois_le_cout_vise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # La cible d'`aiguillage` est de 830 µ$ par appel : 1 100 µ$ par cas la dépasse de plus de 30 %.
    cheap = _report(passes=[{**_report()["passes"][0], "cout_microusd": 40 * 1_000}])
    costly = _report(link=STRONG, passes=[{**_report()["passes"][0], "cout_microusd": 40 * 1_100}])

    output = _matrix(tmp_path, capsys, cheap, costly)

    assert f"| {LINK} | low | 40 | route 100.0 | 1000 µ$ | 300 / 700 ms | accepté |" in output
    assert (
        f"| {STRONG} | low | 40 | route 100.0 | 1100 µ$ (> 1,3 fois 830) | 300 / 700 ms | accepté |" in output
    )
