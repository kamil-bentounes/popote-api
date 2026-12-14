"""Le chemin d'un tour lu dans son flux (plan des évaluations de l'IA, § 5.2, I14c) : un pas par nœud qui
finit, dans l'ordre où ils finissent, avec sa durée, ses chiffres retirés et, pour le nœud qui a rendu la
réponse, le délai du premier mot."""

from typing import Any

from popote_api.ia.chemin import MAX_STEPS, WITHDRAWN, TurnPath
from popote_api.ia.trace import Step

ANSWER = {"answer": {"segments": [{"t": "txt", "v": "Un gratin."}]}}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def start(task: str, name: str) -> dict[str, Any]:
    return {"id": task, "name": name, "input": {"text": "ce que la personne a dit"}, "triggers": ()}


def finish(task: str, name: str, error: Exception | None = None) -> dict[str, Any]:
    return {"id": task, "name": name, "error": error, "result": {}, "interrupts": []}


def test_un_noeud_qui_finit_est_un_pas_qui_dit_son_graphe_son_noeud_et_sa_duree() -> None:
    clock = Clock()
    path = TurnPath(clock)
    clock.now += 0.010
    assert path.read((), "tasks", start("t1", "ouvrir_tour")) is None
    clock.now += 0.042

    step = path.read((), "tasks", finish("t1", "ouvrir_tour"))

    assert step == Step(
        rank=1, graph="fil", node="ouvrir_tour", duration_ms=42, first_word_ms=None, withdrawn_numbers=0
    )


def test_un_noeud_d_une_branche_est_du_graphe_de_la_branche_et_les_rangs_suivent_l_ordre_de_fin() -> None:
    clock = Clock()
    path = TurnPath(clock)
    branch = ("repondre:a1b2",)
    path.read((), "tasks", start("t1", "repondre"))
    path.read(branch, "tasks", start("t2", "appeler_modele"))

    inner = path.read(branch, "tasks", finish("t2", "appeler_modele"))
    outer = path.read((), "tasks", finish("t1", "repondre"))

    assert inner is not None and (inner.rank, inner.graph, inner.node) == (1, "repondre", "appeler_modele")
    assert outer is not None and (outer.rank, outer.graph, outer.node) == (2, "fil", "repondre")


def test_deux_noeuds_paralleles_ont_chacun_leur_duree() -> None:
    clock = Clock()
    path = TurnPath(clock)
    path.read((), "tasks", start("t1", "contexte"))
    path.read((), "tasks", start("t2", "aiguillage"))
    clock.now += 0.005
    context = path.read((), "tasks", finish("t1", "contexte"))
    clock.now += 0.300

    routing = path.read((), "tasks", finish("t2", "aiguillage"))

    assert context is not None and context.duration_ms == 5
    assert routing is not None and routing.duration_ms == 305


def test_le_noeud_qui_rend_la_reponse_porte_le_premier_mot_depuis_le_debut_du_tour() -> None:
    clock = Clock()
    path = TurnPath(clock)
    path.read((), "tasks", start("t1", "conclure_tour"))
    clock.now += 1.250
    path.read((), "updates", {"conclure_tour": ANSWER})
    clock.now += 0.020

    step = path.read((), "tasks", finish("t1", "conclure_tour"))

    assert step is not None and step.first_word_ms == 1_250


def test_seule_la_premiere_reponse_compte_pour_le_premier_mot() -> None:
    clock = Clock()
    path = TurnPath(clock)
    path.read((), "updates", {"conclure_tour": ANSWER})
    path.read((), "tasks", finish("t1", "conclure_tour"))
    clock.now += 2.0
    path.read((), "updates", {"conclure_effet": ANSWER})

    step = path.read((), "tasks", finish("t2", "conclure_effet"))

    assert step is not None and step.first_word_ms is None


def test_une_reponse_d_une_branche_n_est_pas_encore_le_premier_mot() -> None:
    path = TurnPath(Clock())
    branch = ("repondre:a1b2",)
    path.read(branch, "updates", {"appeler_modele": ANSWER})

    step = path.read(branch, "tasks", finish("t1", "appeler_modele"))

    assert step is not None and step.first_word_ms is None


def test_les_chiffres_retires_vont_au_noeud_qui_tourne_dans_la_branche_qui_les_dit() -> None:
    path = TurnPath(Clock())
    branch = ("repondre:a1b2",)
    path.read((), "tasks", start("t1", "repondre"))
    path.read(branch, "tasks", start("t2", "appeler_modele"))
    path.read(branch, "custom", {"event": WITHDRAWN, "count": 2})
    path.read(branch, "custom", {"event": "etat", "etat": "outil", "outils": ["frigo"]})
    path.read(branch, "custom", {"event": WITHDRAWN, "count": 1})

    inner = path.read(branch, "tasks", finish("t2", "appeler_modele"))
    outer = path.read((), "tasks", finish("t1", "repondre"))

    assert inner is not None and inner.withdrawn_numbers == 3
    assert outer is not None and outer.withdrawn_numbers == 0


def test_un_noeud_en_panne_est_un_pas_aussi() -> None:
    path = TurnPath(Clock())
    path.read((), "tasks", start("t1", "aiguillage"))

    step = path.read((), "tasks", finish("t1", "aiguillage", RuntimeError("délai")))

    assert step is not None and step.node == "aiguillage"


def test_un_noeud_fini_sans_depart_lu_dure_depuis_le_debut_du_tour() -> None:
    clock = Clock()
    path = TurnPath(clock)
    clock.now += 0.075

    step = path.read((), "tasks", finish("t1", "ouvrir_tour"))

    assert step is not None and step.duration_ms == 75


def test_au_dela_de_200_pas_plus_rien_ne_se_trace() -> None:
    path = TurnPath(Clock())
    for index in range(MAX_STEPS):
        assert path.read((), "tasks", finish(f"t{index}", "appeler_modele")) is not None

    assert path.read((), "tasks", finish("de-trop", "appeler_modele")) is None


def test_les_mises_a_jour_et_les_evenements_sans_nom_connu_ne_font_aucun_pas() -> None:
    path = TurnPath(Clock())

    assert path.read((), "updates", {"aiguillage": {"route": "repondre"}}) is None
    assert path.read((), "updates", {"__interrupt__": ()}) is None
    assert path.read((), "custom", {"event": "etat", "etat": "outil", "outils": []}) is None
    assert path.read((), "custom", "pas un dictionnaire") is None
