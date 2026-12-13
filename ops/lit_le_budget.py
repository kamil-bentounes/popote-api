#!/usr/bin/env python3
"""Lance la passe des lectures planifiées de la banque : les lectures dues, puis la file de fermeture.

Usage :
    POPOTE_INTERNAL_SECRET=... uv run python ops/lit_le_budget.py https://api.exemple.invalide

Appelle `POST /internal/budget/readings` signée, sans passer par le relais, avec le corps `{}` que `pg_net`
envoie. Le réveil `pg_cron` et le workflow `budget-lectures.yml` l'appellent seuls ; à la main :
docs/exploitation.md. Le secret ne se lit que dans l'environnement (jamais en argument : il finirait dans
l'historique et la liste des processus).
Codes de sortie : 0 rien en retard ; 1 réveil en panne, travail restant, consentement sans lecture depuis
48 h ou fermeture échouée (le message dit lequel) ; 2 erreur d'utilisation ou réponse inattendue (un statut
autre que 200 compris).
"""

import json
import os
import sys
import time
from collections.abc import Mapping, Sequence

from traite_les_departs import Transmission, adresse_permise, envoie

from popote_api.config import LONGUEUR_MINIMALE_DU_SECRET
from popote_api.security import signature

VARIABLE = "POPOTE_INTERNAL_SECRET"
CHEMIN = "/internal/budget/readings"
CORPS = b"{}"
NOMBRES = ("read", "failed", "rate_limited", "lost_access", "closed", "closure_failed", "remaining", "stale")


def lit_le_bilan(corps: bytes) -> tuple[dict[str, int], bool] | None:
    """Les nombres et `cron_alive` ; `None` si la réponse n'a pas exactement leur forme."""
    try:
        bilan = json.loads(corps)
        nombres = {cle: bilan[cle] for cle in NOMBRES}
        reveil_sain = bilan["cron_alive"]
    except (ValueError, KeyError, TypeError):
        return None
    if not all(type(valeur) is int for valeur in nombres.values()) or type(reveil_sain) is not bool:
        return None
    return nombres, reveil_sain


def retards(nombres: Mapping[str, int], reveil_sain: bool) -> list[str]:
    """Ce qui doit faire échouer la passe. L'issue d'une lecture n'y est pas : `stale` dit si elle dure."""
    alertes = []
    if not reveil_sain:
        alertes.append("Le réveil par pg_cron est en panne : public.budget_etat_du_reveil(now()).")
    if nombres["remaining"]:
        alertes.append(f"{nombres['remaining']} lecture(s) ou fermeture(s) restent dues après la passe.")
    if nombres["stale"]:
        alertes.append(f"{nombres['stale']} consentement(s) sans lecture réussie depuis 48 h.")
    if nombres["closure_failed"]:
        alertes.append(f"{nombres['closure_failed']} fermeture(s) de session refusée(s) par la banque.")
    return alertes


def appelle_la_passe(adresse: str, secret: str, instant: int, transmet: Transmission) -> tuple[int, bytes]:
    """`POST /internal/budget/readings` signée, avec le corps exact de `pg_net`."""
    en_tetes = {
        signature.EN_TETE: signature.signe(secret.encode(), "POST", CHEMIN.encode(), CORPS, instant),
        "Content-Type": "application/json",
    }
    return transmet(adresse.rstrip("/") + CHEMIN, en_tetes, CORPS)


def main(
    argv: Sequence[str], environ: Mapping[str, str], instant: int, transmet: Transmission = envoie
) -> int:
    if len(argv) != 1 or not adresse_permise(argv[0]):
        print(
            "Usage : lit_le_budget.py <adresse de l'API en https (http seulement en local)>", file=sys.stderr
        )
        return 2
    secret = environ.get(VARIABLE, "")
    if len(secret) < LONGUEUR_MINIMALE_DU_SECRET or not secret.isascii():
        print(
            "La variable du secret interne est absente ou invalide (32 caractères ASCII au moins).",
            file=sys.stderr,
        )
        return 2
    statut, corps = appelle_la_passe(argv[0], secret, instant, transmet)
    lu = lit_le_bilan(corps) if statut == 200 else None
    if lu is None:
        print(f"Réponse inattendue (statut {statut}).", file=sys.stderr)
        return 2
    nombres, reveil_sain = lu
    print(
        f"Connexions lues : {nombres['read']} ; en échec : {nombres['failed']} ;"
        f" limitées : {nombres['rate_limited']} ; accès perdus : {nombres['lost_access']} ;"
        f" sessions fermées : {nombres['closed']}, refusées : {nombres['closure_failed']} ;"
        f" restantes : {nombres['remaining']} ; sans lecture depuis 48 h : {nombres['stale']} ;"
        f" réveil {'sain' if reveil_sain else 'en panne'}."
    )
    alertes = retards(nombres, reveil_sain)
    for alerte in alertes:
        print(alerte, file=sys.stderr)
    return 1 if alertes else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, int(time.time())))
