"""Le classement assisté par un modèle (Budget C6b ; spec Budget § 8 ; D10) : fermé par défaut.

`POST /internal/budget/readings` le lance après la passe des lectures, hors transaction, quand
`budget_classement_par_modele` est vrai et qu'un classeur est posé. La base rend les opérations « À toi de
dire » du joint dont le motif n'a ni règle ni question déjà posée (0444), un exemplaire par motif. Chaque
libellé part nettoyé (`domain/budget/nettoyage.py`), sans montant ni date, par lots d'un foyer, avec la liste
fermée de ses postes et charges fixes sous des alias `p1…pn`. Seul un alias de cette liste est retenu ;
le reste (`none`, alias inconnu, texte libre, rien) est compté et ne range rien. Un alias retenu devient une
règle `model` : l'opération est rangée en estimation, que la personne confirme ou corrige. Un motif demandé
ne repart jamais, réponse retenue ou non.

Le classeur est le nœud `classe_operations` du plan IA (I21) : la consigne constante, le libellé en donnée
délimitée, la limite de dépense. Il rend `None` quand rien n'est servi (limite atteinte, maillon fermé) :
la passe s'arrête sans erreur, rien n'est marqué, et le motif repartira. Une panne ou l'échéance font de
même. Le classement par règles, fait à la lecture, n'en dépend pas. Ni libellé ni réponse n'entrent au
journal : seulement des nombres et le type d'une panne.
"""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, LiteralString, Protocol
from uuid import UUID

from psycopg.types.json import Jsonb

from popote_api.domain.budget.nettoyage import clean_label
from popote_api.infra.db import Base

journal = logging.getLogger(__name__)

PATTERNS_PER_PASS: Final = 40
LABELS_PER_CALL: Final = 25
PASS_DURATION_S: Final = 8.0
NO_CHOICE: Final = "none"

TO_CLASSIFY: Final[LiteralString] = "select public.budget_a_classer_par_le_modele(%s) as households"
STORE: Final[LiteralString] = "select public.budget_range_les_reponses_du_modele(%s, %s, %s) as result"


@dataclass(frozen=True, slots=True)
class Choice:
    alias: str
    label: str


@dataclass(frozen=True, slots=True)
class Batch:
    """Un lot d'un foyer. `person_id` : celle dont l'accord a branché le joint, à qui la dépense se compte.
    `member_names` ne part jamais : le pare-feu de la charge refuse l'appel qui en porterait un."""

    household_id: UUID
    person_id: UUID
    labels: tuple[str, ...]
    choices: tuple[Choice, ...]
    member_names: tuple[str, ...]


class LabelClassifier(Protocol):
    async def classify(self, batch: Batch) -> Mapping[int, str] | None:
        """L'alias choisi pour chaque libellé, par son rang dans `batch.labels`.

        `None` : rien n'est servi (limite de dépense atteinte, maillon fermé).
        """


@dataclass(slots=True)
class ModelClassificationReport:
    sent: int = 0
    retained: int = 0
    rejected: int = 0
    classified: int = 0


@dataclass(frozen=True, slots=True)
class _Pending:
    pattern: str
    label: str


async def classify_with_model(
    base: Base, classifier: LabelClassifier, now: datetime, deadline: float
) -> ModelClassificationReport:
    """`deadline` : l'heure de la boucle après laquelle plus rien ne part au classeur ; ce qui est acquis
    se range ensuite, une écriture par foyer."""
    report = ModelClassificationReport()
    async with base.service() as cursor:
        await cursor.execute(TO_CLASSIFY, (PATTERNS_PER_PASS,))
        row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne

    for household in row["households"]:
        answers, served = await _answers(classifier, household, report, deadline)
        if answers:
            report.classified += await _store(base, UUID(household["household_id"]), answers, now)
        if not served:
            break

    journal.info(
        "Classement par un modèle : %s libellé(s) envoyé(s), %s retenu(s), %s rejeté(s), "
        "%s opération(s) rangée(s).",
        report.sent,
        report.retained,
        report.rejected,
        report.classified,
    )
    return report


async def _answers(
    classifier: LabelClassifier, household: dict[str, Any], report: ModelClassificationReport, deadline: float
) -> tuple[dict[str, UUID | None], bool]:
    """La charge retenue pour chaque motif demandé (`None` : aucune), et faux si le classeur s'est arrêté."""
    loop = asyncio.get_running_loop()
    names: list[str] = household["names"]
    choices, charge_of = _closed_list(household["choices"], names)
    pending = [_Pending(item["pattern"], clean_label(item["label"], names)) for item in household["labels"]]
    # Un libellé que le nettoyage a vidé, ou une liste fermée vide, ne laissent rien à demander : le motif est
    # marqué sans appel, et ne repart jamais.
    answers: dict[str, UUID | None] = {item.pattern: None for item in pending if not (item.label and choices)}
    to_send = [item for item in pending if item.label and choices]
    for start in range(0, len(to_send), LABELS_PER_CALL):
        chunk = to_send[start : start + LABELS_PER_CALL]
        batch = Batch(
            UUID(household["household_id"]),
            UUID(household["person_id"]),
            tuple(item.label for item in chunk),
            choices,
            tuple(names),
        )
        result = await _ask(classifier, batch, deadline - loop.time())
        if result is None:
            return answers, False
        report.sent += len(chunk)
        for index, item in enumerate(chunk):
            answer = result.get(index)
            charge_id = charge_of.get(answer) if answer is not None else None
            answers[item.pattern] = charge_id
            if charge_id is not None:
                report.retained += 1
            elif answer != NO_CHOICE:
                report.rejected += 1
    return answers, True


def _closed_list(
    charges: list[dict[str, Any]], names: list[str]
) -> tuple[tuple[Choice, ...], dict[str, UUID]]:
    """Les alias `p1…pn` et leur charge ; une charge dont le nom part entier au nettoyage n'en a pas."""
    named = [(clean_label(charge["label"], names), UUID(charge["id"])) for charge in charges]
    kept = [
        (f"p{rank}", label, charge_id)
        for rank, (label, charge_id) in enumerate((n for n in named if n[0]), 1)
    ]
    return tuple(Choice(alias, label) for alias, label, _ in kept), {
        alias: charge_id for alias, _, charge_id in kept
    }


async def _ask(classifier: LabelClassifier, batch: Batch, remaining_s: float) -> Mapping[int, str] | None:
    if remaining_s <= 0:
        return None
    try:
        async with asyncio.timeout(remaining_s):
            return await classifier.classify(batch)
    except TimeoutError:
        journal.warning("Classement par un modèle arrêté à l'échéance.")
    except Exception as error:
        # Un service extérieur : sa panne arrête la passe sans la casser. Son message peut citer un libellé,
        # seul son type entre au journal.
        journal.warning("Classement par un modèle en panne (%s).", type(error).__name__)
    return None


async def _store(base: Base, household_id: UUID, answers: dict[str, UUID | None], now: datetime) -> int:
    rows = [
        {"pattern": pattern, "charge_id": None if charge_id is None else str(charge_id)}
        for pattern, charge_id in answers.items()
    ]
    async with base.service() as cursor:
        await cursor.execute(STORE, (household_id, Jsonb(rows), now))
        row = await cursor.fetchone()
    assert row is not None  # noqa: S101
    result: dict[str, Any] = row["result"]
    return int(result["classified"])
