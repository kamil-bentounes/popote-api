"""La branche `declarer_charges` du fil : les charges du foyer dites en conversation, thème par thème (plan
0.5 IA, I20).

La progression vit à deux endroits. Le brouillon du Budget, relu à chaque tour (`budget_lit_brouillon`), dit
ce qui est posé et fait foi ; jamais l'historique, qui ne garde que douze messages. Ses montants ne servent
qu'à reconnaître une charge déjà posée : ils ne partent jamais chez le modèle. L'état du fil
(`ChargesProgress`) ne garde que ce que la base ne sait pas : le thème demandé, ceux où la personne n'a rien,
les lignes dites et pas encore posées, et si les oublis ont été rappelés.

Le modèle (tâche `declarer_charges`) range une phrase en vrac, charge par charge, dans son thème, et ne
calcule rien : un montant que la phrase ne dit pas est écarté. La pastille du catalogue donne le thème et la
nature. Une charge dite deux fois, ou déjà posée, ne se dit qu'une fois. Les lignes dites passent dans un bloc
`charges` qui remplace le précédent : rien n'est noté avant la validation, qui les pose toutes
(`ia_valide_le_bloc`). Les sept thèmes faits, les oublis fréquents, tirés du catalogue moins ce qui est posé,
sont rappelés une fois.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from string import Template
from typing import Annotated, Final, Literal, Protocol
from uuid import UUID

from langgraph.runtime import Runtime
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from popote_api.domain.budget.catalogue import (
    OUBLIS,
    THEMES,
    Nature,
    Oubli,
    Pastille,
    Periode,
    oublis_a_rappeler,
    pastille,
    themes_de,
)
from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.blocs import DeclaredCharge, DeclaredCharges
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.graphes.aider import destination
from popote_api.ia.graphes.etat import (
    ANSWER_MODES,
    Answer,
    AnswerMode,
    BlockRef,
    ChargesProgress,
    ThreadState,
    TurnContext,
)
from popote_api.ia.graphes.parent import Branch
from popote_api.ia.outils.ecrans import Catalogue, fold
from popote_api.ia.retenue_chiffres import allowed_numbers
from popote_api.ia.routeur import Request, Served, Structurer, Unavailable, UnavailableReason
from popote_api.ia.segments import Segment
from popote_api.infra.db import Base
from popote_api.schemas.valeurs import sans_controle

PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "declarer_charges" / "ranger.v3.md"
BUDGET_SCREEN: Final = "/budget"
READ_DRAFT: Final = "select public.budget_lit_brouillon() as brouillon"

NOT_STARTED: Final = (
    "Ton budget n'est pas encore commencé : commence-le dans le Budget, puis dis-moi tes charges."
)
POSED: Final = "Ton budget est déjà posé : ses charges se changent dans le Budget."
PAUSED: Final = "Ton budget est en pause : ses charges se changent dans le Budget."
OUTAGE: Final = "Je ne peux pas noter tes charges pour le moment. Réessaie dans un instant."
AT_LIMIT: Final = "J'ai atteint ma limite pour le moment. Réessaie un peu plus tard."
NOT_UNDERSTOOD: Final = (
    "Je n'ai pas compris. Dis-moi une charge et son montant, par exemple « électricité 60 »."
)
TO_VALIDATE: Final = "Vérifie, puis valide : rien n'est noté avant."
DONE: Final = "C'est fait : tes charges sont dans ton budget."

type Label = Annotated[str, BeforeValidator(sans_controle), Field(min_length=1, max_length=80)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SaidCharge(_Strict):
    label: Label
    code: str | None
    theme: Annotated[int, Field(ge=1, le=7)]
    amount_euros: Annotated[float, Field(gt=0, le=99_999)]
    period: Periode
    due_month: Annotated[int, Field(ge=1, le=12)] | None
    nature: Nature
    scope: Literal["shared", "mine"]


class SaidCharges(_Strict):
    """Ce que rend `declarer_charges` : les charges que la phrase dit, et les thèmes où il n'y a rien."""

    lines: Annotated[list[SaidCharge], Field(max_length=20)]
    nothing_for: Annotated[list[Annotated[int, Field(ge=1, le=7)]], Field(max_length=7)]


class DraftCharge(BaseModel):
    label: str
    code: str | None
    theme: int
    amount_cents: int


class Draft(BaseModel):
    """`public.budget_lit_brouillon()` : l'état du plan (nul sans plan), les charges que la personne voit."""

    state: Literal["drafting", "posed", "paused"] | None = Field(alias="etat")
    charges: list[DraftCharge]


class Drafts(Protocol):
    async def read(self, person: UUID) -> Draft: ...


class ChargesWriter(Protocol):
    async def create_charges(self, turn: TurnContext, charges: DeclaredCharges) -> BlockRef: ...


@dataclass(frozen=True, slots=True)
class DatabaseDrafts:
    """Sous la RLS du Budget : les charges à deux, et celles de la place de la personne."""

    base: Base

    async def read(self, person: UUID) -> Draft:
        async with self.base.personne(person) as cursor:
            await cursor.execute(READ_DRAFT)
            row = await cursor.fetchone()
        assert row is not None  # noqa: S101  # une lecture sans `from` rend une ligne
        return Draft.model_validate(row["brouillon"])


def _keys(charge: DraftCharge | DeclaredCharge) -> set[str]:
    """Une charge est la même qu'une autre par son nom, ou par sa pastille et son montant : deux forfaits
    mobiles à deux prix sont deux charges, le crédit auto dit dans deux thèmes n'en est qu'une."""
    by_name = f"nom:{fold(charge.label)}"
    return {by_name, f"code:{charge.code}:{charge.amount_cents}"} if charge.code else {by_name}


def themes_prompt() -> str:
    """Les sept thèmes et leurs pastilles, avec les oublis qui n'en sont pas une (les impôts, les cadeaux)."""
    rows = []
    for theme in THEMES:
        items: list[Pastille | Oubli] = [*theme.pastilles]
        items += [oubli for oubli in OUBLIS if oubli.theme == theme.number and pastille(oubli.code) is None]
        named = ", ".join(f"{item.label} ({item.code})" for item in items)
        rows.append(f"{theme.number}. {theme.label} : {named}")
    return "\n".join(rows)


def charges_message(demand: str, progress: ChargesProgress, pseudonyms: Pseudonyms) -> Message:
    """La phrase de la personne, et ce que Popote vient de lui demander : « rien » vaut pour ce thème."""
    if progress["reminded"]:
        asked = [Text(delimit(Provenance.SYSTEM, "Popote vient de rappeler les oublis fréquents."))]
    elif progress["theme"] is not None:
        asked = [Text(delimit(Provenance.SYSTEM, f"Popote vient de demander le thème {progress['theme']}."))]
    else:
        asked = []
    return Message(Role.USER, (*asked, Text(delimit(Provenance.MINE, pseudonyms.mask(demand)))))


@dataclass(frozen=True, slots=True)
class _Sorted:
    """Les lignes d'un tour : à proposer, déjà posées, et à redire (avec la phrase qui le demande)."""

    lines: list[DeclaredCharge]
    known: list[str]
    to_say_again: list[str]


def placed(code: str | None, theme: int, nature: Nature) -> tuple[str | None, int, Nature]:
    """Le code, le thème et la nature qu'une charge garde : sa pastille borne le thème et donne la nature, un
    oubli fréquent les donne ; un code hors du catalogue est oublié."""
    if code is not None and (known := pastille(code)) is not None:
        themes = themes_de(code)
        return code, theme if theme in themes else themes[0], known.nature
    if (oubli := next((oubli for oubli in OUBLIS if oubli.code == code), None)) is not None:
        return code, oubli.theme, oubli.nature
    return None, theme, nature


def _declared(line: SaidCharge, allowed: frozenset[Fraction], pseudonyms: Pseudonyms) -> DeclaredCharge | str:
    label = pseudonyms.unmask(line.label)[:80]
    cents = (Decimal(str(line.amount_euros)) * 100).quantize(Decimal(1), ROUND_HALF_UP)
    if Fraction(int(cents), 100) not in allowed:
        return f"Je n'ai pas trouvé le montant de {label} dans ton message : redis-le-moi."
    code, theme, nature = placed(line.code, line.theme, line.nature)
    if line.period != "month" and line.due_month is None:
        return f"{label} tombe quel mois ?"
    try:
        return DeclaredCharge(
            label=label,
            code=code,
            theme=theme,
            amount_cents=int(cents),
            period=line.period,
            due_month=None if line.period == "month" else line.due_month,
            nature=nature,
            scope=line.scope,
        )
    except ValidationError:
        return f"Je n'ai pas pu noter {label} : redis-la autrement."


def sort_lines(
    said: SaidCharges, pending: list[DeclaredCharge], draft: Draft, demand: str, pseudonyms: Pseudonyms
) -> _Sorted:
    """Les lignes en attente, moins celles que le brouillon a posées, puis celles du tour : une ligne redite
    remplace celle qui attendait, une charge posée ne revient pas."""
    posed = set().union(*(_keys(charge) for charge in draft.charges))
    lines = [line for line in pending if not _keys(line) & posed]
    allowed = allowed_numbers([demand])
    known: list[str] = []
    to_say_again: list[str] = []
    told: set[str] = set()
    for said_line in said.lines:
        match _declared(said_line, allowed, pseudonyms):
            case str(sentence):
                to_say_again.append(sentence)
            case line:
                keys = _keys(line)
                if keys & posed:
                    known.append(line.label)
                elif not keys & told:
                    told |= keys
                    lines = [*(kept for kept in lines if not _keys(kept) & keys), line]
    return _Sorted(lines, known, to_say_again)


def _theme_question(number: int, again: bool) -> str:
    theme = THEMES[number - 1]
    if again:
        return f"Autre chose pour {theme.label} ? Sinon, dis « rien »."
    examples = ", ".join(p.label.lower() for p in theme.pastilles[:3])
    return f"{theme.label} : {examples}… Dis-moi le montant de chacune, ou « rien »."


def current_theme(
    asked: int | None, nothing: list[int], draft: Draft, lines: list[DeclaredCharge]
) -> int | None:
    """Le thème demandé reste en cours jusqu'à ce que la personne dise qu'il n'y a rien d'autre ; ensuite,
    le premier où rien n'est posé, dit ou écarté."""
    if asked is not None and asked not in nothing:
        return asked
    covered = {charge.theme for charge in draft.charges} | {line.theme for line in lines} | set(nothing)
    return next((theme.number for theme in THEMES if theme.number not in covered), None)


def _answer(text: str, mode: AnswerMode = "normal", back_at: str | None = None) -> Answer:
    return Answer(
        segments=[Segment(t="txt", v=text)],
        action=None,
        mode=mode,
        back_at=back_at,
        served_by=None,
        reduced_reason=None,
        remaining_today=None,
    )


def build_charges_branch(
    router: Structurer,
    drafts: Drafts,
    blocks: ChargesWriter,
    catalogue: Catalogue,
    prompt: Path = PROMPT_PATH,
) -> Branch:
    """`prompt` : une autre version de la consigne, que l'exécuteur des évaluations compare."""
    system = Template(prompt.read_text(encoding="utf-8")).substitute(themes=themes_prompt())

    async def declare_charges(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        turn = runtime.context
        draft = await drafts.read(turn.person)
        if draft.state != "drafting":
            answer = _answer({None: NOT_STARTED, "posed": POSED, "paused": PAUSED}[draft.state])
            answer["action"] = destination(BUDGET_SCREEN, catalogue, turn.viewer, turn.today)
            return {"answer": answer, "charges": None}
        started = state.get("charges")
        progress = started or ChargesProgress(theme=None, nothing=[], said=[], block=None, reminded=False)
        abandoned = progress["block"] is not None and progress["block"] == state.get("abandoned_block")
        pending = [] if abandoned else [DeclaredCharge.model_validate(line) for line in progress["said"]]
        pseudonyms = Pseudonyms(turn.member_names, turn.other_member_name)
        outcome = await router.structure(
            Request(
                graph="declarer_charges",
                node="ranger",
                task="declarer_charges",
                household_id=turn.household,
                person_id=turn.person,
                turn_id=turn.turn,
                system=system,
                messages=(charges_message(state["demand"], progress, pseudonyms),),
                member_names=turn.member_names,
            ),
            SaidCharges,
        )
        match outcome:
            case Served(value=structured, mode=served_mode):
                said, mode = structured.value, ANSWER_MODES[served_mode]
            case Unavailable(reason=UnavailableReason.LIMIT, back_at=back_at):
                at = None if back_at is None else back_at.isoformat()
                return {"answer": _answer(AT_LIMIT, "rest", at), "charges": started}
            case _:
                return {"answer": _answer(OUTAGE), "charges": started}
        lines = sort_lines(said, pending, draft, state["demand"], pseudonyms)
        nothing = sorted({*progress["nothing"], *said.nothing_for})
        sentences = [f"{label} est déjà dans ton budget." for label in lines.known] + lines.to_say_again
        theme = current_theme(progress["theme"], nothing, draft, lines.lines)
        reminded, finished = progress["reminded"], False
        if started is not None and not reminded and not said.lines and not said.nothing_for:
            sentences.append(NOT_UNDERSTOOD)
        if lines.lines:
            sentences.append(TO_VALIDATE)
        posed = {charge.code for charge in draft.charges} | {line.code for line in lines.lines}
        if theme is not None:
            sentences.append(_theme_question(theme, again=theme == progress["theme"]))
        elif not reminded and (forgotten := oublis_a_rappeler(frozenset(code for code in posed if code))):
            reminded = True
            names = ", ".join(oubli.label for oubli in forgotten)
            sentences.append(f"Les sept thèmes sont faits. Souvent oubliées : {names}. En as-tu ?")
        elif said.lines:
            sentences.append("Autre chose ?")
        else:
            finished = not lines.lines
            sentences.append(DONE if finished else "Valide, et c'est fait.")
        update: ThreadState = {"answer": _answer(" ".join(sentences), mode)}
        block: BlockRef | None = None
        if lines.lines:
            block = await blocks.create_charges(turn, DeclaredCharges(lines=lines.lines))
            update["pending_block"] = block
        if finished:
            update["charges"] = None
            return update
        said_lines = [line.model_dump(mode="json") for line in lines.lines]
        block_id = None if block is None else block["id"]
        progress = ChargesProgress(
            theme=theme, nothing=nothing, said=said_lines, block=block_id, reminded=reminded
        )
        update["charges"] = progress
        return update

    return declare_charges
