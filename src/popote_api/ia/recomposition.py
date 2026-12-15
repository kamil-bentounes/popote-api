"""Recomposer un bloc en attente (plan socle 0.5 IA, I13b2 ; plan Foyer et réglages, G22), sans modèle.

Deux chemins y mènent : la personne corrige le bloc (`POST …/modifications`), ou sa validation trouve que le
repas a changé depuis (`a_recomposer`, posé par `public.ia_valide_le_bloc`). Le plat prévu de la cible est
relu du planning à chaque fois, jamais repris d'un client ni de l'ancienne charge ; un moment sorti de la
semaine (`moment_change`) perd sa cible, et le bloc redemande le repas. Un bloc `reglage` relit le réglage du
moment pour la même action (`reglage_change`, et le jour d'effet d'un objectif qui a passé minuit) ; une
couleur prise depuis (`couleur_prise`) le laisse sans validation possible. La version suivante s'écrit par
`DatabaseBlocks.modify`, à la version lue : deux recompositions du même bloc n'en écrivent qu'une.
"""

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from popote_api.domain.moment import RepasSaisi
from popote_api.ia.blocs import DatabaseBlocks, MealRecap, Modified
from popote_api.ia.gabarits_reglage import SettingContent, recompose_setting, summarize
from popote_api.ia.graphes.etat import MealTarget
from popote_api.ia.rapprochement import DatabaseFoodFinder, recompose
from popote_api.infra.db import Base

MOMENT_CHANGED = "moment_change"


async def planned_target(
    finder: DatabaseFoodFinder, person: UUID, day: date, meal: RepasSaisi, *, eater: UUID
) -> MealTarget:
    """Le repas de `eater`, avec la part que le planning y prévoit aujourd'hui ; le reste de la journée
    n'en a jamais."""
    portion = None if meal == "rest" else await finder.planned_portion(person, day, meal, eater=eater)
    return MealTarget(day=day, meal=meal, portion_id=portion)


async def recompose_block(base: Base, *, household: UUID, person: UUID, block: Mapping[str, Any]) -> Modified:
    """La version suivante d'un bloc `a_recomposer` : un récapitulatif a toutes ses lignes rapprochées de
    nouveau, un réglage est relu. `block` : la ligne de `ia_bloc`, lue sous la RLS de la personne ou rendue
    par la base."""
    content = (
        await _recomposed_setting(base, person, block["charge"])
        if block["genre"] == "reglage"
        else await _recomposed_recap(base, person, block)
    )
    return await DatabaseBlocks(base).modify(
        household=household,
        person=person,
        thread=UUID(str(block["fil_id"])),
        block=UUID(str(block["id"])),
        version=block["version"],
        content=content,
    )


async def _recomposed_setting(base: Base, person: UUID, charge: Mapping[str, Any]) -> SettingContent:
    action = SettingContent.model_validate(charge).action
    recap = await summarize(base, person, action.model_dump(mode="json"))
    if recap is None:
        raise RuntimeError("l'action d'un bloc montré est complète : elle se récapitule toujours")
    return recompose_setting(recap)


async def _recomposed_recap(base: Base, person: UUID, block: Mapping[str, Any]) -> MealRecap:
    finder = DatabaseFoodFinder(base)
    recap = MealRecap.model_validate(block["charge"])
    target = recap.target
    if target is not None:
        target = (
            None
            if block["a_recomposer"] == MOMENT_CHANGED
            else await planned_target(
                finder, person, target.day, target.meal, eater=recap.person_id or person
            )
        )
    return await recompose(
        finder, person, recap.lines, target, {}, everything=True, person_id=recap.person_id
    )
