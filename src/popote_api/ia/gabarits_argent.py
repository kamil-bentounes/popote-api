"""Une dépense en liquide ou une avance dite à Popote (spec Budget § 9) : le bloc que la personne valide, et
la phrase qui conclut. Tout s'écrit d'après ce que la base a rendu (`public.ia_recapitule_une_avance`,
`public.ia_valide_le_bloc`, migration 0604), jamais d'après le modèle : un montant, un virement ou un prénom
ne viennent que de la base.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Final, Literal, LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

from popote_api.formats import NOMS_DES_MOIS, Montant
from popote_api.ia.segments import Segment, merge
from popote_api.infra.db import Base
from popote_api.schemas.budget_etat import Mois, PersonneNommee

MoneyKind = Literal["depense", "avance"]

SUMMARIZE: Final[LiteralString] = "select public.ia_recapitule_une_avance(%s) as recap"
_COUNTS: Final = ("Une", "Deux", "Trois", "Quatre", "Cinq", "Six", "Sept", "Huit", "Neuf", "Dix")
_NOT_SET: Final = "Le budget n'est pas encore posé : je ne peux rien y noter."
_REFUSALS: Final[Mapping[str, str]] = {
    "budget_non_pose": _NOT_SET,
    "aucun_foyer": _NOT_SET,
    "place_sans_personne": "L'autre place du budget n'a encore personne : je ne note rien.",
}


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MoneyLine(_Closed):
    label: str
    amount: Montant


class MoneyContent(_Closed):
    """La charge d'un bloc `depense` ou `avance`, sans la demande que la validation rejoue."""

    payer: PersonneNommee
    incurred_on: date
    lines: list[MoneyLine]
    cash: bool
    place: str | None
    owed: Montant
    state: Literal["confirmed", "pending_confirmation"]
    deduct_month: Mois | None
    transfer_before: Montant | None
    transfer_after: Montant | None
    carried: Montant | None
    summary: list[Segment]


@dataclass(frozen=True, slots=True)
class ProposedMoney:
    kind: MoneyKind
    content: MoneyContent
    demand: Mapping[str, Any]

    def charge(self) -> dict[str, Any]:
        """Ce que le bloc garde : le contenu montré, et la demande que `ia_valide_le_bloc` rejouera."""
        return self.content.model_dump(mode="json") | {"demande": dict(self.demand)}


async def summarize_money(base: Base, person: UUID, demand: Mapping[str, Any]) -> Mapping[str, Any]:
    async with base.personne(person) as cursor:
        await cursor.execute(SUMMARIZE, (Jsonb(dict(demand)),))
        row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("un récapitulatif de l'assistant rend toujours une ligne")
    recap: Mapping[str, Any] = row["recap"]
    return recap


def compose_money(
    kind: MoneyKind, recap: Mapping[str, Any], *, cash: bool, place: str | None
) -> ProposedMoney:
    """Le bloc d'un récapitulatif réussi (`status` `ok`)."""
    payer = PersonneNommee.model_validate(recap["payer"])
    lines = [MoneyLine(label=line["label"], amount=_amount(line["amount_cents"])) for line in recap["lines"]]
    deduct_month = recap["deduct_month"]
    content = MoneyContent(
        payer=payer,
        incurred_on=recap["incurred_on"],
        lines=lines,
        cash=cash,
        place=place,
        owed=_amount(recap["total_cents"]),
        state=recap["state"],
        deduct_month=None if deduct_month is None else deduct_month[:7],
        transfer_before=_optional_amount(recap["transfer_before_cents"]),
        transfer_after=_optional_amount(recap["transfer_after_cents"]),
        carried=_optional_amount(recap["carried_cents"]),
        summary=[],
    )
    summary = _expense_summary(content) if kind == "depense" else _advance_summary(content)
    return ProposedMoney(kind, content.model_copy(update={"summary": merge(summary)}), recap["demande"])


def refusal_reply(refusal: Mapping[str, Any]) -> str:
    """Ce que le serveur dit à la personne quand le budget refuse ce qu'elle a dit : la charge déjà passée ou
    déjà avancée, le budget pas posé. Un autre statut est une erreur du serveur, jamais une phrase."""
    match refusal["status"]:
        case "deja_passee":
            day = _day(date.fromisoformat(refusal["op_date"]))
            passed = f"La charge {refusal['label']} est déjà passée sur le compte joint, le {day}"
            return f"{passed} : je ne note rien."
        case "deja_avancee":
            return f"La charge {refusal['label']} est déjà avancée ce mois-ci : je ne note rien."
        case status if status in _REFUSALS:
            return _REFUSALS[status]
        case status:
            raise RuntimeError(f"statut inattendu du récapitulatif d'une avance : {status}")


def conclude_money(validated: Mapping[str, Any]) -> list[Segment]:
    """La phrase qui suit « Valider » ou « Me rembourser plutôt », d'après ce que la validation a noté."""
    advance = validated["avance"]
    owed = euros(advance["total_cents"])
    waiting = advance["state"] == "pending_confirmation"
    confirms = _confirms(PersonneNommee.model_validate(validated["payer"]))
    if validated["decision"] == "rembourser":
        said = (
            f"{confirms} ; le compte joint lui rendra {owed}."
            if waiting
            else f"Vire-toi {owed} depuis le compte joint, je le verrai passer."
        )
        return [Segment(t="gras", v="D'accord."), Segment(t="txt", v=f" {said}")]
    if waiting:
        return [Segment(t="gras", v="C'est noté."), Segment(t="txt", v=f" {confirms}.")]
    month = date.fromisoformat(advance["deduct_month"])
    carried = validated["carried_cents"]
    paid = (
        f"tu verses {euros(validated['transfer_after_cents'])}"
        if carried is None
        else f"il passe à {euros(0)}, et {euros(carried)} se retirent de celui {_of_month(_next(month))}"
    )
    withdrawn = f"retirés de ton virement {_of_month(month)} : {paid}"
    return [
        Segment(t="gras", v="C'est noté."),
        Segment(t="txt", v=f" Le compte joint te doit {owed}, {withdrawn}."),
    ]


def euros(cents: int) -> str:
    """« 20 € », « 102,40 € », « 1 062,40 € » : les centimes seulement s'il y en a."""
    whole, rest = divmod(cents, 100)
    written = f"{whole:,}".replace(",", "\u202f")
    return f"{written},{rest:02d}\u00a0€" if rest else f"{written}\u00a0€"


def _advance_summary(content: MoneyContent) -> list[Segment]:
    count = len(content.lines)
    plural = "s" if count > 1 else ""
    listed = ", ".join(f"{line.label} {euros(line.amount.amount_cents)}" for line in content.lines)
    paid_by = f"payée{plural} par {_name(content.payer)}"
    return [
        Segment(t="gras", v=f"{_COUNTS[count - 1]} charge{plural} à deux, {paid_by} :"),
        Segment(t="txt", v=f" {listed}. "),
        *_owed(content, "les" if count > 1 else "la"),
    ]


def _expense_summary(content: MoneyContent) -> list[Segment]:
    (line,) = content.lines
    where = line.label if content.place is None else f"{line.label}, {content.place}"
    paid_by = f"payé par {_name(content.payer)}."
    return [
        Segment(t="txt", v="Si j'ai bien compris : "),
        Segment(t="gras", v=where),
        Segment(t="txt", v=f", {euros(line.amount.amount_cents)}. "),
        Segment(t="txt", v=f"En liquide, {paid_by} " if content.cash else f"{_capitalized(paid_by)} "),
        *_owed(content, "le"),
    ]


def _owed(content: MoneyContent, pronoun: str) -> list[Segment]:
    """Ce que le joint doit, puis le virement d'où il se retire ; dite pour l'autre, elle attend toujours sa
    confirmation (`budget_note_une_avance`), et rien ne se retire avant."""
    owed = euros(content.owed.amount_cents)
    if content.state == "pending_confirmation":
        return [
            Segment(t="gras", v=f"Le compte joint lui doit {owed}."),
            Segment(t="txt", v=f" {_confirms(content.payer)}."),
        ]
    assert content.deduct_month is not None  # noqa: S101  # une avance confirmée a son mois de retrait
    assert content.transfer_before is not None and content.transfer_after is not None  # noqa: S101
    month = date.fromisoformat(f"{content.deduct_month}-01")
    after, before = euros(content.transfer_after.amount_cents), euros(content.transfer_before.amount_cents)
    withdrawn = f" Je {pronoun} retire de ton virement {_of_month(month)} : {after} au lieu de {before}"
    if content.carried is not None:
        rest = euros(content.carried.amount_cents)
        withdrawn += f" ; les {rest} qui restent, de celui {_of_month(_next(month))}"
    return [Segment(t="gras", v=f"Le compte joint te doit {owed}."), Segment(t="txt", v=f"{withdrawn}.")]


def _name(payer: PersonneNommee) -> str:
    if payer.is_me:
        return "toi"
    return payer.first_name or "l'autre"


def _confirms(payer: PersonneNommee) -> str:
    return f"{_capitalized(_name(payer))} le confirmera dans son Budget"


def _capitalized(text: str) -> str:
    return text[:1].upper() + text[1:]


def _of_month(month: date) -> str:
    name = NOMS_DES_MOIS[month.month - 1]
    return f"d'{name}" if name[0] in "aeiou" else f"de {name}"


def _next(month: date) -> date:
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def _day(day: date) -> str:
    return "1er" if day.day == 1 else str(day.day)


def _amount(cents: int) -> Montant:
    return Montant(amount_cents=cents, currency="EUR")


def _optional_amount(cents: int | None) -> Montant | None:
    return None if cents is None else _amount(cents)
