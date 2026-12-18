"""En dépôt privé, la CI et les crons s'allègent d'eux-mêmes ; en dépôt public, rien ne change.

Tout se décide à l'exécution par `github.event.repository.private`, présent dans la charge de chaque
événement, `schedule` compris (docs/ci.md, « Le dépôt en privé »). Ces tests évaluent les `if:`, les noms
et les `env:` comme GitHub, pour chaque événement, dans les deux visibilités.
"""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from _actions_expressions import condition, interpolate

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
MORNING = "40 6 * * *"
EVENING = "40 22 * * *"
REPLACED_SCHEDULES = (
    "departs.yml",
    "push-veille.yml",
    "budget-lectures.yml",
    "reveil-essai.yml",
    "reveil-prod.yml",
)
FULL_CI = {"python", "contrat", "base-part", "base", "image", "secrets", "semgrep"}
DEPLOYMENT = {"migre-essai", "deploie-essai"}
MORNING_PASSES = ("Départs", "Veille des notifications push", "Lectures de la banque", "Réveil")
EVERY_MORNING_STEP = {f"{name} ({target})" for name in MORNING_PASSES for target in ("essai", "prod")}
ESSAI_MORNING_STEPS = {f"{name} (essai)" for name in MORNING_PASSES}


def _workflow(file: str) -> dict[Any, Any]:
    workflow: dict[Any, Any] = yaml.safe_load((WORKFLOWS / file).read_text())
    return workflow


def _schedules(file: str) -> list[str]:
    # PyYAML lit la clé `on` comme le booléen vrai.
    return [entry["cron"] for entry in _workflow(file)[True]["schedule"]]


def _context(
    event: str,
    *,
    private: bool,
    draft: bool | None = None,
    schedule: str | None = None,
    variables: dict[str, str] | None = None,
    secrets: dict[str, str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"repository": {"private": private}}
    if draft is not None:
        payload["pull_request"] = {"draft": draft}
    if schedule is not None:
        payload["schedule"] = schedule
    return {
        "github": {
            "event_name": event,
            "ref": "refs/pull/1/merge" if event == "pull_request" else "refs/heads/main",
            "event": payload,
        },
        "inputs": {},
        "vars": variables or {},
        "secrets": secrets or {},
    }


def _events(private: bool) -> dict[str, dict[str, Any]]:
    return {
        "draft": _context("pull_request", private=private, draft=True),
        "ready": _context("pull_request", private=private, draft=False),
        "main": _context("push", private=private),
        "nightly": _context("schedule", private=private, schedule="23 1 * * *"),
    }


def _started_jobs(file: str, context: dict[str, Any]) -> dict[str, str]:
    """Les jobs qui partent, avec leur nom ; un job dont une dépendance est sautée l'est aussi."""
    started: dict[str, str] = {}
    for key, job in _workflow(file)["jobs"].items():
        needs = job.get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        if condition(job.get("if"), context, dependencies_succeeded=all(need in started for need in needs)):
            started[key] = interpolate(job.get("name", key), context)
    return started


@pytest.mark.parametrize(
    ("event", "public", "private"),
    [
        ("draft", {"python", "secrets"}, {"secrets"}),
        ("ready", FULL_CI, {"python", "contrat", "image", "secrets", "semgrep"}),
        ("main", FULL_CI | DEPLOYMENT, FULL_CI | DEPLOYMENT),
        ("nightly", FULL_CI, set()),
    ],
)
def test_ci_is_lighter_only_in_a_private_repository(event: str, public: set[str], private: set[str]) -> None:
    assert set(_started_jobs("ci.yml", _events(private=False)[event])) == public
    assert set(_started_jobs("ci.yml", _events(private=True)[event])) == private


def test_a_private_draft_skips_python_under_another_name() -> None:
    """Sauté sous son nom, `python` vaudrait réussi : sur un brouillon privé, il attend le passage en prêt."""
    name = _workflow("ci.yml")["jobs"]["python"]["name"]
    assert interpolate(name, _events(private=True)["draft"]) == "python (au passage en prêt)"
    assert interpolate(name, _events(private=True)["ready"]) == "python"
    assert interpolate(name, _events(private=False)["draft"]) == "python"


@pytest.mark.parametrize(
    ("private", "expected"), [(False, {"workflows", "dependances"}), (True, {"workflows"})]
)
def test_dependency_review_is_skipped_in_a_private_repository(private: bool, expected: set[str]) -> None:
    """`dependency-review` exige Code Security en privé ; `pip-audit` (job `python`) reste."""
    assert set(_started_jobs("workflows.yml", _events(private)["ready"])) == expected


@pytest.mark.parametrize("event", ["main", "nightly"])
def test_codeql_is_skipped_in_a_private_repository(event: str) -> None:
    assert set(_started_jobs("codeql.yml", _events(private=False)[event])) == {"analyse"}
    assert _started_jobs("codeql.yml", _events(private=True)[event]) == {}


@pytest.mark.parametrize("file", REPLACED_SCHEDULES)
def test_grouped_schedules_run_only_in_a_public_repository(file: str) -> None:
    for schedule in _schedules(file):
        assert len(_started_jobs(file, _context("schedule", private=False, schedule=schedule))) == 1
        assert _started_jobs(file, _context("schedule", private=True, schedule=schedule)) == {}


def test_the_private_daily_workflow_runs_only_in_a_private_repository() -> None:
    assert _schedules("quotidien-prive.yml") == [MORNING, EVENING]
    for schedule in (MORNING, EVENING):
        assert (
            _started_jobs("quotidien-prive.yml", _context("schedule", private=False, schedule=schedule)) == {}
        )
        started = _started_jobs("quotidien-prive.yml", _context("schedule", private=True, schedule=schedule))
        assert set(started) == {"passes"}


def _started_steps(context: dict[str, Any]) -> dict[str, dict[str, Any]]:
    (job,) = _workflow("quotidien-prive.yml")["jobs"].values()
    return {
        step["name"]: step for step in job["steps"] if "name" in step and condition(step.get("if"), context)
    }


@pytest.mark.parametrize(
    ("schedule", "prod_active", "expected"),
    [
        (MORNING, "oui", EVERY_MORNING_STEP),
        (MORNING, "", ESSAI_MORNING_STEPS),
        (MORNING, "Oui ", ESSAI_MORNING_STEPS),
        (EVENING, "oui", {"Lectures de la banque (essai)", "Lectures de la banque (prod)"}),
        (EVENING, "non", {"Lectures de la banque (essai)"}),
        (None, "oui", EVERY_MORNING_STEP),
    ],
)
def test_each_private_pass_runs_at_its_time_and_prod_only_when_active(
    schedule: str | None, prod_active: str, expected: set[str]
) -> None:
    """Le soir, les lectures seules (leur créneau du soir) ; à la main, tout ; la prod seulement sur `oui`."""
    event = "schedule" if schedule else "workflow_dispatch"
    context = _context(event, private=True, schedule=schedule, variables={"PROD_ACTIVE": prod_active})
    started = {name for name in _started_steps(context) if name.endswith(("(essai)", "(prod)"))}
    assert started == expected


def test_each_private_pass_reads_the_secrets_of_its_own_target() -> None:
    secrets = {
        "ESSAI_POPOTE_INTERNAL_SECRET": "secret-essai",
        "PROD_POPOTE_INTERNAL_SECRET": "secret-prod",
        "ESSAI_API_INTERNE_URL": "https://essai.interne.invalide",
        "PROD_API_INTERNE_URL": "https://prod.interne.invalide",
    }
    context = _context("workflow_dispatch", private=True, variables={"PROD_ACTIVE": "oui"}, secrets=secrets)
    signed = {name: step for name, step in _started_steps(context).items() if not name.startswith("Réveil")}
    assert len(signed) == 6
    for name, step in signed.items():
        target = "prod" if name.endswith("(prod)") else "essai"
        environment = {key: interpolate(value, context) for key, value in step["env"].items()}
        assert environment == {
            "POPOTE_INTERNAL_SECRET": f"secret-{target}",
            "API_INTERNE": f"https://{target}.interne.invalide",
        }, name


@pytest.mark.parametrize(
    ("file", "job", "prefix"),
    [
        ("sauvegarde.yml", "prod", "PROD"),
        ("sauvegarde.yml", "essai", "ESSAI"),
        ("restauration.yml", "restauration", "ESSAI"),
    ],
)
def test_each_private_backup_reads_the_bucket_of_its_target(file: str, job: str, prefix: str) -> None:
    """En privé, plus de variable d'environnement : le seau de chaque cible est une variable du dépôt."""
    variables = {"S3_BUCKET": "seau-de-l-environnement", f"{prefix}_S3_BUCKET": "seau-du-depot"}
    bucket = _workflow(file)["jobs"][job]["env"]["S3_BUCKET"]
    for private, expected in ((False, "seau-de-l-environnement"), (True, "seau-du-depot")):
        context = _context("schedule", private=private, schedule=_schedules(file)[0], variables=variables)
        assert interpolate(bucket, context) == expected


@pytest.mark.parametrize(
    ("file", "job", "prefix"),
    [
        ("sauvegarde.yml", "prod", "PROD"),
        ("sauvegarde.yml", "essai", "ESSAI"),
        ("restauration.yml", "restauration", "ESSAI"),
    ],
)
def test_each_private_backup_reads_the_storage_keys_of_its_target(file: str, job: str, prefix: str) -> None:
    """Les clés du stockage ont le même nom dans les deux environnements, pas forcément la même valeur."""
    environment = {"S3_ACCESS_KEY": "cle-environnement", "S3_SECRET_KEY": "secret-environnement"}
    repository = {f"{prefix}_S3_ACCESS_KEY": "cle-depot", f"{prefix}_S3_SECRET_KEY": "secret-depot"}
    schedule = _schedules(file)[0]
    public, private = (
        _context("schedule", private=visibility, schedule=schedule, secrets=environment | repository)
        for visibility in (False, True)
    )
    found = 0
    for step in _workflow(file)["jobs"][job]["steps"]:
        for value in step.get("env", {}).values():
            if interpolate(value, public) not in environment.values():
                continue
            found += 1
            expected = interpolate(value, public).replace("environnement", "depot")
            assert interpolate(value, private) == expected, (step.get("name"), value)
    assert found >= 2


@pytest.mark.parametrize(("job", "prefix"), [("prod", "PROD"), ("essai", "ESSAI")])
def test_each_private_backup_signals_its_own_probe(job: str, prefix: str) -> None:
    secrets = {
        "SONDE_SAUVEGARDE_URL": "sonde-de-l-environnement",
        f"{prefix}_SONDE_SAUVEGARDE_URL": "sonde-du-depot",
    }
    (step,) = [
        step for step in _workflow("sauvegarde.yml")["jobs"][job]["steps"] if "sonde" in step.get("name", "")
    ]
    for private, expected in ((False, "sonde-de-l-environnement"), (True, "sonde-du-depot")):
        context = _context(
            "schedule", private=private, schedule=_schedules("sauvegarde.yml")[0], secrets=secrets
        )
        assert interpolate(step["env"]["SONDE_URL"], context) == expected


def _fake_tools(directory: Path, status: str, report: str) -> dict[str, str]:
    """`curl` rend `status` et écrit `report` là où `--output` le demande ; `uv` rend une signature.

    Le journal garde les arguments de chaque appel.
    """
    directory.mkdir()
    (directory / "curl").write_text(
        "#!/bin/bash\n"
        'echo "curl $*" >> "$JOURNAL"\n'
        'while [ $# -gt 0 ]; do [ "$1" = --output ] && printf %s "$REPORT" > "$2"; shift; done\n'
        'printf %s "$STATUS"\n'
    )
    (directory / "uv").write_text('#!/bin/bash\necho "uv $*" >> "$JOURNAL"\necho signature\n')
    for tool in ("curl", "uv"):
        (directory / tool).chmod(0o755)
    return {"PATH": f"{directory}:{os.environ['PATH']}", "STATUS": status, "REPORT": report}


def _run(
    tmp_path: Path, script: str, *arguments: str, **environment: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  # le script lancé est celui du dépôt
        ["/bin/bash", str(ROOT / "ops" / script), *arguments],
        env={"JOURNAL": str(tmp_path / "journal"), "RUNNER_TEMP": str(tmp_path), **environment},
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _internal_pass(
    tmp_path: Path, name: str, status: str, report: str, secret: str = "s" * 32
) -> subprocess.CompletedProcess[str]:
    tools = _fake_tools(tmp_path / "outils", status, report)
    return _run(
        tmp_path, "passe_interne.sh", name, "https://api.invalide/", POPOTE_INTERNAL_SECRET=secret, **tools
    )


@pytest.mark.parametrize(
    ("name", "path", "report"),
    [
        (
            "veille",
            "/internal/push/dispatch",
            '{"cron_alive": true, "overdue": 0, "abandoned": 0, "remaining": 0}',
        ),
        (
            "lectures",
            "/internal/budget/readings",
            '{"cron_alive": true, "remaining": 0, "stale": 0, "closure_failed": 0}',
        ),
    ],
)
def test_the_internal_pass_signs_and_posts_to_its_path(
    name: str, path: str, report: str, tmp_path: Path
) -> None:
    result = _internal_pass(tmp_path, name, "200", report)
    assert result.returncode == 0, result.stdout + result.stderr
    journal = (tmp_path / "journal").read_text()
    assert f"ops/signe_interne.py POST {path} --corps" in journal
    assert "X-Popote-Signature: signature" in journal
    assert f"https://api.invalide{path}\n" in journal


@pytest.mark.parametrize(
    ("name", "report", "failed_check"),
    [
        ("veille", '{"cron_alive": false, "overdue": 0, "abandoned": 0, "remaining": 0}', "cron_alive"),
        ("veille", '{"cron_alive": true, "overdue": 2, "abandoned": 0, "remaining": 0}', "overdue"),
        ("veille", '{"cron_alive": true, "overdue": 0, "abandoned": 1, "remaining": 0}', "abandoned"),
        ("veille", '{"cron_alive": true, "overdue": 0, "abandoned": 0, "remaining": 3}', "remaining"),
        ("lectures", '{"cron_alive": false, "remaining": 0, "stale": 0, "closure_failed": 0}', "cron_alive"),
        ("lectures", '{"cron_alive": true, "remaining": 1, "stale": 0, "closure_failed": 0}', "remaining"),
        ("lectures", '{"cron_alive": true, "remaining": 0, "stale": 1, "closure_failed": 0}', "stale"),
        (
            "lectures",
            '{"cron_alive": true, "remaining": 0, "stale": 0, "closure_failed": 1}',
            "closure_failed",
        ),
    ],
)
def test_the_internal_pass_fails_on_each_check_of_the_report(
    name: str, report: str, failed_check: str, tmp_path: Path
) -> None:
    result = _internal_pass(tmp_path, name, "200", report)
    assert result.returncode == 1
    (error,) = result.stdout.splitlines()[-1:]
    assert error.startswith("::error::")
    assert error.endswith(f"({failed_check})")


def test_the_internal_pass_fails_on_a_status_other_than_200(tmp_path: Path) -> None:
    assert _internal_pass(tmp_path, "veille", "503", "{}").returncode == 1


@pytest.mark.parametrize(("name", "secret"), [("veille", ""), ("lectures", ""), ("inconnue", "s" * 32)])
def test_the_internal_pass_refuses_without_a_secret_or_for_an_unknown_pass(
    name: str, secret: str, tmp_path: Path
) -> None:
    result = _internal_pass(tmp_path, name, "200", "{}", secret=secret)
    assert result.returncode == 2
    assert not (tmp_path / "journal").exists()


def _wake_up(tmp_path: Path, target: str, **environment: str) -> subprocess.CompletedProcess[str]:
    return _run(tmp_path, "reveille.sh", target, **_fake_tools(tmp_path / "outils", "", ""), **environment)


@pytest.mark.parametrize(
    ("target", "relay", "key", "environment"),
    [
        (
            "essai",
            "https://essai.notre-popote.fr/api/readyz",
            "sb_publishable_",  # la clé publiable de l'essai, écrite dans le script
            {"ESSAI_SUPABASE_URL": "https://essai.supabase.invalide"},
        ),
        (
            "prod",
            "https://notre-popote.fr/api/readyz",
            "cle-prod",
            {
                "PROD_SUPABASE_URL": "https://prod.supabase.invalide",
                "PROD_SUPABASE_PUBLISHABLE_KEY": "cle-prod",
            },
        ),
    ],
)
def test_waking_up_calls_the_relay_then_supabase(
    target: str, relay: str, key: str, environment: dict[str, str], tmp_path: Path
) -> None:
    result = _wake_up(tmp_path, target, **environment)
    assert result.returncode == 0, result.stdout + result.stderr
    relay_call, supabase_call = (tmp_path / "journal").read_text().splitlines()
    assert relay_call.endswith(f" {relay}")
    assert supabase_call.endswith(f" https://{target}.supabase.invalide/auth/v1/health")
    assert f"--header apikey: {key}" in supabase_call


@pytest.mark.parametrize(
    ("target", "environment"),
    [
        ("essai", {}),
        ("prod", {"PROD_SUPABASE_URL": "https://prod.supabase.invalide"}),
        ("prod", {"PROD_SUPABASE_PUBLISHABLE_KEY": "cle-prod"}),
        ("autre", {}),
    ],
)
def test_waking_up_refuses_a_missing_value_or_an_unknown_target(
    target: str, environment: dict[str, str], tmp_path: Path
) -> None:
    result = _wake_up(tmp_path, target, **environment)
    assert result.returncode == 2
    assert not (tmp_path / "journal").exists()
