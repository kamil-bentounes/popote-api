"""Quels tests joue une poussée : tous, ou ceux que touche la demande (scripts/choisit_les_tests.py)."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "choisit_les_tests.py"
sys.path.insert(0, str(SCRIPT.parent))

import choisit_les_tests as outil  # noqa: E402  # le dossier scripts/ vient d'être ajouté au chemin

UNIT = outil.SUITES["unit"]
INTEGRATION = outil.SUITES["integration"]
VITEST = outil.SUITES["vitest"]
ORDINARY = "fix(budget): une avance"

INTEGRATION_TESTS = [
    "tests/authz/test_matrice.py",
    "tests/integration/test_budget_avances.py",
    "tests/integration/test_budget_avances_http.py",
    "tests/integration/test_courses.py",
    "tests/integration/test_frigo.py",
    "tests/integration/test_menus.py",
    "tests/integration/test_rangement.py",
    "tests/integration/test_semaine.py",
    "tests/integration/test_recettes.py",
    "tests/integration/test_jour.py",
    "tests/integration/test_foyer.py",
    "tests/integration/test_export.py",
]
TRACKED = [
    *INTEGRATION_TESTS,
    "tests/integration/_fabrique.py",
    "tests/unit/test_budget.py",
    "tests/unit/test_menus_regles.py",
    "tests/unit/test_courses_liste.py",
    "tests/unit/ia/test_frigo_stock.py",
    "tests/contract/test_schemathesis.py",
    "tests/db/budget.test.ts",
    "tests/db/helpers/db.ts",
    "worker/test/aliment.test.ts",
    "evals/ia/voix/ecoute.test.js",
    "src/popote_api/api/budget_avances.py",
]


def choose(suite: outil.Suite, changed: list[str], **options: object) -> outil.Choice:
    arguments: dict[str, object] = {
        "part": 1,
        "event": "pull_request",
        "title": ORDINARY,
        "changed": changed,
        "history": [],
        "tracked": TRACKED,
        "dependents": frozenset(),
    }
    arguments.update(options)
    return outil.choose(suite, **arguments)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("event", "title"),
    [("push", ""), ("schedule", ""), ("pull_request", "chore(train): menus, courses")],
)
def test_main_the_night_and_a_train_play_every_test(event: str, title: str) -> None:
    changed = ["src/popote_api/api/budget_avances.py"]
    unit = choose(UNIT, changed, event=event, title=title)
    halves = [choose(INTEGRATION, changed, event=event, title=title, part=part) for part in (1, 2)]

    assert unit == outil.Choice(plays=True, full=True, paths=())
    assert all(half.plays and half.full for half in halves)
    assert sorted(halves[0].paths + halves[1].paths) == sorted(
        [*INTEGRATION_TESTS, "tests/contract/test_schemathesis.py"]
    )
    assert halves[0].paths == tuple(sorted(halves[0].paths + halves[1].paths)[0::2])


@pytest.mark.parametrize(
    "shared_by_every_test",
    [
        ".github/workflows/ci.yml",
        "scripts/choisit_les_tests.py",
        "scripts/joue_pytest.sh",
        "supabase/migrations/0950_une_table.sql",
        "seed/allergens.json",
        "scripts/seed.mjs",
        "package.json",
        "package-lock.json",
        "deno.lock",
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        "tests/integration/conftest.py",
        "tests/conftest.py",
        "supabase/config.toml",
        "vitest.config.ts",
        "tsconfig.json",
        "src/popote_api/config.py",
        "src/popote_api/ia/llm-config.yaml",
        "ops/env-local.sh",
    ],
)
def test_a_change_every_test_reads_plays_every_test(shared_by_every_test: str) -> None:
    changed = ["tests/integration/test_menus.py", shared_by_every_test]

    assert all(
        choose(suite, changed, part=2 if suite is INTEGRATION else 1).full for suite in outil.SUITES.values()
    )


def test_a_pull_request_without_any_change_plays_every_test() -> None:
    assert choose(INTEGRATION, []).full


def test_an_ordinary_pull_request_plays_its_changed_tests_and_those_named_like_its_changes() -> None:
    changed = ["src/popote_api/api/budget_avances.py", "tests/integration/test_frigo.py"]

    choice = choose(INTEGRATION, changed)

    assert choice == outil.Choice(
        plays=True,
        full=False,
        paths=(
            "tests/integration/test_budget_avances.py",
            "tests/integration/test_budget_avances_http.py",
            "tests/integration/test_frigo.py",
        ),
    )


def test_a_test_changed_with_the_changed_files_on_main_is_related() -> None:
    history = [frozenset({"src/popote_api/api/budget_avances.py", "tests/integration/test_rangement.py"})]

    choice = choose(INTEGRATION, ["src/popote_api/api/budget_avances.py"], history=history)

    assert "tests/integration/test_rangement.py" in choice.paths


def test_a_small_commit_relates_more_than_a_big_one() -> None:
    changed = ["src/popote_api/domain/stock.py"]
    history = [
        frozenset({*changed, "tests/integration/test_courses.py", *(f"docs/plan-{n}.md" for n in range(40))}),
        frozenset({*changed, "tests/integration/test_semaine.py"}),
        frozenset({*changed, "tests/integration/test_menus.py", "docs/plan.md"}),
        frozenset({*changed, "tests/integration/test_recettes.py", "docs/plan.md"}),
    ]

    choice = choose(INTEGRATION, changed, history=history)

    assert choice.paths == (
        "tests/integration/test_menus.py",
        "tests/integration/test_recettes.py",
        "tests/integration/test_semaine.py",
    )


def test_at_most_a_quarter_of_a_suite_plays() -> None:
    changed = ["src/popote_api/domain/stock.py"]
    history = [frozenset({*changed, test}) for test in INTEGRATION_TESTS]

    choice = choose(INTEGRATION, changed, history=history)

    assert choice.paths == tuple(sorted(INTEGRATION_TESTS)[:3])


def test_every_changed_test_plays_even_beyond_a_quarter_of_the_suite() -> None:
    changed = INTEGRATION_TESTS[:5]

    assert choose(INTEGRATION, changed).paths == tuple(sorted(changed))


def test_every_test_depending_on_a_changed_file_plays_even_beyond_a_quarter_of_the_suite() -> None:
    dependents = frozenset({*INTEGRATION_TESTS[:5], "tests/integration/_fabrique.py"})

    choice = choose(INTEGRATION, ["tests/integration/_client.py"], dependents=dependents)

    assert choice.paths == tuple(sorted(INTEGRATION_TESTS[:5]))


def test_a_file_importing_a_changed_python_helper_directly_or_through_another_helper_imports_it() -> None:
    sources = {
        "tests/integration/_client.py": "import httpx\n",
        "tests/integration/_budget_http.py": "from _client import Client\n",
        "tests/integration/test_budget_avances_http.py": "import pytest\nfrom _budget_http import avance\n",
        "tests/integration/test_menus.py": "import _client as client\n",
        "tests/integration/test_frigo.py": "from popote_api import _client\nimport _clients\n",
        "tests/unit/test_push.py": "from faux_service_push import FauxService\n",
        "tests/fakes/faux_service_push.py": "",
    }

    assert outil.importers(["tests/integration/_client.py"], sources) == {
        "tests/integration/_budget_http.py",
        "tests/integration/test_budget_avances_http.py",
        "tests/integration/test_menus.py",
    }
    assert outil.importers(["tests/fakes/faux_service_push.py"], sources) == {"tests/unit/test_push.py"}


def test_a_file_importing_a_changed_module_by_a_relative_path_imports_it() -> None:
    sources = {
        "tests/db/helpers/db.ts": "import pg from 'pg'\n",
        "tests/db/budget.test.ts": "import { it } from 'vitest'\nimport { admin } from './helpers/db'\n",
        "tests/db/rappels/mails.test.ts": "await import('../../../supabase/functions/_shared/mails.ts')\n",
        "tests/db/courses.test.ts": "import { db } from './db'\n",
        "worker/test/aliment.test.ts": "import { ingere } from '../src/ingere.ts'\n",
        "worker/src/ingere.ts": "export { db } from './db'\n",
        "worker/src/db.ts": "",
        "supabase/functions/_shared/mails.ts": "",
    }

    assert outil.importers(["tests/db/helpers/db.ts"], sources) == {"tests/db/budget.test.ts"}
    assert outil.importers(["worker/src/db.ts"], sources) == {
        "worker/src/ingere.ts",
        "worker/test/aliment.test.ts",
    }
    assert outil.importers(["supabase/functions/_shared/mails.ts"], sources) == {
        "tests/db/rappels/mails.test.ts"
    }


def test_a_file_naming_a_changed_file_in_a_string_reads_it() -> None:
    sources = {
        "tests/unit/test_contrat.py": 'CONTRAT = ROOT / "openapi.json"\n',
        "tests/db/contrat.test.ts": "const contrat = readFileSync(new URL('../../openapi.json', base))\n",
        "tests/unit/test_copie.py": 'COPIE = "openapi.json.bak"\n',
        "tests/unit/test_commentaire.py": "# régénère openapi.json\n",
        "tests/unit/test_autre.py": 'AUTRE = "docs/openapi.json"\n',
    }

    assert outil.readers(["openapi.json"], sources) == {
        "tests/unit/test_contrat.py",
        "tests/db/contrat.test.ts",
        "tests/unit/test_autre.py",
    }
    assert outil.readers(["src/popote_api/api/budget_avances.py"], sources) == set()


def test_a_word_shared_by_more_than_a_quarter_of_the_suite_relates_nothing() -> None:
    budget = [
        f"tests/integration/test_budget_{subject}.py" for subject in ("mois", "point", "reste", "regles")
    ]
    tracked = [*budget, *INTEGRATION_TESTS[3:7]]

    choice = choose(INTEGRATION, ["src/popote_api/api/budget_reste.py"], tracked=tracked)

    assert choice.paths == ("tests/integration/test_budget_reste.py",)


def test_an_ordinary_pull_request_plays_its_selection_in_the_first_part_only() -> None:
    changed = ["tests/integration/test_menus.py"]

    assert choose(INTEGRATION, changed, part=1).paths == ("tests/integration/test_menus.py",)
    assert choose(INTEGRATION, changed, part=2) == outil.Choice(plays=False, full=False, paths=())


def test_a_suite_without_any_related_test_does_not_play() -> None:
    assert choose(INTEGRATION, ["docs/ci.md"]) == outil.Choice(plays=False, full=False, paths=())


def test_vitest_ignores_python_changes() -> None:
    changed = [
        "src/popote_api/api/budget_avances.py",
        "tests/integration/test_budget_avances.py",
        "Dockerfile",
    ]

    assert choose(VITEST, changed) == outil.Choice(plays=False, full=False, paths=())
    assert choose(VITEST, [*changed, "tests/db/budget.test.ts"]).paths == ("tests/db/budget.test.ts",)


def test_unit_tests_are_chosen_among_unit_and_contract_tests() -> None:
    choice = choose(UNIT, ["tests/integration/test_budget_avances.py"])

    assert choice.paths == ("tests/unit/test_budget.py",)


def test_the_vitest_suite_holds_every_file_vitest_includes_and_its_setup_plays_every_test() -> None:
    config = (ROOT / "vitest.config.ts").read_text()

    def listed(key: str) -> list[str]:
        block = re.search(rf"{key}:\s*\[([^\]]*)\]", config)
        assert block is not None, key
        return re.findall(r"'([^']+)'", block.group(1))

    for pattern in listed("include"):
        directory, name = pattern.split("**/")
        assert directory in VITEST.directories, pattern
        assert name in VITEST.names, pattern
    for setup in listed("setupFiles"):
        assert outil.full_suite_reason("pull_request", ORDINARY, [setup]) is not None, setup


def _git(repository: Path, *arguments: str) -> str:
    command = ["git", "-c", "user.name=essai", "-c", "user.email=essai@exemple.invalid", *arguments]
    return subprocess.run(  # noqa: S603  # arguments écrits ici
        command, cwd=repository, check=True, capture_output=True, text=True
    ).stdout


def _commit(repository: Path, files: dict[str, str], message: str) -> None:
    for name, content in files.items():
        path = repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    _git(repository, "add", "--all")
    _git(repository, "commit", "--quiet", "-m", message)


def _choose_in_a_merged_pull_request(
    repository: Path, main: list[dict[str, str]], pull_request: dict[str, str]
) -> tuple[str, str]:
    repository.mkdir()
    _git(repository, "init", "--quiet", "--initial-branch=main")
    for number, files in enumerate(main):
        _commit(repository, files, f"main {number}")
    _git(repository, "checkout", "--quiet", "-b", "demande")
    _commit(repository, pull_request, "fix(stock): le stock")
    _git(repository, "checkout", "--quiet", "main")
    _git(repository, "merge", "--quiet", "--no-ff", "-m", "fusion", "demande")
    listed = repository.parent / "tests.txt"
    command = [sys.executable, "-I", str(SCRIPT), "--event", "pull_request", "--title", ORDINARY]
    command += ["--suite", "integration", "--part", "1", "--list", str(listed)]
    result = subprocess.run(  # noqa: S603  # arguments écrits ici
        command, cwd=repository, capture_output=True, text=True, check=True
    )
    return result.stdout, listed.read_text()


INTEGRATION_FILES = {
    "src/popote_api/stock.py": "",
    "tests/integration/_aide.py": "",
    "tests/integration/test_frigo.py": "from _aide import aide\n",
    "tests/integration/test_menus.py": "",
    "tests/integration/test_semaine.py": "",
    "tests/integration/test_courses.py": "",
}


def test_the_command_relates_the_tests_main_changed_with_the_changes_of_the_pull_request(
    tmp_path: Path,
) -> None:
    main = [INTEGRATION_FILES, {"src/popote_api/stock.py": "1", "tests/integration/test_semaine.py": "1"}]

    chosen = _choose_in_a_merged_pull_request(tmp_path / "depot", main, {"src/popote_api/stock.py": "2"})

    assert chosen == ("joue=true\nsuite=ciblee\n", "tests/integration/test_semaine.py\n")


def test_the_command_plays_the_tests_importing_a_changed_helper(tmp_path: Path) -> None:
    chosen = _choose_in_a_merged_pull_request(
        tmp_path / "depot", [INTEGRATION_FILES], {"tests/integration/_aide.py": "1"}
    )

    assert chosen == ("joue=true\nsuite=ciblee\n", "tests/integration/test_frigo.py\n")


def test_the_command_plays_the_tests_reading_a_changed_contract_and_those_importing_its_reader(
    tmp_path: Path,
) -> None:
    main = [
        {
            **INTEGRATION_FILES,
            "openapi.json": "{}",
            "tests/integration/test_menus.py": 'CONTRAT = ROOT / "openapi.json"\n',
            "tests/integration/_contrat.py": 'CONTRAT = "../../openapi.json"\n',
            "tests/integration/test_courses.py": "from _contrat import CONTRAT\n",
        }
    ]

    chosen = _choose_in_a_merged_pull_request(tmp_path / "depot", main, {"openapi.json": '{"info": {}}'})

    assert chosen == (
        "joue=true\nsuite=ciblee\n",
        "tests/integration/test_courses.py\ntests/integration/test_menus.py\n",
    )


@pytest.mark.parametrize(
    ("suite", "pytest_code", "code"),
    [("ciblee", 5, 0), ("complete", 5, 5), ("ciblee", 1, 1), ("complete", 0, 0)],
)
def test_pytest_finding_no_test_succeeds_only_for_a_targeted_selection(
    tmp_path: Path, suite: str, pytest_code: int, code: int
) -> None:
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(f'#!/bin/sh\necho "$@"\nexit {pytest_code}\n')
    fake_uv.chmod(0o755)
    listed = tmp_path / "tests.txt"
    listed.write_text("tests/unit/test_a.py\ntests/unit/test b.py\n")

    result = subprocess.run(  # noqa: S603  # arguments écrits ici
        ["/bin/bash", str(ROOT / "scripts" / "joue_pytest.sh"), str(listed), "-m", "serie", "-q"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "SUITE": suite},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == code
    assert result.stdout.splitlines()[0] == "run pytest -m serie -q tests/unit/test_a.py tests/unit/test b.py"
