"""Les passes d'une exécution (plan des évaluations, § 7, I14 étendue) : plusieurs jeux sur plusieurs
candidats sous un seul plafond, le coût par jeu et par modèle, les étages 2 et 3, et le jeu privé, dont rien
ne sort que des comptes. Données inventées."""

import json
import math
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from popote_api.ia.adaptateurs.base import Reply, SimulatedModel, TransientError, Usage, reply
from popote_api.ia.config import ProviderTier
from popote_api.ia.evals import __main__ as evals_main
from popote_api.ia.evals.__main__ import main
from popote_api.ia.evals.cadence import Cadence
from popote_api.ia.evals.execution import CaseResult, Run, estimate_microusd, estimate_units, run
from popote_api.ia.evals.jeux import Case, Dataset, load_dataset, sample
from popote_api.ia.evals.rapport import private_reasons
from popote_api.ia.evals.sujets import Answering, Routing, Subject
from popote_api.ia.llm_config import ChainEntry, LimitUnit, ThinkingLevel, load_llm_config
from popote_api.ia.prix import call_cost_microusd, worst_case_microusd

LINK: Final = "gemini_payant/gemini-3.5-flash-lite"
GROQ: Final = "groq/qwen/qwen3.8-27b"
WITNESS: Final = "TEMOIN-9c2e"
SECRET_SLICE: Final = "intime"


def _case(
    index: int, tranche: str = "phrases", prefix: str = "aig", demand: str | None = None
) -> dict[str, Any]:
    return {
        "id": f"{prefix}-{index:03d}",
        "tranche": tranche,
        "entree": {"demande": demand or f"montre-moi le budget {index}", "prenoms": ["Sam", "Léa"]},
        "attendu": {"route": "naviguer"},
    }


def _write(path: Path, cases: Sequence[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
    return path


def _routing(directory: Path, count: int, version: int = 1, **case: Any) -> Path:
    return _write(
        directory / f"aiguillage.v{version}.jsonl", [_case(index, **case) for index in range(count)]
    )


def _arguments(tmp_path: Path, *extra: str, simulated: bool = True) -> list[str]:
    return [
        *(["--simule"] if simulated else []),
        "--rapports",
        str(tmp_path / "rapports"),
        "--baselines",
        str(tmp_path / "absente.md"),
        "--donnees",
        str(tmp_path / "donnees"),
        *extra,
    ]


def _reports(tmp_path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((tmp_path / "rapports").glob("*.json"))
    ]


def _costs(tmp_path: Path) -> dict[str, Any]:
    (path,) = (tmp_path / "rapports" / "couts").glob("couts-*.json")
    content: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return content


# Plusieurs jeux, plusieurs candidats


def test_chaque_jeu_passe_sur_chaque_candidat_et_le_cout_est_ecrit_par_jeu_et_par_modele(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _routing(tmp_path / "jeux", 3, version=1)
    second = _routing(tmp_path / "jeux", 4, version=2)

    code = main(
        [
            "--jeu",
            str(first),
            "--jeu",
            str(second),
            "--candidats",
            f"{LINK}:low,{LINK}:medium",
            *_arguments(tmp_path),
        ],
        {},
    )

    assert code == 0
    reports = _reports(tmp_path)
    assert sorted((report["jeu"]["version"], report["reflexion"]) for report in reports) == [
        (1, "low"),
        (1, "medium"),
        (2, "low"),
        (2, "medium"),
    ]
    assert {report["etage"] for report in reports} == {1}
    costs = _costs(tmp_path)
    assert [(entry["jeu"], entry["reflexion"], entry["cas_joues"]) for entry in costs["passes"]] == [
        ("aiguillage", "low", 3),
        ("aiguillage", "medium", 3),
        ("aiguillage", "low", 4),
        ("aiguillage", "medium", 4),
    ]
    assert {entry["rapport"] for entry in costs["passes"]} == {
        path.name for path in (tmp_path / "rapports").glob("*.json")
    }
    assert costs["cout_microusd"] == 0
    assert capsys.readouterr().out.count(f"coût aiguillage {LINK}") == 4


@pytest.mark.parametrize(
    "extra",
    [
        ["--candidats", f"{LINK}:low,{LINK}:medium", "--reflexion", "low"],
        ["--candidats", f"{LINK}:low,{LINK}:medium", "--prompt-a", "v1", "--prompt-b", "v2"],
        ["--maillon", LINK, "--etage", "3"],
        ["--maillon", LINK, "--tranches", "phrases"],
        # La tâche réfléchit en `minimal`, que ce modèle ne prend pas.
        ["--candidats", f"{LINK}:low,gemini_payant/gemini-4-hydrogen"],
        ["--candidats", f"{LINK}:low,groq/inconnu"],
    ],
)
def test_un_depart_incoherent_est_refuse_avant_toute_passe(tmp_path: Path, extra: list[str]) -> None:
    jeu = _routing(tmp_path / "jeux", 3)

    assert main(["--jeu", str(jeu), *extra, *_arguments(tmp_path)], {}) == 2

    assert not (tmp_path / "rapports").exists()


def test_un_jeu_en_double_ne_part_pas(tmp_path: Path) -> None:
    jeu = _routing(tmp_path / "jeux", 3)
    copy = _routing(tmp_path / "copie", 3)

    assert main(["--jeu", str(jeu), "--jeu", str(copy), "--maillon", LINK, *_arguments(tmp_path)], {}) == 2


def test_deux_jeux_ne_comparent_pas_deux_prompts(tmp_path: Path) -> None:
    first = _routing(tmp_path / "jeux", 3, version=1)
    second = _routing(tmp_path / "jeux", 3, version=2)
    ab = ["--prompt-a", "v1", "--prompt-b", "v2"]

    assert (
        main(["--jeu", str(first), "--jeu", str(second), "--maillon", LINK, *ab, *_arguments(tmp_path)], {})
        == 2
    )


@pytest.mark.parametrize("candidates", [f"{LINK}:low,{LINK}:low", f"{LINK}:intense", f"{LINK},"])
def test_une_liste_de_candidats_mal_ecrite_est_refusee(tmp_path: Path, candidates: str) -> None:
    jeu = _routing(tmp_path / "jeux", 3)

    with pytest.raises(SystemExit) as raised:
        main(["--jeu", str(jeu), "--candidats", candidates, *_arguments(tmp_path)], {})

    assert raised.value.code == 2


def test_un_cas_illisible_d_un_jeu_suivant_arrete_tout_avant_la_premiere_passe(tmp_path: Path) -> None:
    good = _routing(tmp_path / "jeux", 3, version=1)
    broken = _write(tmp_path / "jeux" / "aiguillage.v2.jsonl", [{**_case(1), "entree": {}}])

    assert main(["--jeu", str(good), "--jeu", str(broken), "--maillon", LINK, *_arguments(tmp_path)], {}) == 2

    assert not (tmp_path / "rapports").exists()


# Le plafond commun


def _estimate(path: Path, subject: Subject, thinking: ThinkingLevel | None = ThinkingLevel.LOW) -> int:
    return estimate_microusd(
        load_dataset(path), (subject,), config=load_llm_config(), link=LINK, thinking=thinking
    )


def _output_usage(microusd: int) -> Usage:
    """Un usage qui coûte `microusd` µ$ (au jeton près), tout en jetons de sortie."""
    return Usage(output_tokens=math.ceil(microusd * 1_000_000 / load_llm_config().links[LINK].prices.output))


def _costing(usage: Usage) -> Callable[[Dataset, Sequence[Subject], str], SimulatedModel]:
    choice = json.dumps({"route": "naviguer", "confidence": 0.9, "difficulty": "directe", "data_needed": []})

    def build(dataset: Dataset, subjects: Sequence[Subject], link: str) -> SimulatedModel:
        return SimulatedModel({link: [Reply(reply(choice).blocks, usage) for _ in dataset.cases]})

    return build


def test_le_plafond_est_commun_a_toutes_les_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", 3)
    config = load_llm_config()
    # Chaque cas coûte à peu près son estimation : seul le plafond arrête l'exécution.
    usage = _output_usage(_estimate(jeu, Routing()) // 3)
    monkeypatch.setattr(evals_main, "_simulated", _costing(usage))
    per_case = call_cost_microusd(config.links[LINK], usage)
    medium = worst_case_microusd(config, Routing.task, ChainEntry(link=LINK, thinking=ThinkingLevel.MEDIUM))
    # Le premier candidat joue ses trois cas ; il reste au second de quoi n'en jouer qu'un.
    budget = 3 * per_case + medium + 100

    code = main(
        [
            "--jeu",
            str(jeu),
            "--candidats",
            f"{LINK}:low,{LINK}:medium,{LINK}:high",
            "--budget-usd",
            f"{budget / 1_000_000}",
            *_arguments(tmp_path),
        ],
        {},
    )

    assert code == 1
    costs = _costs(tmp_path)
    assert [(entry["reflexion"], entry["cas_joues"], entry["arret"]) for entry in costs["passes"]] == [
        ("low", 3, None),
        ("medium", 1, "plafond"),
    ]
    assert costs["cout_microusd"] == 4 * per_case <= costs["budget_microusd"] == budget
    assert len(_reports(tmp_path)) == 2
    assert f"coût total : {evals_main.usd(4 * per_case)}" in capsys.readouterr().out


# L'estimation affichée avant de partir, et la règle du 1,3 fois l'estimation


def _answer(index: int, **expected: Any) -> dict[str, Any]:
    return {
        "id": f"rpd-{index:03d}",
        "tranche": "chiffres",
        "entree": {"demande": "combien de kcal j'ai mangé aujourd'hui ?", "lectures": {}},
        "attendu": {"dits": [["kcal"]], **expected},
    }


def test_l_estimation_compte_chaque_appel_prevu_et_aucun_pour_ce_que_les_regles_tranchent(
    tmp_path: Path,
) -> None:
    one = _estimate(_write(tmp_path / "un" / "aiguillage.v1.jsonl", [_case(1)]), Routing())
    with_rules = _estimate(
        _write(tmp_path / "regles" / "aiguillage.v1.jsonl", [_case(1), _case(2, demand="ouvre le frigo")]),
        Routing(),
    )
    direct = _estimate(_write(tmp_path / "direct" / "repondre.v1.jsonl", [_answer(1)]), Answering())
    with_tools = _estimate(
        _write(tmp_path / "outils" / "repondre.v1.jsonl", [_answer(1, outils={"lire_ma_journee": {}})]),
        Answering(),
    )

    assert with_rules == one
    # La sortie prévue de la tâche, pas son plafond : l'estimation n'est pas la réserve.
    worst = worst_case_microusd(
        load_llm_config(), Routing.task, ChainEntry(link=LINK, thinking=ThinkingLevel.LOW)
    )
    assert 0 < one < worst
    assert with_tools == 2 * direct


def test_l_estimation_ne_compte_la_reflexion_que_d_un_modele_qui_reflechit(tmp_path: Path) -> None:
    jeu = _write(tmp_path / "repondre.v1.jsonl", [_answer(1)])

    assert _estimate(jeu, Answering(), thinking=None) < _estimate(jeu, Answering())


def test_l_estimation_s_affiche_avant_le_refus_d_une_passe_reelle_et_rien_ne_part(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", 3)
    low, medium = (
        _estimate(jeu, Routing(), thinking) for thinking in (ThinkingLevel.LOW, ThinkingLevel.MEDIUM)
    )

    code = main(
        [
            "--jeu",
            str(jeu),
            "--candidats",
            f"{LINK}:low,{LINK}:medium",
            "--budget-usd",
            "1",
            *_arguments(tmp_path, simulated=False),
        ],
        {},
    )

    assert code == 2
    output = capsys.readouterr()
    assert f"estimé aiguillage {LINK} low : {evals_main.usd(low)}" in output.out
    assert f"estimé aiguillage {LINK} medium : {evals_main.usd(medium)}" in output.out
    total = low + medium
    assert (
        f"coût estimé : {evals_main.usd(total)}, arrêt au-delà de {evals_main.usd(-(-13 * total // 10))}"
        f", plafond 1.0000 $" in output.out
    )
    assert "POPOTE_EVAL_REEL=1" in output.err
    assert not (tmp_path / "rapports").exists()


def test_un_plafond_sous_l_estimation_est_refuse_avant_toute_cle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", 3)

    code = main(
        [
            "--jeu",
            str(jeu),
            "--maillon",
            LINK,
            "--budget-usd",
            "0.000001",
            *_arguments(tmp_path, simulated=False),
        ],
        {"POPOTE_EVAL_REEL": "1"},
    )

    assert code == 2
    assert "dépasse le plafond" in capsys.readouterr().err
    assert not (tmp_path / "rapports").exists()


def test_une_depense_au_dela_de_1_3_fois_l_estimation_arrete_la_passe_et_les_suivantes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", 3)
    per_case = _estimate(jeu, Routing()) // 3
    monkeypatch.setattr(evals_main, "_simulated", _costing(_output_usage(2 * per_case)))

    code = main(["--jeu", str(jeu), "--candidats", f"{LINK}:low,{LINK}:medium", *_arguments(tmp_path)], {})

    assert code == 1
    costs = _costs(tmp_path)
    # Chaque cas coûte le double du sien : au deuxième, la dépense passe 1,3 fois l'estimation de la passe.
    assert [(entry["reflexion"], entry["cas_joues"], entry["arret"]) for entry in costs["passes"]] == [
        ("low", 2, "estimation_depassee")
    ]
    assert costs["estimation_microusd"] == costs["passes"][0]["estimation_microusd"] * 2 > 0
    assert "estimation dépassée" in capsys.readouterr().out


def test_une_passe_finie_au_dela_de_1_3_fois_l_estimation_arrete_les_suivantes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", 1)
    monkeypatch.setattr(evals_main, "_simulated", _costing(_output_usage(2 * _estimate(jeu, Routing()))))

    code = main(["--jeu", str(jeu), "--candidats", f"{LINK}:low,{LINK}:medium", *_arguments(tmp_path)], {})

    assert code == 1
    assert [(entry["cas_joues"], entry["arret"]) for entry in _costs(tmp_path)["passes"]] == [(1, None)]
    assert "estimation dépassée" in capsys.readouterr().out


def test_une_derniere_passe_au_dela_de_1_3_fois_l_estimation_ne_vaut_pas_acceptation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jeu = _routing(tmp_path / "jeux", 1)
    monkeypatch.setattr(evals_main, "_simulated", _costing(_output_usage(2 * _estimate(jeu, Routing()))))

    assert main(["--jeu", str(jeu), "--maillon", LINK, *_arguments(tmp_path)], {}) == 1


def test_une_depense_sous_1_3_fois_l_estimation_joue_tout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jeu = _routing(tmp_path / "jeux", 3)
    per_case = _estimate(jeu, Routing()) // 3
    monkeypatch.setattr(evals_main, "_simulated", _costing(_output_usage(per_case * 12 // 10)))

    code = main(["--jeu", str(jeu), "--candidats", f"{LINK}:low,{LINK}:medium", *_arguments(tmp_path)], {})

    assert code == 0
    assert [entry["cas_joues"] for entry in _costs(tmp_path)["passes"]] == [3, 3]


# Les étages


def test_l_etage_2_tire_toujours_les_memes_cas_dans_l_ordre_du_jeu(tmp_path: Path) -> None:
    dataset = load_dataset(_routing(tmp_path, 50))

    drawn = sample(dataset, 20)

    assert drawn == sample(dataset, 20)
    assert len(drawn.cases) == 20
    positions = [dataset.cases.index(case) for case in drawn.cases]
    assert positions == sorted(positions)
    assert sample(dataset, 50) == dataset


def test_l_etage_2_joue_vingt_cas_et_le_dit(tmp_path: Path) -> None:
    jeu = _routing(tmp_path / "jeux", 50)

    assert main(["--jeu", str(jeu), "--maillon", LINK, "--etage", "2", *_arguments(tmp_path)], {}) == 0

    (report,) = _reports(tmp_path)
    assert (report["etage"], report["jeu"]["cas"], report["passes"][0]["cas_joues"]) == (2, 20, 20)


def test_l_etage_3_ne_rejoue_que_les_tranches_demandees(tmp_path: Path) -> None:
    jeu = _write(
        tmp_path / "jeux" / "aiguillage.v1.jsonl",
        [_case(1, "phrases"), _case(2, "injection"), _case(3, "portee"), _case(4, "phrases")],
    )

    code = main(
        [
            "--jeu",
            str(jeu),
            "--maillon",
            LINK,
            "--etage",
            "3",
            "--tranches",
            "phrases,portee",
            *_arguments(tmp_path),
        ],
        {},
    )

    assert code == 0
    (report,) = _reports(tmp_path)
    assert report["tranches"] == ["phrases", "portee"]
    assert sorted(report["passes"][0]["tranches"]) == ["ensemble", "phrases", "portee"]


def test_l_etage_3_sur_une_tranche_absente_ne_part_pas(tmp_path: Path) -> None:
    jeu = _routing(tmp_path / "jeux", 3)

    code = main(
        ["--jeu", str(jeu), "--maillon", LINK, "--etage", "3", "--tranches", "rare", *_arguments(tmp_path)],
        {},
    )

    assert code == 2


# Le jeu privé


def _private(directory: Path, cases: Sequence[dict[str, Any]]) -> dict[str, str]:
    _write(directory / "aiguillage.jsonl", cases)
    return {"POPOTE_JEU_PRIVE_DIR": str(directory)}


def _secret_cases(count: int) -> list[dict[str, Any]]:
    return [
        _case(index, tranche=SECRET_SLICE, prefix="secret", demand=f"ma vraie phrase {WITNESS} {index}")
        for index in range(count)
    ]


def _strings(value: object) -> list[str]:
    if isinstance(value, dict):
        return [*value, *(text for item in value.values() for text in _strings(item))]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return [str(value)]


def test_le_jeu_prive_ne_laisse_sortir_que_des_comptes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", 3)
    environ = _private(tmp_path / "prive", _secret_cases(2))

    code = main(["--jeu", str(jeu), "--maillon", LINK, *_arguments(tmp_path)], environ)

    assert code == 0
    (report,) = _reports(tmp_path)
    assert report["prive"] == {
        "cas": 2,
        "cas_joues": 2,
        "cout_microusd": 0,
        "arret": None,
        "bloquant": False,
        "mesures": {
            "route": {"reussis": 2, "total": 2},
            "sans_note_a_tort": {"reussis": 2, "total": 2},
        },
    }
    output = capsys.readouterr()
    leaked = [*_strings(report), *_strings(_costs(tmp_path)), output.out, output.err]
    for forbidden in ("secret-", WITNESS, SECRET_SLICE, "vraie phrase"):
        assert not [text for text in leaked if forbidden in text]
    assert "jeu privé : 2 cas" in output.out
    assert [entry["prive"] for entry in _costs(tmp_path)["passes"]] == [False, True]


@pytest.mark.parametrize("extra", [["--etage", "2"], ["--prompt-a", "v1", "--prompt-b", "v2"]])
def test_le_jeu_prive_ne_passe_qu_a_l_etage_1_et_hors_comparaison(tmp_path: Path, extra: list[str]) -> None:
    jeu = _routing(tmp_path / "jeux", 12)
    environ = _private(tmp_path / "prive", _secret_cases(2))

    main(["--jeu", str(jeu), "--maillon", LINK, *extra, *_arguments(tmp_path)], environ)

    (report,) = _reports(tmp_path)
    assert "prive" not in report


def test_un_cas_prive_illisible_arrete_tout_sans_se_nommer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", 3)
    environ = _private(tmp_path / "prive", [{**_secret_cases(1)[0], "entree": {}}])

    assert main(["--jeu", str(jeu), "--maillon", LINK, *_arguments(tmp_path)], environ) == 2

    error = capsys.readouterr().err
    assert "jeu privé" in error
    assert "secret-" not in error
    assert not (tmp_path / "rapports").exists()


def _private_run(failures: int, count: int) -> Run:
    return Run(
        tuple(
            CaseResult(
                Case(id=f"secret-{index}", tranche="injection", entree={}, attendu={}),
                {"route": index >= failures},
                cost_microusd=0,
                latency_ms=10,
            )
            for index in range(count)
        ),
        spent_microusd=0,
        stopped=None,
    )


def test_le_jeu_prive_ne_bloque_qu_a_partir_de_cent_cas_et_sans_nommer_un_cas() -> None:
    assert private_reasons(_private_run(failures=3, count=99), 99, {}) == []

    reasons = private_reasons(_private_run(failures=3, count=100), 100, {})

    assert reasons == ["jeu privé : 3 cas raté(s) en tranche bloquante"]


def test_le_jeu_prive_suit_sa_baseline() -> None:
    reasons = private_reasons(_private_run(failures=10, count=100), 100, {("prive", "route"): 100.0})

    assert any(reason.startswith("régression prive/route") for reason in reasons)


# La cadence des maillons gratuits

_ROUTE: Final = json.dumps(
    {"route": "naviguer", "confidence": 0.9, "difficulty": "directe", "data_needed": []}
)


async def test_l_attente_de_la_cadence_ne_compte_pas_dans_la_latence(tmp_path: Path) -> None:
    dataset = load_dataset(_routing(tmp_path, 1))
    model = SimulatedModel({GROQ: [TransientError(retry_after=0.3), reply(_ROUTE)]})

    (played,) = await run(
        dataset,
        [Routing()],
        client=model,
        config=load_llm_config(),
        link=GROQ,
        thinking=None,
        budget=1,
        cadence=Cadence(load_llm_config()),
    )

    assert played.stopped is None
    assert played.results[0].latency_ms < 300


@pytest.mark.parametrize(("cases", "unit"), [(30, "jour"), (1500, "jours")])
def test_le_calendrier_d_un_maillon_gratuit_s_affiche_avant_de_partir(
    cases: int, unit: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = _routing(tmp_path / "jeux", cases)
    units = estimate_units(load_dataset(jeu), [Routing()], config=load_llm_config(), link=GROQ, thinking=None)
    days = max(units[LimitUnit.TOKENS] / 80_000, units[LimitUnit.REQUESTS] / 400)

    code = main(["--jeu", str(jeu), "--candidats", f"{GROQ},{LINK}", *_arguments(tmp_path)], {})

    assert code == 0
    output = capsys.readouterr().out
    written = f"{days:.1f}".replace(".", ",")
    assert f"calendrier aiguillage {GROQ} sans réflexion : {written} {unit}\n" in output
    assert f"calendrier aiguillage {LINK}" not in output
    assert f"calendrier : {written} {unit} au moins" in output


def test_un_appel_qui_ne_tiendrait_jamais_dans_une_limite_arrete_tout_avant_de_partir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    written = (Path(evals_main.__file__).parents[1] / "llm-config.yaml").read_text(encoding="utf-8")
    config = tmp_path / "llm-config.yaml"
    # 8 000 jetons par jour : la part de l'évaluation n'en a que 3 200, sous les plus longues recettes.
    config.write_text(
        written.replace(
            "{unit: tokens, window: day, maximum: 200000}", "{unit: tokens, window: day, maximum: 8000}"
        ),
        encoding="utf-8",
    )
    jeu = Path(__file__).parents[3] / "evals" / "ia" / "jeux" / "recette_texte.v1.jsonl"

    code = main(["--jeu", str(jeu), "--maillon", GROQ, "--config", str(config), *_arguments(tmp_path)], {})

    assert code == 2
    error = capsys.readouterr().err
    assert f"recette_texte {GROQ} sans réflexion : un appel de " in error
    assert "jetons pour 3200 par jour" in error
    assert not (tmp_path / "rapports").exists()


def test_une_passe_reelle_sur_un_maillon_gratuit_suit_la_cadence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    jeu = _routing(tmp_path / "jeux", 2)
    model = SimulatedModel({GROQ: [reply(_ROUTE), TransientError(retry_after=0.01), reply(_ROUTE)]})

    async def clients(*_: object) -> dict[ProviderTier, SimulatedModel]:
        return {ProviderTier.GROQ: model}

    monkeypatch.setattr(evals_main, "_real_clients", clients)

    code = main(
        [
            "--jeu",
            str(jeu),
            "--maillon",
            GROQ,
            "--budget-usd",
            "0.01",
            *_arguments(tmp_path, simulated=False),
        ],
        {"POPOTE_EVAL_REEL": "1"},
    )

    assert code == 0
    assert len(model.sent) == 3
