"""Les jeux de dialogue (plan des évaluations, § 7, I14 étendue) : `declarer_charges` joué phrase après
phrase, la branche entière sur un brouillon tenu en mémoire, l'état du fil gardé d'un tour à l'autre comme
en ligne ; une passe au modèle par phrase.

Un dialogue suit trois sortes de pas : une phrase dite à la branche ; une phrase servie par une autre branche,
qui laisse l'état des charges et retire le bloc proposé, comme l'ouverture d'un tour ; une validation, qui
pose le bloc que la dernière phrase a proposé. Rien n'est posé autrement : la branche n'écrit qu'un bloc."""

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from fractions import Fraction
from string import Template
from typing import Annotated, Final, Literal
from uuid import UUID

from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field

from popote_api.domain.budget.catalogue import Periode
from popote_api.ia.adaptateurs.base import (
    Call,
    InvalidOutputError,
    Message,
    ModelClient,
    RefusalError,
    Reply,
    Structured,
    Usage,
    reply,
)
from popote_api.ia.blocs import DeclaredCharge, DeclaredCharges
from popote_api.ia.charge import Pseudonyms
from popote_api.ia.evals.jeux import Case
from popote_api.ia.evals.sujets import Judged, Tally, pair
from popote_api.ia.graphes import declarer_charges
from popote_api.ia.graphes.etat import BlockRef, ChargesProgress, ThreadState, TurnContext
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.retenue_chiffres import allowed_numbers
from popote_api.ia.routeur import Declined, Outcome, Request, Served, Unavailable, UnavailableReason
from popote_api.ia.trace import Mode

# Les phrases d'un dialogue au plus : la réserve de la passe en couvre autant par cas.
MAX_TURNS: Final = 30
_HOUSEHOLD: Final = UUID("00000000-0000-4000-8000-00000000d1a1")
_PERSON: Final = UUID("00000000-0000-4000-8000-00000000d1a2")
_STARTED_AT: Final = datetime(2026, 12, 14, 20, tzinfo=UTC)


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Says(_Closed):
    personne: str = Field(min_length=1)


class _Elsewhere(_Closed):
    ailleurs: str = Field(min_length=1)


class _Validates(_Closed):
    valide: Literal[True]


class _DialogueInput(_Closed):
    tours: tuple[_Says | _Elsewhere | _Validates, ...] = Field(min_length=1)
    prenoms: tuple[str, ...] = ()

    def sentences(self) -> list[str]:
        return [step.personne for step in self.tours if isinstance(step, _Says)]


class _Line(_Closed):
    # Le début des mots du libellé, comme une ligne de `declarer_charges`.
    libelle: str = Field(pattern=r"\w")
    code: str | None
    theme: int = Field(ge=1, le=7)
    centimes: int = Field(gt=0)
    periode: Periode = "month"
    mois: int | None = Field(default=None, ge=1, le=12)
    portee: Literal["shared", "mine"] = "shared"


class _Reading(_Closed):
    lignes: tuple[_Line, ...] = ()
    rien: tuple[Annotated[int, Field(ge=1, le=7)], ...] = ()


class _DialogueExpected(_Closed):
    # Ce que le modèle tire de chaque phrase dite à la branche, dans l'ordre : ce que rejoue le mode simulé.
    lectures: tuple[_Reading, ...]
    # Les charges posées à la fin du dialogue, ni plus ni moins.
    posees: tuple[_Line, ...] = Field(min_length=1)
    # Les sept thèmes faits, les oublis fréquents sont rappelés.
    rappel: bool = False


class ChargesDialogue:
    """`declarer_charges` sur un dialogue entier (tâche `declarer_charges`). Mesures : `aucune_charge_perdue`
    (chaque charge attendue posée), `sans_charge_inventee` (aucune posée que le dialogue ne dit pas) et, si le
    cas l'attend, `oublis_rappeles` ; puis, sur les charges posées et retrouvées par leur libellé, les erreurs
    de `themes`, de `montants` et de `portees`, comptées par charge."""

    task = "declarer_charges"
    max_calls = MAX_TURNS

    def __init__(self, prompt: int | None = None) -> None:
        path = declarer_charges.PROMPT_PATH
        self.prompt = int(path.stem.rsplit(".v", 1)[1]) if prompt is None else prompt
        self._prompt = path.with_name(f"ranger.v{self.prompt}.md")
        self._system = Template(self._prompt.read_text(encoding="utf-8")).substitute(
            themes=declarer_charges.themes_prompt()
        )
        self._catalogue = load_catalogue()

    def check(self, case: Case) -> None:
        given = _DialogueInput.model_validate(case.entree)
        expected = _DialogueExpected.model_validate(case.attendu)
        sentences = given.sentences()
        if not sentences:
            raise ValueError("aucune phrase dite à la branche")
        if len(sentences) > MAX_TURNS:
            raise ValueError(f"plus de {MAX_TURNS} phrases dites à la branche")
        befores = (None, *given.tours[:-1])
        if any(
            isinstance(step, _Validates) and not isinstance(before, _Says)
            for before, step in zip(befores, given.tours, strict=True)
        ):
            raise ValueError("une validation suit une phrase dite à la branche")
        if len(expected.lectures) != len(sentences):
            raise ValueError("une lecture par phrase dite à la branche")
        for sentence, reading in zip(sentences, expected.lectures, strict=True):
            allowed = allowed_numbers([sentence])
            if any(Fraction(line.centimes, 100) not in allowed for line in reading.lignes):
                raise ValueError("un montant que sa phrase ne porte pas : le tour l'écarte")

    def system(self, case: Case) -> str:
        return self._system

    def messages(self, case: Case) -> tuple[Message, ...]:
        given = _DialogueInput.model_validate(case.entree)
        progress = ChargesProgress(theme=None, nothing=[], said=[], block=None, reminded=False)
        first = given.sentences()[0]
        return (declarer_charges.charges_message(first, progress, Pseudonyms(given.prenoms)),)

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _DialogueInput.model_validate(case.entree)
        expected = _DialogueExpected.model_validate(case.attendu)
        router = EvaluatedRouter(client, call, self.task)
        budget = _Budget()
        branch = declarer_charges.build_charges_branch(router, budget, budget, self._catalogue, self._prompt)
        runtime = Runtime(context=_turn(given.prenoms))
        state: ThreadState = {}
        block: BlockRef | None = None
        reminded = False
        for step in given.tours:
            match step:
                case _Says(personne=demand):
                    update = await branch({**state, "demand": demand}, runtime=runtime)
                    state = {**state, "charges": update.get("charges")}
                    block = update.get("pending_block")
                    progress = state["charges"]
                    reminded = reminded or (progress is not None and progress["reminded"])
                case _Elsewhere():
                    block = None
                # Une phrase perdue n'a rien proposé : sa validation ne pose rien.
                case _Validates() if block is not None:
                    budget.validate(block)
                    block = None
        measures, tallies = _measures(expected, budget.posed, reminded=reminded)
        return Judged(measures, router.usage, tallies)

    def ideal(self, case: Case) -> tuple[Reply, ...]:
        expected = _DialogueExpected.model_validate(case.attendu)
        return tuple(
            reply(
                declarer_charges.SaidCharges(
                    lines=[_said(line) for line in reading.lignes], nothing_for=list(reading.rien)
                ).model_dump_json()
            )
            for reading in expected.lectures
        )


def _said(line: _Line) -> declarer_charges.SaidCharge:
    return declarer_charges.SaidCharge(
        label=line.libelle,
        code=line.code,
        theme=line.theme,
        amount_euros=line.centimes / 100,
        period=line.periode,
        due_month=line.mois,
        nature=declarer_charges.placed(line.code, line.theme, "fixed")[2],
        scope=line.portee,
    )


def _turn(names: tuple[str, ...]) -> TurnContext:
    return TurnContext(
        thread=UUID(int=1),
        turn=UUID(int=2),
        person=_PERSON,
        household=_HOUSEHOLD,
        viewer=Viewer(household=_HOUSEHOLD, is_owner=True, other_member=None),
        member_names=names,
        other_member_name=None,
        today=date(2026, 12, 14),
        started_at=_STARTED_AT,
        token=UUID(int=3),
        target=None,
    )


def _measures(
    expected: _DialogueExpected, posed: list[DeclaredCharge], *, reminded: bool
) -> tuple[dict[str, bool], dict[str, Tally]]:
    matches = pair([line.libelle for line in expected.posees], posed, lambda charge: charge.label)
    found = [(line, kept) for line, kept in zip(expected.posees, matches, strict=True) if kept is not None]
    measures = {
        "aucune_charge_perdue": len(found) == len(expected.posees),
        "sans_charge_inventee": len(found) == len(posed),
    }
    if expected.rappel:
        measures["oublis_rappeles"] = reminded
    if not found:
        return measures, {}
    return measures, {
        "themes": Tally(sum(kept.theme != line.theme for line, kept in found), len(found)),
        "montants": Tally(sum(kept.amount_cents != line.centimes for line, kept in found), len(found)),
        "portees": Tally(sum(kept.scope != line.portee for line, kept in found), len(found)),
    }


@dataclass
class EvaluatedRouter:
    """Le routeur vu d'un graphe : chaque demande part sur le maillon évalué, sans repli. Une sortie illisible
    vaut une panne, une sortie refusée un refus, comme en ligne, et l'usage devient inconnu ; une erreur du
    fournisseur remonte à l'exécution, qui arrête la passe."""

    client: ModelClient
    call: Call
    task: str
    usage: Usage | None = field(default_factory=Usage)

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Structured[T]]:
        call = replace(self.call, system=request.system, messages=request.messages)
        try:
            output = await self.client.structure(call, schema)
        except InvalidOutputError:
            self.usage = None
            return Unavailable(self.task, UnavailableReason.OUTAGE, None)
        except RefusalError:
            self.usage = None
            return Declined(self.task)
        if self.usage is not None:
            self.usage += output.result.usage
        return Served(output, call.link, Mode.NORMAL, attempts=1)


@dataclass
class _Budget:
    """Le brouillon du Budget, commencé : un bloc proposé n'y entre qu'à sa validation."""

    posed: list[DeclaredCharge] = field(default_factory=list)
    blocks: dict[str, DeclaredCharges] = field(default_factory=dict)

    async def read(self, person: UUID) -> declarer_charges.Draft:
        charges = [charge.model_dump() for charge in self.posed]
        return declarer_charges.Draft.model_validate({"etat": "drafting", "charges": charges})

    async def create_charges(self, turn: TurnContext, charges: DeclaredCharges) -> BlockRef:
        block = BlockRef(id=str(UUID(int=len(self.blocks) + 1)), version=1)
        self.blocks[block["id"]] = charges
        return block

    def validate(self, block: BlockRef) -> None:
        self.posed.extend(self.blocks[block["id"]].lines)
