"""`uv run python -m popote_api.ia.evals.recherche --jeu evals/ia/jeux/recherche.v1.jsonl
--corpus <catalogue.jsonl> --empreintes <empreintes.jsonl> --dsn <base locale> --budget-usd 0.50` : les trois
méthodes sur le jeu `recherche`, puis la règle de décision du plan (I23).

Une passe réelle, toujours : les demandes passent par `gemini-embedding-2`, et les empreintes du catalogue qui
manquent au fichier se calculent d'abord. Il y faut `POPOTE_EVAL_REEL=1`, un plafond que le coût estimé ne
dépasse pas, la clé du palier payant et une base locale (le catalogue y entre par une transaction annulée).

Sortie : 0 une méthode adoptée, 1 aucune, 2 départ refusé.
"""

import argparse
import asyncio
import hashlib
import math
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg
from psycopg.conninfo import conninfo_to_dict
from pydantic import SecretStr

from popote_api.ia.adaptateurs.gemini import EmbeddingUse, GeminiClient
from popote_api.ia.config import ProviderTier
from popote_api.ia.evals.__main__ import REAL_RUN_VARIABLE, budget_microusd
from popote_api.ia.evals.jeux import load_dataset
from popote_api.ia.evals.rapport import write_report
from popote_api.ia.evals.recherche.corpus import Recipe, read_corpus
from popote_api.ia.evals.recherche.fts import ForeignRecipeError, FullTextSearch
from popote_api.ia.evals.recherche.fusion import fuse
from popote_api.ia.evals.recherche.mesure import Measurement, Method, SearchCase, measure, search_case
from popote_api.ia.evals.recherche.vecteurs import (
    DIMENSIONS,
    LINK,
    TIMEOUT_SECONDS,
    VectorIndex,
    append_embeddings,
    read_embeddings,
    recipe_text,
    text_key,
)
from popote_api.ia.llm_config import load_llm_config

PAID_KEY_VARIABLE: Final = "POPOTE_GEMINI_API_KEY_PAYANT"
# Ce que rend `public.ia_lit_recettes` : les vecteurs en rendent autant.
RESULTS: Final = 10
_LOCAL_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})
_ADOPTED, _NONE_ADOPTED, _NOT_STARTED = 0, 1, 2


class StartRefusedError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m popote_api.ia.evals.recherche", description=__doc__)
    parser.add_argument("--jeu", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True, help="le catalogue exporté, hors du dépôt")
    parser.add_argument("--empreintes", type=Path, required=True, help="le fichier local des empreintes")
    parser.add_argument("--dsn", required=True, help="une base locale où `public.ia_lit_recettes` existe")
    parser.add_argument("--budget-usd", type=budget_microusd)
    parser.add_argument("--config", type=Path, help="llm-config.yaml ; celui de l'API par défaut")
    parser.add_argument("--rapports", type=Path, default=Path("evals/ia/rapports"))
    return parser


def _estimate(texts: Iterable[str], microusd_per_million: int) -> int:
    """Un plafond : un jeton fait au moins un octet."""
    return math.ceil(sum(len(text.encode()) for text in texts) * microusd_per_million / 1_000_000)


def _is_local(dsn: str) -> bool:
    host = conninfo_to_dict(dsn).get("host")
    return host is None or host in _LOCAL_HOSTS or str(host).startswith("/")


def _check_start(arguments: argparse.Namespace, environ: Mapping[str, str], estimate: int) -> SecretStr:
    if environ.get(REAL_RUN_VARIABLE) != "1":
        raise StartRefusedError(f"une passe réelle demande {REAL_RUN_VARIABLE}=1")
    if arguments.budget_usd is None:
        raise StartRefusedError("une passe réelle demande --budget-usd")
    if estimate > arguments.budget_usd:
        raise StartRefusedError(
            f"le coût estimé, {estimate} µ$, dépasse le plafond de {arguments.budget_usd} µ$"
        )
    if not _is_local(arguments.dsn):
        raise StartRefusedError("le catalogue entre dans public.recipe : une base locale seulement")
    if not (key := environ.get(PAID_KEY_VARIABLE)):
        raise StartRefusedError(f"aucune clé pour {LINK} : {PAID_KEY_VARIABLE}")
    return SecretStr(key)


def _scores(measurement: Measurement) -> dict[str, Any]:
    return {
        method.value: {
            "dans_les_3_premieres": scored.top_three,
            "ratees": list(scored.missed),
            "rien_trouve_a_tort": list(scored.wrongly_empty),
            "ms_mediane": round(scored.median_ms, 1),
            "ms_max": round(scored.slowest_ms, 1),
        }
        for method, scored in measurement.scores.items()
    }


async def _measure(
    arguments: argparse.Namespace, key: SecretStr, cases: Sequence[SearchCase], corpus: Sequence[Recipe]
) -> Measurement:
    texts = {recipe.id: recipe_text(recipe) for recipe in corpus}
    client = GeminiClient(ProviderTier.GEMINI_PAID, key)

    async def embed(batch: Sequence[str], use: EmbeddingUse) -> list[tuple[float, ...]]:
        return await client.embed(
            LINK, batch, use=use, dimensions=DIMENSIONS, timeout_seconds=TIMEOUT_SECONDS
        )

    try:
        stored = read_embeddings(arguments.empreintes)
        if missing := sorted({text for text in texts.values() if text_key(text) not in stored}):
            append_embeddings(
                arguments.empreintes,
                dict(zip(missing, await embed(missing, EmbeddingUse.DOCUMENT), strict=True)),
            )
            stored = read_embeddings(arguments.empreintes)
        index = VectorIndex({recipe: stored[text_key(text)] for recipe, text in texts.items()})

        async def vectors(query: str) -> list[str]:
            (direction,) = await embed([query], EmbeddingUse.QUERY)
            return index.search(direction, limit=RESULTS)

        async with FullTextSearch.over(arguments.dsn, corpus) as full_text:

            async def fusion(query: str) -> list[str]:
                return fuse(await asyncio.gather(full_text.search(query), vectors(query)))

            return await measure(
                cases,
                corpus,
                {Method.FULL_TEXT: full_text.search, Method.VECTORS: vectors, Method.FUSION: fusion},
            )
    finally:
        await client.aclose()


async def _run(arguments: argparse.Namespace, environ: Mapping[str, str]) -> int:
    try:
        dataset = load_dataset(arguments.jeu)
        cases = [search_case(case) for case in dataset.cases]
        corpus = read_corpus(arguments.corpus)
    except (OSError, ValueError) as error:  # un jeu, un catalogue ou un cas illisible
        raise StartRefusedError(str(error)) from error
    price = load_llm_config(arguments.config).links[LINK].prices.input
    stored = read_embeddings(arguments.empreintes)
    missing = {text for text in map(recipe_text, corpus) if text_key(text) not in stored}
    # Chaque demande part deux fois : par les vecteurs seuls, puis dans la fusion.
    estimate = _estimate(missing, price) + 2 * _estimate((case.request for case in cases), price)
    key = _check_start(arguments, environ, estimate)
    try:
        measurement = await _measure(arguments, key, cases, corpus)
    except (psycopg.OperationalError, ForeignRecipeError) as error:
        raise StartRefusedError(str(error)) from error
    started = datetime.now(UTC)
    report = {
        "date": started.isoformat(timespec="seconds"),
        "jeu": {
            "nom": dataset.name,
            "version": dataset.version,
            "empreinte": dataset.sha256,
            "cas": len(cases),
        },
        "catalogue": {
            "recettes": len(corpus),
            "empreinte": hashlib.sha256(arguments.corpus.read_bytes()).hexdigest(),
        },
        "empreintes": {"maillon": LINK, "dimensions": DIMENSIONS},
        "cout_estime_microusd": estimate,
        "budget_microusd": arguments.budget_usd,
        "sans_cible": list(measurement.untargeted),
        "methodes": _scores(measurement),
        "adoptee": measurement.adopted,
    }
    path, sha256 = write_report(
        report, arguments.rapports, f"recherche.v{dataset.version}-{started:%Y%m%dT%H%M%SZ}.json"
    )
    print(f"{path} {sha256}")
    if measurement.untargeted:
        print(f"aucune décision : {len(measurement.untargeted)} cas sans bonne recette au catalogue")
    elif measurement.adopted is None:
        print("aucune méthode ne tient la règle")
    else:
        print(f"adoptée : {measurement.adopted}")
    return _ADOPTED if measurement.adopted else _NONE_ADOPTED


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    arguments = _parser().parse_args(argv)
    try:
        return asyncio.run(_run(arguments, environ))
    except StartRefusedError as error:
        print(f"départ refusé : {error}", file=sys.stderr)
        return _NOT_STARTED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
