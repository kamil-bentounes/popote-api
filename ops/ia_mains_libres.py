#!/usr/bin/env python3
"""Décide des mains libres (socle 0.6, J5) d'après l'essai fait sur les deux téléphones du propriétaire.

La page `evals/ia/voix/mains-libres/` se publie telle quelle ; chaque téléphone y fait l'essai (un quart
d'heure) et affiche un bloc « POPOTE-MAINS-LIBRES v1 » à copier dans un fichier hors dépôt. L'outil lit les
deux blocs, écrit `evals/ia/rapports/mains-libres-<date>.md` et dit la décision : les mains libres ne sont
livrés que si les deux téléphones passent chaque mesure ; sinon la spec Cuisiner garde « maintenir pour
parler » seul (K-C6), et le rapport dit au propriétaire ce qui a manqué.

Usage :
    npx wrangler pages deploy evals/ia/voix/mains-libres --project-name popote-mains-libres
    uv run python ops/ia_mains_libres.py --resultats ~/mains-libres.txt

Codes de sortie : 0 rapport écrit ; 1 résultats refusés ou absents ; 2 lecture impossible.
"""

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, NonNegativeInt, ValidationError

from popote_api.ia.evals.voix import Platform

RESULT_MARK: Final = "POPOTE-MAINS-LIBRES v1 "
CUT_LIMIT_MS: Final = 300
CUT_ROUNDS: Final = 5
ENDURANCE_SECONDS: Final = 600
REPORT_DIR: Final = Path(__file__).resolve().parents[1] / "evals" / "ia" / "rapports"


class Phone(StrEnum):
    FIRST = "premier"
    SECOND = "second"


class Voice(StrEnum):
    FILE = "fichier"
    SYNTHETIC = "synthetique"


class Measures(BaseModel):
    """Ce que la page a mesuré sur un téléphone."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    telephone: Phone
    plateforme: Platform
    voix: Voice
    annulation_echo: bool
    coupures_ms: tuple[NonNegativeInt, ...]
    auto_declenchements: NonNegativeInt
    ecoute_secondes: NonNegativeInt
    trous: NonNegativeInt
    micro_muet: NonNegativeInt
    ecran_allume: bool
    # `None` : la personne n'est pas passée par l'arrière-plan.
    reprise: bool | None


class ResultError(ValueError):
    pass


def read_results(text: str) -> dict[Phone, Measures]:
    """Les blocs copiés depuis la page, où qu'ils soient dans le texte collé, un par téléphone."""
    results: dict[Phone, Measures] = {}
    for line in text.splitlines():
        _, mark, content = line.partition(RESULT_MARK)
        if not mark:
            continue
        try:
            measures = Measures.model_validate_json(content)
        except ValidationError as error:
            raise ResultError(f"un résultat illisible : {error.error_count()} erreur(s)") from error
        if measures.telephone in results:
            raise ResultError(
                f"deux résultats pour le téléphone {measures.telephone.value} : n'en garder qu'un"
            )
        results[measures.telephone] = measures
    return results


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'s' if count > 1 else ''}"


def failures_of(measures: Measures) -> list[str]:
    failures = []
    if not measures.annulation_echo:
        failures.append("le téléphone n'annule pas l'écho")
    if len(measures.coupures_ms) < CUT_ROUNDS:
        failures.append(f"coupures mesurées : {len(measures.coupures_ms)} sur {CUT_ROUNDS}")
    if slow := [cut for cut in measures.coupures_ms if cut > CUT_LIMIT_MS]:
        listed = ", ".join(f"{cut} ms" for cut in slow)
        failures.append(f"coupure trop lente : {listed} ({CUT_LIMIT_MS} ms au plus)")
    if measures.auto_declenchements:
        failures.append(f"déclenché {measures.auto_declenchements} fois par sa propre voix")
    if measures.ecoute_secondes < ENDURANCE_SECONDS:
        minutes, seconds = divmod(measures.ecoute_secondes, 60)
        failures.append(f"écoute tenue {minutes} min {seconds} s sur {ENDURANCE_SECONDS // 60} min")
    if measures.trous:
        failures.append(f"{_plural(measures.trous, 'trou')} dans l'écoute")
    if measures.micro_muet:
        failures.append(f"micro devenu muet {measures.micro_muet} fois")
    if not measures.ecran_allume:
        failures.append("l'écran s'est éteint ou n'a pas pu rester allumé")
    if measures.reprise is None:
        failures.append("retour d'arrière-plan pas essayé")
    elif not measures.reprise:
        failures.append("l'écoute n'a pas repris après l'arrière-plan")
    return failures


@dataclass(frozen=True)
class Decision:
    results: Mapping[Phone, Measures]
    # Pour chaque téléphone, ce qui a manqué ; vide s'il passe.
    failures: Mapping[Phone, list[str]]
    hands_free: bool


def decide(results: Mapping[Phone, Measures]) -> Decision:
    failures = {phone: failures_of(results[phone]) if phone in results else ["pas essayé"] for phone in Phone}
    return Decision(results, failures, all(not reasons for reasons in failures.values()))


def _name(decision: Decision, phone: Phone) -> str:
    measures = decision.results.get(phone)
    return phone.value if measures is None else f"{phone.value} ({measures.plateforme.value})"


def _yes_no(value: bool) -> str:
    return "oui" if value else "non"


def _row(name: str, measures: Measures) -> str:
    minutes, seconds = divmod(measures.ecoute_secondes, 60)
    cells = (
        name,
        ", ".join(map(str, measures.coupures_ms)) or "aucune",
        str(measures.auto_declenchements),
        f"{minutes} min {seconds} s",
        str(measures.trous),
        str(measures.micro_muet),
        _yes_no(measures.ecran_allume),
        "non essayée" if measures.reprise is None else _yes_no(measures.reprise),
        _yes_no(measures.annulation_echo),
    )
    return f"| {' | '.join(cells)} |"


def report(decision: Decision, day: date) -> str:
    rows = [_row(_name(decision, phone), measures) for phone, measures in sorted(decision.results.items())]
    verdicts = [
        f"- {_name(decision, phone)} : {'passe' if not reasons else ' ; '.join(reasons)}."
        for phone, reasons in decision.failures.items()
    ]
    conclusion = (
        "Les mains libres peuvent être livrés (H7, spec Cuisiner § 11.5) : les deux téléphones passent."
        if decision.hands_free
        else "La spec garde « maintenir pour parler » seul (K-C6) : les mains libres restent masqués."
    )
    synthetic = (
        [
            "",
            "La voix de Popote était celle de synthèse de la page : avant de livrer, refaire l'essai avec "
            "la voix retenue (J3), déposée en `popote.wav` à côté de la page.",
        ]
        if decision.hands_free and any(m.voix is Voice.SYNTHETIC for m in decision.results.values())
        else []
    )
    return "\n".join(
        [
            f"# Essai des mains libres, {day:%d/%m/%Y}",
            "",
            "Page `evals/ia/voix/mains-libres/`, ouverte sur les deux téléphones (`ops/ia_mains_libres.py`). "
            f"Chaque téléphone doit : couper Popote en {CUT_LIMIT_MS} ms au plus sur chacune des "
            f"{CUT_ROUNDS} manches, ne jamais se déclencher sur sa voix, écouter {ENDURANCE_SECONDS // 60} "
            "minutes sans trou ni micro muet, garder l'écran allumé et reprendre seul après l'arrière-plan, "
            "l'écho annulé.",
            "",
            "| Téléphone | Coupures (ms) | Faux départs | Écoute | Trous | Micro muet | Écran allumé "
            "| Reprise | Écho annulé |",
            "|---|---|---|---|---|---|---|---|---|",
            *rows,
            "",
            *verdicts,
            "",
            f"**Décision** : {conclusion}",
            *synthetic,
            "",
        ]
    )


def today() -> date:
    return date.today()


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--resultats", type=Path, required=True, dest="results")
    parser.add_argument("--report-dir", type=Path, default=REPORT_DIR)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _arguments(argv)
    try:
        text = arguments.results.read_text(encoding="utf-8")
    except OSError as error:
        print(f"Lecture impossible : {error}", file=sys.stderr)
        return 2
    try:
        results = read_results(text)
    except ResultError as error:
        print(f"Résultats refusés : {error}.", file=sys.stderr)
        return 1
    if not results:
        print(f"Aucun bloc « {RESULT_MARK.strip()} » dans {arguments.results}.", file=sys.stderr)
        return 1
    decision = decide(results)
    arguments.report_dir.mkdir(parents=True, exist_ok=True)
    path = arguments.report_dir / f"mains-libres-{today():%Y-%m-%d}.md"
    path.write_text(report(decision, today()), encoding="utf-8")
    print(path)
    print("Mains libres livrables." if decision.hands_free else "« Maintenir pour parler » seul.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
