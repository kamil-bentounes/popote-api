"""Les parts du job `base` qu'une poussée fait jouer, d'après les fichiers que la demande de fusion change.

Sur une demande de fusion, la part `vitest` est sautée quand chaque fichier changé est du Python ou de son
outillage, qu'aucun test de `tests/db`, de `worker` ni des évaluations vocales ne lit. Les parts `pytest`
jouent toujours : presque chaque demande change une de leurs entrées. Un envoi sur `main` et une demande de
train font tout jouer (docs/ci.md). Le job `selection` de la CI le lance avec le Python du runner, sans
dépendance, et lui passe sur son entrée les chemins de `git diff --no-renames --name-only HEAD^1 HEAD`.
"""

import argparse
import json
import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase

ALL_PARTS = ("vitest", "pytest 1", "pytest 2")
TRAIN_TITLE_PREFIX = "chore(train)"
# `*` crosses `/` in fnmatch: `src/*` is the whole Python package, its YAML and JSON included.
NOT_READ_BY_VITEST = ("src/*", "*.py", "pyproject.toml", "uv.lock", "openapi.json", "Dockerfile")


def _read_by_vitest(path: str) -> bool:
    return not any(fnmatchcase(path, pattern) for pattern in NOT_READ_BY_VITEST)


def parts_to_play(event: str, title: str, changed_paths: Iterable[str]) -> list[str]:
    changed = list(changed_paths)
    if event != "pull_request" or title.startswith(TRAIN_TITLE_PREFIX) or not changed:
        return list(ALL_PARTS)
    if any(_read_by_vitest(path) for path in changed):
        return list(ALL_PARTS)
    return [part for part in ALL_PARTS if part != "vitest"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True)
    parser.add_argument("--title", default="")
    arguments = parser.parse_args()
    changed = [line.strip() for line in sys.stdin if line.strip()]
    print(json.dumps(parts_to_play(arguments.event, arguments.title, changed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
