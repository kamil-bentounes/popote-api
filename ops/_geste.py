"""Ce qu'ont en commun les gestes du propriétaire sur l'assistant : la base désignée par l'environnement, une
seule transaction, et aucun secret à l'écran.

La chaîne de connexion du compte administrateur de la base ne se lit que dans `POPOTE_ADMIN_DSN` ;
seul son hôte s'affiche. Une erreur de la base ne s'affiche que par son type : le message de libpq peut
contenir la chaîne.
"""

from collections.abc import Callable, Mapping

import psycopg
from psycopg import conninfo
from psycopg.rows import TupleRow

DSN_VARIABLE = "POPOTE_ADMIN_DSN"
CONNECT_TIMEOUT_S = 10

Say = Callable[[str], None]
Gesture = Callable[[psycopg.Connection[TupleRow]], int]


def run(environ: Mapping[str, str], say: Say, gesture: Gesture) -> int:
    """Le code de sortie du geste ; 2 si la base n'est pas désignée, injoignable ou refuse (rien d'écrit)."""
    dsn = environ.get(DSN_VARIABLE, "")
    try:
        host = conninfo.conninfo_to_dict(dsn).get("host") if dsn else None
    except psycopg.ProgrammingError:
        dsn = ""
    if not dsn:
        say(f"La variable {DSN_VARIABLE} est absente ou illisible : aucune base n'est désignée.")
        return 2
    say(f"Base : {host or 'socket locale'}.")
    try:
        with psycopg.connect(dsn, connect_timeout=CONNECT_TIMEOUT_S) as connection:
            # Une recharge attend au plus une réservation en cours ; au-delà, rien n'est écrit.
            connection.execute("set local lock_timeout = '5s'")
            return gesture(connection)
    except psycopg.Error as error:
        say(f"La base a refusé le geste ({type(error).__name__}) : rien n'a été écrit.")
        return 2


def dry_run(say: Say) -> None:
    say("À blanc : rien n'est écrit. Relancer avec --applique pour l'écrire.")
