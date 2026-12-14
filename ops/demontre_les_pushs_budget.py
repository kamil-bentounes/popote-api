#!/usr/bin/env python3
"""Envoie les neuf notifications du Budget aux appareils d'une personne : le faux déclencheur (C14).

Usage :
    POPOTE_INTERNAL_SECRET=... uv run python ops/demontre_les_pushs_budget.py <adresse de l'API> <personne>

Appelle `POST /internal/push/budget-demonstration` signée, sans passer par le relais, avec une clé de
démonstration neuve : chacune part avec son vrai texte et son écran, sans que sa condition soit vraie. La
route n'est pas montée en production : là, la réponse est `404`. `<personne>` est l'identifiant
(`auth.users.id`) du propriétaire sur l'essai, dont le téléphone est abonné. Le secret ne se lit que dans
l'environnement.
Codes de sortie : 0 tout est parti ; 1 aucun appareil, un appareil expiré, un envoi refusé, à réessayer ou
sans réponse à temps ; 2 erreur d'utilisation ou réponse inattendue (la route absente comprise).
"""

import json
import os
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from uuid import UUID

from traite_les_departs import Transmission, adresse_permise, envoie

from popote_api.config import LONGUEUR_MINIMALE_DU_SECRET
from popote_api.security import signature

VARIABLE = "POPOTE_INTERNAL_SECRET"
CHEMIN = "/internal/push/budget-demonstration"
NOMBRES = ("taken", "sent", "retrying", "expired", "refused")


def lit_le_bilan(corps: bytes) -> dict[str, int] | None:
    """Les nombres de la réponse ; `None` si elle n'a pas exactement leur forme."""
    try:
        bilan = json.loads(corps)
        nombres = {cle: bilan[cle] for cle in NOMBRES}
    except (ValueError, KeyError, TypeError):
        return None
    return nombres if all(type(valeur) is int for valeur in nombres.values()) else None


def identifiant(texte: str) -> UUID | None:
    try:
        return UUID(texte)
    except ValueError:
        return None


def manques(nombres: Mapping[str, int]) -> list[str]:
    """Ce qui fait échouer la démonstration : le propriétaire n'aura pas tout reçu."""
    if not nombres["taken"]:
        return [
            "La personne n'a aucun appareil abonné en service : activer les notifications sur le téléphone."
        ]
    alertes = []
    if nombres["retrying"]:
        alertes.append(
            f"{nombres['retrying']} à réessayer : le service de push a demandé d'attendre ; relancer."
        )
    if nombres["expired"]:
        alertes.append(
            f"{nombres['expired']} appareil(s) expiré(s) : l'abonnement est effacé ; se réabonner."
        )
    if nombres["refused"]:
        alertes.append(f"{nombres['refused']} refusée(s) par le service de push.")
    if not alertes and nombres["sent"] < nombres["taken"]:
        alertes.append(
            f"{nombres['taken'] - nombres['sent']} sans réponse à temps du service de push ; relancer."
        )
    return alertes


def main(
    argv: Sequence[str],
    environ: Mapping[str, str],
    instant: int,
    transmet: Transmission = envoie,
    nouvelle_demonstration: Callable[[], UUID] = uuid.uuid4,
) -> int:
    personne = identifiant(argv[1]) if len(argv) == 2 else None
    if personne is None or not adresse_permise(argv[0]):
        print(
            "Usage : demontre_les_pushs_budget.py <adresse de l'API en https (http seulement en local)>"
            " <identifiant de la personne>",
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
    corps = json.dumps(
        {"person_id": str(personne), "demonstration_id": str(nouvelle_demonstration())}
    ).encode()
    en_tetes = {
        signature.EN_TETE: signature.signe(secret.encode(), "POST", CHEMIN.encode(), corps, instant),
        "Content-Type": "application/json",
    }
    statut, reponse = transmet(argv[0].rstrip("/") + CHEMIN, en_tetes, corps)
    if statut == 404:
        print("Route absente (404) : la production ne l'a pas, ou la signature est refusée.", file=sys.stderr)
        return 2
    nombres = lit_le_bilan(reponse) if statut == 200 else None
    if nombres is None:
        print(f"Réponse inattendue (statut {statut}).", file=sys.stderr)
        return 2
    print(f"{nombres['sent']} notification(s) envoyée(s) sur {nombres['taken']}.")
    alertes = manques(nombres)
    for alerte in alertes:
        print(alerte, file=sys.stderr)
    return 1 if alertes else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ, int(time.time())))
