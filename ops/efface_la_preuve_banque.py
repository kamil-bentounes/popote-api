#!/usr/bin/env python3
"""Efface la preuve réelle de la banque sur l'essai (plan Budget, K9), dans l'ordre du plan.

Usage (le DSN et le secret ne se lisent que dans l'environnement, jamais en argument ni à l'écran) :
    POPOTE_PREUVE_DSN=postgresql://postgres...@.../postgres POPOTE_INTERNAL_SECRET=... ESSAI_REF=... \\
        uv run python ops/efface_la_preuve_banque.py https://<API de l'essai> <foyer> \\
        [--a-blanc] [--archives JOUR]

1. Plus aucun accès ouvert dans le foyer : chaque consentement est débranché dans l'appli, ce qui coupe
   l'accès, efface le brut et met la session dans la file de fermeture.
2. Chaque session de la file est fermée : celles du foyer, et celles qu'aucune connexion ne relie plus à un
   foyer (une candidate abandonnée, purgée). Sinon : `ops/lit_le_budget.py` passe la file, puis relancer.
3. La banque confirme chaque fermeture (`POST /internal/budget/closure-checks` : seul le conteneur tient la
   clé du coffre). Tant qu'une seule ne l'est pas, rien n'est effacé.
4. `public.budget_efface_le_foyer_d_essai`, par le rôle de service, sur ce seul foyer : l'historique validé,
   les soldes, les comptes, les demandes.
5. Ce qui reste, table par table, en nombres : zéro exigé pour les données lues, résidus permis et leur délai.
6. `--archives JOUR` : supprime du seau de l'essai les sauvegardes de ce jour UTC (`essai/popote-JOUR*`),
   quand l'effacement a fini après la sauvegarde de 02:30 UTC. Lit S3_BUCKET, S3_ACCESS_KEY, S3_SECRET_KEY
   (et S3_ENDPOINT, S3_REGION), comme `ops/sauvegarde/sauvegarde.sh`.
Restent au propriétaire (geste G7) : les secrets de la preuve du conteneur de l'essai et « Unlink » du compte
dans le Control Panel d'Enable Banking.

`--a-blanc` lit et vérifie (la base, puis la banque, sans rien y écrire) et n'efface rien. La base est l'essai
(ESSAI_REF) ou un hôte local ; la prod est refusée en dur. Aucune valeur lue n'est affichée : des nombres.
Codes de sortie : 0 effacé (ou à blanc sans obstacle) ; 1 pas encore (accès ouvert, fermeture à faire ou non
confirmée, reste) ; 2 erreur d'utilisation, garde-fou, réponse inattendue ou erreur de la base.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import date
from typing import Any, Protocol
from uuid import UUID

import psycopg
from aligne_droits import AlignmentError, check_target_dsn, check_target_dsn_allowed
from traite_les_departs import Transmission, adresse_permise, envoie

from popote_api.config import LONGUEUR_MINIMALE_DU_SECRET
from popote_api.security import signature

VARIABLE_DSN = "POPOTE_PREUVE_DSN"
VARIABLE_SECRET = "POPOTE_INTERNAL_SECRET"  # noqa: S105  # le nom de la variable
VARIABLE_REF = "ESSAI_REF"
CHEMIN = "/internal/budget/closure-checks"
FERMETURES_PAR_APPEL = 20  # la limite de la route
ISSUES = ("closed", "open", "unverified", "unchecked")
DOIVENT_ETRE_VIDES = (
    "budget_operation",
    "budget_balance",
    "budget_bank_account",
    "budget_bank_secret",
    "budget_bank_authorization",
    "budget_bank_read.cursor_enc",
)
RESIDUS_PERMIS = {
    "budget_bank_connection": "révoquées, sans secret : partent avec le foyer d'essai",
    "budget_bank_closure": "faites : purgées à purge_at, 7 jours au plus",
    "budget_bank_read": "des nombres : 30 jours",
    "budget_month_total": "des totaux sans libellé : 12 mois",
    "push_outbox": "sans contenu",
}
VARIABLES_S3 = ("S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY")
POINT_D_ACCES_S3 = "https://s3.fr-par.scw.cloud"
RAPPEL_G7 = (
    "Reste le geste G7 du propriétaire : retirer du conteneur de l'essai les secrets de la preuve,"
    " puis « Unlink » du compte dans le Control Panel d'Enable Banking (docs/exploitation.md)."
)

ACCES_OUVERTS = """
select count(*) from public.budget_bank_connection c
 where c.household_id = %(foyer)s
   and (c.state in ('choosing_account', 'reading', 'connected', 'unreachable')
        or exists (select 1 from public.budget_bank_secret s where s.connection_id = c.id))
"""
# Celles du foyer, et celles qu'aucune connexion ne relie plus à un foyer : rien ne dit qu'elles n'en
# viennent pas.
FERMETURES = """
select f.id, f.done_at is not null
  from public.budget_bank_closure f
 where f.purge_at > public.maintenant()
   and (exists (select 1 from public.budget_bank_connection c
                 where c.household_id = %(foyer)s and f.aad = 'budget_bank_secret|session|' || c.id::text)
        or not exists (select 1 from public.budget_bank_connection c
                        where f.aad = 'budget_bank_secret|session|' || c.id::text))
 order by f.id
"""
EFFACE = "select public.budget_efface_le_foyer_d_essai(%(foyer)s)"
RESTES = """
select
  (select count(*) from public.budget_operation where household_id = %(foyer)s),
  (select count(*) from public.budget_balance b
     join public.budget_bank_account a on a.id = b.account_id
     join public.budget_bank_connection c on c.id = a.connection_id where c.household_id = %(foyer)s),
  (select count(*) from public.budget_bank_account a
     join public.budget_bank_connection c on c.id = a.connection_id where c.household_id = %(foyer)s),
  (select count(*) from public.budget_bank_secret s
     join public.budget_bank_connection c on c.id = s.connection_id where c.household_id = %(foyer)s),
  (select count(*) from public.budget_bank_authorization where household_id = %(foyer)s),
  (select count(*) from public.budget_bank_read r
     join public.budget_bank_connection c on c.id = r.connection_id
    where c.household_id = %(foyer)s and r.cursor_enc is not null),
  (select count(*) from public.budget_bank_connection where household_id = %(foyer)s),
  (select count(*) from public.budget_bank_closure f
     join public.budget_bank_connection c on f.aad = 'budget_bank_secret|session|' || c.id::text
    where c.household_id = %(foyer)s),
  (select count(*) from public.budget_bank_read r
     join public.budget_bank_connection c on c.id = r.connection_id where c.household_id = %(foyer)s),
  (select count(*) from public.budget_month_total where household_id = %(foyer)s),
  (select count(*) from public.push_outbox o
     join public.user_profile p on p.id = o.person_id
    where p.household_id = %(foyer)s and o.kind like 'budget%%')
"""


class BaseDeLEssai(Protocol):
    def acces_ouverts(self, foyer: UUID) -> int: ...
    def fermetures(self, foyer: UUID) -> list[tuple[UUID, bool]]: ...
    def efface(self, foyer: UUID) -> dict[str, Any]: ...
    def restes(self, foyer: UUID) -> dict[str, int]: ...


class BasePsycopg:
    def __init__(self, connexion: psycopg.Connection[tuple[Any, ...]]) -> None:
        self._cx = connexion

    def acces_ouverts(self, foyer: UUID) -> int:
        ligne = self._cx.execute(ACCES_OUVERTS, {"foyer": foyer}).fetchone()
        return int(ligne[0]) if ligne else 0

    def fermetures(self, foyer: UUID) -> list[tuple[UUID, bool]]:
        return [(UUID(str(i)), bool(faite)) for i, faite in self._cx.execute(FERMETURES, {"foyer": foyer})]

    def efface(self, foyer: UUID) -> dict[str, Any]:
        # La fonction n'est qu'au rôle de service : le plan l'exige, et rien d'autre ne passe par ce rôle.
        with self._cx.transaction():
            self._cx.execute("set local role service_role")
            ligne = self._cx.execute(EFFACE, {"foyer": foyer}).fetchone()
        resultat: dict[str, Any] = ligne[0] if ligne else {}
        return resultat

    def restes(self, foyer: UUID) -> dict[str, int]:
        ligne = self._cx.execute(RESTES, {"foyer": foyer}).fetchone()
        assert ligne is not None  # noqa: S101  # un `select` sans `from` rend toujours une ligne
        return dict(zip((*DOIVENT_ETRE_VIDES, *RESIDUS_PERMIS), map(int, ligne), strict=True))


@contextmanager
def ouvre_l_essai(dsn: str) -> Iterator[BaseDeLEssai]:
    with psycopg.connect(
        dsn, autocommit=True, connect_timeout=10, application_name="ops-efface-la-preuve-banque"
    ) as connexion:
        yield BasePsycopg(connexion)


Ouverture = Callable[[str], AbstractContextManager[BaseDeLEssai]]
Lancement = Callable[[Sequence[str], Mapping[str, str]], tuple[int, str]]


def lance(commande: Sequence[str], environ: Mapping[str, str]) -> tuple[int, str]:
    fini = subprocess.run(  # noqa: S603  # commande fixe, aucune entrée de shell
        list(commande), env=dict(environ), capture_output=True, text=True, timeout=60, check=False
    )
    return fini.returncode, fini.stdout


def garde_le_dsn(dsn: str, ref_de_l_essai: str) -> str | None:
    """Le motif du refus, ou `None` : l'essai (ESSAI_REF) ou un hôte local, jamais la prod."""
    try:
        check_target_dsn(dsn)
        check_target_dsn_allowed(dsn, {ref_de_l_essai} if ref_de_l_essai else set())
    except AlignmentError as erreur:
        return str(erreur)
    return None


def jour_utc(texte: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", texte):
        raise argparse.ArgumentTypeError("un jour AAAA-MM-JJ")
    date.fromisoformat(texte)
    return texte


def arguments(argv: Sequence[str]) -> argparse.Namespace | None:
    lecteur = argparse.ArgumentParser(prog="efface_la_preuve_banque.py", exit_on_error=False, add_help=False)
    lecteur.add_argument("adresse")
    lecteur.add_argument("foyer", type=UUID)
    lecteur.add_argument("--a-blanc", action="store_true")
    lecteur.add_argument("--archives", type=jour_utc)
    try:
        lus, reste = lecteur.parse_known_args(argv)
    except (argparse.ArgumentError, ValueError):
        return None
    return None if reste or not adresse_permise(lus.adresse) else lus


def verifie_les_fermetures(
    adresse: str, secret: str, instant: int, fermetures: Sequence[UUID], transmet: Transmission
) -> dict[str, int] | None:
    """La somme des issues rendues par la route, par lots ; `None` si une réponse n'a pas leur forme."""
    total = dict.fromkeys(ISSUES, 0)
    for debut in range(0, len(fermetures), FERMETURES_PAR_APPEL):
        lot = [str(f) for f in fermetures[debut : debut + FERMETURES_PAR_APPEL]]
        corps = json.dumps({"closures": lot}, separators=(",", ":")).encode()
        en_tetes = {
            signature.EN_TETE: signature.signe(secret.encode(), "POST", CHEMIN.encode(), corps, instant),
            "Content-Type": "application/json",
        }
        statut, reponse = transmet(adresse.rstrip("/") + CHEMIN, en_tetes, corps)
        try:
            issues = json.loads(reponse) if statut == 200 else None
            nombres = {cle: issues[cle] for cle in ISSUES} if isinstance(issues, dict) else None
        except (ValueError, KeyError):
            nombres = None
        if nombres is None or not all(type(n) is int for n in nombres.values()):
            print(f"Réponse inattendue de la vérification (statut {statut}).", file=sys.stderr)
            return None
        for cle, nombre in nombres.items():
            total[cle] += nombre
    return total


def efface_les_archives(jour: str, environ: Mapping[str, str], lancement: Lancement) -> int:
    # Les clés passent par l'environnement d'`aws`, jamais en argument (liste des processus).
    pour_aws = {
        "PATH": environ.get("PATH", "/usr/bin:/bin"),
        "HOME": environ.get("HOME", "/tmp"),  # noqa: S108  # le cache d'`aws`, rien d'autre
        "AWS_ACCESS_KEY_ID": environ["S3_ACCESS_KEY"],
        "AWS_SECRET_ACCESS_KEY": environ["S3_SECRET_KEY"],
        "AWS_DEFAULT_REGION": environ.get("S3_REGION", "fr-par"),
        "AWS_REQUEST_CHECKSUM_CALCULATION": "when_required",
        "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_required",
    }
    seau = ["--bucket", environ["S3_BUCKET"], "--endpoint-url", environ.get("S3_ENDPOINT", POINT_D_ACCES_S3)]
    prefixe = f"essai/popote-{jour}"

    def liste() -> list[str] | None:
        """Les clés du jour, ou `None` si la liste échoue ou porte une clé hors du préfixe."""
        requete = ["--prefix", prefixe, "--query", "Contents[].Key", "--output", "json"]
        code, sortie = lancement(["aws", "s3api", "list-objects-v2", *seau, *requete], pour_aws)
        try:
            cles = json.loads(sortie) if code == 0 else None
        except ValueError:
            cles = None
        if code == 0 and sortie.strip() == "null":
            return []  # aucun objet sous le préfixe
        if not isinstance(cles, list) or not all(
            isinstance(c, str) and c.startswith(prefixe) and c.endswith(".tar.age") for c in cles
        ):
            print(f"La liste des archives de l'essai a échoué (code {code}).", file=sys.stderr)
            return None
        return cles

    cles = liste()
    if cles is None:
        return 2
    for cle in cles:
        code, _ = lancement(["aws", "s3api", "delete-object", *seau, "--key", cle], pour_aws)
        if code != 0:
            print(f"La suppression d'une archive de l'essai a échoué (code {code}).", file=sys.stderr)
            return 2
    restantes = liste()
    if restantes is None:
        return 2
    if restantes:
        print(f"{len(restantes)} archive(s) de l'essai du {jour} restent dans le seau.", file=sys.stderr)
        return 1
    print(f"Archives de l'essai du {jour} supprimées : {len(cles)}.")
    return 0


def efface(
    base: BaseDeLEssai,
    lus: argparse.Namespace,
    secret: str,
    instant: int,
    transmet: Transmission,
) -> int:
    ouverts = base.acces_ouverts(lus.foyer)
    if ouverts:
        print(
            f"{ouverts} accès encore ouvert(s) dans le foyer : les débrancher dans l'appli, puis relancer.",
            file=sys.stderr,
        )
        return 1
    fermetures = base.fermetures(lus.foyer)
    a_faire = sum(1 for _, faite in fermetures if not faite)
    if a_faire:
        print(
            f"{a_faire} session(s) pas encore fermée(s) chez la banque :"
            " ops/lit_le_budget.py <adresse de l'API>, puis relancer.",
            file=sys.stderr,
        )
        return 1
    issues = verifie_les_fermetures(lus.adresse, secret, instant, [f for f, _ in fermetures], transmet)
    if issues is None:
        return 2
    print(
        f"Fermetures confirmées par la banque : {issues['closed']} sur {len(fermetures)}"
        f" (ouvertes : {issues['open']}, non vérifiées : {issues['unverified']},"
        f" non lues faute de temps : {issues['unchecked']})."
    )
    if issues["closed"] != len(fermetures):
        print("Rien n'est effacé tant que chaque fermeture n'est pas confirmée.", file=sys.stderr)
        return 1
    if lus.a_blanc:
        print("À blanc : rien n'est effacé, aucune archive n'est touchée.")
        return 0

    resultat = base.efface(lus.foyer)
    if resultat.get("status") != "ok":
        print(f"Effacement refusé par la base : {resultat.get('status')}.", file=sys.stderr)
        return 1
    print(
        f"Effacés : {resultat['operations']} opération(s), {resultat['balances']} solde(s),"
        f" {resultat['accounts']} compte(s), {resultat['authorizations']} demande(s)."
    )
    restes = base.restes(lus.foyer)
    for table in DOIVENT_ETRE_VIDES:
        print(f"  {table} : {restes[table]} (zéro exigé)")
    for table, delai in RESIDUS_PERMIS.items():
        print(f"  {table} : {restes[table]} ({delai})")
    non_vides = [table for table in DOIVENT_ETRE_VIDES if restes[table]]
    if non_vides:
        print(f"Il reste des données lues : {', '.join(non_vides)}.", file=sys.stderr)
        return 1
    return 0


def main(
    argv: Sequence[str],
    environ: Mapping[str, str],
    instant: int,
    ouvre: Ouverture = ouvre_l_essai,
    transmet: Transmission = envoie,
    lancement: Lancement = lance,
) -> int:
    lus = arguments(argv)
    if lus is None:
        print(
            "Usage : efface_la_preuve_banque.py <adresse de l'API en https (http seulement en local)>"
            " <UUID du foyer d'essai> [--a-blanc] [--archives AAAA-MM-JJ]",
            file=sys.stderr,
        )
        return 2
    secret = environ.get(VARIABLE_SECRET, "")
    if len(secret) < LONGUEUR_MINIMALE_DU_SECRET or not secret.isascii():
        print(
            "La variable du secret interne est absente ou invalide (32 caractères ASCII au moins).",
            file=sys.stderr,
        )
        return 2
    manquantes = [variable for variable in VARIABLES_S3 if lus.archives and not environ.get(variable)]
    if manquantes:
        print(f"Il faut {', '.join(manquantes)} dans l'environnement pour --archives.", file=sys.stderr)
        return 2
    dsn = environ.get(VARIABLE_DSN, "")
    refus = garde_le_dsn(dsn, environ.get(VARIABLE_REF, ""))
    if refus is not None:
        print(f"{VARIABLE_DSN} refusé : {refus}.", file=sys.stderr)
        return 2
    # Jamais le message d'une erreur de psycopg : il peut citer la chaîne de connexion, mot de passe compris.
    try:
        with ouvre(dsn) as base:
            code = efface(base, lus, secret, instant, transmet)
    except psycopg.Error as erreur:
        print(f"Erreur de la base (code {erreur.sqlstate or 'inconnu'}).", file=sys.stderr)
        return 2
    if code != 0 or lus.a_blanc:
        return code
    if lus.archives:
        code = efface_les_archives(lus.archives, environ, lancement)
        if code != 0:
            return code
    print(RAPPEL_G7)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, int(time.time())))
