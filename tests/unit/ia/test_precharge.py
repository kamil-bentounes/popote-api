"""Le préchargement (plan 0.5 IA, I18) : les lectures que l'aiguillage dit utiles sont faites avant le premier
appel au modèle, deux à la fois, pour la personne du tour seule. La base réelle (témoins de l'autre membre et
d'un autre foyer) est dans `tests/integration/ia/test_repondre_base.py`. Données inventées."""

import asyncio
from dataclasses import dataclass, field
from datetime import date
from typing import cast
from uuid import UUID

from popote_api.ia.adaptateurs.base import Text
from popote_api.ia.charge import Provenance, Pseudonyms, TurnAliases, delimit
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.outils.outil import Arguments, Limits, Outcome, ToolContext
from popote_api.ia.outils.registre import Registry, load_registry
from popote_api.ia.precharge import prefetch
from popote_api.infra.db import Base

HOUSEHOLD = UUID("00000000-0000-4000-8000-0000000000f0")
REGISTRY = load_registry(load_catalogue())
CONTEXT = ToolContext(
    base=cast(Base, None),
    person=UUID("00000000-0000-4000-8000-0000000000a1"),
    viewer=Viewer(household=HOUSEHOLD, is_owner=False, other_member=None),
    today=date(2026, 11, 20),
    aliases=TurnAliases(),
)


READINGS = (
    "lire_ma_journee",
    "lire_la_semaine",
    "lire_le_frigo",
    "lire_les_courses",
    "lire_le_budget",
    "chercher_recettes",
)


@dataclass
class Readings:
    """Les lectures simulées : chacune rend `résultat de <nom>` ; on garde ce qui a été lu, et avec quoi."""

    contents: dict[str, str] = field(default_factory=dict)
    read: list[tuple[str, Arguments]] = field(default_factory=list)
    running: int = 0
    peak: int = 0

    def registry(self) -> Registry:
        return Registry(
            REGISTRY.file, {**REGISTRY.implementations, **{name: Reading(name, self) for name in READINGS}}
        )


@dataclass
class Reading:
    name: str
    readings: Readings

    @property
    def arguments(self) -> type[Arguments]:
        return REGISTRY.implementations[self.name].arguments

    async def run(self, context: ToolContext, arguments: Arguments, limits: Limits) -> Outcome:
        readings = self.readings
        readings.read.append((self.name, arguments))
        readings.running += 1
        readings.peak = max(readings.peak, readings.running)
        await asyncio.sleep(0.01)
        readings.running -= 1
        return Outcome(readings.contents.get(self.name, delimit(Provenance.MINE, f"résultat de {self.name}")))


def read_ahead(name: str) -> Text:
    return Text(f"Résultat de `{name}`, lu d'avance :\n{delimit(Provenance.MINE, f'résultat de {name}')}")


async def test_chaque_donnee_utile_est_lue_d_avance_dans_l_ordre_demande() -> None:
    readings = Readings()

    blocks = await prefetch(readings.registry(), ["frigo", "journee"], CONTEXT, Pseudonyms(()))

    assert blocks == (read_ahead("lire_le_frigo"), read_ahead("lire_ma_journee"))
    # Aucun argument : la base lit la personne de la transaction (`auth.uid()`), jamais une personne donnée.
    assert readings.read == [
        (name, REGISTRY.implementations[name].arguments.model_validate({}))
        for name in ("lire_le_frigo", "lire_ma_journee")
    ]


async def test_le_budget_se_lit_d_avance_sans_argument() -> None:
    readings = Readings()

    blocks = await prefetch(readings.registry(), ["budget"], CONTEXT, Pseudonyms(()))

    assert blocks == (read_ahead("lire_le_budget"),)
    assert readings.read == [("lire_le_budget", REGISTRY.implementations["lire_le_budget"].arguments())]


async def test_les_donnees_sans_lecture_simple_restent_a_la_boucle_d_outils() -> None:
    readings = Readings()

    blocks = await prefetch(readings.registry(), ["recettes", "foyer"], CONTEXT, Pseudonyms(()))

    assert blocks == ()
    assert readings.read == []


async def test_les_lectures_d_avance_tournent_deux_a_la_fois() -> None:
    readings = Readings()

    await prefetch(readings.registry(), ["journee", "semaine", "frigo", "courses"], CONTEXT, Pseudonyms(()))

    assert len(readings.read) == 4
    assert readings.peak == 2


async def test_un_prenom_lu_d_avance_part_masque() -> None:
    readings = Readings({"lire_le_frigo": delimit(Provenance.HOUSEHOLD, '{"dish": "gâteau de Léa"}')})

    (block,) = await prefetch(readings.registry(), ["frigo"], CONTEXT, Pseudonyms(("Sam", "Léa")))

    assert "Léa" not in block.text and "⟦n1⟧" in block.text
