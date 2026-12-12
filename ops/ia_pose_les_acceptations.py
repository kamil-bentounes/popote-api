#!/usr/bin/env python3
"""Pose une ligne datée de l'assistant : l'acceptation ou la vérification qui ouvre une classe ou un palier.

Usage :
    POPOTE_ADMIN_DSN=... uv run python ops/ia_pose_les_acceptations.py --ligne ia_groq_zdr_confirme_le \\
        --date 2026-11-14 [--applique]

La ligne vaut à partir de ce jour (heure de Paris) ; une date passée ou future se pose de même. À blanc par
défaut. Codes de sortie : 0 fait (ou dit ce qui serait fait), 2 erreur d'utilisation ou de la base.
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import date

import psycopg
from _geste import Say, dry_run, run
from psycopg.rows import TupleRow

from popote_api.ia.llm_config import DatedSetting

READ = "select value from public.instance_setting where key = %s"
WRITE = (
    "insert into public.instance_setting (key, value) values (%s, %s)"
    " on conflict (key) do update set value = excluded.value"
)


def main(argv: Sequence[str], environ: Mapping[str, str], say: Say = print) -> int:
    parser = argparse.ArgumentParser(prog="ia_pose_les_acceptations.py", description=__doc__.splitlines()[0])
    parser.add_argument("--ligne", choices=[str(line) for line in DatedSetting], required=True)
    parser.add_argument("--date", type=date.fromisoformat, required=True, help="AAAA-MM-JJ")
    parser.add_argument("--applique", action="store_true", help="écrit la ligne (à blanc sinon)")
    arguments = parser.parse_args(argv)
    value = {"date": arguments.date.isoformat()}

    def write(connection: psycopg.Connection[TupleRow]) -> int:
        row = connection.execute(READ, (arguments.ligne,)).fetchone()
        before = "absente" if row is None else json.dumps(row[0])
        say(f"{arguments.ligne} : {before} → {json.dumps(value)}.")
        if not arguments.applique:
            dry_run(say)
            return 0
        connection.execute(WRITE, (arguments.ligne, json.dumps(value)))
        say("Ligne écrite.")
        return 0

    return run(environ, say, write)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
