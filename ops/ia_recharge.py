#!/usr/bin/env python3
"""Déclare le solde prépayé de la clé Gemini payante, celui qu'affiche la console de facturation.

Usage :
    POPOTE_ADMIN_DSN=... uv run python ops/ia_recharge.py --montant-usd 20 [--applique]

Après un `402` (le solde est à zéro et le payant fermé) ou une recharge chez Google : le montant remplace
le solde déclaré, rouvre le payant s'il est positif, et ouvre ou résout les alertes du solde.
À blanc par défaut.
Codes de sortie : 0 fait (ou dit ce qui serait fait), 2 erreur d'utilisation ou de la base (rien n'est écrit).
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation

import psycopg
from _geste import Say, dry_run, run
from psycopg.rows import TupleRow

MICROUSD_PER_USD = 1_000_000
MAXIMUM_USD = 100_000
READ = (
    "select (value ->> 'amount')::bigint from public.instance_setting where key = 'ia_solde_prepaye_microusd'"
)
RECHARGE = "select private.ia_recharge(%s)"


def microusd(text: str) -> int:
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"« {text} » n'est pas un montant") from None
    if not amount.is_finite() or not 0 <= amount <= MAXIMUM_USD:
        raise argparse.ArgumentTypeError(f"le montant va de 0 à {MAXIMUM_USD} $")
    scaled = amount * MICROUSD_PER_USD
    if scaled != scaled.to_integral_value():
        raise argparse.ArgumentTypeError("le montant se compte en micro-dollars entiers")
    return int(scaled)


def dollars(amount_microusd: int) -> str:
    return f"{Decimal(amount_microusd) / MICROUSD_PER_USD:.2f} $"


def main(argv: Sequence[str], environ: Mapping[str, str], say: Say = print) -> int:
    parser = argparse.ArgumentParser(prog="ia_recharge.py", description=__doc__.splitlines()[0])
    parser.add_argument("--montant-usd", type=microusd, required=True, help="le solde affiché par la console")
    parser.add_argument("--applique", action="store_true", help="écrit le solde (à blanc sinon)")
    arguments = parser.parse_args(argv)

    def recharge(connection: psycopg.Connection[TupleRow]) -> int:
        row = connection.execute(READ + (" for update" if arguments.applique else "")).fetchone()
        if row is None or row[0] is None:
            say("Le solde prépayé n'est pas déclaré dans cette base : rien n'est écrit.")
            return 2
        say(f"Solde déclaré : {dollars(row[0])} → {dollars(arguments.montant_usd)}.")
        if not arguments.applique:
            dry_run(say)
            return 0
        connection.execute(RECHARGE, (arguments.montant_usd,))
        say("Solde écrit ; ses alertes sont à jour.")
        return 0

    return run(environ, say, recharge)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
