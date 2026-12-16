"""La part `vitest` du job `base` joue-t-elle pour cette poussée ? D'après les fichiers que la demande change.

Sur une demande de fusion, elle s'arrête dès son début quand chaque fichier changé est du Python ou de son
outillage, qu'aucun test de `tests/db`, de `worker` ni des évaluations vocales ne lit. Les parts `pytest`
jouent toujours : presque chaque demande change une de leurs entrées. Un envoi sur `main` et une demande de
train font tout jouer (docs/ci.md). La part `vitest` le lance avec le Python du runner, sans dépendance, et
lui passe sur son entrée les chemins de `git diff --no-renames --name-only HEAD^1 HEAD`. Il écrit
`joue=true` ou `joue=false`, la ligne que l'étape ajoute à `$GITHUB_OUTPUT`.
"""

import argparse
import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase

TRAIN_TITLE_PREFIX = "chore(train)"
# `*` crosses `/` in fnmatch: `src/*` is the whole Python package, its YAML and JSON included.
NOT_READ_BY_VITEST = ("src/*", "*.py", "pyproject.toml", "uv.lock", "openapi.json", "Dockerfile")


def _read_by_vitest(path: str) -> bool:
    return not any(fnmatchcase(path, pattern) for pattern in NOT_READ_BY_VITEST)


def vitest_plays(event: str, title: str, changed_paths: Iterable[str]) -> bool:
    changed = list(changed_paths)
    if event != "pull_request" or title.startswith(TRAIN_TITLE_PREFIX) or not changed:
        return True
    return any(_read_by_vitest(path) for path in changed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True)
    parser.add_argument("--title", default="")
    arguments = parser.parse_args()
    changed = [line.strip() for line in sys.stdin if line.strip()]
    plays = vitest_plays(arguments.event, arguments.title, changed)
    print(f"joue={'true' if plays else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
