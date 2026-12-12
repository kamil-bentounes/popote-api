"""Le job `migre-essai` pousse aussi les migrations en retard (docs/exploitation.md, « Les tranches »)."""

import re
from pathlib import Path

CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def db_push_commands() -> list[str]:
    return [line.strip() for line in CI.read_text().splitlines() if "supabase db push" in line]


def test_ci_pushes_only_to_the_trial_database_in_dry_run_then_for_real() -> None:
    commands = db_push_commands()

    assert len(commands) == 2
    assert all('--db-url "$(cat "$RUNNER_TEMP/essai.url")"' in command for command in commands)
    assert [("--dry-run" in command) for command in commands] == [True, False]


def test_every_push_applies_migrations_older_than_the_last_applied_one() -> None:
    for command in db_push_commands():
        assert re.search(r"(^|\s)--include-all(\s|$)", command), command
