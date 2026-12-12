#!/usr/bin/env python3
"""Reprend l'ancien budget de chaque foyer dans le brouillon du budget neuf, à la bascule (C13, décision D13).

Usage :
    POPOTE_REPRISE_DSN=... uv run python ops/reprend_l_ancien_budget.py [--a-blanc] [--foyer <uuid>]

Pour chaque foyer qui a un ancien budget (un revenu, une règle de partage ou une charge non archivée),
appelle `public.budget_reprend_l_ancien` au nom de son premier membre, dans une transaction par foyer : un
foyer en échec (verrou, délai) n'empêche pas les autres d'être repris, ce qui est repris l'est en entier, et
relancer le script reprend ce qui manque sans rien doubler. Un foyer dont le budget est déjà posé est écarté.
`--a-blanc` joue tout puis annule chaque transaction : les nombres sont ceux d'une vraie reprise, rien n'est
écrit. `--foyer` borne la reprise à un foyer (un premier essai).
La chaîne de connexion ne se lit que dans l'environnement (jamais en argument : elle finirait dans
l'historique) et n'est jamais affichée. Le bilan ne porte que des nombres, jamais un libellé ni un montant.
Codes de sortie : 0 reprise faite (ou jouée à blanc) ; 1 un foyer au moins en échec ; 2 erreur d'utilisation
ou de connexion.
"""

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from uuid import UUID

import psycopg

VARIABLE = "POPOTE_REPRISE_DSN"
DELAI_DE_CONNEXION_S = 10
NOMBRES = (
    "incomes",
    "share_rule",
    "shared_charges",
    "seat_charges",
    "missing_due_months",
    "already_there",
    "skipped",
)
LIT_LES_FOYERS = """
    select h.id,
           (select p.id from public.user_profile p
             where p.household_id = h.id order by p.created_at, p.id limit 1)
      from public.household h
     where (%(foyer)s::uuid is null or h.id = %(foyer)s::uuid)
       and (exists (select 1 from public.revenu r where r.household_id = h.id)
            or exists (select 1 from public.regle_partage r where r.household_id = h.id)
            or exists (select 1 from public.charge c where c.household_id = h.id and c.archive_le is null))
     order by h.id
"""
REPREND = "select public.budget_reprend_l_ancien()"


def lit_les_arguments(argv: Sequence[str]) -> argparse.Namespace | None:
    parser = argparse.ArgumentParser(
        prog="reprend_l_ancien_budget.py", description="Reprend l'ancien budget en brouillon, à la bascule."
    )
    parser.add_argument(
        "--a-blanc", action="store_true", help="joue la reprise puis l'annule : rien n'est écrit"
    )
    parser.add_argument("--foyer", type=UUID, help="ne reprend que ce foyer")
    try:
        return parser.parse_args(argv)
    except SystemExit:
        return None


def reprend(
    connexion: psycopg.Connection[tuple[object, ...]], foyer: UUID | None, a_blanc: bool
) -> Counter[str]:
    """Reprend chaque foyer dans sa transaction ; rend les nombres additionnés et le compte des foyers."""
    bilan: Counter[str] = Counter()
    for _, membre in connexion.execute(LIT_LES_FOYERS, {"foyer": foyer}).fetchall():
        if membre is None:
            continue
        try:
            with connexion.transaction(force_rollback=a_blanc):
                connexion.execute("set local lock_timeout = '3s'")
                connexion.execute("set local statement_timeout = '30s'")
                connexion.execute(
                    "select set_config('request.jwt.claims', %s, true)",
                    (json.dumps({"sub": str(membre), "role": "authenticated"}),),
                )
                ligne = connexion.execute(REPREND).fetchone()
        except (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable):
            bilan["echecs"] += 1
            continue
        resultat = ligne[0] if ligne else None
        if not isinstance(resultat, dict) or resultat.get("status") != "ok":
            bilan["ecartes"] += 1
            continue
        bilan["repris"] += 1
        bilan.update({cle: int(resultat[cle]) for cle in NOMBRES})
    return bilan


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    arguments = lit_les_arguments(argv)
    chaine = environ.get(VARIABLE, "")
    if arguments is None or not chaine:
        print(
            f"Usage : {VARIABLE}=... reprend_l_ancien_budget.py [--a-blanc] [--foyer <uuid>]", file=sys.stderr
        )
        return 2
    try:
        with psycopg.connect(
            chaine, connect_timeout=DELAI_DE_CONNEXION_S, autocommit=True, prepare_threshold=None
        ) as connexion:
            bilan = reprend(connexion, arguments.foyer, arguments.a_blanc)
    except psycopg.Error as erreur:
        # Le message de psycopg peut citer l'hôte ou l'utilisateur de la chaîne : seule sa classe est dite.
        print(f"Échec de la reprise ({type(erreur).__name__}).", file=sys.stderr)
        return 2
    if arguments.a_blanc:
        print("À blanc : rien n'est écrit.")
    print(
        f"Foyers repris : {bilan['repris']} ; écartés (budget déjà posé) : {bilan['ecartes']} ;"
        f" en échec : {bilan['echecs']}."
    )
    print(
        f"Revenus : {bilan['incomes']} ; règles de partage : {bilan['share_rule']} ;"
        f" charges à deux : {bilan['shared_charges']} ; charges à soi : {bilan['seat_charges']} ;"
        f" échéances à demander : {bilan['missing_due_months']} ; déjà là : {bilan['already_there']} ;"
        f" écartées : {bilan['skipped']}."
    )
    return 1 if bilan["echecs"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
