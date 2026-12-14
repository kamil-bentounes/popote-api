#!/usr/bin/env python3
"""Retire du jeu privé les phrases dont l'accord est retiré ou dont la personne est partie (plan des
évaluations de l'IA, § 5.2, I14c).

Usage :
    POPOTE_ADMIN_DSN=... POPOTE_JEU_PRIVE_DIR=/chemin/hors/depot POPOTE_JEU_PRIVE_CLE=... \\
        uv run python ops/ia_efface_les_retours.py [--applique]

Le dossier ne garde que ce que le registre de la base y sait : les fichiers des phrases retirées, ceux qu'une
sortie ratée aurait laissés et les cas `retour-<clé>` qui en sont tirés partent ; le registre les oublie
dans la même transaction, validée seulement si tout est effacé. À lancer chaque jour, après la sortie.
À blanc par défaut. Codes de sortie : 0 fait (ou dit ce qui serait fait), 2 erreur d'utilisation, de la base
ou du dossier.
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

import psycopg
from _geste import Say, dry_run, run
from _jeu_prive import open_private_set
from psycopg.rows import TupleRow

STILL_OUT = "select tour_id from public.ia_phrase_sortie where a_retirer_le is null and person_id is not null"
RETIRE = "select tour_id from private.ia_retire_les_phrases()"


def main(argv: Sequence[str], environ: Mapping[str, str], say: Say = print) -> int:
    parser = argparse.ArgumentParser(prog="ia_efface_les_retours.py", description=__doc__.splitlines()[0])
    parser.add_argument("--applique", action="store_true", help="efface du dossier (à blanc sinon)")
    arguments = parser.parse_args(argv)
    private_set = open_private_set(environ, say)
    if private_set is None:
        return 2

    def erase(connection: psycopg.Connection[TupleRow]) -> int:
        query = RETIRE if arguments.applique else STILL_OUT
        kept = [turn for (turn,) in connection.execute(query).fetchall()]
        try:
            removal = private_set.removal(kept)
            say(f"{len(removal.files)} phrase(s) et {removal.removed_cases} cas à retirer du jeu privé.")
            if not arguments.applique:
                dry_run(say)
                return 0
            private_set.remove(removal)
        except OSError as error:
            connection.rollback()
            say(f"Le dossier a refusé l'effacement ({type(error).__name__}) : le registre n'oublie rien.")
            return 2
        say("Fait : le dossier et le registre sont à jour.")
        return 0

    return run(environ, say, erase)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
