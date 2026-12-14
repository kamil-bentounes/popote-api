"""Le job `migre-essai` pousse aussi les migrations en retard (docs/exploitation.md, « Les tranches »)."""

import re
from pathlib import Path
from typing import Any

import yaml

CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def db_push_commands() -> list[str]:
    return [line.strip() for line in CI.read_text().splitlines() if "supabase db push" in line]


def migre_essai_steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = yaml.safe_load(CI.read_text())["jobs"]["migre-essai"]["steps"]
    return steps


def step_index(steps: list[dict[str, Any]], fragment: str) -> int:
    matches = [index for index, step in enumerate(steps) if fragment in step.get("run", "")]
    assert len(matches) == 1, fragment
    return matches[0]


def test_ci_pushes_only_to_the_trial_database_in_dry_run_then_for_real() -> None:
    commands = db_push_commands()

    assert len(commands) == 2
    assert all('--db-url "$(cat "$RUNNER_TEMP/essai.url")"' in command for command in commands)
    assert [("--dry-run" in command) for command in commands] == [True, False]


def test_every_push_applies_migrations_older_than_the_last_applied_one() -> None:
    for command in db_push_commands():
        assert re.search(r"(^|\s)--include-all(\s|$)", command), command


def test_the_trial_reloads_the_reference_data_once_its_migrations_and_rights_are_in_place() -> None:
    steps = migre_essai_steps()
    seed = step_index(steps, "node scripts/seed.mjs")

    assert seed > step_index(steps, "--include-all --skip-vault --yes")
    assert seed > step_index(steps, "ops/aligne_droits.py")
    assert "if" not in steps[seed]
    assert steps[seed]["env"] == {
        "VITE_SUPABASE_URL": "${{ vars.ESSAI_SUPABASE_URL }}",
        "SUPABASE_SERVICE_ROLE_KEY": "${{ secrets.ESSAI_SUPABASE_SECRET_KEY }}",
    }
