"""La liste des banques du prestataire, gardée 24 heures en mémoire (B5).

Une liste demandée pendant qu'une autre se lit attend la même réponse : un seul appel part, quel que soit le
nombre d'écrans ouverts. Un échec atteint chaque demande en attente et n'est pas gardé : la suivante réessaie.
L'appel tourne dans sa propre tâche : une demande annulée (client parti, délai de la route) ne coupe pas la
lecture que d'autres attendent.
"""

import asyncio
from datetime import datetime, timedelta
from typing import Final

from popote_api.infra.banque import Banque, BanqueDeLaListe

PAYS: Final = "FR"
DUREE: Final = timedelta(hours=24)


class ListeDesBanques:
    def __init__(self) -> None:
        self._liste: tuple[BanqueDeLaListe, ...] | None = None
        self._lue_le: datetime | None = None
        self._lecture: asyncio.Task[tuple[BanqueDeLaListe, ...]] | None = None

    async def lit(self, banque: Banque, maintenant: datetime) -> tuple[BanqueDeLaListe, ...]:
        if self._liste is not None and self._lue_le is not None and maintenant < self._lue_le + DUREE:
            return self._liste
        if self._lecture is None:
            self._lecture = asyncio.create_task(self._charge(banque, maintenant))
            # Personne n'attend peut-être plus la tâche quand elle échoue : son erreur est lue ici.
            self._lecture.add_done_callback(lambda tache: tache.cancelled() or tache.exception())
        return await asyncio.shield(self._lecture)

    async def _charge(self, banque: Banque, maintenant: datetime) -> tuple[BanqueDeLaListe, ...]:
        try:
            liste = await banque.banques(PAYS)
            self._liste, self._lue_le = liste, maintenant
            return liste
        finally:
            self._lecture = None
