#!/usr/bin/env python3
"""La mesure de la banque sur données réelles (plan des évaluations de l'IA, § 3.3, K9, I15e).

Compte, sur la semaine (du lundi 6 h au lundi 6 h, heure de Paris), les opérations du joint qu'une règle
apprise du modèle a rangées et que le foyer a validées : gardées telles quelles, ou corrigées (l'étiquette
posée a changé la charge proposée, `budget_operation.model_charge_id`, migration 0564). Des nombres
seulement : la requête ne lit ni libellé, ni montant, ni foyer, et rien n'en sort. Une opération corrigée
après sa validation compte de nouveau la semaine de sa correction. Le rapport de la semaine
(`ia_rapport_hebdo.py`) porte les mêmes lignes. Sous 85 % gardées, le classement par le modèle se coupe ;
le classement par règles continue.

Usage :
    POPOTE_ADMIN_DSN=... uv run python ops/ia_banque_mesure.py [--semaine AAAA-MM-JJ]

Lecture seule. Codes de sortie : 0 fait, 2 erreur d'utilisation ou de la base.
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import psycopg
from _geste import Say, run
from _semaine import last_full_week, monday_argument, week_bounds
from psycopg.rows import TupleRow

# Le seuil du premier soir du jeu `banque` (plan des évaluations, § 3.3), en pour cent.
KEPT_PERCENT_THRESHOLD: Final = 85
# En deçà, un taux ne dit rien : une opération de plus le ferait basculer.
MINIMUM_SAMPLE: Final = 10

MEASURE: Final = """
select count(*) filter (where charge_id is not distinct from model_charge_id),
       count(*) filter (where charge_id is distinct from model_charge_id)
  from public.budget_operation
 where model_charge_id is not null and scope = 'household' and state = 'validated'
   and validated_at >= %(start)s and validated_at < %(end)s
"""


@dataclass(frozen=True)
class BankMeasure:
    kept: int
    corrected: int


def read_bank_measure(
    connection: psycopg.Connection[TupleRow], start: datetime, end: datetime
) -> BankMeasure:
    # Une agrégation sans `group by` rend toujours une ligne.
    kept, corrected = connection.execute(MEASURE, {"start": start, "end": end}).fetchall()[0]
    return BankMeasure(kept=kept, corrected=corrected)


def bank_lines(measure: BankMeasure) -> list[str]:
    total = measure.kept + measure.corrected
    if total == 0:
        return ["Aucune opération rangée par le modèle n'a été validée cette semaine."]
    counts = f"Gardées telles quelles : {measure.kept} ; corrigées : {measure.corrected}"
    if total < MINIMUM_SAMPLE:
        return [f"{counts}.", f"Trop peu pour un taux : il en faut {MINIMUM_SAMPLE}."]
    rate = f"{measure.kept / total * 100:.1f} %".replace(".", ",")
    lines = [f"{counts} ; gardées : {rate}."]
    if measure.kept * 100 < total * KEPT_PERCENT_THRESHOLD:
        lines.append(
            f"Sous {KEPT_PERCENT_THRESHOLD} % : couper le classement par le modèle "
            "(`POPOTE_BUDGET_CLASSEMENT_PAR_MODELE=false`) ; le classement par règles continue."
        )
    return lines


def _utc_now() -> datetime:
    return datetime.now(UTC)


def main(
    argv: Sequence[str], environ: Mapping[str, str], say: Say = print, now: Callable[[], datetime] = _utc_now
) -> int:
    parser = argparse.ArgumentParser(prog="ia_banque_mesure.py", description=__doc__.splitlines()[0])
    parser.add_argument(
        "--semaine", type=monday_argument, help="le lundi de la semaine (la dernière finie sinon)"
    )
    arguments = parser.parse_args(argv)
    start, end = week_bounds(arguments.semaine or last_full_week(now()))

    def measure(connection: psycopg.Connection[TupleRow]) -> int:
        for line in bank_lines(read_bank_measure(connection, start, end)):
            say(line)
        return 0

    return run(environ, say, measure)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
