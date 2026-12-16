"""Quels tests d'une suite joue cette poussée : tous, ou ceux que touche la demande de fusion (docs/ci.md).

Un envoi sur `main`, l'exécution de la nuit, une demande de train et une demande qui change un fichier
que lisent tous les tests (`FULL_SUITE_CHANGES`) jouent toute la suite. Une autre demande joue, dans la
première part de la suite seulement, les fichiers de tests qu'elle change, ceux qui importent un fichier
changé ou le nomment dans une chaîne (directement ou par une aide de test), puis les plus liés à ses
autres changements jusqu'à un quart de la suite. Un test est lié à un fichier changé par les mots de leurs
chemins et par les commits de `main` qui les ont changés ensemble, un petit commit comptant plus qu'un gros.

La CI le lance avec le Python du runner, sans dépendance, sur le commit vérifié (pour une demande, sa
fusion avec main). Il écrit `joue=true|false` et `suite=complete|ciblee`, les lignes que l'étape ajoute
à `$GITHUB_OUTPUT`, et les fichiers à jouer dans `--list`, un par ligne : aucun quand toute la suite
joue sans être coupée en parts.
"""

import argparse
import posixpath
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

TRAIN_TITLE_PREFIX = "chore(train)"
# `*` crosses `/` in fnmatch.
FULL_SUITE_CHANGES = (
    ".github/*",
    "scripts/choisit_les_tests.py",
    "scripts/joue_pytest.sh",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "*conftest.py",
    "package.json",
    "package-lock.json",
    "deno.lock",
    "vitest.config.ts",
    "tsconfig*.json",
    "tests/db/helpers/installe-fetch-reprise.ts",
    "tests/db/helpers/fetch-reprise.ts",
    "supabase/config.toml",
    "supabase/migrations/*",
    "seed/*",
    "scripts/seed.mjs",
    "ops/env-local.sh",
    "src/popote_api/config.py",
    "src/popote_api/ia/llm-config.yaml",
)
# The history of main read for co-changes: about four days.
HISTORY_COMMITS = 300
SELECTION_SHARE = 4
# The `pythonpath` of pytest (pyproject.toml): a test helper is imported by its bare module name.
PYTHON_PATH = ("tests/unit", "tests/integration", "tests/fakes")
PYTHON_IMPORT = re.compile(r"^\s*(?:from\s+(\w+)[\w.]*\s+import|import\s+(\w+))", re.MULTILINE)
RELATIVE_IMPORT = re.compile(r"""(?:\bfrom|\bimport|\bmock)\s*\(?\s*['"](\.{1,2}/[^'"]+)['"]""")
SCRIPT_EXTENSIONS = ("", ".ts", ".mts", ".js", "/index.ts")
# The files whose imports are read: those of the tests and of whatever a test can import.
SOURCES = (
    "tests/*.py",
    "tests/*.ts",
    "tests/*.mts",
    "worker/*.ts",
    "evals/ia/voix/*.js",
    "supabase/functions/*.ts",
)


@dataclass(frozen=True)
class Suite:
    directories: tuple[str, ...]
    names: tuple[str, ...]
    parts: int = 1
    excluded_directories: tuple[str, ...] = ()
    # Changes no test of the suite reads: they relate it to nothing.
    unread_changes: tuple[str, ...] = ()

    def holds(self, path: str) -> bool:
        return (
            path.startswith(self.directories)
            and not path.startswith(self.excluded_directories)
            and any(fnmatchcase(PurePosixPath(path).name, name) for name in self.names)
        )

    def reads(self, path: str) -> bool:
        return not any(fnmatchcase(path, pattern) for pattern in self.unread_changes)


SUITES = {
    "unit": Suite(directories=("tests/unit/", "tests/contract/"), names=("test_*.py",)),
    "integration": Suite(
        directories=("tests/",), names=("test_*.py",), parts=2, excluded_directories=("tests/unit/",)
    ),
    "vitest": Suite(
        directories=("tests/db/", "worker/test/", "evals/ia/voix/"),
        names=("*.test.ts", "*.test.js"),
        unread_changes=("src/*", "*.py", "Dockerfile"),
    ),
}


@dataclass(frozen=True)
class Choice:
    plays: bool
    full: bool
    # Empty when the whole suite plays in one part.
    paths: tuple[str, ...]


def _full_suite_whatever_changes(event: str, title: str) -> str | None:
    if event != "pull_request":
        return f"événement {event}"
    if title.startswith(TRAIN_TITLE_PREFIX):
        return "demande de train"
    return None


def full_suite_reason(event: str, title: str, changed: Sequence[str]) -> str | None:
    if reason := _full_suite_whatever_changes(event, title):
        return reason
    if not changed:
        return "aucun changement"
    for path in changed:
        if any(fnmatchcase(path, pattern) for pattern in FULL_SUITE_CHANGES):
            return f"{path} change ce que lisent tous les tests"
    return None


def _imported(path: str, text: str, known: set[str]) -> set[str]:
    if path.endswith(".py"):
        modules = {first or second for first, second in PYTHON_IMPORT.findall(text)}
        candidates = {f"{directory}/{module}.py" for module in modules for directory in PYTHON_PATH}
    else:
        base = posixpath.dirname(path)
        candidates = {
            posixpath.normpath(posixpath.join(base, specifier)) + extension
            for specifier in RELATIVE_IMPORT.findall(text)
            for extension in SCRIPT_EXTENSIONS
        }
    return candidates & known


def importers(changed: Iterable[str], sources: Mapping[str, str]) -> set[str]:
    """The files of `sources` that import a changed file, directly or through other files of `sources`."""
    known = set(sources)
    imported_by: dict[str, set[str]] = {}
    for path, text in sources.items():
        for module in _imported(path, text, known):
            imported_by.setdefault(module, set()).add(path)
    found: set[str] = set()
    pending = list(changed)
    while pending:
        for importer in imported_by.get(pending.pop(), set()) - found:
            found.add(importer)
            pending.append(importer)
    return found


def readers(changed: Iterable[str], sources: Mapping[str, str]) -> set[str]:
    """The files of `sources` that name a changed file in a string, as `ROOT / "openapi.json"` does."""
    names = {PurePosixPath(path).name for path in changed}
    if not names:
        return set()
    alternatives = "|".join(map(re.escape, sorted(names)))
    named = re.compile(r"""["'](?:[^"'\n]*/)?(?:""" + alternatives + r""")["']""")
    return {path for path, text in sources.items() if named.search(text)}


def _words(path: str) -> frozenset[str]:
    # A stem of six letters: `avances` and `avance`, `reglages` and `regles` meet.
    return frozenset(
        word.rstrip("sx")[:6] for word in re.findall(r"[^\W\d_]+", path.lower()) if len(word) >= 4
    )


def _ranked_by_relation(
    tests: Sequence[str], changed: Sequence[str], history: Iterable[frozenset[str]]
) -> list[str]:
    test_words = {test: _words(test) for test in tests}
    frequency = Counter(word for words in test_words.values() for word in words)
    common = {word for word, count in frequency.items() if count * SELECTION_SHARE > len(tests)}
    scores: defaultdict[str, float] = defaultdict(float)
    for path in changed:
        changed_words = _words(path) - common
        for test, words in test_words.items():
            scores[test] += len(words & changed_words)
    changed_set = set(changed)
    test_set = set(tests)
    for commit in history:
        if commit & changed_set:
            for test in commit & test_set:
                scores[test] += 1 / len(commit)
    related = [test for test in tests if scores[test] > 0]
    return sorted(related, key=lambda test: (-scores[test], test))


def choose(
    suite: Suite,
    *,
    part: int,
    event: str,
    title: str,
    changed: Sequence[str],
    history: Iterable[frozenset[str]],
    tracked: Iterable[str],
    dependents: frozenset[str],
) -> Choice:
    tests = sorted(path for path in tracked if suite.holds(path))
    if full_suite_reason(event, title, changed) is not None:
        paths = tuple(tests[part - 1 :: suite.parts]) if suite.parts > 1 else ()
        return Choice(plays=True, full=True, paths=paths)
    if part > 1:
        return Choice(plays=False, full=False, paths=())
    read = [path for path in changed if suite.reads(path)]
    required = set(read) | dependents
    others = [test for test in tests if test not in required]
    required_tests = [test for test in tests if test in required]
    room = max(0, len(tests) // SELECTION_SHARE - len(required_tests))
    related = _ranked_by_relation(others, read, history)[:room] if read else []
    paths = tuple(sorted(required_tests + related))
    return Choice(plays=bool(paths), full=False, paths=paths)


def _git(*arguments: str) -> str:
    # An accented path stays as it is, not quoted in octal.
    command = ["git", "-c", "core.quotePath=false", *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603  # git du runner


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line]


def _main_history() -> list[frozenset[str]]:
    log = _git(
        "log",
        "--first-parent",
        "--no-renames",
        "--name-only",
        "--format=%x00",
        f"-n{HISTORY_COMMITS}",
        "HEAD^1",
    )
    return [frozenset(_lines(commit)) for commit in log.split("\0") if _lines(commit)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--suite", required=True, choices=sorted(SUITES))
    parser.add_argument("--part", type=int, default=1)
    parser.add_argument("--list", required=True, type=Path)
    arguments = parser.parse_args()
    suite = SUITES[arguments.suite]
    if not 1 <= arguments.part <= suite.parts:
        parser.error(f"la suite {arguments.suite} a {suite.parts} part(s)")
    changed: list[str] = []
    history: list[frozenset[str]] = []
    dependents: set[str] = set()
    tracked = _lines(_git("ls-files"))
    if _full_suite_whatever_changes(arguments.event, arguments.title) is None:
        # The commit checked for a pull request is its merge with main: its first parent is main. Without
        # rename detection, a moved file counts by its old path and by its new one.
        changed = _lines(_git("diff", "--no-renames", "--name-only", "HEAD^1", "HEAD"))
        if full_suite_reason(arguments.event, arguments.title, changed) is None:
            history = _main_history()
            sources = [path for path in tracked if any(fnmatchcase(path, pattern) for pattern in SOURCES)]
            texts = {path: Path(path).read_text(encoding="utf-8", errors="replace") for path in sources}
            reading = readers(changed, texts)
            dependents = reading | importers([*changed, *reading], texts)
    choice = choose(
        suite,
        part=arguments.part,
        event=arguments.event,
        title=arguments.title,
        changed=changed,
        history=history,
        tracked=tracked,
        dependents=frozenset(dependents),
    )
    arguments.list.write_text("".join(f"{path}\n" for path in choice.paths))
    print(f"joue={'true' if choice.plays else 'false'}")
    print(f"suite={'complete' if choice.full else 'ciblee'}")
    if choice.full:
        reason = full_suite_reason(arguments.event, arguments.title, changed)
        print(f"Toute la suite {arguments.suite} ({reason}).", file=sys.stderr)
    else:
        print(
            f"{len(choice.paths)} fichiers de la suite {arguments.suite} :",
            *choice.paths,
            sep="\n  ",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
