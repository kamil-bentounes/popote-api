"""Ce que la banque a lu, mis en forme avant d'être rangé : jour, clé de dédoublonnage, solde retenu.

Pur : ni réseau ni base. Le client (`infra/banque_enable.py`) a déjà converti les montants en centimes signés,
nettoyé les libellés et écarté les opérations qui ne sont pas comptabilisées en euro.
"""

import hashlib
import hmac
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from popote_api.infra.banque import OperationLue, SoldeLu

PREFERENCE_DES_SOLDES = ("ITBD", "CLBD", "OPBD", "ITAV", "CLAV")
MARGE_DE_FUSEAU = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class OperationRangee:
    """Une opération prête à être écrite : son jour, ce qu'on en garde et sa clé opaque."""

    op_date: date
    amount_cents: int
    label: str
    dedupe_key: bytes
    undated: bool
    future_dated: bool


def jour_de_l_operation(lu: date | None, jour_de_lecture: date) -> tuple[date, bool, bool]:
    """Rend (jour, sans_date, date_future).

    Une date plus d'un jour après le jour de lecture (fuseau de la banque, valeur aberrante) vaut « sans
    date » et se compte comme future : jamais une opération perdue.
    """
    if lu is None:
        return jour_de_lecture, True, False
    if lu > jour_de_lecture + MARGE_DE_FUSEAU:
        return jour_de_lecture, True, True
    return lu, False, False


def cle_de_dedoublonnage(cle: bytes, compte: str, operation: OperationLue, jour: date, rang: int) -> bytes:
    """HMAC-SHA-256 opaque : la référence de la banque si elle existe, sinon les champs gardés et le rang.

    `compte` est l'identifiant local du compte. Jamais la référence brute de la banque ne sort d'ici.
    """
    if operation.entry_reference:
        base = f"ref|{compte}|{operation.entry_reference}"
    else:
        base = f"champs|{compte}|{jour.isoformat()}|{operation.amount_cents}|{operation.label}|{rang}"
    return hmac.new(cle, base.encode(), hashlib.sha256).digest()


def range_les_operations(
    cle: bytes, compte: str, operations: tuple[OperationLue, ...], jour_de_lecture: date
) -> tuple[OperationRangee, ...]:
    """Les opérations d'une lecture, chacune avec son jour et sa clé.

    Deux opérations sans référence, au même jour, montant et libellé, se distinguent par leur rang dans la
    lecture : la même lecture rejouée redonne les mêmes clés.
    """
    vues: Counter[tuple[date, int, str]] = Counter()
    rangees: list[OperationRangee] = []
    for operation in operations:
        jour, sans_date, future = jour_de_l_operation(operation.date, jour_de_lecture)
        identite = (jour, operation.amount_cents, operation.label)
        rang = vues[identite]
        vues[identite] += 1
        rangees.append(
            OperationRangee(
                op_date=jour,
                amount_cents=operation.amount_cents,
                label=operation.label,
                dedupe_key=cle_de_dedoublonnage(cle, compte, operation, jour, rang),
                undated=sans_date,
                future_dated=future,
            )
        )
    return tuple(rangees)


def choisit_le_solde(soldes: tuple[SoldeLu, ...]) -> SoldeLu | None:
    """Le solde retenu : le premier type de la préférence qui est présent ; son signe est gardé."""
    par_type = {solde.kind: solde for solde in soldes}
    for type_de_solde in PREFERENCE_DES_SOLDES:
        if type_de_solde in par_type:
            return par_type[type_de_solde]
    return None
