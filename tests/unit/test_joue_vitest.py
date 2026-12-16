"""La part `vitest` du job `base` joue-t-elle pour cette poussée (scripts/joue_vitest.py, docs/ci.md) ?"""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import joue_vitest as outil  # noqa: E402  # le dossier scripts/ vient d'être ajouté au chemin

PYTHON_ONLY = [
    "src/popote_api/api/menus.py",
    "src/popote_api/ia/llm-config.yaml",
    "tests/integration/test_menus.py",
    "tests/unit/test_menus.py",
    "ops/scaleway.py",
    "pyproject.toml",
    "uv.lock",
    "openapi.json",
    "Dockerfile",
]


def test_a_push_on_main_plays_vitest_without_reading_the_changes() -> None:
    assert outil.vitest_plays("push", "", PYTHON_ONLY) is True


def test_a_pull_request_that_changes_only_python_skips_vitest() -> None:
    assert outil.vitest_plays("pull_request", "feat(menus): un menu", PYTHON_ONLY) is False


@pytest.mark.parametrize(
    "read_by_vitest",
    [
        "supabase/migrations/0400_un_menu.sql",
        "supabase/functions/aide/index.ts",
        "seed/allergens.json",
        "tests/db/menus.test.ts",
        "tests/unit/vecteurs_valeurs.json",
        "worker/src/aliment.ts",
        "docs/aide/foyer-inviter.md",
        "docs/allergenes.md",
        "scripts/manuel.mjs",
        "package-lock.json",
        "vitest.config.ts",
        ".github/workflows/ci.yml",
    ],
)
def test_a_change_vitest_may_read_plays_vitest(read_by_vitest: str) -> None:
    changed = [*PYTHON_ONLY, read_by_vitest]
    assert outil.vitest_plays("pull_request", "feat(menus): un menu", changed) is True


def test_a_train_plays_vitest_even_when_it_changes_only_python() -> None:
    assert outil.vitest_plays("pull_request", "chore(train): menus et courses", PYTHON_ONLY) is True


def test_a_pull_request_without_any_change_read_plays_vitest() -> None:
    assert outil.vitest_plays("pull_request", "feat(menus): un menu", []) is True


def test_the_command_reads_the_changes_on_its_input_and_writes_the_output_line() -> None:
    command = [sys.executable, "-I", str(SCRIPTS / "joue_vitest.py"), "--event", "pull_request"]
    result = subprocess.run(  # noqa: S603  # arguments écrits ici
        command,
        input="src/popote_api/main.py\n\ntests/unit/test_application.py\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == "joue=false\n"
