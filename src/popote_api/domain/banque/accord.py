"""Les termes d'un accord avec la banque : sa durée et ce que l'écran en annonce avant (D7, D33)."""

from datetime import datetime, timedelta
from typing import Final

DUREE_MAX: Final = timedelta(days=180)
LECTURES_AUTOMATIQUES_PAR_JOUR: Final = 2
LECTURES_SANS_PRESENCE_PAR_24H: Final = 4


def fin_de_l_accord(maintenant: datetime, maximum_de_la_banque_s: int) -> datetime:
    return maintenant + min(timedelta(seconds=maximum_de_la_banque_s), DUREE_MAX)
