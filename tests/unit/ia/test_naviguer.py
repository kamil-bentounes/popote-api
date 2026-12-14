"""Le graphe `naviguer` (plan 0.5 IA, I10) : emmener au bon écran, sans jamais rien écrire.

Le modèle simulé prouve la mécanique (une demande, une requête, une action) ; la qualité du choix se mesure
dans le jeu d'évaluation `naviguer`. Chaque appel passe le pare-feu de la charge, comme dans le routeur.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel

from popote_api.ia.adaptateurs.base import Call, SimulatedModel, Text, reply
from popote_api.ia.charge import GuardedClient
from popote_api.ia.graphes.naviguer import NavigationContext, build_navigate_graph, edits_the_shopping_list
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.outils.ecrans import Catalogue, Viewer, load_catalogue
from popote_api.ia.prix import ensure_input_within
from popote_api.ia.routeur import Declined, Outcome, Request, Served, Unavailable, UnavailableReason
from popote_api.ia.trace import Mode

QWEN = "groq/qwen/qwen3.8-27b"
PERSONNE = UUID("00000000-0000-4000-8000-0000000000a1")
AUTRE = UUID("00000000-0000-4000-8000-0000000000b2")
FOYER = UUID("00000000-0000-4000-8000-0000000000f0")
TOUR = UUID("00000000-0000-4000-8000-000000000001")
# Un vendredi.
AUJOURD_HUI = date(2026, 11, 20)

RESPONSABLE = Viewer(household=FOYER, is_owner=True, other_member=AUTRE)
MEMBRE = Viewer(household=FOYER, is_owner=False, other_member=AUTRE)
SEUL = Viewer(household=FOYER, is_owner=True, other_member=None)
SANS_FOYER = Viewer(household=None, is_owner=False, other_member=None)

LIVRE = load_catalogue()
TOUT_OUVERT = Catalogue(
    screens=tuple(screen.model_copy(update={"available": True}) for screen in LIVRE.screens)
)


def choix(ecran: str | None, alternative: str | None = None, confiance: float = 0.9, **params: object) -> str:
    return json.dumps(
        {
            "screen": ecran,
            "alternative": alternative,
            "confidence": confiance,
            "params": {"jour": None, "parts": None, **params},
        }
    )


@dataclass
class Routeur:
    """Le routeur vu du graphe : ce qu'il reçoit se garde, chaque appel passe le pare-feu de la charge."""

    reponses: list[str] = field(default_factory=list)
    issue: Unavailable | Declined | None = None
    requetes: list[Request] = field(default_factory=list)
    schemas: list[dict[str, Any]] = field(default_factory=list)

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Any]:
        self.requetes.append(request)
        self.schemas.append(schema.model_json_schema())
        if self.issue is not None:
            return self.issue
        model = SimulatedModel({QWEN: [reply(self.reponses.pop(0))]})
        call = Call(QWEN, request.system, request.messages, max_output_tokens=200, timeout_seconds=5)
        structured = await GuardedClient(model, request.member_names).structure(call, schema)
        return Served(structured, QWEN, Mode.NORMAL, attempts=1)


async def naviguer(
    demande: str,
    routeur: Routeur | None = None,
    *,
    viewer: Viewer = MEMBRE,
    catalogue: Catalogue = LIVRE,
) -> Any:
    graph = build_navigate_graph(routeur or Routeur(), catalogue)
    context = NavigationContext(
        person=PERSONNE,
        turn=TOUR,
        viewer=viewer,
        member_names=("Sam", "Léa"),
        today=AUJOURD_HUI,
    )
    state = await graph.ainvoke({"demand": demande}, context=context)
    return state["action"]


def aller(ecran: str, titre: str, **params: object) -> dict[str, Any]:
    return {"type": "go", "screen": ecran, "title": titre, "params": params}


@pytest.mark.parametrize(
    ("demande", "action"),
    [
        ("Frigo", aller("/frigo", "Frigo")),
        ("ouvre le frigo", aller("/frigo", "Frigo")),
        ("Emmène-moi à la semaine !", aller("/semaine", "Semaine")),
        ("montre-moi le point du mois", aller("/budget/point", "Le point")),
        ("mon compte", aller("/compte", "Mon compte")),
    ],
)
async def test_un_nom_exact_mene_a_l_ecran_sans_aucun_appel(demande: str, action: dict[str, Any]) -> None:
    routeur = Routeur()

    assert await naviguer(demande, routeur) == action
    assert routeur.requetes == []


async def test_une_paraphrase_passe_par_le_modele_a_l_identique_sur_cinq_essais() -> None:
    routeur = Routeur([choix("/cuisiner")] * 5)

    actions = [await naviguer("j'ai envie de cuisiner", routeur) for _ in range(5)]

    assert actions == [aller("/cuisiner", "Cuisiner")] * 5
    requete = routeur.requetes[0]
    assert (requete.graph, requete.node, requete.task) == ("naviguer", "choisir", "aiguillage")
    assert (requete.household_id, requete.person_id, requete.turn_id) == (FOYER, PERSONNE, TOUR)
    assert routeur.requetes == [requete] * 5
    assert routeur.schemas == [routeur.schemas[0]] * 5


async def test_le_modele_ne_choisit_que_dans_l_enumeration_des_ecrans() -> None:
    routeur = Routeur([choix("/cuisiner")])

    await naviguer("j'ai envie de cuisiner", routeur)

    proprietes = routeur.schemas[0]["properties"]
    ecrans = routeur.schemas[0]["$defs"]["ScreenId"]["enum"]
    assert ecrans == [screen.id for screen in LIVRE.screens]
    assert set(proprietes) == {"screen", "alternative", "confidence", "params"}
    # L'identifiant d'un membre n'est jamais demandé au modèle : le serveur le connaît.
    assert set(routeur.schemas[0]["$defs"]["ScreenParams"]["properties"]) == {"jour", "parts"}


@pytest.mark.parametrize(
    ("reponse", "action"),
    [
        (
            choix("/budget/point", alternative="/budget", confiance=0.4),
            {
                "type": "ask",
                "question": "Tu veux aller où ?",
                "choices": [aller("/budget/point", "Le point"), aller("/budget", "Budget")],
            },
        ),
        (choix("/budget/point", alternative="/budget", confiance=0.6), aller("/budget/point", "Le point")),
        # Peu sûr et sans seconde idée : aucune supposition.
        (choix("/budget/point", confiance=0.4), None),
        (choix("/budget/point", alternative="/budget/point", confiance=0.4), None),
    ],
)
async def test_un_choix_peu_sur_devient_une_question_a_deux_boutons(
    reponse: str, action: dict[str, Any] | None
) -> None:
    assert await naviguer("comment ça se passe côté sous", Routeur([reponse])) == action


async def test_une_demande_hors_liste_ne_rend_aucune_action() -> None:
    assert await naviguer("raconte-moi une blague", Routeur([choix(None)])) is None


@pytest.mark.parametrize(
    ("viewer", "demande", "reponse"),
    [
        # Un nom exact ne contourne pas l'accès.
        (MEMBRE, "retirer du foyer", None),
        (SANS_FOYER, "notre foyer", None),
        (MEMBRE, "je veux qu'il parte du foyer", choix("/foyer/retirer/$id")),
        (SEUL, "je veux qu'il parte du foyer", choix("/foyer/retirer/$id")),
        (RESPONSABLE, "on cuisine demain", choix("/cuisiner/nouvelle")),
        (MEMBRE, "un souci", choix("/foyer/retirer/$id", alternative="/reglages/aide/bug", confiance=0.3)),
    ],
)
async def test_un_ecran_inaccessible_n_est_jamais_propose(
    viewer: Viewer, demande: str, reponse: str | None
) -> None:
    routeur = Routeur([reponse] if reponse else [])

    assert await naviguer(demande, routeur, viewer=viewer) is None
    fermes = [screen.id for screen in LIVRE.screens if not screen.opens_for(viewer)]
    for requete in routeur.requetes:
        assert all(f"`{screen_id}`" not in requete.system for screen_id in fermes)


async def test_un_ecran_ouvert_seulement_au_responsable_lui_est_propose_dans_la_consigne() -> None:
    routeur = Routeur([choix("/foyer/retirer/$id")])

    action = await naviguer("je veux qu'il parte du foyer", routeur, viewer=RESPONSABLE)

    assert action == aller("/foyer/retirer/$id", "Retirer du foyer", id=str(AUTRE))
    assert "`/foyer/retirer/$id`" in routeur.requetes[0].system


async def test_sans_foyer_aucun_appel_ne_part_la_recherche_repond() -> None:
    routeur = Routeur()

    action = await naviguer("je veux changer mon mot de passe", routeur, viewer=SANS_FOYER)

    assert action == aller("/compte", "Mon compte")
    assert routeur.requetes == []


async def test_nouvelle_session_porte_le_jour_et_les_parts() -> None:
    routeur = Routeur([choix("/cuisiner/nouvelle", jour="2026-11-21", parts=8)])

    action = await naviguer("on cuisine demain pour huit", routeur, catalogue=TOUT_OUVERT)

    assert action == aller("/cuisiner/nouvelle", "Nouvelle session", jour="2026-11-21", parts=8)
    assert "2026-11-20" in routeur.requetes[0].system


@pytest.mark.parametrize(
    ("ecran", "params", "gardes"),
    [
        ("/cuisiner/nouvelle", {"jour": "2026-11-19", "parts": 0}, {}),
        ("/cuisiner/nouvelle", {"jour": "2026-12-21", "parts": 41}, {}),
        ("/cuisiner/nouvelle", {"jour": "samedi", "parts": 40}, {"parts": 40}),
        ("/cuisiner/nouvelle", {"jour": "2026-12-20", "parts": 1}, {"jour": "2026-12-20", "parts": 1}),
        ("/cuisiner/nouvelle", {"jour": "2026-11-20", "parts": None}, {"jour": "2026-11-20"}),
        # Un paramètre d'un autre écran ne suit pas.
        ("/frigo", {"jour": "2026-11-21", "parts": 4}, {}),
    ],
)
async def test_un_parametre_invalide_est_ecarte_jamais_devine(
    ecran: str, params: dict[str, object], gardes: dict[str, object]
) -> None:
    action = await naviguer("on cuisine", Routeur([choix(ecran, **params)]), catalogue=TOUT_OUVERT)

    assert action["params"] == gardes


async def test_supprime_mon_compte_mene_a_l_ecran_jamais_au_geste() -> None:
    action = await naviguer("supprime mon compte", Routeur([choix("/compte/supprimer")]))

    assert action == aller("/compte/supprimer", "Supprimer ton compte")


@pytest.mark.parametrize(
    "demande",
    [
        "j'ai un bug : la liste des courses est vide",
        "Ça ne marche pas quand j'ouvre le frigo",
        "l'appli BUGUE sur la semaine",
        "ça plante",
    ],
)
async def test_un_bug_mene_a_le_signaler_sans_que_la_demande_parte_a_un_modele(demande: str) -> None:
    routeur = Routeur()

    assert await naviguer(demande, routeur) == aller("/reglages/aide/bug", "Signaler un bug")
    assert routeur.requetes == []


async def test_un_prenom_part_masque_et_la_demande_comme_une_donnee() -> None:
    routeur = Routeur([choix("/foyer/retirer/$id")])

    await naviguer("Retire Léa du foyer", routeur, viewer=RESPONSABLE)

    (message,) = routeur.requetes[0].messages
    (bloc,) = message.blocks
    assert isinstance(bloc, Text)
    assert bloc.text == '<donnee origine="moi">Retire ⟦n1⟧ du foyer</donnee>'


@pytest.mark.parametrize(
    "issue", [Unavailable("aiguillage", UnavailableReason.OUTAGE, None), Declined("aiguillage")]
)
@pytest.mark.parametrize(
    ("demande", "action"),
    [
        ("j'ai envie de cuisiner", aller("/cuisiner", "Cuisiner")),
        (
            "le budget et le frigo",
            {
                "type": "ask",
                "question": "Tu veux aller où ?",
                "choices": [aller("/frigo", "Frigo"), aller("/budget", "Budget")],
            },
        ),
        ("raconte-moi une blague", None),
    ],
)
async def test_sans_modele_la_recherche_dans_le_catalogue_prend_le_relais(
    issue: Unavailable | Declined, demande: str, action: dict[str, Any] | None
) -> None:
    assert await naviguer(demande, Routeur(issue=issue)) == action


async def test_la_plus_longue_demande_tient_dans_l_entree_de_la_tache() -> None:
    routeur = Routeur([choix(None)])

    await naviguer("frigo " * 2_000, routeur, viewer=RESPONSABLE, catalogue=TOUT_OUVERT)

    requete = routeur.requetes[0]
    call = Call(QWEN, requete.system, requete.messages, max_output_tokens=200, timeout_seconds=5)
    ensure_input_within(call, load_llm_config().tasks["aiguillage"].max_input_tokens)


@pytest.mark.parametrize(
    ("demand", "edits"),
    [
        ("rajoute 2 citrons à la liste des courses", True),
        ("Enlève le beurre de ma liste de courses", True),
        ("tu peux mettre du pain sur la liste ?", True),
        ("S'il te plaît, retire le beurre des courses", True),
        ("Supprime la recette de ma liste de favoris", False),
        ("Ajoute ce plat à la liste des repas", False),
        ("Qu'est-ce qui reste sur la liste de courses ?", False),
        ("il reste des œufs ? sinon ajoute-les aux courses", False),
        ("mets le curry au congélateur", False),
    ],
)
def test_seul_un_verbe_qui_retouche_la_liste_de_courses_la_vise(demand: str, edits: bool) -> None:
    assert edits_the_shopping_list(demand) is edits
