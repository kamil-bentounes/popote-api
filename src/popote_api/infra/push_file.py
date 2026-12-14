"""La file d'envoi push vue par `popote_api` : une transaction courte par appel, validée avant tout envoi.

Les fonctions appelées (`0191`) ne sont exécutables que par `popote_api` nu : d'où `base.connexion()`.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal
from uuid import UUID

from popote_api.infra.db import Base, BaseIndisponibleError

# Deux relevés (avant, après) et la passe (15 s) tiennent ensemble sous les 25 s de la route.
RELEVE_S: Final = 3.0

# Ce que la passe dit d'une ligne ; `retry` la remet en file, ou l'abandonne si l'échéance est trop proche.
type EtatVoulu = Literal["sent", "retry", "abandoned", "dropped"]


@dataclass(frozen=True, slots=True)
class LigneDue:
    """Une ligne prise. L'adresse et les clés de l'abonné restent hors du `repr`, donc des journaux."""

    id: UUID
    kind: str
    subscription_id: UUID
    # Le numéro de la prise : un classement qui ne le porte plus (ligne reprise depuis) ne touche à rien.
    essai: int
    reglages: Mapping[str, bool]
    # Jusqu'à l'échéance de la ligne : le `TTL` envoyé au service.
    ttl_restant_s: int
    endpoint: str = field(repr=False)
    p256dh: str = field(repr=False)
    auth: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Retard:
    due: int
    overdue: int
    abandoned_24h: int
    dropped_24h: int
    # L'état du réveil par `pg_cron` (`etat_du_reveil_push`, 0192), relevé avec la file qu'il doit vider.
    reveil: str


class FilePush:
    def __init__(self, base: Base) -> None:
        self._base = base

    async def _une_ligne(self, requete: str, parametres: tuple[Any, ...]) -> dict[str, Any]:
        async with self._base.connexion() as curseur:
            await curseur.execute(requete, parametres)
            ligne = await curseur.fetchone()
        if ligne is None:
            msg = "La fonction de la file n'a rendu aucune ligne."
            raise RuntimeError(msg)
        return ligne

    async def prend(self, limite: int) -> list[LigneDue]:
        async with self._base.connexion() as curseur:
            await curseur.execute("select * from public.prend_les_pushs(%s)", (limite,))
            lignes = await curseur.fetchall()
        return [
            LigneDue(
                id=ligne["id"],
                kind=ligne["kind"],
                subscription_id=ligne["subscription_id"],
                essai=ligne["attempts"],
                reglages=ligne["reglages"],
                ttl_restant_s=ligne["ttl_restant_s"],
                endpoint=ligne["endpoint"],
                p256dh=ligne["p256dh"],
                auth=ligne["auth"],
            )
            for ligne in lignes
        ]

    async def prend_la_demonstration_budget(self, personne: UUID, demonstration: UUID) -> list[LigneDue]:
        """Celles du Budget, déjà prises, pour chaque appareil en service ; rien si la clé a déjà servi."""
        async with self._base.connexion() as curseur:
            await curseur.execute(
                "select * from public.prend_la_demonstration_budget(%s, %s)", (personne, demonstration)
            )
            lignes = await curseur.fetchall()
        return [
            LigneDue(
                id=ligne["id"],
                kind=ligne["kind"],
                subscription_id=ligne["subscription_id"],
                essai=1,
                reglages={},
                ttl_restant_s=ligne["ttl_restant_s"],
                endpoint=ligne["endpoint"],
                p256dh=ligne["p256dh"],
                auth=ligne["auth"],
            )
            for ligne in lignes
        ]

    async def classe(
        self,
        ligne: LigneDue,
        etat: EtatVoulu,
        statut: int | None = None,
        reessayer_apres_s: int | None = None,
    ) -> str:
        """L'état de la ligne ensuite ; `perimee` si une autre prise l'a reprise, `inconnue` si disparue."""
        resultat = await self._une_ligne(
            "select public.classe_le_push(%s, %s::smallint, %s, %s::smallint, %s::integer) as etat",
            (ligne.id, ligne.essai, etat, statut, reessayer_apres_s),
        )
        return str(resultat["etat"])

    async def rend(self, ligne: LigneDue) -> bool:
        """Remet en file une ligne prise dont l'envoi n'a pas commencé, en lui rendant son essai."""
        resultat = await self._une_ligne(
            "select public.rend_le_push(%s, %s::smallint) as rendue", (ligne.id, ligne.essai)
        )
        return bool(resultat["rendue"])

    async def differe(self, ligne: LigneDue, jusqua: datetime) -> bool:
        """Faux : la ligne ne peut plus être reportée (échue, ou plus de sept jours après sa création)."""
        resultat = await self._une_ligne(
            "select public.differe_le_push(%s, %s::smallint, %s) as differee",
            (ligne.id, ligne.essai, jusqua),
        )
        return bool(resultat["differee"])

    async def condition_vraie(self, ligne: LigneDue) -> bool:
        """Faux aussi pour une ligne disparue : il n'y a plus rien à envoyer."""
        resultat = await self._une_ligne("select public.push_condition_vraie(%s) as vraie", (ligne.id,))
        return bool(resultat["vraie"])

    async def parametres(self, ligne: LigneDue) -> Mapping[str, object]:
        """Vide pour une ligne disparue : le gabarit qui en attend ne se formera pas."""
        resultat = await self._une_ligne("select public.push_parametres(%s) as parametres", (ligne.id,))
        parametres: Mapping[str, object] | None = resultat["parametres"]
        return parametres or {}

    async def efface_l_abonnement(self, abonnement: UUID) -> bool:
        resultat = await self._une_ligne(
            "select public.efface_l_abonnement_push(%s) as efface", (abonnement,)
        )
        return bool(resultat["efface"])

    async def retard(self) -> Retard:
        try:
            async with asyncio.timeout(RELEVE_S):
                ligne = await self._une_ligne(
                    "select r.*, public.etat_du_reveil_push() as reveil from public.push_en_retard() r", ()
                )
        except TimeoutError as erreur:
            raise BaseIndisponibleError from erreur
        return Retard(
            due=ligne["due"],
            overdue=ligne["overdue"],
            abandoned_24h=ligne["abandoned_24h"],
            dropped_24h=ligne["dropped_24h"],
            reveil=ligne["reveil"],
        )
