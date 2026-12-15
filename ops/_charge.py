"""Ce qu'ont en commun les preuves de charge de l'essai (A11b, C14, W21, S14, C10 et R12).

Une preuve pose des foyers fictifs en base, leur ouvre des sessions, lance k6 (`ops/charge/*.js`) contre
l'API, puis efface tout. Les foyers portent la marque `preuve-charge-` dans leur nom, leurs personnes dans
leur adresse : le balayage, au début (les restes d'une preuve interrompue) et à la fin, même après un échec,
ne touche qu'eux, et les recettes de ces foyers (`recipe` n'a pas de clé vers le foyer).

Le débit par adresse (600 lectures et 120 écritures par minute, `security/debit.py`) vaut pour la machine qui
lance k6 : chaque utilisateur virtuel attend `READ_PAUSE_S` entre deux lectures, soit 500 lectures par minute
pour 50 ; une course d'écritures en envoie 25, et les courses d'une preuve sont séparées par une charge de
lecture de deux minutes.

Jamais affichés : la chaîne de connexion et les jetons de session. k6 reçoit ces derniers dans un fichier
`0600` d'un dossier temporaire, effacé dès qu'il a fini ; sa commande n'en porte aucun.
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

import psycopg
from aligne_droits import FORBIDDEN_PROJECT_REF, project_ref_of_dsn
from preuve_auth_sans_mot_de_passe import EMPREINTE_DE_LA_REFERENCE_D_ESSAI
from psycopg.types.json import Jsonb


@dataclass(frozen=True, slots=True)
class Target:
    """L'API que k6 charge, et l'origine du front qu'elle attend dans `Origin` pour une écriture."""

    api: str
    origin: str


@dataclass(frozen=True, slots=True)
class Person:
    id: UUID
    token: str = field(repr=False)


MARK: Final = "preuve-charge"
ESSAI: Final = Target("https://essai.notre-popote.fr", "https://essai.notre-popote.fr")
LOCAL: Final = Target("http://127.0.0.1:8000", "http://localhost:5173")
LOCAL_DSN: Final = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
SCRIPTS: Final = Path(__file__).resolve().parent / "charge"
READ_P95_TARGET_MS: Final = 300  # spec Aujourd'hui § 9.3, spec Budget v4 : une lecture
READ_PAUSE_S: Final = 6
READ_DURATION: Final = "2m"
THRESHOLDS_CROSSED: Final = 99  # le code de sortie de k6 quand un seuil est franchi
K6_TIMEOUT_S: Final = 600
CONNECT_TIMEOUT_S: Final = 10
SESSION_LIFETIME: Final = "1 hour"

Say = Callable[[str], None]
Runner = Callable[..., subprocess.CompletedProcess[Any]]
Stages = Callable[["Bench", Target, Say], bool]


class Refusal(Exception):
    """Un garde-fou refuse, ou k6 manque ou plante : sortie 2, rien n'est prouvé."""


class Discrepancy(Exception):
    """Une vérification échoue : sortie 1. Le texte ne porte ni jeton ni chaîne de connexion."""


def check_essai_dsn(dsn: str) -> None:
    """La base de l'essai, et elle seule : la référence se compare par son empreinte (le dépôt est public)."""
    if not dsn:
        raise Refusal("ESSAI_DSN est absente.")
    if FORBIDDEN_PROJECT_REF in dsn:
        raise Refusal("La prod n'est jamais une cible.")
    ref = project_ref_of_dsn(dsn) or ""
    if not hmac.compare_digest(hashlib.sha256(ref.encode()).hexdigest(), EMPREINTE_DE_LA_REFERENCE_D_ESSAI):
        raise Refusal("ESSAI_DSN ne désigne pas la base de l'essai de Popote.")


class Bench:
    """Les gestes en base d'une preuve : marquer, ouvrir les sessions, relever et balayer."""

    def __init__(self, connection: psycopg.Connection[tuple[Any, ...]], mark: str = MARK) -> None:
        self.connection = connection
        self.mark = mark

    def count(self, query: LiteralString, parameters: Sequence[object] = ()) -> int:
        row = self.connection.execute(query, parameters).fetchone()
        assert row is not None  # noqa: S101  # un `count(*)` rend toujours une ligne
        return int(row[0])

    def add_household(self, first_names: Sequence[str]) -> tuple[UUID, list[UUID]]:
        """Un foyer marqué et ses personnes, sans rien d'autre."""
        household, people = uuid4(), [uuid4() for _ in first_names]
        with self.connection.transaction():
            self.connection.execute(
                "insert into public.household (id, name) values (%s, %s)",
                (household, f"{self.mark}-{household.hex}"),
            )
            for person, first_name in zip(people, first_names, strict=True):
                self.connection.execute(
                    "insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at,"
                    " created_at, updated_at) values ('00000000-0000-0000-0000-000000000000', %s,"
                    " 'authenticated', 'authenticated', %s, now(), now(), now())",
                    (person, f"{self.mark}-{person.hex}@example.com"),
                )
                self.connection.execute(
                    "insert into public.user_profile (id, household_id, display_name) values (%s, %s, %s)",
                    (person, household, first_name),
                )
        return household, people

    def claim(self, household: UUID, people: Sequence[UUID]) -> None:
        """Pose la marque sur un foyer qu'un chargeur de mesure a posé, et sur ses personnes, comme
        `add_household` : le balayage les reconnaîtra."""
        self.connection.execute(
            "update public.household set name = %s || '-' || replace(id::text, '-', '') where id = %s",
            (self.mark, household),
        )
        self.connection.execute(
            "update auth.users set email = %s || '-' || replace(id::text, '-', '') || '@example.com'"
            " where id = any(%s)",
            (self.mark, list(people)),
        )

    def open_session(self, person: UUID) -> Person:
        """Une session d'une heure, écrite comme la connexion l'écrit : seule l'empreinte reste en base."""
        raw = secrets.token_bytes(32)
        self.connection.execute(
            "insert into public.login_session (token_hash, person_id, expires_at, absolute_expires_at)"
            " values (%s, %s, now() + %s::interval, now() + %s::interval)",
            (hashlib.sha256(raw).digest(), person, SESSION_LIFETIME, SESSION_LIFETIME),
        )
        return Person(person, base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="))

    def end_sessions(self, person: UUID) -> None:
        self.connection.execute("delete from public.login_session where person_id = %s", (person,))

    def leftovers(self) -> dict[str, int]:
        households, accounts, sessions = self.connection.execute(
            "select (select count(*) from public.household where name like %(foyer)s),"
            " (select count(*) from auth.users where email like %(compte)s),"
            " (select count(*) from public.login_session s join auth.users u on u.id = s.person_id"
            "   where u.email like %(compte)s)",
            {"foyer": f"{self.mark}-%", "compte": f"{self.mark}-%@example.com"},
        ).fetchone() or (0, 0, 0)
        return {"foyers": households, "comptes": accounts, "sessions": sessions}

    def sweep(self) -> None:
        """Le foyer d'abord : il emporte profils, repas, parts, sessions de cuisine et budget ; puis ses
        recettes, que leurs sessions ne retiennent plus ; puis les comptes et sessions."""
        with self.connection.transaction():
            households = [
                row[0]
                for row in self.connection.execute(
                    "delete from public.household where name like %s returning id", (f"{self.mark}-%",)
                )
            ]
            self.connection.execute(
                "delete from public.recipe where owner_household_id = any(%s)", (households,)
            )
            self.connection.execute(
                "delete from auth.users where email like %s", (f"{self.mark}-%@example.com",)
            )

    def household_creation(self) -> object:
        """Le réglage qu'un foyer posé par l'administrateur referme (`tg_ferme_la_creation`)."""
        row = self.connection.execute(
            "select value from public.instance_setting where key = 'allow_household_creation'"
        ).fetchone()
        return None if row is None else row[0]

    def restore_household_creation(self, value: object) -> None:
        self.connection.execute(
            "update public.instance_setting set value = %s where key = 'allow_household_creation'",
            (Jsonb(value),),
        )


@dataclass(frozen=True, slots=True)
class K6Run:
    passed: bool
    metrics: Mapping[str, Mapping[str, float]]

    def value(self, metric: str, statistic: str) -> float:
        """Une valeur du bilan ; 0 pour une métrique sans échantillon (k6 ne l'écrit pas)."""
        return float(self.metrics.get(metric, {}).get(statistic, 0))


def run_k6(script: str, inputs: Mapping[str, object], *, run: Runner = subprocess.run) -> K6Run:
    """Lance `ops/charge/<script>` ; `passed` dit si ses seuils ont tenu."""
    with tempfile.TemporaryDirectory(prefix=f"{MARK}-") as directory:
        inputs_path = Path(directory) / "entrees.json"
        summary_path = Path(directory) / "bilan.json"
        with os.fdopen(os.open(inputs_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            json.dump(inputs, file)
        command = [
            "k6", "run", "--quiet", "--no-usage-report", "--summary-export", str(summary_path),
            "--env", f"ENTREES={inputs_path}", str(SCRIPTS / script),
        ]  # fmt: skip
        try:
            completed = run(command, check=False, timeout=K6_TIMEOUT_S)
        except FileNotFoundError as missing:
            raise Refusal(
                "k6 est introuvable : l'installer (https://grafana.com/docs/k6/latest/)."
            ) from missing
        except subprocess.TimeoutExpired as late:
            raise Refusal(f"k6 n'a pas fini en {K6_TIMEOUT_S} s.") from late
        if completed.returncode not in (0, THRESHOLDS_CROSSED):
            raise Refusal(f"k6 n'a pas mené la charge (code {completed.returncode}).")
        summary = json.loads(summary_path.read_text())
    return K6Run(passed=completed.returncode == 0, metrics=summary["metrics"])


def read_load(
    target: Target,
    people: Sequence[Person],
    path: str,
    say: Say,
    *,
    paths: Sequence[str] = (),
    revalidate: bool = False,
    run: Runner = subprocess.run,
) -> bool:
    """Chaque personne lit `path` en boucle pendant `READ_DURATION` ; vrai si p95 et statuts tiennent.

    `paths` : un chemin par personne (la cuisine de sa session), que `path` nomme alors dans le bilan.
    `revalidate` : chacune renvoie l'`ETag` de sa dernière lecture dans `If-None-Match`, comme le front qui
    relit un écran ouvert ; les `304` doivent alors être majoritaires.
    """
    if paths and len(paths) != len(people):
        raise ValueError(f"un chemin par personne : {len(paths)} pour {len(people)}")
    result = run_k6(
        "lectures.js",
        {
            "api": target.api,
            "path": path,
            "paths": list(paths) or [path] * len(people),
            "tokens": [person.token for person in people],
            "pause_s": READ_PAUSE_S,
            "duration": READ_DURATION,
            "p95_ms": READ_P95_TARGET_MS,
            "revalidate": revalidate,
        },
        run=run,
    )
    unchanged = f", {result.value('revalidees', 'value'):.0%} en 304" if revalidate else ""
    say(
        f"   {path} : {result.value('http_reqs', 'count'):.0f} lectures{unchanged},"
        f" p95 {result.value('http_req_duration', 'p(95)'):.0f} ms (cible {READ_P95_TARGET_MS} ms),"
        f" {result.value('checks', 'fails'):.0f} refus : {'tenu' if result.passed else 'DÉPASSÉ'}."
    )
    return result.passed


@dataclass(frozen=True, slots=True)
class Outcome:
    """Une réponse attendue dans une course : son statut et, s'il le faut, la valeur d'un champ du corps."""

    name: str
    status: int
    field: str | None = None
    values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Write:
    """Une écriture de la course, comme le front l'envoie ; `key` : sa clé d'idempotence, s'il en faut une."""

    method: str
    path: str
    token: str = field(repr=False)
    body: Mapping[str, object]
    key: str | None = None
    if_match: str | None = None


@dataclass(frozen=True, slots=True)
class Race:
    counts: Mapping[str, int]
    retries: int
    unexpected: bool  # une réponse ne correspond à aucune réponse attendue


def race(
    target: Target, writes: Sequence[Write], outcomes: Sequence[Outcome], *, run: Runner = subprocess.run
) -> Race:
    """Les écritures partent ensemble, une par utilisateur virtuel ; rend le compte de chaque réponse."""
    result = run_k6(
        "ensemble.js",
        {
            "api": target.api,
            "origin": target.origin,
            "writes": [asdict(write) for write in writes],
            "outcomes": [asdict(outcome) for outcome in outcomes],
        },
        run=run,
    )
    return Race(
        counts={outcome.name: round(result.value(outcome.name, "count")) for outcome in outcomes},
        retries=round(result.value("reprises", "count")),
        unexpected=not result.passed,
    )


def prove(
    argv: Sequence[str] | None, environ: Mapping[str, str], say: Say, *, description: str, stages: Stages
) -> int:
    """Le cadre d'une preuve : garde-fous, à blanc, balayages autour des étapes, et le code de sortie."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--locale", action="store_true", help="la pile locale et l'API sur le port 8000")
    parser.add_argument("--a-blanc", action="store_true", help="lectures seules, rien n'est écrit")
    options = parser.parse_args(argv)
    try:
        if options.locale:
            target, dsn = LOCAL, LOCAL_DSN
        else:
            target, dsn = ESSAI, environ.get("ESSAI_DSN", "")
            check_essai_dsn(dsn)
        # Pas d'instruction préparée : le pooler (mode transaction) change de serveur entre deux transactions.
        with psycopg.connect(
            dsn, connect_timeout=CONNECT_TIMEOUT_S, autocommit=True, prepare_threshold=None
        ) as connection:
            bench = Bench(connection)
            if options.a_blanc:
                connection.read_only = True
                say(f"À blanc : base joignable ; restes d'une preuve passée : {bench.leftovers()}.")
                return 0
            return _run(bench, target, say, stages)
    except Refusal as refusal:
        say(f"REFUS : {refusal}")
        return 2
    except psycopg.Error as error:
        # Ni le message ni la cause : celui d'une connexion refusée cite l'hôte et l'utilisateur.
        say(f"Base injoignable ou refus ({type(error).__name__} {error.sqlstate or ''}) : rien n'est prouvé.")
        return 2


def _run(bench: Bench, target: Target, say: Say, stages: Stages) -> int:
    creation = bench.household_creation()
    bench.sweep()
    try:
        held = stages(bench, target, say)
    except Discrepancy as discrepancy:
        say(f"ÉCART : {discrepancy}")
        held = False
    finally:
        bench.sweep()
        bench.restore_household_creation(creation)
    leftovers = bench.leftovers()
    if any(leftovers.values()):
        say(f"ÉCART : la preuve laisse {leftovers}.")
        return 1
    say("Rien ne reste de la preuve (foyers, comptes, sessions).")
    return 0 if held else 1
