"""Heures calmes : de 22 h à 8 h, heure de Paris, jamais celle du serveur."""

from datetime import UTC, datetime, time, timedelta
from typing import Final
from zoneinfo import ZoneInfo

PARIS: Final = ZoneInfo("Europe/Paris")
DEBUT: Final = time(22, 0)
FIN: Final = time(8, 0)


def reprise_apres_les_heures_calmes(maintenant: datetime) -> datetime | None:
    """`None` hors des heures calmes (on envoie) ; sinon le prochain 8 h de Paris, en UTC.

    `maintenant` est toujours passé : aucune horloge ici, et un instant sans fuseau est refusé.
    """
    if maintenant.tzinfo is None:
        msg = "L'instant doit porter son fuseau."
        raise ValueError(msg)
    local = maintenant.astimezone(PARIS)
    if FIN <= local.time() < DEBUT:
        return None
    jour = local.date() + timedelta(days=1) if local.time() >= DEBUT else local.date()
    return datetime.combine(jour, FIN, tzinfo=PARIS).astimezone(UTC)
