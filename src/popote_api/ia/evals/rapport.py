"""Le verdict d'une passe et son rapport, sans contenu du jeu : des identifiants de cas, des noms de tranche,
des nombres et des versions. Son empreinte SHA-256 est celle qu'une admission cite (`llm-config.yaml`).

Les baselines (`evals/ia/baselines.md`) sont un tableau `| date | jeu | tranche | mesure | taux | rapport |` ;
la dernière ligne d'un jeu, d'une tranche et d'une mesure l'emporte.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from popote_api.ia.evals.execution import Run
from popote_api.ia.evals.jeux import BLOCKING_SLICES
from popote_api.ia.evals.metriques import (
    TOLERANCE_POINTS,
    Difference,
    Key,
    error_rates,
    paired_difference,
    percentile,
    rates,
    regressions,
)
from popote_api.ia.evals.sujets import Tally

_BASELINE_COLUMNS: Final = ("date", "jeu", "tranche", "mesure", "taux", "rapport")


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
    return reasons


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
    return played


def build_report(
    *,
    header: Mapping[str, Any],
    prompts: Sequence[int],
    runs: Sequence[Run],
    accepted: bool,
    reasons: Sequence[str],
    comparison: Comparison | None,
) -> dict[str, Any]:
    report = {
        **header,
        "cout_microusd": sum(run.spent_microusd for run in runs),
        "arret": runs[0].stopped,
        "tolerance_points": TOLERANCE_POINTS,
        "passes": [_pass(prompt, run) for prompt, run in zip(prompts, runs, strict=True)],
        "verdict": {"accepte": accepted, "motifs": list(reasons)},
    }
    if comparison is not None:
        report["comparaison"] = {"ecart_points": list(comparison.difference)}
    return report


def write_report(report: Mapping[str, Any], directory: Path, file_name: str) -> tuple[Path, str]:
    content = (json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / file_name
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()
