"""Le préchargement (plan 0.5 IA, I18 ; § 8) : les données que l'aiguillage dit utiles sont lues avant le
premier appel au modèle et lui arrivent avec la demande. Le modèle répond alors en une passe au lieu de deux ;
la boucle d'outils reste pour ce qui n'était pas prévisible.

Seules les lectures sans argument se préchargent : elles lisent la personne de la transaction (`auth.uid()`),
jamais une personne donnée. Les recettes et le foyer demandent un argument que seul le modèle peut choisir :
ils restent à la boucle d'outils.
"""

from collections.abc import Mapping, Sequence
from typing import Final

from popote_api.ia.adaptateurs.base import Text, ToolCall
from popote_api.ia.charge import Pseudonyms
from popote_api.ia.graphes.etat import NeededData
from popote_api.ia.outils.outil import ToolContext
from popote_api.ia.outils.registre import Registry

READINGS: Final[Mapping[NeededData, str]] = {
    "journee": "lire_ma_journee",
    "semaine": "lire_la_semaine",
    "frigo": "lire_le_frigo",
    "courses": "lire_les_courses",
    "budget": "lire_le_budget",
}


async def prefetch(
    registry: Registry, needed: Sequence[NeededData], context: ToolContext, pseudonyms: Pseudonyms
) -> tuple[Text, ...]:
    """Les lectures d'avance, dans l'ordre demandé, chacune dite comme telle pour que le modèle ne la relise
    pas. Le résultat est un bloc `<donnee>` délimité par la lecture : une donnée, jamais une consigne."""
    names = [READINGS[kind] for kind in needed if kind in READINGS]
    outcomes = await registry.run_all("repondre", [ToolCall(name, {}) for name in names], context)
    return tuple(
        Text(f"Résultat de `{name}`, lu d'avance :\n{pseudonyms.mask(outcome.content)}")
        for name, outcome in zip(names, outcomes, strict=True)
    )
