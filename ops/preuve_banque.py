#!/usr/bin/env python3
"""Relève la preuve de la banque sur l'essai (plan Budget, K9) : des nombres et des noms d'énumération.

Usage (le DSN et le secret ne se lisent que dans l'environnement, jamais en argument ni à l'écran) :
    POPOTE_PREUVE_DSN=postgresql://postgres...@.../postgres ESSAI_REF=... \\
        uv run python ops/preuve_banque.py --bac-a-sable|--reel <foyer> [--a-blanc] [--n15] \\
        [--passe https://<API de l'essai>]   (avec POPOTE_INTERNAL_SECRET)

Se lance après le parcours dans l'appli (accord, choix des comptes, première lecture, lectures du soir),
avant l'effacement (`ops/efface_la_preuve_banque.py`). Lit, dans une transaction en lecture seule, ce que les
lectures du foyer ont laissé : leurs issues et leur durée (p50, p95), les en-têtes `Psu-*` exigés (N3), les
types de solde (N4), les pages (N5), les opérations sans date (N6), si le joint a été lu (N8), les requêtes
sans la personne jusqu'au premier `429` (N13).
`--passe` lance d'abord une passe des lectures planifiées signée, comme le réveil, et la chronomètre : sur un
conteneur endormi, c'est le démarrage à froid ; plus de 18 s fait échouer la preuve (C5).
`--n15` demande, sans écho, le nom du compte destinataire tel que la banque l'écrit, et compte en base les
débits des comptes perso qui ressemblent à un virement (`VIR`, `VIREMENT`) et ceux dont le libellé le
contient. Le nom ne s'affiche ni ne s'écrit.
Le relevé s'écrit entre les repères `preuve:<mode>` de docs/preuves-banque.md, sauf `--a-blanc` qui l'affiche
seulement. La base est l'essai (ESSAI_REF) ou un hôte local ; la prod est refusée en dur.
Codes de sortie : 0 relevé ; 1 rien à relever ou passe trop lente ; 2 erreur d'utilisation, garde-fou, réponse
inattendue, valeur refusée ou erreur de la base.
"""

import argparse
import getpass
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import psycopg
from banque_essai import EssaiError, Releve, ecrit_la_section
from efface_la_preuve_banque import VARIABLE_DSN, VARIABLE_REF, VARIABLE_SECRET, garde_le_dsn
from lit_le_budget import appelle_la_passe, lit_le_bilan
from psycopg.rows import dict_row
from traite_les_departs import Transmission, adresse_permise, envoie

from popote_api.config import LONGUEUR_MINIMALE_DU_SECRET

DOCUMENT = Path(__file__).resolve().parents[1] / "docs" / "preuves-banque.md"
PLAGE = "<!-- preuve:{mode}:{bord} -->"
PASSE_MAX_MS = 18_000
LONGUEUR_MINIMALE_DU_NOM = 3
# L'inconnue du plan que chaque mesure éclaire, dans l'ordre du relevé.
INCONNUES = {
    "consentements_joints": "K9",
    "consentements_perso": "K9",
    "lectures_ok": "K9",
    "lectures_partial": "N5",
    "lectures_unreachable": "K9",
    "lectures_rate_limited": "N13",
    "lectures_lost_access": "K9",
    "lectures_failed": "K9",
    "lecture_p50_ms": "C5",
    "lecture_p95_ms": "C5",
    "en_tetes_psu_exiges": "N3",
    "types_de_solde": "N4",
    "pages_max": "N5",
    "operations_gardees": "N6",
    "operations_sans_date": "N6",
    "en_attente_max_par_lecture": "K9",
    "joint_lu": "N8",
    "requetes_sans_psu_max_par_lecture": "N13",
    "requetes_24h_jusqu_au_premier_429": "N13",
}

# Aucune ligne si le foyer n'a jamais eu de consentement. Une durée ne compte que les lectures abouties ;
# N13 somme les requêtes sans `Psu-*` des 24 heures qui finissent au premier `429` sans `Psu-*`.
MESURES = """
with c as (
  select id, account_use, required_psu_headers
    from public.budget_bank_connection where household_id = %(foyer)s
), r as (
  select l.connection_id, c.account_use, l.with_psu, l.started_at, l.finished_at, l.outcome, l.request_count,
         l.pages, l.pending_count
    from public.budget_bank_read l join c on c.id = l.connection_id
), d as (
  select extract(epoch from finished_at - started_at) * 1000 as ms from r where outcome in ('ok', 'partial')
), premier_429 as (
  select distinct on (connection_id) connection_id, started_at from r
   where outcome = 'rate_limited' and not with_psu order by connection_id, started_at
)
select
  (select count(*) from c where account_use = 'joint') as consentements_joints,
  (select count(*) from c where account_use = 'personal') as consentements_perso,
  (select count(*) from r where outcome = 'ok') as lectures_ok,
  (select count(*) from r where outcome = 'partial') as lectures_partial,
  (select count(*) from r where outcome = 'unreachable') as lectures_unreachable,
  (select count(*) from r where outcome = 'rate_limited') as lectures_rate_limited,
  (select count(*) from r where outcome = 'lost_access') as lectures_lost_access,
  (select count(*) from r where outcome = 'failed') as lectures_failed,
  (select round(percentile_cont(0.5) within group (order by ms))::int from d) as lecture_p50_ms,
  (select round(percentile_cont(0.95) within group (order by ms))::int from d) as lecture_p95_ms,
  (select coalesce(array_agg(distinct h order by h), '{}')
     from c cross join lateral unnest(c.required_psu_headers) h) as en_tetes_psu_exiges,
  (select coalesce(array_agg(distinct b.balance_kind order by b.balance_kind), '{}')
     from public.budget_balance b
     join public.budget_bank_account a on a.id = b.account_id
     join c on c.id = a.connection_id) as types_de_solde,
  (select coalesce(max(pages), 0) from r) as pages_max,
  (select count(*) from public.budget_operation where household_id = %(foyer)s) as operations_gardees,
  (select count(*) from public.budget_operation
    where household_id = %(foyer)s and undated) as operations_sans_date,
  (select coalesce(max(pending_count), 0) from r) as en_attente_max_par_lecture,
  exists (select 1 from r where account_use = 'joint' and outcome in ('ok', 'partial')) as joint_lu,
  (select coalesce(max(request_count), 0) from r where not with_psu) as requetes_sans_psu_max_par_lecture,
  (select max((select sum(p.request_count) from r p
                where p.connection_id = q.connection_id and not p.with_psu
                  and p.started_at between q.started_at - interval '24 hours' and q.started_at))
     from premier_429 q) as requetes_24h_jusqu_au_premier_429
 where exists (select 1 from c)
"""
# Un virement sortant se reconnaît au mot « VIR » ou « VIREMENT » (VIR SEPA, VIR INST) : une estimation.
N15 = """
select count(*) filter (where virement),
       count(*) filter (where virement and position(%(nom)s in upper(label)) > 0)
  from (select label, upper(label) ~ '(^|[^[:alpha:]])VIR(EMENT)?([^[:alpha:]]|$)' as virement
          from public.budget_operation
         where household_id = %(foyer)s and scope = 'personal' and amount_cents < 0) o
"""


class BaseDeLaPreuve(Protocol):
    def mesures(self, foyer: UUID) -> dict[str, Any] | None: ...
    def n15(self, foyer: UUID, nom: str) -> tuple[int, int]: ...


class BasePsycopg:
    def __init__(self, connexion: psycopg.Connection[tuple[Any, ...]]) -> None:
        self._cx = connexion

    def mesures(self, foyer: UUID) -> dict[str, Any] | None:
        with self._cx.cursor(row_factory=dict_row) as curseur:
            return curseur.execute(MESURES, {"foyer": foyer}).fetchone()

    def n15(self, foyer: UUID, nom: str) -> tuple[int, int]:
        ligne = self._cx.execute(N15, {"foyer": foyer, "nom": nom}).fetchone()
        assert ligne is not None  # noqa: S101  # un agrégat sans `group by` rend toujours une ligne
        return int(ligne[0]), int(ligne[1])


@contextmanager
def ouvre_la_preuve(dsn: str) -> Iterator[BaseDeLaPreuve]:
    with psycopg.connect(dsn, connect_timeout=10, application_name="ops-preuve-banque") as connexion:
        connexion.read_only = True
        yield BasePsycopg(connexion)


Ouverture = Callable[[str], AbstractContextManager[BaseDeLaPreuve]]


def releves_de(mesures: Mapping[str, Any]) -> list[Releve]:
    """Une ligne par mesure connue ; une mesure absente (nulle) n'est pas écrite, une inconnue est refusée."""
    return [
        Releve(INCONNUES[cle], cle, tuple(valeur) if isinstance(valeur, list) else valeur)
        for cle, valeur in mesures.items()
        if valeur is not None
    ]


def arguments(argv: Sequence[str]) -> argparse.Namespace | None:
    lecteur = argparse.ArgumentParser(prog="preuve_banque.py", exit_on_error=False, add_help=False)
    mode = lecteur.add_mutually_exclusive_group(required=True)
    mode.add_argument("--bac-a-sable", dest="mode", action="store_const", const="bac-a-sable")
    mode.add_argument("--reel", dest="mode", action="store_const", const="reel")
    lecteur.add_argument("foyer", type=UUID)
    lecteur.add_argument("--a-blanc", action="store_true")
    lecteur.add_argument("--n15", action="store_true")
    lecteur.add_argument("--passe")
    try:
        lus, reste = lecteur.parse_known_args(argv)
    except (argparse.ArgumentError, ValueError):
        return None
    if reste or (lus.passe is not None and not adresse_permise(lus.passe)):
        return None
    return lus


def chronometre_la_passe(
    adresse: str, secret: str, instant: int, transmet: Transmission, horloge: Callable[[], float]
) -> int | None:
    """La durée de la passe en millisecondes, ou `None` si la réponse n'est pas un bilan."""
    debut = horloge()
    statut, corps = appelle_la_passe(adresse, secret, instant, transmet)
    duree_ms = round((horloge() - debut) * 1000)
    if statut != 200 or lit_le_bilan(corps) is None:
        print(f"Réponse inattendue de la passe (statut {statut}).", file=sys.stderr)
        return None
    return duree_ms


def main(
    argv: Sequence[str],
    environ: Mapping[str, str],
    instant: int,
    ouvre: Ouverture = ouvre_la_preuve,
    transmet: Transmission = envoie,
    demande: Callable[[str], str] = getpass.getpass,
    horloge: Callable[[], float] = time.monotonic,
    document: Path = DOCUMENT,
) -> int:
    lus = arguments(argv)
    if lus is None:
        print(
            "Usage : preuve_banque.py --bac-a-sable|--reel <UUID du foyer d'essai> [--a-blanc] [--n15]"
            " [--passe <adresse de l'API en https (http seulement en local)>]",
            file=sys.stderr,
        )
        return 2
    secret = environ.get(VARIABLE_SECRET, "")
    if lus.passe is not None and (len(secret) < LONGUEUR_MINIMALE_DU_SECRET or not secret.isascii()):
        print(
            "--passe : la variable du secret interne est absente ou invalide (32 caractères ASCII au moins).",
            file=sys.stderr,
        )
        return 2
    dsn = environ.get(VARIABLE_DSN, "")
    refus = garde_le_dsn(dsn, environ.get(VARIABLE_REF, ""))
    if refus is not None:
        print(f"{VARIABLE_DSN} refusé : {refus}.", file=sys.stderr)
        return 2
    nom = ""
    if lus.n15:
        nom = demande("N15 : nom du compte destinataire, tel que la banque l'écrit (rien ne s'affiche) : ")
        nom = nom.strip().upper()
        if len(nom) < LONGUEUR_MINIMALE_DU_NOM:
            print(f"N15 : il faut un nom de {LONGUEUR_MINIMALE_DU_NOM} caractères au moins.", file=sys.stderr)
            return 2

    passe_ms = None
    if lus.passe is not None:
        passe_ms = chronometre_la_passe(lus.passe, secret, instant, transmet, horloge)
        if passe_ms is None:
            return 2
    # Jamais le message d'une erreur de psycopg : il peut citer la chaîne de connexion, mot de passe compris.
    try:
        with ouvre(dsn) as base:
            mesures = base.mesures(lus.foyer)
            virements = base.n15(lus.foyer, nom) if lus.n15 and mesures is not None else None
    except psycopg.Error as erreur:
        print(f"Erreur de la base (code {erreur.sqlstate or 'inconnu'}).", file=sys.stderr)
        return 2
    if mesures is None:
        print("Aucun consentement dans ce foyer : rien à relever.", file=sys.stderr)
        return 1

    try:
        releves = releves_de(mesures)
        if virements is not None:
            releves += [
                Releve("N15", "virements_sortants_perso", virements[0]),
                Releve("N15", "dont_nomment_le_joint", virements[1]),
            ]
        if passe_ms is not None:
            releves.append(Releve("C5", "passe_ms", passe_ms))
        for releve in releves:
            print(f"{releve.inconnue} {releve.cle} : {releve.rendu()}")
        if not lus.a_blanc:
            jour = datetime.fromtimestamp(instant, UTC).date()
            ecrit_la_section(document, lus.mode, releves, jour, plage=PLAGE)
    except EssaiError as erreur:
        print(f"Relevé refusé : {erreur}.", file=sys.stderr)
        return 2
    if passe_ms is not None and passe_ms > PASSE_MAX_MS:
        print(
            f"La passe a pris {passe_ms} ms : plus de 18 s, la lecture du soir ne tient pas.", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, int(time.time())))
