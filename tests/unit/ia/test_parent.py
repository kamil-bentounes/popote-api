"""Le graphe parent « fil » (plan 0.5 IA, I7b) : un tour ouvre, lit le contexte en même temps qu'il aiguille,
passe la main à une branche, puis conclut ; une panne devient `issue = "panne"` et un événement `erreur`.

Le saver en mémoire suffit ici ; la base réelle (métadonnées, `checkpointer=False`, changement de foyer)
est dans `tests/integration/ia/test_graphe_parent.py`. Le modèle simulé passe le pare-feu de la charge,
comme dans le routeur. Données inventées.
"""

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.runtime import Runtime
from pydantic import BaseModel

from popote_api.ia.adaptateurs.base import Call, SimulatedModel, Text, reply
from popote_api.ia.charge import GuardedClient
from popote_api.ia.graphes.etat import Answer, HouseholdContext, Route, ThreadState, TurnContext
from popote_api.ia.graphes.naviguer import build_navigate_graph
from popote_api.ia.graphes.parent import (
    Branch,
    build_thread_graph,
    navigation_branch,
)
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.routeur import Declined, Outcome, Request, Served, Unavailable, UnavailableReason
from popote_api.ia.trace import Mode

QWEN = "groq/qwen/qwen3.8-27b"
PERSON = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER = UUID("00000000-0000-4000-8000-0000000000b2")
HOUSEHOLD = UUID("00000000-0000-4000-8000-0000000000f0")
THREAD = UUID("00000000-0000-4000-8000-0000000000c3")
STARTED_AT = datetime(2026, 11, 20, 11, 30, tzinfo=UTC)
CONTEXT = HouseholdContext('<donnee origine="moi">contexte-de-sam</donnee>', carries_health_data=False)
PROVIDER_TEXT = "texte-du-fournisseur"
CATALOGUE = load_catalogue()


def route(
    name: str, confidence: float = 0.9, difficulty: str = "directe", data_needed: Sequence[str] = ()
) -> str:
    return json.dumps(
        {"route": name, "confidence": confidence, "difficulty": difficulty, "data_needed": list(data_needed)}
    )


@dataclass
class Router:
    """Le routeur vu du graphe : il garde ce qu'il reçoit, et chaque appel passe le pare-feu de la charge."""

    replies: list[str] = field(default_factory=list)
    outcome: Unavailable | Declined | None = None
    delay: float = 0
    requests: list[Request] = field(default_factory=list)
    schemas: list[dict[str, Any]] = field(default_factory=list)

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Any]:
        self.requests.append(request)
        self.schemas.append(schema.model_json_schema())
        await asyncio.sleep(self.delay)
        if self.outcome is not None:
            return self.outcome
        model = SimulatedModel({QWEN: [reply(self.replies.pop(0))]})
        call = Call(QWEN, request.system, request.messages, max_output_tokens=200, timeout_seconds=5)
        structured = await GuardedClient(model, request.member_names).structure(call, schema)
        return Served(structured, QWEN, Mode.NORMAL, attempts=1)


@dataclass
class FakeBranch:
    """Une branche qui répond son nom, et garde le contexte du foyer qu'elle a reçu."""

    name: str
    error: Exception | None = None
    contexts: list[HouseholdContext | None] = field(default_factory=list)

    async def __call__(self, state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
        self.contexts.append(state.get("household_context"))
        if self.error is not None:
            raise self.error
        return {
            "answer": Answer(
                segments=[{"t": "txt", "v": f"réponse de {self.name}"}],
                action=None,
                mode="normal",
                back_at=None,
                served_by=None,
                reduced_reason=None,
                remaining_today=None,
            )
        }


@dataclass
class ContextReader:
    error: Exception | None = None
    delay: float = 0
    persons: list[UUID] = field(default_factory=list)

    async def __call__(self, person: UUID) -> HouseholdContext:
        self.persons.append(person)
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return CONTEXT


@dataclass
class Effects:
    """Ce que la validation a écrit, par bloc ; un bloc absent n'a pas été validé."""

    written: dict[UUID, dict[str, Any]] = field(default_factory=dict)

    async def __call__(self, turn: TurnContext, block: UUID) -> dict[str, Any] | None:
        return self.written.get(block)


@dataclass
class Turn:
    """Un fil d'essai : son graphe, ses branches, son saver, et ce que chaque tour a fait passer."""

    router: Router = field(default_factory=Router)
    reader: ContextReader = field(default_factory=ContextReader)
    answer: FakeBranch = field(default_factory=lambda: FakeBranch("repondre"))
    meal: FakeBranch | None = None
    routing_timeout: float = 5
    branch_timeout: float = 5
    saver: InMemorySaver = field(default_factory=InMemorySaver)
    effects: Effects = field(default_factory=Effects)
    events: list[Any] = field(default_factory=list)
    last_turn: UUID | None = None

    @property
    def branches(self) -> Mapping[Route, Branch]:
        branches: dict[Route, Branch] = {
            "repondre": self.answer,
            "naviguer": navigation_branch(build_navigate_graph(self.router, CATALOGUE)),
        }
        if self.meal is not None:
            branches["noter_repas"] = self.meal
        return branches

    async def play(
        self, demand: str, *, resumed: str | None = None, person: UUID = PERSON, thread: UUID = THREAD
    ) -> dict[str, Any]:
        graph = build_thread_graph(
            router=self.router,
            catalogue=CATALOGUE,
            read_context=self.reader,
            read_effect=self.effects,
            branches=self.branches,
            checkpointer=self.saver,
            routing_timeout=self.routing_timeout,
            branch_timeout=self.branch_timeout,
        )
        self.last_turn = uuid4()
        context = TurnContext(
            thread=thread,
            turn=self.last_turn,
            person=person,
            household=HOUSEHOLD,
            viewer=Viewer(household=HOUSEHOLD, is_owner=False, other_member=OTHER),
            member_names=("Sam", "Léa"),
            other_member_name="Léa",
            today=date(2026, 11, 20),
            started_at=STARTED_AT,
            token=uuid4(),
            target=None,
        )
        config: RunnableConfig = {"configurable": {"thread_id": f"{thread}.0"}}
        async for event in graph.astream(
            {"demand": demand, "resumed": resumed},
            config,
            context=context,
            stream_mode=["custom", "updates"],
            subgraphs=True,
            durability="sync",
        ):
            self.events.append(event)
        return dict((await graph.aget_state(config)).values)

    def custom_events(self) -> list[Any]:
        return [payload for _, mode, payload in self.events if mode == "custom"]


def go(screen: str, title: str) -> dict[str, Any]:
    return {"type": "go", "screen": screen, "title": title, "params": {}}


# --- L'aiguillage ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("demand", "action"),
    [
        ("Frigo", go("/frigo", "Frigo")),
        ("ouvre le frigo", go("/frigo", "Frigo")),
        ("Emmène-moi à la semaine !", go("/semaine", "Semaine")),
        ("la liste de courses", go("/courses", "Courses")),
        ("Ouvre les recettes", go("/recettes", "Recettes")),
    ],
)
async def test_un_nom_d_ecran_va_a_naviguer_sans_aucun_appel(demand: str, action: dict[str, Any]) -> None:
    turn = Turn()

    state = await turn.play(demand)

    assert state["route"] == "naviguer"
    assert state["answer"]["action"] == action
    assert state["answer"]["segments"] == [
        {"t": "txt", "v": "Je t'emmène sur l'écran "},
        {"t": "gras", "v": action["title"]},
    ]
    assert turn.router.requests == []
    assert turn.answer.contexts == []


async def test_le_bouton_d_une_reponse_reste_dans_le_fil_relu() -> None:
    state = await Turn().play("Emmène-moi au frigo")

    person, assistant = state["messages"]
    assert (person["action"], assistant["action"]) == (None, go("/frigo", "Frigo"))


@pytest.mark.parametrize(
    "demand",
    [
        "Ajoute du lait et des œufs aux courses",
        "tu peux mettre du pain sur la liste ?",
        "Enlève le beurre de ma liste de courses",
        "coche les tomates dans mes courses",
    ],
)
async def test_retoucher_la_liste_de_courses_dit_que_popote_ne_sait_pas_et_mene_a_la_liste(
    demand: str,
) -> None:
    """Popote n'écrit pas la liste (aucun plan ne le prévoit) : il le dit, sans modèle, et mène à l'écran où
    la personne le fait, jamais à « je ne trouve pas cet écran »."""
    turn = Turn()

    state = await turn.play(demand)

    assert state["route"] == "naviguer"
    assert state["answer"]["action"] == go("/courses", "Courses")
    assert state["answer"]["segments"] == [
        {
            "t": "txt",
            "v": "Je ne sais pas encore modifier ta liste de courses. Tu peux le faire sur l'écran ",
        },
        {"t": "gras", "v": "Courses"},
    ]
    assert turn.router.requests == []


async def test_un_bug_signale_en_retouchant_la_liste_mene_au_signalement_sans_parler_de_la_liste() -> None:
    turn = Turn()

    state = await turn.play("Ajoute du lait aux courses, il y a un bug")

    assert state["answer"]["action"] == go("/reglages/aide/bug", "Signaler un bug")
    assert state["answer"]["segments"] == [
        {"t": "txt", "v": "Je t'emmène sur l'écran "},
        {"t": "gras", "v": "Signaler un bug"},
    ]


@pytest.mark.parametrize(
    "demand", ["Qu'est-ce qui reste sur la liste de courses ?", "Note que j'ai fait les courses hier"]
)
async def test_une_question_sur_les_courses_reste_au_modele(demand: str) -> None:
    turn = Turn(router=Router(replies=[route("repondre")]))

    state = await turn.play(demand)

    assert state["route"] == "repondre"
    assert len(turn.router.requests) == 1


@pytest.mark.parametrize("demand", ["Le budget\u202f?", "Frigo ?"])
async def test_un_nom_d_ecran_en_question_demande_ce_qu_il_contient(demand: str) -> None:
    """« Le budget ? », un raccourci de la feuille de Popote, demande où en est le budget : le modèle
    aiguille, au lieu d'un écran où la personne est peut-être déjà."""
    turn = Turn(router=Router(replies=[route("repondre")]))

    state = await turn.play(demand)

    assert state["route"] == "repondre"
    assert len(turn.router.requests) == 1


async def test_un_ordre_d_aller_a_un_ecran_en_question_y_mene_sans_aucun_appel() -> None:
    turn = Turn()

    state = await turn.play("Montre-moi le budget ?")

    assert state["answer"]["action"] == go("/budget", "Budget")
    assert turn.router.requests == []


async def test_un_mot_de_bug_va_a_naviguer_sans_que_la_description_parte_a_un_modele() -> None:
    turn = Turn()

    state = await turn.play("il y a un bug quand Léa ouvre la semaine")

    assert state["route"] == "naviguer"
    assert turn.router.requests == []


@pytest.mark.parametrize("demand", ["J'ai mangé une pomme", "j\u2019ai bu un café", "J'ai pris un yaourt"])
async def test_un_repas_dit_va_a_noter_repas_sans_aucun_appel(demand: str) -> None:
    turn = Turn(meal=FakeBranch("noter_repas"))

    state = await turn.play(demand)

    assert state["route"] == "noter_repas"
    assert turn.router.requests == []


async def test_une_route_sans_branche_inscrite_revient_a_repondre() -> None:
    turn = Turn()

    state = await turn.play("J'ai mangé une pomme")

    assert state["route"] == "repondre"
    assert turn.answer.contexts == [CONTEXT]


async def test_le_reste_passe_par_la_tache_aiguillage_sur_la_seule_demande_masquee() -> None:
    turn = Turn(router=Router([route("repondre")]))

    state = await turn.play("Léa peut finir le gratin ?")

    assert state["route"] == "repondre"
    (request,) = turn.router.requests
    assert (request.graph, request.node, request.task) == ("fil", "aiguillage", "aiguillage")
    assert (request.household_id, request.person_id) == (HOUSEHOLD, PERSON)
    (message,) = request.messages
    (content,) = message.blocks
    assert isinstance(content, Text)
    assert "Léa" not in content.text
    assert content.text.startswith('<donnee origine="moi">')
    assert "Léa" not in request.system


async def test_le_modele_ne_choisit_que_parmi_les_branches_inscrites() -> None:
    turn = Turn(router=Router([route("repondre")]))

    await turn.play("qu'est-ce que je mange ce soir ?")

    (schema,) = turn.router.schemas
    assert set(schema["properties"]) == {"route", "confidence", "difficulty", "data_needed"}
    assert schema["properties"]["route"]["enum"] == ["repondre", "naviguer"]
    assert schema["properties"]["difficulty"]["enum"] == ["directe", "outils"]
    assert schema["properties"]["data_needed"]["items"]["enum"] == [
        "journee",
        "semaine",
        "frigo",
        "courses",
        "budget",
        "recettes",
        "foyer",
    ]


async def test_le_modele_dit_le_niveau_et_les_donnees_a_lire_d_avance() -> None:
    turn = Turn(router=Router([route("repondre", 0.4, "outils", ["frigo", "semaine", "frigo"])]))

    state = await turn.play("qu'est-ce que je cuisine cette semaine avec mon frigo ?")

    assert (state["route"], state["difficulty"], state["data_needed"]) == (
        "repondre",
        "outils",
        ["frigo", "semaine"],
    )


async def test_un_modele_sur_de_lui_mene_a_sa_route() -> None:
    turn = Turn(router=Router([route("naviguer"), choix_frigo()]))

    state = await turn.play("je voudrais voir ce qui reste au frais")

    assert state["route"] == "naviguer"
    assert state["answer"]["action"] == go("/frigo", "Frigo")


def choix_frigo() -> str:
    return json.dumps(
        {
            "screen": "/frigo",
            "alternative": None,
            "confidence": 0.9,
            "params": {"jour": None, "parts": None},
        }
    )


@pytest.mark.parametrize(
    "router",
    [
        Router([route("naviguer", confidence=0.59)]),
        Router(outcome=Unavailable("aiguillage", UnavailableReason.OUTAGE, None)),
        Router(outcome=Declined("aiguillage")),
    ],
)
async def test_un_doute_ou_aucun_modele_mene_a_repondre(router: Router) -> None:
    turn = Turn(router=router)

    state = await turn.play("je voudrais voir ce qui reste au frais")

    assert state["route"] == "repondre"
    assert (state["difficulty"], state["data_needed"]) == ("directe", [])
    assert state["issue"] == "repondu"


# --- Le contexte du foyer ----------------------------------------------------------------------------------


async def test_le_contexte_est_lu_pour_la_personne_du_tour_et_n_est_garde_dans_aucun_point() -> None:
    turn = Turn(router=Router([route("repondre")]))

    state = await turn.play("qu'est-ce que je mange ce soir ?")

    assert turn.reader.persons == [PERSON]
    assert turn.answer.contexts == [CONTEXT]
    assert "household_context" not in state
    assert "contexte-de-sam" not in repr(turn.saver.storage)
    assert "contexte-de-sam" not in repr(turn.saver.writes)
    assert "contexte-de-sam" not in repr(turn.saver.blobs)


async def test_le_contexte_se_lit_pendant_que_le_modele_aiguille() -> None:
    turn = Turn(router=Router([route("repondre")], delay=0.3), reader=ContextReader(delay=0.3))

    started = asyncio.get_running_loop().time()
    await turn.play("qu'est-ce que je mange ce soir ?")

    assert asyncio.get_running_loop().time() - started < 0.55


async def test_un_contexte_illisible_arrete_le_tour_avant_toute_branche() -> None:
    turn = Turn(router=Router([route("repondre")]), reader=ContextReader(error=RuntimeError("base")))

    state = await turn.play("qu'est-ce que je mange ce soir ?")

    assert state["issue"] == "panne"
    assert turn.answer.contexts == []
    assert state.get("answer") is None


async def test_le_contexte_et_l_aiguillage_en_panne_ensemble_font_une_seule_panne() -> None:
    turn = Turn(
        router=Router(outcome=None, delay=10),
        reader=ContextReader(error=RuntimeError("base"), delay=0.1),
        routing_timeout=0.1,
    )

    state = await turn.play("qu'est-ce que je mange ce soir ?")

    assert state["issue"] == "panne"
    assert turn.answer.contexts == []


# --- Les pannes --------------------------------------------------------------------------------------------


async def test_un_aiguillage_trop_lent_est_coupe_et_devient_une_panne() -> None:
    turn = Turn(router=Router([route("repondre")], delay=10), routing_timeout=0.1)

    started = asyncio.get_running_loop().time()
    state = await turn.play("qu'est-ce que je mange ce soir ?")

    assert asyncio.get_running_loop().time() - started < 2
    assert state["issue"] == "panne"
    assert turn.custom_events() == [{"event": "erreur", "issue": "panne"}]


async def test_une_branche_trop_lente_est_coupee_et_devient_une_panne() -> None:
    @dataclass
    class SlowBranch(FakeBranch):
        async def __call__(self, state: ThreadState, runtime: Runtime[TurnContext]) -> ThreadState:
            await asyncio.sleep(10)
            return {}

    turn = Turn(router=Router([route("repondre")]), answer=SlowBranch("repondre"), branch_timeout=0.1)

    state = await turn.play("qu'est-ce que je mange ce soir ?")

    assert state["issue"] == "panne"


async def test_une_exception_imprevue_devient_une_panne_sans_le_texte_du_fournisseur(
    caplog: pytest.LogCaptureFixture,
) -> None:
    failing = FakeBranch("repondre", RuntimeError(PROVIDER_TEXT))
    turn = Turn(router=Router([route("repondre")]), answer=failing)

    with caplog.at_level(logging.ERROR, logger="popote_api.ia.graphes.parent"):
        state = await turn.play("qu'est-ce que je mange ce soir ?")

    assert state["issue"] == "panne"
    assert state.get("answer") is None
    assert state.get("messages", []) == []
    assert turn.custom_events() == [{"event": "erreur", "issue": "panne"}]
    assert PROVIDER_TEXT not in repr(turn.events)
    assert PROVIDER_TEXT not in repr(state)
    assert PROVIDER_TEXT not in caplog.text
    assert "repondre" in caplog.text


# --- La copie de contrôle ----------------------------------------------------------------------------------


async def test_le_premier_tour_pose_la_copie_de_controle() -> None:
    state = await Turn(router=Router([route("repondre")])).play("qu'est-ce que je mange ce soir ?")

    assert (state["thread_id"], state["person_id"]) == (str(THREAD), str(PERSON))


async def test_une_copie_de_controle_differente_leve_une_alerte_et_refuse_le_tour(
    caplog: pytest.LogCaptureFixture,
) -> None:
    turn = Turn(router=Router([route("repondre")]))
    await turn.play("qu'est-ce que je mange ce soir ?")

    with caplog.at_level(logging.CRITICAL, logger="popote_api.ia.graphes.parent"):
        state = await turn.play("et demain ?", person=OTHER)

    assert state["issue"] == "panne"
    assert turn.answer.contexts == [CONTEXT]
    assert turn.reader.persons == [PERSON]
    (record,) = [record for record in caplog.records if record.levelno == logging.CRITICAL]
    assert record.__dict__["ia_alert"] == "copie_de_controle"
    assert str(OTHER) not in caplog.text
    assert state["person_id"] == str(PERSON)


# --- La conclusion ----------------------------------------------------------------------------------------


async def test_un_tour_complet_ajoute_le_message_de_la_personne_puis_la_reponse_et_son_tour() -> None:
    turn = Turn(router=Router([route("repondre")]))

    state = await turn.play("qu'est-ce que je mange ce soir ?")

    assert state["issue"] == "repondu"
    assert state["messages"] == [
        {
            "role": "person",
            "at": STARTED_AT.isoformat(),
            "segments": [{"t": "txt", "v": "qu'est-ce que je mange ce soir ?"}],
            "block_ref": None,
            "turn_id": None,
            "action": None,
        },
        {
            "role": "assistant",
            "at": STARTED_AT.isoformat(),
            "segments": [{"t": "txt", "v": "réponse de repondre"}],
            "block_ref": None,
            "turn_id": str(turn.last_turn),
            "action": None,
        },
    ]


async def test_le_message_d_un_tour_interrompu_passe_une_fois_avant_le_nouveau() -> None:
    state = await Turn(router=Router([route("repondre")])).play("et demain ?", resumed="Des pâtes ce soir ?")

    assert [(message["role"], message["segments"][0]["v"]) for message in state["messages"]] == [
        ("person", "Des pâtes ce soir ?"),
        ("person", "et demain ?"),
        ("assistant", "réponse de repondre"),
    ]


async def test_seuls_les_douze_derniers_messages_restent() -> None:
    turn = Turn()

    for demand in ["Frigo", "Semaine"] * 3 + ["Frigo"]:
        state = await turn.play(demand)

    assert len(state["messages"]) == 12
    assert state["messages"][0]["segments"] == [{"t": "txt", "v": "Semaine"}]
    assert state["messages"][-1]["role"] == "assistant"


async def test_un_nouveau_tour_ne_garde_ni_la_reponse_ni_la_panne_du_precedent() -> None:
    turn = Turn(
        router=Router([route("repondre", difficulty="outils", data_needed=["frigo"])]),
        answer=FakeBranch("repondre", RuntimeError("panne")),
    )
    await turn.play("qu'est-ce que je mange ce soir ?")
    turn.answer = FakeBranch("repondre")

    state = await turn.play("Frigo")

    assert state["issue"] == "repondu"
    assert (state["route"], state["difficulty"], state["data_needed"]) == ("naviguer", "directe", [])
    assert state["answer"]["action"] == go("/frigo", "Frigo")


def test_un_graphe_sans_branche_repondre_ne_se_construit_pas() -> None:
    with pytest.raises(ValueError, match="repondre"):
        build_thread_graph(
            router=Router(),
            catalogue=CATALOGUE,
            read_context=ContextReader(),
            read_effect=Effects(),
            branches={},
            checkpointer=None,
        )
