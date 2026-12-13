"""Recomposer un récapitulatif en attente (plan socle 0.5 IA, I13b2), sans modèle.

Deux chemins y mènent : la personne corrige le bloc (`POST …/modifications`), ou sa validation trouve que le
repas a changé depuis (`a_recomposer`, posé par `public.ia_valide_le_bloc`). Le plat prévu de la cible est
relu du planning à chaque fois, jamais repris d'un client ni de l'ancienne charge ; un moment sorti de la
semaine (`moment_change`) perd sa cible, et le bloc redemande le repas. La version suivante s'écrit par
`DatabaseBlocks.modify`, à la version lue : deux recompositions du même bloc n'en écrivent qu'une.
"""

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from popote_api.domain.moment import Repas
from popote_api.ia.blocs import DatabaseBlocks, MealRecap, Modified
from popote_api.ia.graphes.etat import MealTarget
from popote_api.ia.rapprochement import DatabaseFoodFinder, recompose
from popote_api.infra.db import Base

MOMENT_CHANGED = "moment_change"


async def planned_target(finder: DatabaseFoodFinder, person: UUID, day: date, meal: Repas) -> MealTarget:
    """Le repas, avec la part que le planning y prévoit aujourd'hui."""
    return MealTarget(day=day, meal=meal, portion_id=await finder.planned_portion(person, day, meal))


async def recompose_block(base: Base, *, household: UUID, person: UUID, block: Mapping[str, Any]) -> Modified:
    """La version suivante d'un bloc `a_recomposer`, toutes ses lignes rapprochées de nouveau. `block` : la
    ligne de `ia_bloc`, lue sous la RLS de la personne ou rendue par la base."""
    finder = DatabaseFoodFinder(base)
    recap = MealRecap.model_validate(block["charge"])
    target = recap.target
    if target is not None:
        target = (
            None
            if block["a_recomposer"] == MOMENT_CHANGED
            else await planned_target(finder, person, target.day, target.meal)
        )
    recomposed = await recompose(finder, person, recap.lines, target, {}, everything=True)
    return await DatabaseBlocks(base).modify(
        household=household,
        person=person,
        thread=UUID(str(block["fil_id"])),
        block=UUID(str(block["id"])),
        version=block["version"],
        recap=recomposed,
    )
