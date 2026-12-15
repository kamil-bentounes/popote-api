"""Le récapitulatif et sa validation dans le graphe parent (plan 0.5 IA, I13c) : le tour qui propose un bloc
se ferme dessus, s'arrête (`interrupt`), puis la reprise relit ce que la validation a écrit et le dit.

La branche `noter_repas` est simulée : son graphe a ses propres tests (`test_noter_repas.py`). La base réelle
(création et remplacement d'un bloc, son résultat) est dans `tests/integration/ia/test_blocs.py`.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime
from langgraph.types import Command
from pydantic import BaseModel

from popote_api.ia.blocs import MEAL_QUESTION, RecapLine, RecapQuantity, compose_recap
from popote_api.ia.graphes.etat import (
    Answer,
    BlockRef,
    HouseholdContext,
    MealTarget,
    ThreadState,
    TurnContext,
)
from popote_api.ia.graphes.parent import VALIDATE, build_thread_graph
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.rapprochement import recap_answer
from popote_api.ia.routeur import Outcome, Request, Unavailable, UnavailableReason

PERSON = UUID("00000000-0000-4000-8000-0000000000a1")
HOUSEHOLD = UUID("00000000-0000-4000-8000-0000000000f0")
THREAD = UUID("00000000-0000-4000-8000-0000000000c3")
TODAY = date(2026, 11, 20)
CATALOGUE = load_catalogue()
DEMAND = "J'ai mangé une pomme, du pain et un yaourt"
LUNCH = MealTarget(day=TODAY, meal="lunch", portion_id=None)


class Router:
    """Un repas dit s'aiguille sans appel ; le reste retombe sur `repondre`, routeur en panne."""

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Any]:
        return Unavailable(request.task, UnavailableReason.OUTAGE, None)


async def no_context(person: UUID) -> HouseholdContext:
    return HouseholdContext('<donnee origine="moi">contexte</donnee>', carries_health_data=False)


@dataclass
class MealBranch:
    """Une branche qui propose un bloc neuf à chaque tour, comme `meal_branch` ; un bouton tapé pendant que
    le récapitulatif attend y renvoie."""

    blocks: list[BlockRef] = field(default_factory=list)
    awaited: list[BlockRef | None] = field(default_factory=list)

    async def __call__(self, state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        awaited = state.get("awaited_recap")
        self.awaited.append(awaited)
        if awaited is not None and recap_answer(state["demand"]):
            return {"answer": answer("Touche le bouton."), "pending_block": awaited}
        block = BlockRef(id=str(uuid4()), version=1)
        self.blocks.append(block)
        return {"answer": answer("Voici ton déjeuner."), "pending_block": block}


async def other_subject(state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
    return {"answer": answer("Il fait beau.")}


def answer(text: str) -> Answer:
    return Answer(segments=[{"t": "txt", "v": text}], action=None, mode="normal", back_at=None)


@dataclass
class Effects:
    """Ce que `ia_valide_le_bloc` aurait écrit, par bloc ; et chaque lecture qu'en fait le graphe."""

    written: dict[str, dict[str, Any]] = field(default_factory=dict)
    reads: list[UUID] = field(default_factory=list)

    async def __call__(self, turn: TurnContext, block: UUID) -> dict[str, Any] | None:
        self.reads.append(block)
        return self.written.get(str(block))


@dataclass
class Thread:
    """Un fil d'essai ; chaque appel construit un graphe neuf sur le même saver, comme un processus neuf."""

    meal: MealBranch = field(default_factory=MealBranch)
    effects: Effects = field(default_factory=Effects)
    saver: InMemorySaver = field(default_factory=InMemorySaver)
    events: list[Any] = field(default_factory=list)
    config: RunnableConfig = field(default_factory=lambda: {"configurable": {"thread_id": f"{THREAD}.0"}})

    def _graph(self) -> Any:
        return build_thread_graph(
            router=Router(),
            catalogue=CATALOGUE,
            read_context=no_context,
            read_effect=self.effects,
            branches={"repondre": other_subject, "noter_repas": self.meal},
            checkpointer=self.saver,
        )

    async def _run(self, graph_input: Any) -> dict[str, Any]:
        graph = self._graph()
        context = TurnContext(
            thread=THREAD,
            turn=uuid4(),
            person=PERSON,
            household=HOUSEHOLD,
            viewer=Viewer(household=HOUSEHOLD, is_owner=False, other_member=None),
            member_names=("Sam", "Léa"),
            other_member_name="Léa",
            today=TODAY,
            started_at=datetime(2026, 11, 20, 12, 30, tzinfo=UTC),
            token=uuid4(),
            target=LUNCH,
        )
        self.events = []
        async for event in graph.astream(
            graph_input,
            self.config,
            context=context,
            stream_mode=["custom", "updates"],
            subgraphs=True,
            durability="sync",
        ):
            self.events.append(event)
        return dict((await graph.aget_state(self.config)).values)

    async def say(self, demand: str) -> dict[str, Any]:
        return await self._run({"demand": demand, "resumed": None})

    async def resume(self, action: str, block_id: str) -> dict[str, Any]:
        return await self._run(Command(resume={"action": action, "block_id": block_id}))

    async def waiting_on(self) -> list[Any]:
        snapshot = await self._graph().aget_state(self.config)
        return [pending.value for pending in snapshot.interrupts]

    async def next_nodes(self) -> tuple[str, ...]:
        return tuple((await self._graph().aget_state(self.config)).next)

    def custom_events(self) -> list[Any]:
        return [payload for _, mode, payload in self.events if mode == "custom"]


def effect(
    day: date, *, lines: int = 3, goals_set: bool = True, value: int = 1200, goal: int = 2000
) -> dict[str, Any]:
    """La forme de `note_un_repas` (plan voisin, M4), réduite à ce que la conclusion lit."""
    return {
        "status": "ok",
        "entry": {
            "id": str(uuid4()),
            "version": 1,
            "kind": "repas",
            "day": day.isoformat(),
            "meal": "dejeuner",
        },
        "lines": [{"id": str(uuid4())} for _ in range(lines)],
        "today": {
            "journey": {
                "goals_set": goals_set,
                "energy": {"value": value, "goal": goal},
                "protein": {"value": 40, "goal": 90},
            }
        },
    }


def texts(state: dict[str, Any]) -> str:
    return "".join(segment["v"] for segment in state["answer"]["segments"])


# --- Le récapitulatif ---------------------------------------------------------------------------------------


def line(
    label: str, *, mark: str = "compris", kcal: int | None = 100, protein_g: float | None = 0.1
) -> RecapLine:
    return RecapLine.model_validate(
        {
            "id": uuid4(),
            "mark": mark,
            "label": label,
            "quantity": None if mark == "a_preciser" else RecapQuantity(value=100, unit="g"),
            "kcal": kcal,
            "protein_g": protein_g,
            "source": "ciqual",
            "food_id": None,
            "question": None,
            "already_noted": False,
        }
    )


def test_un_recapitulatif_complet_se_valide_et_son_total_tombe_juste_au_dixieme() -> None:
    recap = compose_recap(LUNCH, [line("pomme"), line("pain"), line("yaourt", mark="estime")])

    assert (recap.total.kcal, recap.total.protein_g, recap.total.estimated) == (300, 0.3, True)
    assert (recap.missing, recap.can_validate, recap.question) == (0, True, None)


def test_une_ligne_a_preciser_empeche_la_validation_et_ne_compte_pas_au_total() -> None:
    recap = compose_recap(LUNCH, [line("pomme"), line("pain", mark="a_preciser", kcal=None, protein_g=None)])

    assert (recap.total.kcal, recap.missing, recap.can_validate) == (100, 1, False)


def test_sans_repas_le_recapitulatif_pose_la_question_et_ne_se_valide_pas() -> None:
    recap = compose_recap(None, [line("pomme")])

    assert recap.question is not None
    assert recap.question.text == MEAL_QUESTION
    assert [(choice.label, choice.meal) for choice in recap.question.answers] == [
        ("Déjeuner", "lunch"),
        ("Dîner", "dinner"),
    ]
    assert (recap.missing, recap.can_validate) == (1, False)


# --- L'arrêt sur le bloc ------------------------------------------------------------------------------------


async def test_le_tour_du_recapitulatif_se_ferme_sur_son_bloc_et_s_arrete_sans_rien_lire() -> None:
    thread = Thread()

    state = await thread.say(DEMAND)

    block = thread.meal.blocks[0]
    assert state["issue"] == "repondu"
    assert state["pending_block"] == block
    assert state["messages"][-1]["block_ref"] == block
    assert await thread.next_nodes() == (VALIDATE,)
    assert await thread.waiting_on() == [block]
    assert thread.effects.reads == []
    assert thread.custom_events() == []


async def test_valider_relit_l_effet_dans_un_graphe_neuf_et_dit_ce_qui_reste() -> None:
    thread = Thread()
    await thread.say(DEMAND)
    block = thread.meal.blocks[0]
    thread.effects.written[block["id"]] = effect(TODAY)

    state = await thread.resume("valider", block["id"])

    assert texts(state) == "Tout est noté. 3 choses d'un coup. Il te reste 800 kcal aujourd'hui."
    assert state["answer"]["segments"][0] == {"t": "gras", "v": "Tout est noté."}
    assert thread.effects.reads == [UUID(block["id"])]
    assert (state["pending_block"], state["issue"]) == (None, "repondu")
    assert state["messages"][-1]["segments"] == state["answer"]["segments"]
    assert state["messages"][-1]["block_ref"] is None
    assert await thread.next_nodes() == ()


@pytest.mark.parametrize(
    ("written", "said"),
    [
        (effect(TODAY, lines=1), "Tout est noté. Il te reste 800 kcal aujourd'hui."),
        (effect(TODAY, lines=1, value=778), "Tout est noté. Il te reste 1\u202f222 kcal aujourd'hui."),
        (effect(date(2026, 11, 19)), "Tout est noté. 3 choses d'un coup."),
        (effect(TODAY, goals_set=False), "Tout est noté. 3 choses d'un coup."),
        (effect(TODAY, value=2100), "Tout est noté. 3 choses d'un coup."),
        ({"status": "replay"}, "Tout est noté."),
        ({"status": "ok", "fait": {"id": str(uuid4())}}, "C'est retenu."),
        (
            effect(TODAY) | {"person_id": str(PERSON)},
            "Tout est noté. 3 choses d'un coup. Il te reste 800 kcal aujourd'hui.",
        ),
        (effect(TODAY) | {"person_id": str(uuid4())}, "Tout est noté. 3 choses d'un coup."),
    ],
    ids=[
        "une-chose",
        "milliers",
        "hier",
        "sans-objectif",
        "objectif-depasse",
        "forme-inattendue",
        "fait",
        "mon-repas",
        "le-repas-de-l-autre",
    ],
)
async def test_la_conclusion_ne_dit_que_ce_que_l_effet_porte(written: dict[str, Any], said: str) -> None:
    thread = Thread()
    await thread.say(DEMAND)
    block = thread.meal.blocks[0]
    thread.effects.written[block["id"]] = written

    state = await thread.resume("valider", block["id"])

    assert texts(state) == said


async def test_abandonner_conclut_sans_rien_lire() -> None:
    thread = Thread()
    await thread.say(DEMAND)
    block = thread.meal.blocks[0]

    state = await thread.resume("abandonner", block["id"])

    assert texts(state) == "D'accord, je ne note rien."
    assert thread.effects.reads == []
    assert (state["pending_block"], state["effect"], state["issue"]) == (None, None, "repondu")
    # Une conclusion n'est pas la réponse d'un tour : « Ce n'est pas ça » ne s'y pose pas.
    assert state["messages"][-1]["turn_id"] is None


@pytest.mark.parametrize(
    "resume",
    [
        {"action": "valider", "block_id": str(uuid4())},
        {"action": "accepter", "block_id": "_"},
        {"action": "valider"},
    ],
    ids=["autre-bloc", "action-inconnue", "sans-bloc"],
)
async def test_une_reprise_qui_ne_parle_pas_du_bloc_en_attente_est_une_panne(
    resume: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    thread = Thread()
    await thread.say(DEMAND)
    block = thread.meal.blocks[0]
    if resume.get("block_id") == "_":
        resume["block_id"] = block["id"]

    state = await thread._run(Command(resume=resume))

    assert state["issue"] == "panne"
    assert thread.custom_events() == [{"event": "erreur", "issue": "panne"}]
    assert thread.effects.reads == []
    assert "valider" in caplog.text


async def test_un_bloc_valide_qui_n_a_rien_ecrit_est_une_panne() -> None:
    thread = Thread()
    await thread.say(DEMAND)
    block = thread.meal.blocks[0]

    state = await thread.resume("valider", block["id"])

    assert state["issue"] == "panne"
    assert thread.effects.reads == [UUID(block["id"])]


async def test_un_message_pendant_l_attente_joue_un_tour_neuf_et_laisse_l_arret() -> None:
    thread = Thread()
    await thread.say(DEMAND)

    state = await thread.say("Quel temps fait-il ?")

    assert texts(state) == "Il fait beau."
    assert (state["route"], state["pending_block"], state["issue"]) == ("repondre", None, "repondu")
    assert await thread.waiting_on() == []
    assert thread.effects.reads == []


async def test_un_bouton_tape_pendant_l_attente_va_au_recapitulatif_qui_attend_encore_sa_validation() -> None:
    thread = Thread()
    await thread.say(DEMAND)
    (block,) = thread.meal.blocks

    state = await thread.say("Une poignée")

    assert thread.meal.awaited == [None, block]
    assert (state["route"], state["pending_block"]) == ("noter_repas", block)
    answers = [message for message in state["messages"] if message["role"] == "assistant"]
    assert [message["block_ref"] for message in answers] == [block, None]
    assert await thread.waiting_on() == [block]
    thread.effects.written[block["id"]] = effect(TODAY)
    concluded = await thread.resume("valider", block["id"])
    assert concluded["issue"] == "repondu"


async def test_un_bouton_tape_sans_recapitulatif_qui_attend_suit_l_aiguillage_ordinaire() -> None:
    thread = Thread()

    state = await thread.say("Une poignée")

    assert (state["route"], thread.meal.awaited) == ("repondre", [])


async def test_un_nouveau_recapitulatif_remplace_l_arret_sur_l_ancien() -> None:
    thread = Thread()
    await thread.say(DEMAND)

    await thread.say("J'ai mangé une poire")

    first, second = thread.meal.blocks
    assert await thread.waiting_on() == [second]
    state = await thread.resume("valider", first["id"])
    assert state["issue"] == "panne"


async def test_la_phrase_de_la_personne_n_est_dans_aucun_journal(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    thread = Thread()
    await thread.say(DEMAND)
    block = thread.meal.blocks[0]
    thread.effects.written[block["id"]] = effect(TODAY)

    await thread.resume("valider", block["id"])

    assert "pomme" not in caplog.text
