#!/usr/bin/env python3
"""Prouve, sur l'essai seulement, que le checkpointer de LangGraph passe Supavisor en mode transaction.

Plan 0.5, tête de I2a ; les résultats sont dans `docs/preuves-0.5.md`. `AsyncPostgresSaver` (sérialiseur
strict) tourne sur le réglage de pool de `cree_pool` (autocommit, `prepare_threshold=None`, 0 à 3
connexions), sous le rôle `popote_api`, port 6543. Ses tables vivent dans un schéma jetable `popote_api`, que
`"$user"` met en tête du `search_path` du rôle sans rien changer au rôle : `prepare` le crée (rôle
`postgres`, pooler en mode session), `nettoie` le supprime. Chaque étape tourne dans un processus neuf, comme
la preuve P1 du plan (une reprise se fait après le sommeil du conteneur) :

    A  init, verifie, run, ecritures, mauvaise_reprise, elague, reprise, rejeu, efface
    B  init, run, course
    C  init, charge, melange, pipeline_en_erreur

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a     # lu sans rien afficher
    uv run python ops/preuve_supavisor_checkpointer.py prepare
    uv run python ops/preuve_supavisor_checkpointer.py preuve                  # le pipeline de psycopg
    uv run python ops/preuve_supavisor_checkpointer.py preuve --sans-pipeline  # le repli du plan
    uv run python ops/preuve_supavisor_checkpointer.py nettoie

Environnement : `ESSAI_REF`, `ESSAI_PW_API` (rôle `popote_api`) et, pour `prepare` et `nettoie`,
`ESSAI_DB_PASSWORD` (rôle `postgres`). `PREUVE_DSN` vise à la place un Postgres jetable, pour la comparaison
en direct (`preuve` seulement ; le schéma s'y crée à la main).
Garde-fous : refuse tout projet autre que l'essai (empreinte de sa référence) ; une étape s'arrête avant toute
écriture si `current_schema()` n'est pas le schéma jetable ; `nettoie` ne supprime que le schéma qui porte la
marque de `prepare`. Rien n'affiche la référence, un mot de passe ni une adresse de connexion : une erreur de
la base ne s'affiche que par son type.
Codes de sortie : 0 preuve complète, 1 écart constaté, 2 accès impossible ou refus d'un garde-fou.
"""

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, TypedDict

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from preuve_auth_sans_mot_de_passe import EMPREINTE_DE_LA_REFERENCE_D_ESSAI
from psycopg import sql
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

Say = Callable[[str], None]

SCHEMA = "popote_api"
SCHEMA_MARK = "preuve-supavisor-checkpointer : schéma jetable"
POOLER_HOST = "aws-1-eu-west-1.pooler.supabase.com"
TRANSACTION_PORT = 6543
SESSION_PORT = 5432
DIRECT_DSN_VARIABLE = "PREUVE_DSN"
SEQUENCES = (
    ("init", "verifie", "run", "ecritures", "mauvaise_reprise", "elague", "reprise", "rejeu", "efface"),
    ("init", "run", "course"),
    ("init", "charge", "melange", "pipeline_en_erreur"),
)
CONCURRENT_THREADS = 24
# Plus de connexions clientes que le pooler de l'essai n'a de serveurs : il doit en changer d'une
# transaction à l'autre, et un pipeline ne doit jamais être coupé entre deux serveurs.
CLIENTS = 40
PIPELINES_PER_CLIENT = 15
STEP_TIMEOUT_S = 300
GOOD_ANSWER = {"repas": "pâtes au pesto", "kcal": 620, "confirme": True}
SAVER_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")


class Refusal(Exception):
    """Un garde-fou refuse : rien n'a été écrit."""


class Mismatch(Exception):
    """La preuve constate un écart."""


def check(condition: bool, message: str) -> None:
    if not condition:
        raise Mismatch(message)


def refusal_of_target(environ: Mapping[str, str], *, admin: bool) -> str | None:
    """Pourquoi l'environnement ne désigne pas l'essai ; None s'il le désigne."""
    reference = environ.get("ESSAI_REF", "")
    if not reference:
        return "ESSAI_REF est absente : aucun projet n'est désigné."
    fingerprint = hashlib.sha256(reference.encode()).hexdigest()
    if not hmac.compare_digest(fingerprint, EMPREINTE_DE_LA_REFERENCE_D_ESSAI):
        return "ESSAI_REF ne désigne pas le projet d'essai : refusé."
    password = "ESSAI_DB_PASSWORD" if admin else "ESSAI_PW_API"
    if not environ.get(password):
        return f"{password} est absente."
    return None


def api_conninfo(environ: Mapping[str, str]) -> str:
    if direct := environ.get(DIRECT_DSN_VARIABLE):
        return direct
    return psycopg.conninfo.make_conninfo(
        host=POOLER_HOST,
        port=TRANSACTION_PORT,
        dbname="postgres",
        user=f"popote_api.{environ['ESSAI_REF']}",
        password=environ["ESSAI_PW_API"],
        sslmode="require",
    )


def administer(environ: Mapping[str, str], command: str, say: Say) -> int:
    with psycopg.connect(
        host=POOLER_HOST,
        port=SESSION_PORT,
        dbname="postgres",
        user=f"postgres.{environ['ESSAI_REF']}",
        password=environ["ESSAI_DB_PASSWORD"],
        sslmode="require",
        autocommit=True,
        connect_timeout=10,
    ) as connection:
        mark = connection.execute(
            "select obj_description(oid, 'pg_namespace') from pg_namespace where nspname = %s", (SCHEMA,)
        ).fetchone()
        if command == "prepare":
            if mark is not None:
                raise Refusal(f"Le schéma {SCHEMA} existe déjà sur l'essai : rien n'est créé.")
            with connection.transaction():
                connection.execute(f"create schema {SCHEMA}")
                connection.execute(f"comment on schema {SCHEMA} is '{SCHEMA_MARK}'")
                connection.execute(f"grant usage, create on schema {SCHEMA} to popote_api")
            say(f"Schéma jetable {SCHEMA} créé.")
            return 0
        if mark is None:
            say(f"Aucun schéma {SCHEMA} sur l'essai : rien à supprimer.")
            return 0
        if mark[0] != SCHEMA_MARK:
            raise Refusal(f"Le schéma {SCHEMA} ne porte pas la marque de la preuve : il n'est pas supprimé.")
        connection.execute(f"drop schema {SCHEMA} cascade")
        say(f"Schéma jetable {SCHEMA} supprimé.")
        return 0


def run_sequences(without_pipeline: bool, environ: Mapping[str, str], say: Say) -> int:
    """Chaque étape dans un processus neuf ; s'arrête au premier code non nul."""
    child_environ = {**environ, "LANGGRAPH_STRICT_MSGPACK": "true"}
    for letter, steps in zip("ABC", SEQUENCES, strict=True):
        thread = str(uuid.uuid4())
        say(f"######## séquence {letter}, pipeline : {'non' if without_pipeline else 'oui'}")
        for step in steps:
            say(f"== {step}")
            command = [sys.executable, __file__, "etape", step, thread]
            if without_pipeline:
                command.append("--sans-pipeline")
            sys.stdout.flush()
            completed = subprocess.run(command, env=child_environ, timeout=STEP_TIMEOUT_S, check=False)  # noqa: S603
            if completed.returncode:
                say(f"ÉCHEC de l'étape {step}")
                return completed.returncode
    return 0


class Recap(BaseModel):
    repas: str = Field(max_length=80)
    kcal: int = Field(ge=0, le=3000)
    confirme: bool


class State(TypedDict, total=False):
    phrase: str
    recap: dict[str, Any]
    ecrit: bool


@dataclass
class Step:
    pool: AsyncConnectionPool
    saver: AsyncPostgresSaver
    graph: CompiledStateGraph
    config: dict[str, Any]
    thread: str
    without_pipeline: bool
    say: Say


def api_pool(conninfo: str, size: int) -> AsyncConnectionPool:
    """Le réglage de `popote_api.infra.db.cree_pool`, sans `row_factory` (le saver pose `dict_row`)."""
    return AsyncConnectionPool(
        conninfo,
        min_size=0,
        max_size=size,
        open=False,
        timeout=10.0,
        check=AsyncConnectionPool.check_connection,
        kwargs={"autocommit": True, "prepare_threshold": None, "connect_timeout": 5},
    )


def new_saver(pool: AsyncConnectionPool, without_pipeline: bool) -> AsyncPostgresSaver:
    saver = AsyncPostgresSaver(pool, serde=JsonPlusSerializer(allowed_msgpack_modules=None))
    if without_pipeline:
        saver.supports_pipeline = False
    return saver


async def scalar(
    connection: psycopg.AsyncConnection[Any], query: str | sql.Composable, params: Sequence[Any] = ()
) -> Any:
    row = await (await connection.execute(query, params)).fetchone()
    return None if row is None else row[0]


async def count_effect(pool: AsyncConnectionPool, name: str) -> None:
    async with pool.connection() as connection:
        await connection.execute(
            "insert into effets(nom, n) values (%s, 1) on conflict (nom) do update set n = effets.n + 1",
            (name,),
        )


def build_graph(pool: AsyncConnectionPool, saver: AsyncPostgresSaver, suffix: str = "") -> CompiledStateGraph:
    """Le graphe de P1 : un parent, et un sous-graphe interrompu avant d'écrire."""

    async def understand(state: State) -> State:
        await count_effect(pool, "appel_modele" + suffix)
        return {"recap": {"repas": state["phrase"], "kcal": 650, "confirme": False}}

    async def validate(state: State) -> State:
        await count_effect(pool, "avant_interrupt" + suffix)
        return {"recap": interrupt(state["recap"], response_schema=Recap).model_dump()}

    async def write(state: State) -> State:
        await count_effect(pool, "ecriture" + suffix)
        return {"ecrit": True}

    note = StateGraph(State)
    note.add_node("comprendre", understand)
    note.add_node("valider", validate)
    note.add_node("ecrire", write)
    note.add_edge(START, "comprendre")
    note.add_edge("comprendre", "valider")
    note.add_edge("valider", "ecrire")
    note.add_edge("ecrire", END)

    async def route(state: State) -> State:
        return {}

    parent = StateGraph(State)
    parent.add_node("route", route)
    parent.add_node("noter", note.compile())
    parent.add_edge(START, "route")
    parent.add_edge("route", "noter")
    parent.add_edge("noter", END)
    return parent.compile(checkpointer=saver)


def dumped(chunks: list[Any]) -> str:
    return json.dumps(chunks, default=str, ensure_ascii=False)[:160]


async def checkpoints_of(pool: AsyncConnectionPool, thread: str) -> int:
    async with pool.connection() as connection:
        return int(
            await scalar(connection, "select count(*) from checkpoints where thread_id = %s", (thread,))
        )


async def full_thread(step: Step, thread: str) -> tuple[int, bool]:
    """Un fil entier sur un saver à lui (le verrou d'un saver sérialiserait les fils) : run, reprise,
    élagage, effacement. Rend les points de contrôle gardés par l'élagage et si le fil a fini."""
    saver = new_saver(step.pool, step.without_pipeline)
    graph = build_graph(step.pool, saver, suffix=":" + thread)
    config = {"configurable": {"thread_id": thread}}
    [chunk async for chunk in graph.astream({"phrase": "pâtes"}, config, durability="sync")]
    [chunk async for chunk in graph.astream(Command(resume=GOOD_ANSWER), config, durability="sync")]
    finished = (await graph.aget_state(config)).values.get("ecrit") is True
    await saver.aprune([thread], strategy="keep_latest")
    kept = await checkpoints_of(step.pool, thread)
    await saver.adelete_thread(thread)
    return kept, finished


async def step_init(step: Step) -> None:
    async with step.pool.connection() as connection:
        await connection.execute(
            "drop table if exists checkpoint_migrations, checkpoints, checkpoint_blobs, checkpoint_writes,"
            " effets"
        )
        await connection.execute("create table effets(nom text primary key, n int not null)")
        for version, migration in enumerate(AsyncPostgresSaver.MIGRATIONS):
            await connection.execute(migration.replace("CONCURRENTLY ", ""))
            await connection.execute("insert into checkpoint_migrations(v) values (%s)", (version,))
    step.say(f"init : {len(AsyncPostgresSaver.MIGRATIONS)} migrations du saver, schéma {SCHEMA}")


async def step_verify(step: Step) -> None:
    async with step.pool.connection() as connection:
        for query in (
            "select session_user",
            "show search_path",
            "select current_schema()",
            "show statement_timeout",
            "show idle_in_transaction_session_timeout",
        ):
            step.say(f"{query} -> {await scalar(connection, query)}")


async def step_run(step: Step) -> None:
    chunks = [
        c async for c in step.graph.astream({"phrase": "pâtes au pesto"}, step.config, durability="sync")
    ]
    step.say(f"run : {dumped(chunks)}")
    check(bool((await step.graph.aget_state(step.config)).next), "le fil devait s'arrêter sur l'interruption")


async def step_writes(step: Step) -> None:
    # Sur un fil à part : une écriture ajoutée au fil interrompu fausserait sa reprise.
    current = await step.saver.aget_tuple(step.config)
    if current is None:
        raise Mismatch("aucun point de contrôle à copier")
    other = {"configurable": {**current.config["configurable"], "thread_id": step.thread + "-ecritures"}}
    stored = await step.saver.aput(other, current.checkpoint, current.metadata, {})
    await step.saver.aput_writes(stored, [("recap", {"note": "écriture de preuve"})], task_id="preuve")
    reread = await step.saver.aget_tuple(other)
    written = [w for w in (reread.pending_writes or []) if w[0] == "preuve"] if reread else []
    step.say(f"aput_writes, relue : {written}")
    check(written == [("preuve", "recap", {"note": "écriture de preuve"})], "l'écriture relue diffère")
    await step.saver.adelete_thread(step.thread + "-ecritures")


async def step_wrong_resume(step: Step) -> None:
    before = await checkpoints_of(step.pool, step.thread)
    try:
        bad = Command(resume={"repas": "x", "kcal": 99999, "confirme": True})
        [chunk async for chunk in step.graph.astream(bad, step.config, durability="sync")]
    except Exception as error:
        step.say(f"mauvaise reprise -> {type(error).__name__}")
    else:
        raise Mismatch("une reprise invalide a été acceptée")
    after = await checkpoints_of(step.pool, step.thread)
    pending = (await step.graph.aget_state(step.config)).next
    step.say(f"toujours en attente : {pending} | points de contrôle avant, après : {before}, {after}")
    check(before == after and bool(pending), "une reprise invalide a écrit un point de contrôle")


async def step_prune(step: Step) -> None:
    before = await checkpoints_of(step.pool, step.thread)
    await step.saver.aprune([step.thread], strategy="keep_latest")
    after = await checkpoints_of(step.pool, step.thread)
    pending = (await step.graph.aget_state(step.config)).next
    step.say(f"élagage : points de contrôle {before} -> {after} | toujours interrompu : {pending}")
    check(after == 2 and bool(pending), "l'élagage a perdu un espace de noms ou l'interruption")


async def step_resume(step: Step) -> None:
    chunks = [
        c async for c in step.graph.astream(Command(resume=GOOD_ANSWER), step.config, durability="sync")
    ]
    step.say(f"reprise : {dumped(chunks)}")
    final = await step.graph.aget_state(step.config)
    check(final.values.get("ecrit") is True and not final.next, "la reprise n'a pas fini le fil")


async def step_replay(step: Step) -> None:
    chunks = [
        c async for c in step.graph.astream(Command(resume=GOOD_ANSWER), step.config, durability="sync")
    ]
    step.say(f"rejeu : {chunks}")
    check(chunks == [], "une reprise après la fin a refait quelque chose")


async def step_delete(step: Step) -> None:
    await step.saver.adelete_thread(step.thread)
    async with step.pool.connection() as connection:
        left = {
            table: await scalar(
                connection,
                sql.SQL("select count(*) from {} where thread_id = %s").format(sql.Identifier(table)),
                (step.thread,),
            )
            for table in SAVER_TABLES
        }
    step.say(f"effacement : {left}")
    check(not any(left.values()), "des lignes du fil restent")


async def step_race(step: Step) -> None:
    async def resume() -> int:
        return len(
            [c async for c in step.graph.astream(Command(resume=GOOD_ANSWER), step.config, durability="sync")]
        )

    results = await asyncio.gather(resume(), resume(), return_exceptions=True)
    async with step.pool.connection() as connection:
        writes = await scalar(connection, "select n from effets where nom = 'ecriture'")
    step.say(f"course : {[type(r).__name__ if isinstance(r, BaseException) else r for r in results]}")
    # Le constat de P1 : deux reprises simultanées écrivent deux fois, d'où le verrou de reprise du plan (C4).
    step.say(f"écritures après deux reprises simultanées : {writes}")
    check(writes == 2, "la course n'a pas reproduit la double écriture de P1")


async def step_load(step: Step) -> None:
    results = await asyncio.gather(
        *(full_thread(step, f"{step.thread}-{i}") for i in range(CONCURRENT_THREADS)), return_exceptions=True
    )
    errors = [repr(r) for r in results if isinstance(r, BaseException)]
    done = [r for r in results if not isinstance(r, BaseException)]
    async with step.pool.connection() as connection:
        single_writes = await scalar(
            connection,
            "select count(*) from effets where nom like %s and n = 1",
            (f"ecriture:{step.thread}-%",),
        )
        left = await scalar(
            connection, "select count(*) from checkpoints where thread_id like %s", (f"{step.thread}-%",)
        )
    step.say(
        f"charge : {CONCURRENT_THREADS} fils, erreurs : {errors or 0} | points après élagage : "
        f"{sorted({kept for kept, _ in done})} | tous finis : {all(finished for _, finished in done)}"
    )
    step.say(f"écritures uniques : {single_writes} / {CONCURRENT_THREADS} | points restants : {left}")
    check(
        not errors and single_writes == CONCURRENT_THREADS and left == 0, "la charge a perdu ou doublé un fil"
    )


async def step_mix(step: Step, conninfo: str) -> None:
    clients = api_pool(conninfo, CLIENTS)
    await clients.open()

    async def one_client(index: int) -> tuple[set[int], int]:
        seen: set[int] = set()
        split = 0
        async with clients.connection() as connection:
            for turn in range(PIPELINES_PER_CLIENT):
                async with connection.pipeline():
                    first = await connection.execute("select pg_backend_pid()")
                    await connection.execute(
                        "insert into effets(nom, n) values (%s, 1)",
                        (f"melange:{step.thread}:{index}:{turn}",),
                    )
                    last = await connection.execute("select pg_backend_pid()")
                    first_backend = (await first.fetchone() or (None,))[0]
                    last_backend = (await last.fetchone() or (None,))[0]
                seen.add(first_backend)
                split += first_backend != last_backend
                await asyncio.sleep(0.05)
        return seen, split

    try:
        threads = asyncio.gather(
            *(full_thread(step, f"{step.thread}-m{i}") for i in range(CONCURRENT_THREADS)),
            return_exceptions=True,
        )
        mixed, thread_results = await asyncio.gather(
            asyncio.gather(*(one_client(i) for i in range(CLIENTS))), threads
        )
    finally:
        await clients.close()
    switched = sum(len(seen) > 1 for seen, _ in mixed)
    split = sum(count for _, count in mixed)
    errors = [repr(r) for r in thread_results if isinstance(r, BaseException)]
    async with step.pool.connection() as connection:
        rows = await scalar(
            connection, "select count(*) from effets where nom like %s", (f"melange:{step.thread}:%",)
        )
    step.say(
        f"mélange : connexions clientes qui ont vu plus d'un serveur : {switched} / {CLIENTS}"
        f" | pipelines coupés entre deux serveurs : {split}"
        f" | serveurs distincts : {len(set().union(*(seen for seen, _ in mixed)))}"
    )
    step.say(
        f"fils du saver en même temps : erreurs {errors or 0} | tous finis : "
        f"{all(r[1] for r in thread_results if not isinstance(r, BaseException))} | lignes des pipelines : "
        f"{rows} / {CLIENTS * PIPELINES_PER_CLIENT}"
    )
    check(not errors and split == 0 and rows == CLIENTS * PIPELINES_PER_CLIENT, "le mélange a perdu ou coupé")


async def step_failing_pipeline(step: Step) -> None:
    async with step.pool.connection() as connection:
        try:
            async with connection.pipeline():
                await connection.execute(
                    "insert into effets(nom, n) values (%s, 1)", (f"avant:{step.thread}",)
                )
                await connection.execute("select 1 / 0")
                await connection.execute(
                    "insert into effets(nom, n) values (%s, 1)", (f"apres:{step.thread}",)
                )
        except psycopg.Error as error:
            step.say(f"pipeline en erreur -> {type(error).__name__}")
        else:
            raise Mismatch("la division par zéro est passée")
    async with step.pool.connection() as connection:
        alive = await scalar(connection, "select 1")
        kept = await scalar(
            connection, "select count(*) from effets where nom like %s", (f"%:{step.thread}",)
        )
    step.say(f"connexion suivante : {alive} | lignes du pipeline gardées : {kept}")
    check(alive == 1 and kept == 0, "la connexion n'est pas revenue saine ou le pipeline a gardé une ligne")


STEPS: dict[str, Callable[[Step], Awaitable[None]]] = {
    "init": step_init,
    "verifie": step_verify,
    "run": step_run,
    "ecritures": step_writes,
    "mauvaise_reprise": step_wrong_resume,
    "elague": step_prune,
    "reprise": step_resume,
    "rejeu": step_replay,
    "efface": step_delete,
    "course": step_race,
    "charge": step_load,
    "pipeline_en_erreur": step_failing_pipeline,
}
STEP_NAMES = (*STEPS, "melange")


@asynccontextmanager
async def counting_pipelines() -> AsyncIterator[Counter[str]]:
    """Compte les pipelines que psycopg ouvre : la preuve doit passer par eux, pas seulement ne pas échouer.

    `executemany` ouvre le sien par une méthode privée (`_pipeline_nolock`), même hors d'un pipeline du saver.
    """
    opened: Counter[str] = Counter()
    connection_class = psycopg.AsyncConnection
    originals = {"pipeline": connection_class.pipeline, "_pipeline_nolock": connection_class._pipeline_nolock}

    def counted(method: str) -> Callable[[psycopg.AsyncConnection[Any]], Any]:
        def open_pipeline(self: psycopg.AsyncConnection[Any]) -> Any:
            opened[method] += 1
            return originals[method](self)

        return open_pipeline

    for method in originals:
        setattr(connection_class, method, counted(method))
    try:
        yield opened
    finally:
        for method, original in originals.items():
            setattr(connection_class, method, original)


async def run_step(
    name: str, thread: str, without_pipeline: bool, environ: Mapping[str, str], say: Say
) -> int:
    if environ.get("LANGGRAPH_STRICT_MSGPACK") != "true":
        raise Refusal("LANGGRAPH_STRICT_MSGPACK=true doit être posée avant l'import de langgraph.")
    conninfo = api_conninfo(environ)
    pool = api_pool(conninfo, 3)
    await pool.open()
    try:
        async with pool.connection() as connection:
            schema = await scalar(connection, "select current_schema()")
        if schema != SCHEMA:
            raise Refusal(
                f"Le schéma courant n'est pas le schéma jetable {SCHEMA} : aucune table n'est touchée."
            )
        saver = new_saver(pool, without_pipeline)
        step = Step(
            pool=pool,
            saver=saver,
            graph=build_graph(pool, saver),
            config={"configurable": {"thread_id": thread}},
            thread=thread,
            without_pipeline=without_pipeline,
            say=say,
        )
        async with counting_pipelines() as opened:
            await (step_mix(step, conninfo) if name == "melange" else STEPS[name](step))
        if name != "init":
            async with pool.connection() as connection:
                rows = await (
                    await connection.execute(
                        "select nom, n from effets where nom not like '%:%' order by nom"
                    )
                ).fetchall()
            say(f"effets : {dict(rows)}")
        say(
            f"pipelines ouverts : {opened['pipeline']} explicites, {opened['_pipeline_nolock']} d'executemany"
            f" | supports_pipeline : {saver.supports_pipeline}"
        )
    finally:
        await pool.close()
    return 0


def main(argv: Sequence[str], environ: Mapping[str, str], say: Say = print) -> int:
    parser = argparse.ArgumentParser(
        prog="preuve_supavisor_checkpointer.py", description=__doc__.splitlines()[0]
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare", help="crée le schéma jetable sur l'essai")
    commands.add_parser("nettoie", help="supprime le schéma jetable de l'essai")
    proof = commands.add_parser("preuve", help="les séquences A, B et C, une étape par processus")
    proof.add_argument("--sans-pipeline", action="store_true", help="supports_pipeline = False")
    step = commands.add_parser("etape", help="une étape (appelée par preuve)")
    step.add_argument("nom", choices=STEP_NAMES)
    step.add_argument("fil")
    step.add_argument("--sans-pipeline", action="store_true")
    arguments = parser.parse_args(argv)

    administration = arguments.command in ("prepare", "nettoie")
    if environ.get(DIRECT_DSN_VARIABLE):
        if administration:
            say(f"{DIRECT_DSN_VARIABLE} est posée : prepare et nettoie ne visent que l'essai.")
            return 2
    elif refusal := refusal_of_target(environ, admin=administration):
        say(refusal)
        return 2
    try:
        if administration:
            return administer(environ, arguments.command, say)
        if arguments.command == "preuve":
            return run_sequences(arguments.sans_pipeline, environ, say)
        return asyncio.run(run_step(arguments.nom, arguments.fil, arguments.sans_pipeline, environ, say))
    except Refusal as refused:
        say(str(refused))
        return 2
    except Mismatch as mismatch:
        say(f"ÉCART : {mismatch}")
        return 1
    except psycopg.Error as error:
        # Le message de libpq peut contenir l'identifiant de connexion, donc la référence du projet.
        say(f"La base refuse ou ne répond pas : {type(error).__name__}.")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
