#!/usr/bin/env python3
"""Relève les critères d'acceptation de voix et de photo des specs, et dit ceux qui n'ont pas de preuve.

Usage :
    uv run python ops/releve_criteres_voix_photo.py ../popote-web/docs/superpowers/specs [--preuves FICHIER]

Un critère est un point numéroté d'une section « Critères d'acceptation ». Il est de voix ou de photo quand un
de ses mots commence par photo, voix, vocal, vocaux, dict, ticket ou étiquette : le début du mot, pour que
« contradiction » n'en soit pas un. Son nom est celui de la spec, sans date ni `-design`, suivi de son numéro
(`monde-cuisiner/5`). Sa preuve est la deuxième colonne de sa ligne dans `docs/preuves-0.6.md` ; vide ou
« — », le critère reste ouvert.
Codes de sortie : 0 tout critère relevé est fermé, 1 un critère reste ouvert ou une preuve ne vise aucun
critère relevé, 2 erreur d'utilisation (dossier sans critère, fichier illisible, nom en double).
"""

import argparse
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

PROOFS = Path(__file__).resolve().parents[1] / "docs" / "preuves-0.6.md"
NO_PROOF = "—"

_CRITERIA_HEADING = re.compile("^## .*Crit[èe]res d['\u2019]acceptation")
_HEADING = re.compile(r"^#{1,2} ")
_ITEM = re.compile(r"^(\d+)\. (.*)")
_TOPIC = re.compile(r"\b(?:photo|voix|vocal|vocaux|dict|ticket|[ée]tiquette)", re.IGNORECASE)
_SPEC_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_PROOF_ROW = re.compile(r"^\|\s*`?([\w-]+/\d+)`?\s*\|([^|]*)\|")


class UsageError(Exception):
    """Le relevé ne peut pas se faire : il ne dirait rien de juste."""


@dataclass(frozen=True)
class Criterion:
    name: str
    text: str


def read_criteria(specs: Path) -> list[Criterion]:
    if not specs.is_dir():
        raise UsageError(f"{specs} n'est pas un dossier.")
    criteria = [criterion for spec in sorted(specs.glob("*.md")) for criterion in _criteria_of(spec)]
    if not criteria:
        raise UsageError(f"Aucune section « Critères d'acceptation » dans {specs}.")
    _refuse_duplicates(criterion.name for criterion in criteria)
    return [criterion for criterion in criteria if _TOPIC.search(criterion.text)]


def read_proofs(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise UsageError(f"Preuves illisibles ({path}) : {error}.") from error
    rows = [match.groups() for line in lines if (match := _PROOF_ROW.match(line))]
    _refuse_duplicates(name for name, _ in rows)
    return {name: proof.strip() for name, proof in rows}


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    parser.add_argument("specs", type=Path, help="le dossier docs/superpowers/specs de popote-web")
    parser.add_argument("--preuves", type=Path, default=PROOFS, help="par défaut docs/preuves-0.6.md")
    arguments = parser.parse_args(argv)

    try:
        criteria = read_criteria(arguments.specs)
        proofs = read_proofs(arguments.preuves)
    except UsageError as error:
        print(error, file=sys.stderr)
        return 2

    open_criteria = [criterion for criterion in criteria if proofs.get(criterion.name, "") in ("", NO_PROOF)]
    strays = sorted(proofs.keys() - {criterion.name for criterion in criteria})
    closed = len(criteria) - len(open_criteria)
    print(
        f"{_count(len(criteria), 'critère', 'critères')} de voix et de photo : "
        f"{_count(closed, 'fermé', 'fermés')}, {_count(len(open_criteria), 'ouvert', 'ouverts')}."
    )
    if open_criteria:
        print("Ouverts :")
        for criterion in open_criteria:
            print(f"  {criterion.name} : {criterion.text}")
    if strays:
        print("Preuves sans critère relevé :")
        for name in strays:
            print(f"  {name}")
    return 1 if open_criteria or strays else 0


def _criteria_of(spec: Path) -> list[Criterion]:
    try:
        lines = spec.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise UsageError(f"Spec illisible ({spec}) : {error}.") from error
    prefix = _SPEC_DATE.sub("", spec.stem).removesuffix("-design")
    items: list[tuple[str, list[str]]] = []
    in_criteria = False
    current: list[str] | None = None
    for line in lines:
        if _HEADING.match(line):
            in_criteria = bool(_CRITERIA_HEADING.match(line))
            current = None
        elif not in_criteria or not line.strip():
            continue
        elif item := _ITEM.match(line):
            current = [item[2]]
            items.append((item[1], current))
        elif current is not None and line[0].isspace():
            current.append(line.strip())
        else:
            current = None
    return [Criterion(f"{prefix}/{number}", " ".join(text)) for number, text in items]


def _refuse_duplicates(names: Iterable[str]) -> None:
    seen: set[str] = set()
    for name in names:
        if name in seen:
            raise UsageError(f"{name} en double.")
        seen.add(name)


def _count(number: int, singular: str, plural: str) -> str:
    return f"{number} {plural if number > 1 else singular}"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
