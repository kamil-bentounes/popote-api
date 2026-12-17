"""Le réglage de modèle par tâche (plan § 11) : le foyer choisit un préréglage, et tâche par tâche le
premier maillon, parmi ceux que la tâche peut choisir (`LlmConfig.selectable_chain`). La chaîne de repli ne
change pas : le routeur ne fait que passer ce premier en tête.

Tout ce que l'écran montre vient de `llm-config.yaml` : le nom du fournisseur, où il tourne, ce qu'il garde,
le coût d'un mois (l'estimation de la tâche à ses prix) et le gratuit par jour ; aucun nom n'est écrit ici.

La base (migration 0315) garde le réglage et son journal. Les routes lisent et écrivent sous la personne ; le
routeur lit par `base.connexion()` une fonction réservée à `popote_api`, qui vérifie que la personne est du
foyer.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final, LiteralString
from uuid import UUID

from popote_api.ia.adaptateurs.base import Usage
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import (
    ChainEntry,
    LimitUnit,
    LimitWindow,
    LlmConfig,
    PresetChoice,
    PresetName,
    tier_of,
)
from popote_api.ia.prix import call_cost_microusd
from popote_api.infra.db import Base, Curseur

DAYS_PER_MONTH = 30

READ_FOR_ROUTER: Final[LiteralString] = "select preset, premiers from private.ia_reglage_lit(%s, %s)"
READ: Final[LiteralString] = (
    "select preset, premiers, usd_par_eur, plafond_microusd from public.ia_reglage_du_foyer()"
)
CHOOSE_PRESET: Final[LiteralString] = "select public.ia_choisis_le_prereglage(%s)"
CHOOSE_FIRST: Final[LiteralString] = "select public.ia_choisis_le_premier(%s, %s)"


@dataclass(frozen=True, slots=True)
class HouseholdSetting:
    preset: PresetName = PresetName.BALANCED
    # `{tâche: maillon}` : le premier choisi tâche par tâche, par-dessus le préréglage.
    firsts: Mapping[str, str] = field(default_factory=dict)

    def choice(self, config: LlmConfig, task_name: str) -> PresetChoice | None:
        """Le maillon à passer en tête : le choix du foyer pour la tâche, sinon celui du préréglage ; la
        réflexion du préréglage le suit quand il désigne le même maillon."""
        preset = config.presets.get(self.preset)
        from_preset = preset.tasks.get(task_name) if preset is not None else None
        chosen = self.firsts.get(task_name)
        if chosen is None or (from_preset is not None and from_preset.first == chosen):
            return from_preset
        return PresetChoice(first=chosen)

    def paid_last(self, config: LlmConfig) -> bool:
        preset = config.presets.get(self.preset)
        return preset is not None and preset.paid_last


@dataclass(frozen=True, slots=True)
class HouseholdReading:
    setting: HouseholdSetting
    # Le taux du jour : l'écran annonce les coûts en euros.
    usd_per_eur: Decimal
    # Le maximum par foyer que fixe le propriétaire (`ia_plafond_foyer_max_eur`), au taux du jour.
    cap_microusd: int


@dataclass(frozen=True, slots=True)
class Option:
    link: str
    label: str
    location: str
    keeps: str
    trains: bool
    human_review: bool
    reduced: bool
    # Sans estimation de la tâche, aucun coût n'est annoncé.
    month_microusd: int | None
    # Un maillon gratuit dont le fournisseur borne les requêtes du jour.
    free_per_day: int | None


@dataclass(frozen=True, slots=True)
class Service:
    name: str
    location: str
    keeps: str
    trains: bool
    human_review: bool
    used_for: tuple[str, ...]


def month_cost_microusd(config: LlmConfig, task_name: str, link: str) -> int | None:
    estimate = config.tasks[task_name].estimate
    if estimate is None:
        return None
    usage = Usage(
        input_tokens=estimate.input_tokens,
        output_tokens=estimate.output_tokens,
        thinking_tokens=estimate.thinking_tokens,
    )
    per_call = call_cost_microusd(config.links[link], usage)
    return math.ceil(per_call * Decimal(str(estimate.calls_per_day)) * DAYS_PER_MONTH)


def _is_free(config: LlmConfig, link: str) -> bool:
    prices = config.links[link].prices
    return not (prices.input or prices.cached_input or prices.output or prices.audio_minute)


def _free_per_day(config: LlmConfig, link: str) -> int | None:
    if not _is_free(config, link):
        return None
    return next(
        (
            limit.maximum
            for limit in config.links[link].limits
            if limit.unit == LimitUnit.REQUESTS and limit.window == LimitWindow.DAY
        ),
        None,
    )


def options(config: LlmConfig, task_name: str) -> tuple[Option, ...]:
    """Ce que le foyer peut mettre en tête de la tâche, dans l'ordre de sa chaîne ; une variante d'un maillon
    déjà proposé ne se propose pas deux fois."""
    seen: set[str] = set()
    found = []
    for entry in config.selectable_chain(task_name):
        if entry.link in seen:
            continue
        seen.add(entry.link)
        provider = config.providers[ProviderTier(tier_of(entry.link))]
        found.append(
            Option(
                link=entry.link,
                label=config.label_of(entry.link),
                location=provider.location,
                keeps=provider.keeps,
                trains=provider.trains,
                human_review=provider.human_review,
                reduced=config.is_reduced(task_name, entry),
                month_microusd=month_cost_microusd(config, task_name, entry.link),
                free_per_day=_free_per_day(config, entry.link),
            )
        )
    return tuple(found)


def _head(config: LlmConfig, preset: PresetName, task_name: str) -> ChainEntry | None:
    """Le maillon que le préréglage met en tête, admis ou non : son coût ne dépend pas des admissions."""
    choice = HouseholdSetting(preset).choice(config, task_name)
    if choice is not None:
        return next(entry for entry in config.chains[task_name] if entry.link == choice.first)
    chain = [entry for entry in config.chains[task_name] if not entry.batch]
    if HouseholdSetting(preset).paid_last(config):
        free = [entry for entry in chain if _is_free(config, entry.link)]
        chain = free or chain
    return chain[0] if chain else None


def preset_month_microusd(config: LlmConfig, preset: PresetName) -> int:
    """Le coût d'un mois d'usage fort sous ce préréglage : chaque tâche estimée, servie par sa tête."""
    total = 0
    for task_name in config.chains:
        head = _head(config, preset, task_name)
        if head is not None:
            total += month_cost_microusd(config, task_name, head.link) or 0
    return total


def affordable(config: LlmConfig, preset: PresetName, cap_microusd: int) -> bool:
    """Un préréglage dont le mois dépasse le maximum par foyer ne se choisit pas (« Qualité » tant que le
    propriétaire n'a pas relevé le maximum)."""
    return preset_month_microusd(config, preset) <= cap_microusd


def services(config: LlmConfig) -> tuple[Service, ...]:
    """Les fournisseurs où les données d'une tâche peuvent partir, et pour quelles tâches."""
    used_for: dict[ProviderTier, set[str]] = {}
    for task_name, chain in config.chains.items():
        for entry in chain:
            used_for.setdefault(ProviderTier(tier_of(entry.link)), set()).add(task_name)
    return tuple(
        Service(
            name=provider.label,
            location=provider.location,
            keeps=provider.keeps,
            trains=provider.trains,
            human_review=provider.human_review,
            used_for=tuple(sorted(used_for[tier])),
        )
        for tier, provider in config.providers.items()
        if tier in used_for and not provider.dormant
    )


def euro_cents(microusd: int, usd_per_eur: Decimal) -> int:
    """Au centime supérieur : un coût annoncé n'est jamais sous le réel."""
    return math.ceil(Decimal(microusd) / (10_000 * usd_per_eur))


async def _one(cursor: Curseur, query: LiteralString, params: tuple[object, ...] = ()) -> dict[str, Any]:
    await cursor.execute(query, params)
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError(f"{query} n'a rien rendu")
    return row


def _setting(row: Mapping[str, Any]) -> HouseholdSetting:
    return HouseholdSetting(PresetName(row["preset"]), row["premiers"])


async def read_for_router(base: Base, household_id: UUID, person_id: UUID) -> HouseholdSetting:
    async with base.connexion() as cursor:
        return _setting(await _one(cursor, READ_FOR_ROUTER, (household_id, person_id)))


async def read(cursor: Curseur) -> HouseholdReading:
    row = await _one(cursor, READ)
    return HouseholdReading(_setting(row), row["usd_par_eur"], row["plafond_microusd"])


async def choose_preset(cursor: Curseur, preset: PresetName) -> None:
    await cursor.execute(CHOOSE_PRESET, (str(preset),))


async def choose_first(cursor: Curseur, task_name: str, link: str | None) -> None:
    await cursor.execute(CHOOSE_FIRST, (task_name, link))
