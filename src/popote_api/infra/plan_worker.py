"""Le travailleur des plans : prendre un travail, calculer son plan dans un processus à part, le poser.

Le calcul dure des secondes : il tourne hors du processus de l'API, pour que la boucle d'événements
continue de répondre. Chaque appel à la base est une transaction courte, aucune n'est ouverte pendant le
calcul. Le bail, pris quand le calcul commence, est renouvelé tant qu'il dure ; si le calcul meurt
(processus tué, conteneur endormi), le travail reste en cours jusqu'à l'échéance de son bail, puis il est
repris : le calcul est déterministe, il donne le même plan. Le journal ne dit que l'identifiant du travail
et un code.

La reprise vide la file avec un vidage par processus. Ces vidages appartiennent au travailleur, pas à la
requête qui les lance : elle les attend un temps borné, puis ils continuent sans elle. De même, la route qui
demande ou lit un travail le lance sans l'attendre.

Les processus de calcul sont comptés sur les CPU que le conteneur peut user, pas sur ceux de la machine qu'il
voit : deux calculs qui se partagent une fraction de CPU passent chacun la garde de JOB_MAX_S, un seul à la
fois les mène tous au bout.
"""

import asyncio
import logging
import math
import multiprocessing
import os
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from popote_api.domain.plan.computation import JobFailure, compute, compute_within
from popote_api.domain.plan.replan import compute_replan
from popote_api.infra.db import Base, BaseError

journal = logging.getLogger(__name__)

LEASE_S = 90
RENEW_EVERY_S = 30
# Le calcul est borné en essais, pas en temps : la garde ne sert qu'à ne jamais pendre.
JOB_MAX_S = 60
# Sous le délai de 25 s des requêtes : la route de la reprise rend la main avant d'être coupée.
RESUME_WAIT_S = 20
CGROUP = Path("/sys/fs/cgroup")


def usable_cpus() -> int:
    """Les CPU entiers que ce processus peut user : ceux de la machine, bornés par le quota de CPU de son
    cgroup (v2, ou v1 monté sous `cpu/`), qu'os.process_cpu_count() ignore. Au moins un : sous une fraction
    de CPU, un calcul à la fois avance encore."""
    cpus = os.process_cpu_count() or 1
    quota = _cgroup_quota()
    if quota is None:
        return cpus
    return max(1, min(cpus, math.floor(quota)))


def _cgroup_quota() -> float | None:
    """Le quota en CPU, ou rien sans quota, sans cgroup lisible ou devant un fichier qui ne se lit pas."""
    try:
        if (CGROUP / "cpu.max").exists():
            quota, period = (CGROUP / "cpu.max").read_text().split()
        else:
            quota = (CGROUP / "cpu" / "cpu.cfs_quota_us").read_text().strip()
            period = (CGROUP / "cpu" / "cpu.cfs_period_us").read_text().strip()
        if quota in {"max", "-1"}:
            return None
        return int(quota) / int(period)
    except (OSError, ValueError, ZeroDivisionError):
        return None


class PlanWorker:
    def __init__(self, base: Base) -> None:
        self._base = base
        self._workers = min(2, usable_cpus())
        # Un travail n'est pris que lorsqu'un processus est libre : attendre sa place n'use ni bail ni essai.
        self._free = asyncio.Semaphore(self._workers)
        self._pool = self._new_pool()
        self._draining: set[asyncio.Task[None]] = set()
        self._started: dict[UUID, asyncio.Task[None]] = {}

    async def close(self) -> None:
        tasks = [*self._draining, *self._started.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def start(self, job: UUID) -> None:
        """Lance ce travail sans l'attendre, sauf s'il tourne déjà ici : une lecture chaque seconde ne doit
        pas empiler des lancements qui attendent un processus libre. Une coroutine, pour être appelée dans la
        boucle : une tâche d'arrière-plan synchrone tourne dans un fil, sans boucle où créer la tâche."""
        if job in self._started:
            return
        task = asyncio.create_task(self._run_alone(job))
        self._started[job] = task
        task.add_done_callback(lambda _: self._started.pop(job))

    async def resume(self) -> int:
        """Vide la file, un vidage par processus en plus de ceux qui tournent déjà ; rend le nombre de
        vidages encore en cours après l'attente."""
        for _ in range(self._workers - len(self._draining)):
            drain = asyncio.create_task(self._drain())
            self._draining.add(drain)
            drain.add_done_callback(self._draining.discard)
        _, pending = await asyncio.wait(self._draining, timeout=RESUME_WAIT_S)
        return len(pending)

    async def run(self, job: UUID | None = None) -> bool:
        """Mène au bout ce travail, ou le plus ancien en attente ; faux s'il n'y avait rien à prendre."""
        async with self._free:
            taken = await self._call(
                "select public.cuisiner_prend_un_travail(%s, %s) as result", job, LEASE_S
            )
            if taken is None:
                return False
            job_id, attempt = UUID(taken["id"]), taken["attempt"]
            read = await self._call(
                "select public.cuisiner_lit_les_entrees(%s, %s) as result", job_id, attempt
            )
            if read["status"] != "ok":
                return True
            renewal = asyncio.create_task(self._renew(job_id, attempt))
            try:
                plan = await self._compute(
                    compute_replan if taken["kind"] == "replan" else compute, read["inputs"]
                )
            except JobFailure as failure:
                journal.warning("Travail de plan %s abandonné : %s", job_id, failure.code)
                await self._call(
                    "select public.cuisiner_abandonne_le_travail(%s, %s, %s) as result",
                    job_id,
                    attempt,
                    failure.code,
                )
                return True
            finally:
                renewal.cancel()
            if plan is not None:
                await self._call(
                    "select public.cuisiner_pose_le_plan(%s, %s, %s) as result", job_id, attempt, Jsonb(plan)
                )
            return True

    async def _drain(self) -> None:
        try:
            while await self.run():
                pass
        except Exception as error:
            # Personne n'attend ce vidage : son erreur se dit ici, par son seul type (le message peut citer
            # une donnée).
            journal.warning("Reprise des travaux de plan arrêtée : %s", type(error).__name__)

    async def _run_alone(self, job: UUID) -> None:
        try:
            await self.run(job)
        except Exception as error:
            # Personne n'attend ce lancement : son erreur se dit ici, par son seul type.
            journal.warning("Travail de plan %s arrêté : %s", job, type(error).__name__)

    async def _compute(
        self, computation: Callable[[Mapping[str, Any]], dict[str, Any]], inputs: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Le plan, ou rien si le processus du calcul est mort : le bail échu, le travail sera repris."""
        pool = self._pool
        try:
            return await asyncio.wrap_future(pool.submit(compute_within, computation, inputs, JOB_MAX_S))
        except BrokenProcessPool:
            journal.warning("Le processus du calcul des plans est mort ; le pool est recréé")
            # Les calculs en cours sur ce pool meurent ensemble : un seul le remplace.
            if self._pool is pool:
                pool.shutdown(wait=False, cancel_futures=True)
                self._pool = self._new_pool()
            return None

    async def _renew(self, job: UUID, attempt: int) -> None:
        while True:
            await asyncio.sleep(RENEW_EVERY_S)
            try:
                renewed = await self._call(
                    "select public.cuisiner_renouvelle_le_bail(%s, %s, %s) as result", job, attempt, LEASE_S
                )
            except (psycopg.Error, BaseError) as error:
                journal.warning("Bail du travail de plan %s non renouvelé : %s", job, type(error).__name__)
                continue
            if not renewed:
                return

    async def _call(self, sql: LiteralString, *parameters: object) -> Any:
        async with self._base.connexion() as cursor:
            await cursor.execute(sql, parameters)
            row = await cursor.fetchone()
        return None if row is None else row["result"]

    def _new_pool(self) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(max_workers=self._workers, mp_context=multiprocessing.get_context("spawn"))
