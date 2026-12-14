"""Les alertes de l'assistant : une ligne `ia_alerte` ouverte par type et par objet, et une ligne de journal
quand elle s'ouvre, jamais à chaque appel qui la retrouve. Aucun contenu : un type, un palier ou un maillon,
une tâche. `base.connexion()` : les fonctions sont réservées à `popote_api`.
"""

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from popote_api.infra.db import Base

journal = logging.getLogger(__name__)

RAISE = "select private.ia_alerte_leve(%(type)s, %(link)s, %(task)s) as opened"
WATCH = "select type, maillon, tache from private.ia_surveille(%(task)s, %(link)s)"


class AlertType(StrEnum):
    FREE_ACCESS_DENIED = "acces_refuse_gratuit"
    PAID_ACCESS_DENIED = "acces_refuse_payant"
    LINK_RETIRED = "maillon_retire"
    MODEL_DRIFTED = "modele_derive"
    BALANCE_TO_PLAN = "solde_a_prevoir"
    BALANCE_LOW = "solde_bas"
    BALANCE_EMPTY = "solde_nul"
    COST_OFF_TARGET = "cout_hors_cible"


# Critique : le payant est fermé tant que le propriétaire n'a pas agi. Erreur ou critique : le propriétaire
# est prévenu sur ses appareils à l'ouverture (migration 0583).
LEVELS: Final[dict[AlertType, int]] = {
    AlertType.PAID_ACCESS_DENIED: logging.CRITICAL,
    AlertType.BALANCE_EMPTY: logging.CRITICAL,
    AlertType.FREE_ACCESS_DENIED: logging.ERROR,
    AlertType.LINK_RETIRED: logging.ERROR,
    AlertType.MODEL_DRIFTED: logging.ERROR,
    AlertType.BALANCE_LOW: logging.ERROR,
    AlertType.BALANCE_TO_PLAN: logging.WARNING,
    AlertType.COST_OFF_TARGET: logging.WARNING,
}


@dataclass(frozen=True, slots=True)
class Alert:
    """`link` : le palier d'une clé refusée, le maillon d'un modèle retiré ou qui dérive ; `task` : la tâche
    d'un coût hors cible. Les alertes du solde n'ont pas d'objet."""

    type: AlertType
    link: str | None = None
    task: str | None = None


def log_opened(alert: Alert) -> None:
    journal.log(
        LEVELS[alert.type],
        "Alerte de l'assistant",
        extra={"ia_alert": str(alert.type), "ia_link": alert.link, "ia_task": alert.task},
    )


async def raise_alert(base: Base, alert: Alert) -> None:
    async with base.connexion() as cursor:
        await cursor.execute(RAISE, {"type": alert.type, "link": alert.link, "task": alert.task})
        row = await cursor.fetchone()
    if row is not None and row["opened"]:
        log_opened(alert)


async def watch(base: Base, task: str, link: str) -> None:
    """Après un appel au modèle : le solde déclaré, le coût de la tâche et la dérive du maillon demandé
    ouvrent ou résolvent leur alerte."""
    async with base.connexion() as cursor:
        await cursor.execute(WATCH, {"task": task, "link": link})
        rows = await cursor.fetchall()
    for row in rows:
        log_opened(Alert(AlertType(row["type"]), row["maillon"], row["tache"]))
