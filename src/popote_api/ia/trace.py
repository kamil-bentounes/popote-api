"""La trace de l'assistant, aucun contenu : une ligne `ia_appel` par appel du routeur, une ligne `ia_trace`
par pas d'un tour (`chemin.py`).

Des identifiants (graphe, nœud, tâche, maillons, motif, issue) et des nombres : les migrations 0311 et 0560
refusent tout texte qui ne suit pas le motif d'un identifiant ; un message ou une erreur du fournisseur n'y
entre pas. `base.connexion()` : les fonctions sont réservées à `popote_api`.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID

from popote_api.ia.adaptateurs.base import Usage
from popote_api.infra.db import Base

RECORD = """
select private.ia_trace_appel(
  p_personne => %(person_id)s, p_graphe => %(graph)s, p_noeud => %(node)s, p_tache => %(task)s,
  p_maillon_demande => %(requested_link)s, p_maillon_servi => %(served_link)s, p_fournisseur => %(provider)s,
  p_mode => %(mode)s, p_cache => %(cached)s, p_tentatives => %(attempts)s, p_motif => %(fallback_reason)s,
  p_jetons_entree => %(input_tokens)s, p_jetons_cache => %(cached_input_tokens)s,
  p_jetons_sortie => %(output_tokens)s, p_jetons_reflexion => %(thinking_tokens)s,
  p_reserve_microusd => %(reserved_microusd)s, p_cout_microusd => %(cost_microusd)s,
  p_cout_vise_microusd => %(target_cost_microusd)s, p_duree_ms => %(duration_ms)s, p_issue => %(outcome)s,
  p_tour => %(turn_id)s)
"""

RECORD_STEP = """
select private.ia_trace_le_pas(
  p_tour => %(turn_id)s, p_rang => %(rank)s, p_graphe => %(graph)s, p_noeud => %(node)s,
  p_duree_ms => %(duration_ms)s, p_premier_mot_ms => %(first_word_ms)s,
  p_chiffres_retires => %(withdrawn_numbers)s)
"""


class Mode(StrEnum):
    """Ce que la personne voit (§ 7 du routeur) : complet, réduit, ou au repos faute de maillon."""

    NORMAL = "normal"
    REDUCED = "reduced"
    REST = "rest"


# Ce qui écarte le premier maillon fermé de la réponse (`public.ia_limite()`, 0323).
LimitCause = Literal["day", "month", "global", "balance", "removed", "off", "outage"]


@dataclass(frozen=True, slots=True, kw_only=True)
class CallTrace:
    """`served_link` et `provider` sont `None` quand aucun maillon n'a répondu ; `attempts` vaut 0 sans
    appel au modèle (cache, repos). `turn_id` : le tour du fil, ou l'identifiant propre d'une lecture hors
    fil."""

    person_id: UUID | None
    turn_id: UUID
    graph: str
    node: str
    task: str
    requested_link: str
    served_link: str | None
    provider: str | None
    mode: Mode
    cached: bool
    attempts: int
    fallback_reason: str | None
    usage: Usage
    reserved_microusd: int
    cost_microusd: int
    target_cost_microusd: int
    duration_ms: int
    outcome: str


async def record(base: Base, trace: CallTrace) -> None:
    async with base.connexion() as cursor:
        await cursor.execute(
            RECORD,
            {
                "person_id": trace.person_id,
                "graph": trace.graph,
                "node": trace.node,
                "task": trace.task,
                "requested_link": trace.requested_link,
                "served_link": trace.served_link,
                "provider": trace.provider,
                "mode": trace.mode,
                "cached": trace.cached,
                "attempts": trace.attempts,
                "fallback_reason": trace.fallback_reason,
                "input_tokens": trace.usage.input_tokens,
                "cached_input_tokens": trace.usage.cached_input_tokens,
                "output_tokens": trace.usage.output_tokens,
                "thinking_tokens": trace.usage.thinking_tokens,
                "reserved_microusd": trace.reserved_microusd,
                "cost_microusd": trace.cost_microusd,
                "target_cost_microusd": trace.target_cost_microusd,
                "duration_ms": trace.duration_ms,
                "outcome": trace.outcome,
                "turn_id": trace.turn_id,
            },
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Step:
    """Un nœud qui a fini, `rank`-ième du tour. `first_word_ms` : sur le seul nœud qui a rendu la réponse,
    depuis le début du tour."""

    rank: int
    graph: str
    node: str
    duration_ms: int
    first_word_ms: int | None
    withdrawn_numbers: int


async def record_step(base: Base, turn_id: UUID, step: Step) -> None:
    async with base.connexion() as cursor:
        await cursor.execute(
            RECORD_STEP,
            {
                "turn_id": turn_id,
                "rank": step.rank,
                "graph": step.graph,
                "node": step.node,
                "duration_ms": step.duration_ms,
                "first_word_ms": step.first_word_ms,
                "withdrawn_numbers": step.withdrawn_numbers,
            },
        )
