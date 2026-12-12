"""Le travailleur des plans : prendre un travail, calculer son plan dans un processus à part, le poser.

Le calcul dure des secondes : il tourne hors du processus de l'API, pour que la boucle d'événements
continue de répondre. Chaque appel à la base est une transaction courte, aucune n'est ouverte pendant le
calcul. Le bail, pris quand le calcul commence, est renouvelé tant qu'il dure ; si le calcul meurt
(processus tué, conteneur endormi), le travail reste en cours jusqu'à l'échéance de son bail, puis il est
repris : le calcul est déterministe, il donne le même plan. Le journal ne dit que l'identifiant du travail
et un code.
"""

import asyncio
import logging
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from popote_api.domain.plan.computation import JobFailure, compute_within
from popote_api.infra.db import Base, BaseError

journal = logging.getLogger(__name__)

LEASE_S = 90
RENEW_EVERY_S = 30
# Le calcul est borné en essais, pas en temps : la garde ne sert qu'à ne jamais pendre.
JOB_MAX_S = 60


class PlanWorker:
    def __init__(self, base: Base) -> None:
        self._base = base
        self._workers = min(2, os.cpu_count() or 1)
        # Un travail n'est pris que lorsqu'un processus est libre : attendre sa place n'use ni bail ni essai.
        self._free = asyncio.Semaphore(self._workers)
        self._pool = self._new_pool()

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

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
                plan = await self._compute(read["inputs"])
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

    async def _compute(self, inputs: dict[str, Any]) -> dict[str, Any] | None:
        """Le plan, ou rien si le processus du calcul est mort : le bail échu, le travail sera repris."""
        pool = self._pool
        try:
            return await asyncio.wrap_future(pool.submit(compute_within, inputs, JOB_MAX_S))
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
