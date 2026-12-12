#!/usr/bin/env python3
"""Lance la passe quotidienne des départs : rappels à J-7, effacements à l'échéance, Auth et file vidés.

Usage :
    POPOTE_INTERNAL_SECRET=... uv run python ops/traite_les_departs.py https://api.exemple.invalide

Appelle `POST /internal/departures/processing` signée, sans passer par le relais, avec le corps `{}`
que `pg_net` envoie. Le workflow `departs.yml` le lance chaque jour ; à la main : docs/exploitation.md.
Le secret ne se lit que dans l'environnement (jamais en argument : il finirait dans l'historique et la
liste des processus).
Codes de sortie : 0 rien en retard ; 1 des comptes échus, des comptes restants ou des mails abandonnés
(le bilan dit lesquels) ; 2 erreur d'utilisation ou réponse inattendue (un statut autre que 200 compris).
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence

from popote_api.config import LONGUEUR_MINIMALE_DU_SECRET
from popote_api.security import signature

VARIABLE = "POPOTE_INTERNAL_SECRET"
CHEMIN = "/internal/departures/processing"
CORPS = b"{}"
HOTES_LOCAUX = ("localhost", "127.0.0.1")
DELAI_S = 60  # la route répond en moins de 25 s
NOMBRES = ("reminders_sent", "accounts_erased", "remaining", "abandoned", "dropped", "due")

Transmission = Callable[[str, Mapping[str, str], bytes], tuple[int, bytes]]


class _SansRedirection(urllib.request.HTTPRedirectHandler):
    """Une redirection emporterait l'en-tête signé vers une autre adresse : le `3xx` reste une réponse."""

    def redirect_request(self, *_: object) -> None:
        return None


def envoie(url: str, en_tetes: Mapping[str, str], corps: bytes) -> tuple[int, bytes]:
    requete = urllib.request.Request(  # noqa: S310  # l'adresse est donnée par la personne d'exploitation
        url, data=corps, method="POST", headers=dict(en_tetes)
    )
    try:
        with urllib.request.build_opener(_SansRedirection()).open(requete, timeout=DELAI_S) as reponse:
            return reponse.status, reponse.read(4096)
    except urllib.error.HTTPError as erreur:
        return erreur.code, b""
    except urllib.error.URLError:
        return 0, b""


def lit_le_bilan(corps: bytes) -> tuple[dict[str, int], bool] | None:
    """Les nombres et le drapeau ; `None` si la réponse n'a pas exactement leur forme."""
    try:
        bilan = json.loads(corps)
        nombres = {cle: bilan[cle] for cle in NOMBRES}
        arme = bilan["armed"]
    except (ValueError, KeyError, TypeError):
        return None
    if not all(type(valeur) is int for valeur in nombres.values()) or type(arme) is not bool:
        return None
    return nombres, arme


def retards(nombres: Mapping[str, int], arme: bool) -> list[str]:
    """Ce qui doit faire échouer la passe. `dropped` n'y est pas : ces mails n'avaient personne à prévenir."""
    alertes = []
    if nombres["due"]:
        cause = "l'effacement est désarmé" if not arme else "ils n'ont pas pu être effacés"
        alertes.append(f"{nombres['due']} compte(s) échu(s) existent encore : {cause}.")
    if nombres["remaining"]:
        alertes.append(
            f"{nombres['remaining']} compte(s) restent à traiter"
            " (Auth en panne, délai atteint ou plus de 20 par passe)."
        )
    if nombres["abandoned"]:
        alertes.append(f"{nombres['abandoned']} mail(s) abandonné(s) à remettre en file.")
    return alertes


def adresse_permise(adresse: str) -> bool:
    """`https`, ou `http` vers la machine locale ; sans requête ni ancre, que le chemin ajouté suivrait."""
    try:
        morceaux = urllib.parse.urlsplit(adresse)
        hote = morceaux.hostname
        morceaux.port  # noqa: B018  # lève sur un port invalide
    except ValueError:
        return False
    if not hote or "?" in adresse or "#" in adresse:
        return False
    return morceaux.scheme == "https" or (morceaux.scheme == "http" and hote in HOTES_LOCAUX)


def main(
    argv: Sequence[str], environ: Mapping[str, str], instant: int, transmet: Transmission = envoie
) -> int:
    if len(argv) != 1 or not adresse_permise(argv[0]):
        print(
            "Usage : traite_les_departs.py <adresse de l'API en https (http seulement en local)>",
            file=sys.stderr,
        )
        return 2
    secret = environ.get(VARIABLE, "")
    if len(secret) < LONGUEUR_MINIMALE_DU_SECRET or not secret.isascii():
        print(
            "La variable du secret interne est absente ou invalide (32 caractères ASCII au moins).",
            file=sys.stderr,
        )
        return 2
    en_tetes = {
        signature.EN_TETE: signature.signe(secret.encode(), "POST", CHEMIN.encode(), CORPS, instant),
        "Content-Type": "application/json",
    }
    statut, corps = transmet(argv[0].rstrip("/") + CHEMIN, en_tetes, CORPS)
    lu = lit_le_bilan(corps) if statut == 200 else None
    if lu is None:
        print(f"Réponse inattendue (statut {statut}).", file=sys.stderr)
        return 2
    nombres, arme = lu
    print(
        f"Rappels mis en file : {nombres['reminders_sent']} ;"
        f" comptes effacés : {nombres['accounts_erased']} ;"
        f" restants : {nombres['remaining']} ; échus : {nombres['due']} ;"
        f" mails abandonnés : {nombres['abandoned']}, écartés : {nombres['dropped']} ;"
        f" effacement {'armé' if arme else 'désarmé'}."
    )
    alertes = retards(nombres, arme)
    for alerte in alertes:
        print(alerte, file=sys.stderr)
    return 1 if alertes else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, int(time.time())))
