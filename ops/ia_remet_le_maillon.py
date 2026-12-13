#!/usr/bin/env python3
"""Remet à `ok` un maillon de l'assistant retiré (clé refusée, modèle disparu) ou épuisé, la cause réglée.

Usage :
    POPOTE_ADMIN_DSN=... uv run python ops/ia_remet_le_maillon.py groq/qwen/qwen3.8-27b [--applique]

Résout l'alerte du maillon, et celle de la clé de son palier quand plus aucun maillon du palier n'est retiré
pour une clé refusée.
À blanc par défaut.
Codes de sortie : 0 fait (ou dit ce qui serait fait), 1 rien à remettre, 2 erreur d'utilisation ou de la base.
"""

import argparse
import os
import re
import sys
from collections.abc import Mapping, Sequence

import psycopg
from _geste import Say, dry_run, run
from psycopg.rows import TupleRow

# Celui de `private.ia_remet_le_maillon` : un maillon, jamais un palier seul.
LINK = re.compile(r"[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}")
RESTORABLE = ("retire", "epuise")
READ = "select etat from public.ia_maillon_etat where maillon = %s"
RESTORE = "select private.ia_remet_le_maillon(%s)"


def link(text: str) -> str:
    if not LINK.fullmatch(text):
        raise argparse.ArgumentTypeError(f"« {text} » n'est pas un maillon (palier/modèle)")
    return text


def main(argv: Sequence[str], environ: Mapping[str, str], say: Say = print) -> int:
    parser = argparse.ArgumentParser(prog="ia_remet_le_maillon.py", description=__doc__.splitlines()[0])
    parser.add_argument("maillon", type=link, help="le maillon à remettre, palier/modèle")
    parser.add_argument("--applique", action="store_true", help="le remet à ok (à blanc sinon)")
    arguments = parser.parse_args(argv)

    def restore(connection: psycopg.Connection[TupleRow]) -> int:
        row = connection.execute(READ, (arguments.maillon,)).fetchone()
        state = "ok" if row is None else row[0]
        say(f"Le maillon {arguments.maillon} est « {state} ».")
        if state not in RESTORABLE:
            say("Ni retiré ni épuisé : rien à remettre.")
            return 1
        if not arguments.applique:
            dry_run(say)
            return 0
        # Faux : un autre geste l'a remis entre la lecture et l'écriture.
        if not connection.execute(RESTORE, (arguments.maillon,)).fetchone() == (True,):
            say("Il a été remis entre-temps : rien à remettre.")
            return 1
        say("Remis à « ok » ; ses alertes sont à jour.")
        return 0

    return run(environ, say, restore)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
