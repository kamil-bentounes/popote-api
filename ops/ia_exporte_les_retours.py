#!/usr/bin/env python3
"""Sort vers le jeu privé les phrases gardées avec l'accord, et les efface de la base (plan des évaluations de
l'IA, § 5.2, I14c).

Usage :
    POPOTE_ADMIN_DSN=... POPOTE_JEU_PRIVE_DIR=/chemin/hors/depot POPOTE_JEU_PRIVE_CLE=... \\
        uv run python ops/ia_exporte_les_retours.py [--applique]

Une seule transaction : les phrases quittent la base quand leurs fichiers sont écrits, et une écriture ratée
les y laisse toutes. Chaque fichier porte la cause, le nœud et le maillon, la phrase et la réponse déjà
masquées, le jour, et une référence HMAC de la personne : jamais son identité. Rien du contenu ne s'affiche.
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

BATCH = 200
WAITING = "select count(*) from public.ia_retour_phrase"
TAKE = (
    "select tour_id, person_id, cause, noeud, maillon, phrase, reponse, cree_le"
    " from private.ia_sort_les_phrases(%s)"
)


def main(argv: Sequence[str], environ: Mapping[str, str], say: Say = print) -> int:
    parser = argparse.ArgumentParser(prog="ia_exporte_les_retours.py", description=__doc__.splitlines()[0])
    parser.add_argument("--applique", action="store_true", help="sort les phrases (à blanc sinon)")
    arguments = parser.parse_args(argv)
    private_set = open_private_set(environ, say)
    if private_set is None:
        return 2

    def export(connection: psycopg.Connection[TupleRow]) -> int:
        if not arguments.applique:
            waiting = connection.execute(WAITING).fetchone()
            say(f"{waiting[0] if waiting else 0} phrase(s) gardée(s) à sortir.")
            dry_run(say)
            return 0
        written = 0
        try:
            while rows := connection.execute(TAKE, (BATCH,)).fetchall():
                for turn, person, cause, node, link, phrase, answer, noted in rows:
                    line = {
                        "personne": private_set.person_reference(person),
                        "cause": cause,
                        "noeud": node,
                        "maillon": link,
                        "phrase": phrase,
                        "reponse": answer,
                        "jour": noted.date().isoformat(),
                    }
                    private_set.write(turn, line)
                    written += 1
        except OSError as error:
            connection.rollback()
            say(f"Le dossier a refusé l'écriture ({type(error).__name__}) : les phrases restent en base.")
            return 2
        say(f"{written} phrase(s) sortie(s) vers le jeu privé et effacée(s) de la base.")
        return 0

    return run(environ, say, export)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
