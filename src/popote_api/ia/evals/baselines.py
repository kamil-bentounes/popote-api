"""Les baselines et la matrice de l'admission (plan 0.5 IA, I16 ; plan des évaluations, § 1).

`python -m popote_api.ia.evals.baselines ajouter <rapport.json>…` inscrit dans `evals/ia/baselines.md` les
taux d'un rapport réel accepté de l'étage 1, le jeu entier passé, chaque ligne avec l'empreinte du rapport.
Tous les rapports sont vérifiés avant la première ligne écrite.

`python -m popote_api.ia.evals.baselines matrice <rapports/couts/couts-….json>` lit les rapports d'une
exécution et écrit, par jeu, le tableau des candidats (taux, coût par cas face au coût visé, latences,
verdict), puis le premier candidat face à chacun des autres sur les mêmes cas : il n'est gardé que s'il est
accepté et, sur chaque mesure, à 1 point au plus, la borne haute de l'intervalle à 4 points au plus. Le
premier candidat est donc le petit : `--candidats petit,fort`. Le choix de la tête de chaîne reste celui du
propriétaire.

`admission_errors` vérifie, en test sur le dépôt (l'image ne livre pas les rapports), que chaque admission de
`llm-config.yaml` cite un rapport qui la prouve : réel, accepté, le jeu entier passé, sur la tâche de la
chaîne (les deux niveaux de `repondre` partagent un jeu), le maillon admis et la réflexion que la chaîne lui
donne.

Sortie : 0 fait, 2 refusé.
"""

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Final

from popote_api.ia.evals.jeux import OVERALL
from popote_api.ia.evals.juge import with_grading_task
from popote_api.ia.evals.metriques import Difference, Rate, paired_difference
from popote_api.ia.evals.rapport import BASELINE_COLUMNS, PRIVATE
from popote_api.ia.graphes import repondre
from popote_api.ia.llm_config import LlmConfig, load_llm_config

# Le petit est gardé à 1 point au plus du fort sur chaque mesure, la borne haute de l'écart apparié à 4 points
# au plus.
KEEP_SMALL_POINTS: Final = 1.0
KEEP_SMALL_HIGH: Final = 4.0
# Le coût réel d'une tâche ne passe pas 1,3 fois son coût visé (plan 0.5 IA, § 4).
TARGET_FACTOR: Final = Fraction(13, 10)
_DONE, _REFUSED = 0, 2
# Le jeu de `repondre` passe tous les appels du graphe, l'escalade comprise, sur le maillon évalué : son
# rapport prouve les deux niveaux du graphe.
_ANSWER_TASKS: Final = frozenset(repondre.TASKS.values())


class BaselineError(Exception):
    pass


@dataclass(frozen=True)
class _Read:
    path: Path
    sha256: str
    content: Mapping[str, Any]


def _read(path: Path) -> _Read:
    raw = path.read_bytes()
    return _Read(path, hashlib.sha256(raw).hexdigest(), json.loads(raw))


def _incomplete(report: Mapping[str, Any]) -> str | None:
    """Pourquoi ce rapport ne fait pas une baseline : il doit mesurer le jeu entier, vraiment."""
    if report["mode"] != "reel":
        return "un rapport simulé ne mesure aucun modèle"
    if report["etage"] != 1:
        return "seul l'étage 1 passe le jeu entier"
    if report["arret"] is not None or (report.get(PRIVATE) or {}).get("arret") is not None:
        return "une passe interrompue"
    if not report["verdict"]["accepte"]:
        return "un rapport refusé"
    return None


def admission_errors(config: LlmConfig, reports: Path) -> list[str]:
    """Chaque admission dont le rapport cité manque ou ne prouve pas ce qu'elle admet, avec pourquoi."""
    by_sha256 = {read.sha256: read.content for read in map(_read, sorted(reports.glob("*.json")))}
    errors = []
    for task, chain in config.chains.items():
        for entry in chain:
            if entry.admission is None:
                continue
            report = by_sha256.get(entry.admission.report)
            if report is None:
                errors.append(f"{task} : {entry.link} cite un rapport absent")
            elif reason := _unproven(report, task, entry.link, entry.thinking or config.tasks[task].thinking):
                errors.append(f"{task} : {entry.link} : {reason}")
    return errors


def _unproven(report: Mapping[str, Any], task: str, link: str, thinking: str | None) -> str | None:
    if (reason := _incomplete(report)) is not None:
        return reason
    if report["tache"] != task and not {report["tache"], task} <= _ANSWER_TASKS:
        return f"le rapport mesure la tâche {report['tache']}"
    if report["maillon"] != link:
        return f"le rapport mesure {report['maillon']}"
    if report["reflexion"] != thinking:
        return (
            f"le rapport mesure la réflexion {report['reflexion'] or 'sans réflexion'}, "
            f"la chaîne appelle {thinking or 'sans réflexion'}"
        )
    return None


def _rows(read: _Read) -> list[str]:
    report = read.content
    date, name = report["date"][:10], report["jeu"]["nom"]
    # Après une comparaison de prompts acceptée, la passe de B, qui est adopté.
    counted = [
        (tranche, measure, counts)
        for tranche, measures in sorted(report["passes"][-1]["tranches"].items())
        for measure, counts in sorted(measures.items())
    ]
    counted += [
        (PRIVATE, measure, counts)
        for measure, counts in sorted((report.get(PRIVATE) or {}).get("mesures", {}).items())
    ]
    return [
        f"| {date} | {name} | {tranche} | {measure} | "
        f"{Rate(counts['reussis'], counts['total'], ()).points} | {read.sha256} |"
        for tranche, measure, counts in counted
    ]


def add(baselines: Path, reports: Sequence[Path]) -> int:
    """Inscrit les rapports à la fin du tableau ; rend le nombre de lignes écrites."""
    lines = baselines.read_text(encoding="utf-8").splitlines()
    header = next(
        (
            index
            for index, line in enumerate(lines)
            if tuple(cell.strip() for cell in line.strip().strip("|").split("|")) == BASELINE_COLUMNS
        ),
        None,
    )
    if header is None:
        raise BaselineError(f"{baselines} : aucun tableau de baselines")
    end = next(
        (index for index in range(header + 1, len(lines)) if not lines[index].lstrip().startswith("|")),
        len(lines),
    )
    rows: list[str] = []
    for read in map(_read, reports):
        if (reason := _incomplete(read.content)) is not None:
            raise BaselineError(f"{read.path.name} : {reason}")
        if any(read.sha256 in line for line in lines[header:end]) or any(read.sha256 in row for row in rows):
            raise BaselineError(f"{read.path.name} : déjà inscrit")
        rows += _rows(read)
    baselines.write_text("\n".join([*lines[:end], *rows, *lines[end:]]) + "\n", encoding="utf-8")
    return len(rows)


def _differences(small: Mapping[str, Any], strong: Mapping[str, Any]) -> dict[str, Difference]:
    """Le fort sur le petit, en points, mesure par mesure, sur les mêmes cas : le rapport ne nomme que les cas
    ratés, les autres sont réussis des deux côtés."""
    for key in ("mode", "etage", "tranches"):
        if small[key] != strong[key]:
            raise BaselineError(f"{key} différent")
    if small["jeu"]["empreinte"] != strong["jeu"]["empreinte"]:
        raise BaselineError("jeux différents")
    if small["arret"] is not None or strong["arret"] is not None:
        raise BaselineError("une passe interrompue")
    if small["passes"][-1]["cas_joues"] != strong["passes"][-1]["cas_joues"]:
        raise BaselineError("pas les mêmes cas joués")
    small_measures = small["passes"][-1]["tranches"].get(OVERALL, {})
    strong_measures = strong["passes"][-1]["tranches"].get(OVERALL, {})
    totals = {measure: counts["total"] for measure, counts in small_measures.items()}
    if not totals or totals != {measure: counts["total"] for measure, counts in strong_measures.items()}:
        raise BaselineError("pas les mêmes mesures")
    differences = {}
    for measure, total in sorted(totals.items()):
        small_failed = set(small_measures[measure]["rates"])
        strong_failed = set(strong_measures[measure]["rates"])
        either = sorted(small_failed | strong_failed)
        both_passed = [True] * (total - len(either))
        differences[measure] = paired_difference(
            [case not in small_failed for case in either] + both_passed,
            [case not in strong_failed for case in either] + both_passed,
        )
    return differences


def _candidate(report: Mapping[str, Any]) -> str:
    return f"{report['maillon']}:{report['reflexion'] or 'sans-reflexion'}"


def _row(report: Mapping[str, Any], target: int) -> str:
    played = report["passes"][-1]
    cases = played["cas_joues"]
    rates = ", ".join(
        f"{measure} {Rate(counts['reussis'], counts['total'], ()).points}"
        for measure, counts in sorted(played["tranches"].get(OVERALL, {}).items())
    )
    cost = "—"
    if cases:
        per_case = round(Fraction(played["cout_microusd"], cases))
        over = f" (> 1,3 fois {target})" if per_case > TARGET_FACTOR * target else ""
        cost = f"{per_case} µ$" + over
    latency = played["latence_ms"]
    latencies = f"{latency['p50']} / {latency['p95']} ms" if latency else "—"
    accepted = "accepté" if report["verdict"]["accepte"] else "refusé"
    return (
        f"| {report['maillon']} | {report['reflexion'] or 'sans réflexion'} | {cases} | {rates} | {cost} "
        f"| {latencies} | {accepted} |"
    )


def _decision(small: Mapping[str, Any], other: Mapping[str, Any]) -> str:
    prefix = f"- {_candidate(small)} face à {_candidate(other)} : "
    try:
        differences = _differences(small, other)
    except BaselineError as error:
        return prefix + f"non comparables ({error})"
    kept = small["verdict"]["accepte"] and all(
        difference.points <= KEEP_SMALL_POINTS and difference.high <= KEEP_SMALL_HIGH
        for difference in differences.values()
    )
    measured = ", ".join(
        f"{measure} {difference.points:+.1f} points (intervalle {difference.low} à {difference.high})"
        for measure, difference in differences.items()
    )
    return prefix + f"{measured} : le premier {'est gardé' if kept else "n'est pas gardé"}"


def matrix(costs: Path, config: LlmConfig) -> str:
    """Le tableau des candidats de chaque jeu, dans l'ordre où ils sont passés, et ses décisions."""
    reports = costs.parent.parent
    by_dataset: dict[tuple[str, int], list[Mapping[str, Any]]] = {}
    for played in json.loads(costs.read_text(encoding="utf-8"))["passes"]:
        if played["prive"]:
            continue
        report = _read(reports / played["rapport"]).content
        by_dataset.setdefault((report["jeu"]["nom"], report["jeu"]["version"]), []).append(report)
    sections = []
    for (name, version), candidates in by_dataset.items():
        task = candidates[0]["tache"]
        target = config.tasks[task].target_cost_microusd
        sections += [
            f"### {name}.v{version} (tâche {task}, coût visé {target} µ$ par appel)",
            "",
            "| maillon | réflexion | cas | taux sur l'ensemble | coût par cas | p50 / p95 | verdict |",
            "|---|---|---|---|---|---|---|",
            *(_row(report, target) for report in candidates),
            "",
            *(_decision(candidates[0], other) for other in candidates[1:]),
            "",
        ]
    return "\n".join(sections)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m popote_api.ia.evals.baselines", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    adding = commands.add_parser("ajouter")
    adding.add_argument("rapports", type=Path, nargs="+")
    adding.add_argument("--baselines", type=Path, default=Path("evals/ia/baselines.md"))
    matrix_command = commands.add_parser("matrice")
    matrix_command.add_argument("couts", type=Path)
    matrix_command.add_argument("--config", type=Path, help="llm-config.yaml ; celui de l'API par défaut")
    return parser


def main(argv: Sequence[str]) -> int:
    arguments = _parser().parse_args(argv)
    try:
        if arguments.command == "ajouter":
            print(
                f"{add(arguments.baselines, arguments.rapports)} lignes inscrites dans {arguments.baselines}"
            )
        else:
            print(matrix(arguments.couts, with_grading_task(load_llm_config(arguments.config))))
    except (OSError, ValueError, BaselineError) as error:
        print(f"refusé : {error}", file=sys.stderr)
        return _REFUSED
    return _DONE


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
