#!/usr/bin/env python3
"""Désigne le compte du propriétaire, le seul que les fonctions `private.owner_*` (0306) acceptent.

Usage (la chaîne d'administration ne se lit que dans l'environnement, jamais en argument ni à l'écran) :
    DESIGNE_DSN=postgresql://postgres:...@.../postgres uv run python ops/designe_le_proprietaire.py <uuid>

`private.proprietaire` n'a de droit pour personne : seul le propriétaire de la base (`postgres`) l'écrit. Une
nouvelle désignation remplace l'ancienne. Le compte doit exister dans Auth ; effacé, sa désignation part.
Codes de sortie : 0 désigné ; 1 aucun compte Auth avec cet UUID ; 2 erreur d'utilisation ou de la base.
"""

import os
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence

import psycopg
from psycopg import errors
from signalements import FORME_DE_L_IDENTIFIANT, Connexion

VARIABLE_DSN = "DESIGNE_DSN"
DESIGNE = (
    "insert into private.proprietaire (person_id) values (%s)"
    " on conflict (singleton) do update set person_id = excluded.person_id, designated_at = now()"
)


def connecte(dsn: str) -> Connexion:
    return psycopg.connect(dsn, connect_timeout=10, application_name="ops-designe-le-proprietaire")


def main(
    argv: Sequence[str], environ: Mapping[str, str], ouvre: Callable[[str], Connexion] = connecte
) -> int:
    if len(argv) != 1 or not FORME_DE_L_IDENTIFIANT.fullmatch(argv[0]):
        print("Usage : designe_le_proprietaire.py <UUID du compte Auth>", file=sys.stderr)
        return 2
    dsn = environ.get(VARIABLE_DSN, "")
    if not dsn:
        print(f"Il faut {VARIABLE_DSN} (rôle postgres) dans l'environnement.", file=sys.stderr)
        return 2
    # Jamais le message d'une erreur de psycopg : il peut citer la chaîne de connexion, mot de passe compris.
    try:
        with ouvre(dsn) as cx:
            cx.execute(DESIGNE, (uuid.UUID(argv[0]),))
    except errors.ForeignKeyViolation:
        print("Aucun compte Auth avec cet UUID : rien n'a changé.", file=sys.stderr)
        return 1
    except psycopg.Error as erreur:
        print(f"Erreur de la base (code {erreur.sqlstate or 'inconnu'}).", file=sys.stderr)
        return 2
    print("Propriétaire désigné.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
