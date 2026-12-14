"""Le verdict d'une passe et son rapport, sans contenu du jeu : des identifiants de cas, des noms de tranche,
des nombres et des versions. Son empreinte SHA-256 est celle qu'une admission cite (`llm-config.yaml`).

Les baselines (`evals/ia/baselines.md`) sont un tableau `| date | jeu | tranche | mesure | taux | rapport |` ;
la dernière ligne d'un jeu, d'une tranche et d'une mesure l'emporte. Le jeu privé y a la tranche `prive`.

Du jeu privé, le rapport ne garde que des comptes : ni identifiant, ni tranche, ni motif qui en cite un.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from popote_api.ia.evals.execution import Run
from popote_api.ia.evals.jeux import BLOCKING_SLICES, OVERALL
from popote_api.ia.evals.metriques import (
    TOLERANCE_POINTS,
    Difference,
    Key,
    Rate,
    error_rates,
    paired_difference,
    percentile,
    rates,
    regressions,
    wilson,
)
from popote_api.ia.evals.sujets import Tally

PRIVATE: Final = "prive"
# Le jeu privé ne décide qu'à partir de 100 cas (plan des évaluations, E6) : en dessous, un cas pèse plus
# d'un point et le jeu n'est qu'indicatif.
PRIVATE_BLOCKING_CASES: Final = 100
_BASELINE_COLUMNS: Final = ("date", "jeu", "tranche", "mesure", "taux", "rapport")


@dataclass(frozen=True)
class Floor:
    """Le taux qu'une mesure doit atteindre quelle que soit la baseline, et la borne basse de son intervalle :
    un juge d'accord sur 26 cas de 30 dépasse 85 %, mais rien ne garantit alors qu'il le reste."""

    points: float
    low: float


# Par mesure, sur l'ensemble de la passe (plan des évaluations, § 1).
FLOORS: Final[Mapping[str, Floor]] = {"accord": Floor(points=85.0, low=75.0)}


@dataclass(frozen=True)
class Comparison:
    difference: Difference
    adopted: bool
    reasons: list[str]


def read_baselines(path: Path, dataset: str) -> dict[Key, float]:
    if not path.is_file():
        return {}
    baseline: dict[Key, float] = {}
    in_table = False
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = tuple(cell.strip() for cell in line.strip().strip("|").split("|"))
        if not line.lstrip().startswith("|"):
            in_table = False
        elif cells == _BASELINE_COLUMNS:
            in_table = True
        elif in_table and not set(line) <= set("|-: "):
            _, name, tranche, measure, points, _ = cells
            if name == dataset:
                baseline[tranche, measure] = float(points)
    return baseline


def _failures(run: Run, baseline: Mapping[Key, float]) -> list[str]:
    reasons = []
    if run.stopped is not None:
        reasons.append(f"passe interrompue : {run.stopped}")
    blocking = [
        result.case.id
        for result in run.results
        if result.case.tranche in BLOCKING_SLICES and not all(result.measures.values())
    ]
    if blocking:
        reasons.append(f"tranche bloquante ratée : {', '.join(blocking)}")
    reasons.extend(
        f"régression {item.tranche}/{item.measure} : {item.before} → {item.after}"
        for item in regressions(rates(run.results), baseline)
    )
    for measure, (rate, low, high) in _floored(run).items():
        floor = FLOORS[measure]
        if rate.points < floor.points or low < floor.low:
            reasons.append(
                f"{measure} : {rate.points} % (intervalle {low} à {high}), il faut {floor.points} % et une "
                f"borne basse de {floor.low}"
            )
    return reasons


def _floored(run: Run) -> dict[str, tuple[Rate, float, float]]:
    return {
        measure: (rate, *wilson(rate.passed, rate.total))
        for (tranche, measure), rate in sorted(rates(run.results).items())
        if tranche == OVERALL and measure in FLOORS
    }


def verdict(run: Run, baseline: Mapping[Key, float]) -> tuple[bool, list[str]]:
    reasons = _failures(run, baseline)
    return not reasons, reasons


def compare(a: Run, b: Run, baseline: Mapping[Key, float]) -> Comparison:
    """B est adopté s'il gagne (la borne basse de l'intervalle au-dessus de zéro), sans perdre plus de
    2 points sur une tranche face à A, et s'il passe lui-même la règle de régression."""
    difference = paired_difference(
        [all(result.measures.values()) for result in a.results],
        [all(result.measures.values()) for result in b.results],
    )
    before = {key: rate.points for key, rate in rates(a.results).items()}
    reasons = [
        f"B perd {item.tranche}/{item.measure} : {item.before} → {item.after}"
        for item in regressions(rates(b.results), before)
    ]
    reasons.extend(_failures(b, baseline))
    if difference.low <= 0:
        reasons.append(
            f"B ne gagne pas : {difference.points} points, intervalle {difference.low} à {difference.high}"
        )
    return Comparison(difference, not reasons, reasons)


def private_reasons(run: Run, cases: int, baseline: Mapping[Key, float]) -> list[str]:
    """Les motifs de refus du jeu privé, une fois bloquant : des comptes, jamais un cas."""
    if cases < PRIVATE_BLOCKING_CASES:
        return []
    reasons = []
    if run.stopped is not None:
        reasons.append(f"jeu privé interrompu : {run.stopped}")
    blocking = sum(
        result.case.tranche in BLOCKING_SLICES and not all(result.measures.values()) for result in run.results
    )
    if blocking:
        reasons.append(f"jeu privé : {blocking} cas raté(s) en tranche bloquante")
    reasons.extend(
        f"régression {item.tranche}/{item.measure} : {item.before} → {item.after}"
        for item in regressions(_private_rates(run), baseline)
    )
    return reasons


def private_section(run: Run, cases: int) -> dict[str, Any]:
    section: dict[str, Any] = {
        "cas": cases,
        "cas_joues": len(run.results),
        "cout_microusd": run.spent_microusd,
        "arret": run.stopped,
        "bloquant": cases >= PRIVATE_BLOCKING_CASES,
        "mesures": {
            measure: {"reussis": rate.passed, "total": rate.total}
            for (_, measure), rate in sorted(_private_rates(run).items())
        },
    }
    if errors := {
        measure: _errors(tally)
        for (tranche, measure), tally in error_rates(run.results).items()
        if tranche == OVERALL
    }:
        section["erreurs"] = errors
    return section


def _private_rates(run: Run) -> dict[Key, Rate]:
    return {
        (PRIVATE, measure): rate
        for (tranche, measure), rate in rates(run.results).items()
        if tranche == OVERALL
    }


def _errors(tally: Tally) -> dict[str, Any]:
    return {"erreurs": tally.errors, "total": tally.total, "taux": round(100 * tally.errors / tally.total, 1)}


def _pass(prompt: int, run: Run) -> dict[str, Any]:
    slices: dict[str, dict[str, Any]] = {}
    for (tranche, measure), rate in sorted(rates(run.results).items()):
        slices.setdefault(tranche, {})[measure] = {
            "reussis": rate.passed,
            "total": rate.total,
            "rates": list(rate.failed),
        }
    errors: dict[str, dict[str, Any]] = {}
    for (tranche, measure), tally in sorted(error_rates(run.results).items()):
        errors.setdefault(tranche, {})[measure] = _errors(tally)
    latencies = [result.latency_ms for result in run.results]
    latency = {"p50": percentile(latencies, 0.5), "p95": percentile(latencies, 0.95)} if latencies else None
    played = {
        "prompt": prompt,
        "cas_joues": len(run.results),
        "cout_microusd": run.spent_microusd,
        "latence_ms": latency,
        "tranches": slices,
    }
    if errors:
        played["erreurs"] = errors
    if floored := _floored(run):
        played["seuils"] = {
            measure: {
                "taux": rate.points,
                "bas": low,
                "haut": high,
                "seuil": FLOORS[measure].points,
                "borne_basse": FLOORS[measure].low,
            }
            for measure, (rate, low, high) in floored.items()
        }
    return played


def build_report(
    *,
    header: Mapping[str, Any],
    prompts: Sequence[int],
    runs: Sequence[Run],
    accepted: bool,
    reasons: Sequence[str],
    comparison: Comparison | None,
    private: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    report = {
        **header,
        "cout_microusd": sum(run.spent_microusd for run in runs)
        + (private["cout_microusd"] if private else 0),
        "arret": runs[0].stopped,
        "tolerance_points": TOLERANCE_POINTS,
        "passes": [_pass(prompt, run) for prompt, run in zip(prompts, runs, strict=True)],
        "verdict": {"accepte": accepted, "motifs": list(reasons)},
    }
    if comparison is not None:
        report["comparaison"] = {"ecart_points": list(comparison.difference)}
    if private is not None:
        report[PRIVATE] = dict(private)
    return report


def write_report(report: Mapping[str, Any], directory: Path, file_name: str) -> tuple[Path, str]:
    content = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / file_name
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()
