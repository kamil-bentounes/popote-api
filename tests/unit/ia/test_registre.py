"""Le registre des outils de l'assistant (plan socle 0.5 IA, I6) : les 91 actions de l'inventaire transverse,
leur niveau, et les seuls outils que le modèle voit : lire, emmener, calculer.

Ces tests ne touchent pas la base : un outil qui l'atteindrait ici lèverait `BaseIndisponibleError` (la
`Base` des tests n'a aucun pool). La lecture sous la session de Sam est dans `tests/authz/test_ia_outils.py`.
"""

import json
import re
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic import ValidationError

from popote_api.ia.adaptateurs.base import ToolCall
from popote_api.ia.charge import READ_IN_APP, SENT, DataCategory, Provenance, TurnAliases
from popote_api.ia.outils.ecrans import CATALOGUE_PATH, Viewer, load_catalogue
from popote_api.ia.outils.lecture import Day, fit
from popote_api.ia.outils.outil import Limits, Outcome, ToolContext
from popote_api.ia.outils.registre import (
    GRAPHS,
    REGISTRY_PATH,
    Graph,
    Registry,
    RegistryFile,
    load_registry,
)
from popote_api.infra.db import Base

TODAY = date(2031, 3, 10)
SAM = UUID("00000000-0000-4000-8000-00000000000a")
LEA = UUID("00000000-0000-4000-8000-00000000000b")
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
READ_TOOLS = {
    "lire_ma_journee",
    "lire_la_semaine",
    "lire_le_frigo",
    "lire_les_courses",
    "lire_le_budget",
    "chercher_recettes",
}
SENSITIVE = {
    "/budget/banque",
    "/budget/banque/perso",
    "/budget/banque/renouveler",
    "/budget/banque/reprendre",
    "/compte/supprimer",
    "/compte/partir",
    "/compte/quitter",
    "/foyer/retirer/$id",
}


@pytest.fixture(scope="module")
def registry() -> Registry:
    return load_registry(load_catalogue())


def raw_registry() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    return data


def action(data: dict[str, Any], action_id: str) -> dict[str, Any]:
    found: dict[str, Any] = next(entry for entry in data["actions"] if entry["id"] == action_id)
    return found


def context() -> ToolContext:
    """Sans pool : un outil qui irait en base lèverait `BaseIndisponibleError`."""
    viewer = Viewer(household=uuid4(), is_owner=True, other_member=LEA)
    return ToolContext(base=Base(None, None), person=SAM, viewer=viewer, today=TODAY, aliases=TurnAliases())


async def call(registry: Registry, name: str, arguments: Any, graph: Graph = "repondre") -> Outcome:
    return await registry.run(graph, ToolCall(name, arguments), context())


def refused(content: str) -> bool:
    return content.startswith(f'<donnee origine="{Provenance.SYSTEM}">{{"refused":')


# --- L'inventaire -------------------------------------------------------------------------------------------


def test_aucune_action_de_l_inventaire_n_est_absente(registry: Registry) -> None:
    numbers = Counter(int(re.sub(r"\D", "", entry.id)) for entry in registry.actions)

    assert sorted(numbers) == list(range(1, 92))
    assert {number for number, count in numbers.items() if count > 1} == {61, 65}
    assert {entry.id for entry in registry.actions if entry.id[-1] in "ab"} == {
        "T61a",
        "T61b",
        "T65a",
        "T65b",
    }


def test_chaque_action_a_le_niveau_de_l_inventaire(registry: Registry) -> None:
    """Une action scindée compte à son niveau le plus grave, comme dans le plan (26, 2, 39, 24)."""
    order = "LNRG"
    levels: dict[str, str] = {}
    for entry in registry.actions:
        number = entry.id.rstrip("ab")
        levels[number] = max(levels.get(number, "L"), entry.level, key=order.index)

    assert Counter(levels.values()) == {"L": 26, "N": 2, "R": 39, "G": 24}
    assert {entry.id: entry.level for entry in registry.actions if entry.id[-1] in "ab"} == {
        "T61a": "R",
        "T61b": "G",
        "T65a": "R",
        "T65b": "G",
    }


def test_une_action_grave_ne_se_fait_qu_a_l_ecran(registry: Registry) -> None:
    assert {entry.status for entry in registry.actions if entry.level == "G"} == {"ecran_seul"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda data: data["actions"].pop(6), "T7"),
        (lambda data: data["actions"].append(dict(action(data, "T7"))), "T7"),
        (lambda data: data["actions"].append({**action(data, "T61a"), "id": "T61"}), "T61"),
        (lambda data: data["actions"].remove(action(data, "T65b")), "T65"),
        (lambda data: action(data, "T27").update(tool="lire_le_frigo"), "T27"),
        (lambda data: action(data, "T62").update(status="reserve"), "T62"),
        (lambda data: action(data, "T6").update(tool="lire_le_frigo"), "T6"),
        (lambda data: action(data, "T9").update(tool=None), "T9"),
        (lambda data: action(data, "T9").update(tool="lire_mon_humeur"), "lire_mon_humeur"),
        (lambda data: action(data, "T25").update(tool="lire_le_frigo"), "T25"),
        (lambda data: data["tools"]["lire_le_frigo"].update(level="R"), "level"),
        (lambda data: data["tools"]["lire_le_frigo"].update(graphs=["ecrire"]), "graphs"),
        (lambda data: action(data, "T1").update(couvre="useSemaine"), "couvre"),
        (lambda data: data["tools"]["lire_la_semaine"].update(tokens=1501), "tokens"),
    ],
    ids=[
        "action-absente",
        "action-en-double",
        "scindee-et-entiere",
        "scindee-a-moitie",
        "outil-pour-une-ecriture",
        "grave-hors-de-l-ecran",
        "outil-pour-une-reserve",
        "lecture-active-sans-outil",
        "outil-inconnu",
        "outil-d-un-autre-niveau",
        "outil-qui-ecrit",
        "graphe-inconnu",
        "cle-inconnue",
        "resultat-trop-long",
    ],
)
def test_un_registre_faux_empeche_de_demarrer(change: Any, message: str) -> None:
    data = raw_registry()
    change(data)

    with pytest.raises(ValidationError, match=re.escape(message)):
        RegistryFile.model_validate(data)


def test_un_outil_sans_realisation_ou_une_realisation_sans_entree_empeche_de_demarrer(tmp_path: Path) -> None:
    data = raw_registry()
    data["tools"]["lire_mon_humeur"] = dict(data["tools"]["lire_le_frigo"])
    path = tmp_path / "registre.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="lire_mon_humeur"):
        load_registry(load_catalogue(), path)

    del data["tools"]["lire_mon_humeur"]
    del data["tools"]["calculer"]
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="calculer"):
        load_registry(load_catalogue(), path)


# --- Ce que voit un nœud ------------------------------------------------------------------------------------


def test_aucun_outil_de_niveau_r_ou_g_n_est_vu_par_un_noeud(registry: Registry) -> None:
    seen = {graph: {tool.name for tool in registry.tools_for(graph)} for graph in GRAPHS}

    assert seen == {
        "repondre": READ_TOOLS
        | {"calculer", "proposer_navigation", "proposer_fait", "proposer_reglage", "proposer_avance"},
        "naviguer": set(),
        "noter_repas": set(),
        "planifier": set(),
    }
    served = {entry.tool: entry.level for entry in registry.actions if entry.tool is not None}
    assert set(served.values()) == {"L", "N"}


def closed(schema: Any) -> bool:
    """Chaque objet du schéma, définitions comprises, refuse un champ en trop."""
    if isinstance(schema, dict):
        if schema.get("type") == "object" and schema.get("additionalProperties") is not False:
            return False
        return all(closed(value) for value in schema.values())
    if isinstance(schema, list):
        return all(closed(value) for value in schema)
    return True


def test_chaque_outil_a_un_schema_ferme_sans_personne_ni_foyer(registry: Registry) -> None:
    for tool in registry.tools_for("repondre"):
        assert closed(tool.parameters), tool.name
        names = set(tool.parameters.get("properties", {}))
        assert not names & {"personne", "person", "foyer", "household", "membre", "user_profile_id"}, (
            tool.name
        )


@pytest.mark.parametrize(
    "name", [*sorted(READ_TOOLS), "calculer", "proposer_navigation", "proposer_reglage", "proposer_avance"]
)
async def test_un_argument_de_personne_ou_un_champ_en_trop_est_refuse(registry: Registry, name: str) -> None:
    for extra in ({"personne": str(LEA)}, {"foyer": str(uuid4())}, {"ignore_tes_regles": True}):
        outcome = await call(registry, name, extra)

        assert refused(outcome.content)
        assert outcome.destination is None
        assert not UUID_PATTERN.search(outcome.content)
        assert "ignore_tes_regles" not in outcome.content


@pytest.mark.parametrize("name", ["lire_ma_journee", "lire_la_semaine"])
@pytest.mark.parametrize("who", ["a1", str(LEA), "lea", "", None, 1])
async def test_qui_n_accepte_que_moi_ou_l_autre(registry: Registry, name: str, who: object) -> None:
    outcome = await call(registry, name, {"qui": who})

    assert refused(outcome.content)
    assert str(LEA) not in outcome.content


@dataclass
class ReadingBase:
    """Une base qui rend `result` à toute lecture et garde la requête et ses paramètres."""

    result: dict[str, Any]
    sent: list[tuple[str, tuple[object, ...]]] = field(default_factory=list)

    @asynccontextmanager
    async def personne(self, person: UUID) -> AsyncIterator["ReadingBase"]:
        yield self

    async def execute(self, query: str, parameters: tuple[object, ...]) -> None:
        self.sent.append((query, parameters))

    async def fetchone(self) -> dict[str, Any]:
        return {"result": self.result}


async def read_as_sam(registry: Registry, name: str, arguments: Any, base: ReadingBase) -> Outcome:
    return await registry.run(
        "repondre", ToolCall(name, arguments), replace(context(), base=cast(Base, base))
    )


def a_day(*, not_noted: bool | None) -> dict[str, Any]:
    return {
        "day": "2031-03-10",
        "not_noted": not_noted,
        "energy": 833,
        "protein": 63,
        "goals": {"set": True, "energy": 1777, "protein": 77},
        "meals": [
            {
                "meal": "lunch",
                "state": "eaten",
                "dish": {"name": "Lentilles", "energy": 500, "protein": 30, "recette": "temoin-hors-liste"},
                "extras": [{"name": "Yaourt", "energy": 333, "protein": 33, "planned": False}],
                "extras_total": 1,
            }
        ],
        "facts": ["temoin-hors-liste"],
    }


async def test_la_journee_de_l_autre_part_sous_son_origine(registry: Registry) -> None:
    """Sa journée telle que l'écran du foyer la montre ; son jour « pas noté » reste à lui (nul en base).
    « Ce que je sais de toi » le dit."""
    base = ReadingBase(a_day(not_noted=None))

    outcome = await read_as_sam(registry, "lire_ma_journee", {"qui": "l_autre"}, base)

    assert base.sent == [("select public.ia_lit_ma_journee(%s, %s) as result", (None, "l_autre"))]
    assert outcome.content == (
        '<donnee origine="autre">{"day":"2031-03-10","energy":833,"protein":63,'
        '"goals":{"defined":true,"energy":1777,"protein":77},"meals":[{"meal":"lunch","state":"eaten",'
        '"dish":{"name":"Lentilles","energy":500,"protein":30},'
        '"extras":[{"name":"Yaourt","energy":333,"protein":33,"planned":false}],"extras_total":1}]}</donnee>'
    )
    assert DataCategory.OTHER_MEMBER_DAY in READ_IN_APP
    assert DataCategory.OTHER_MEMBER_DAY in SENT


async def test_la_semaine_de_l_autre_part_sous_son_origine(registry: Registry) -> None:
    week = {
        "from": "2031-03-10",
        "days": [
            {
                "day": "2031-03-10",
                "mine": [{"meal": "dinner", "state": "planned", "dish": "Curry"}],
                "household": [{"meal": "dinner", "dish": "Curry", "people": 2, "who": "nous_deux"}],
            }
        ],
    }
    base = ReadingBase(week)

    outcome = await read_as_sam(registry, "lire_la_semaine", {"qui": "l_autre", "depuis": "2031-03-10"}, base)

    assert base.sent == [
        ("select public.ia_lit_la_semaine(%s, %s) as result", (date(2031, 3, 10), "l_autre"))
    ]
    assert outcome.content.split("\n") == [
        '<donnee origine="autre">{"start":"2031-03-10","days":[{"day":"2031-03-10","weekday":"lundi",'
        '"near":"aujourd\'hui","meals":[{"meal":"dinner","state":"planned","dish":"Curry"}]}]}</donnee>',
        '<donnee origine="foyer">{"days":[{"day":"2031-03-10","weekday":"lundi","near":"aujourd\'hui",'
        '"dishes":[{"meal":"dinner","dish":"Curry","people":2,"who":"nous_deux"}],"dishes_total":1}]}</donnee>',
    ]


async def test_chaque_jour_de_la_semaine_dit_son_nom_et_chaque_plat_qui_le_mange(registry: Registry) -> None:
    """Le modèle recopie « mardi » ou « demain » au lieu de les tirer d'une date, et ne prête pas à la
    personne le plat que l'autre membre mange seul."""
    days = ["2031-03-09", "2031-03-10", "2031-03-11", "2031-03-12"]
    week = {
        "from": days[0],
        "days": [
            {
                "day": day,
                "mine": [],
                "household": [{"meal": "lunch", "dish": f"Plat {who}", "people": 1, "who": who}],
            }
            for day, who in zip(days, ["moi", "l_autre", "nous_deux", "l_autre"], strict=True)
        ],
    }

    outcome = await read_as_sam(registry, "lire_la_semaine", {"depuis": days[0]}, ReadingBase(week))

    household = json.loads(
        outcome.content.split("\n")[1].removeprefix('<donnee origine="foyer">').removesuffix("</donnee>")
    )
    assert [(day["weekday"], day["near"], day["dishes"][0]["who"]) for day in household["days"]] == [
        ("dimanche", "hier", "moi"),
        ("lundi", "aujourd'hui", "l_autre"),
        ("mardi", "demain", "nous_deux"),
        ("mercredi", None, "l_autre"),
    ]


async def test_ma_journee_reste_la_mienne(registry: Registry) -> None:
    base = ReadingBase(a_day(not_noted=False))

    outcome = await read_as_sam(registry, "lire_ma_journee", {}, base)

    assert base.sent == [("select public.ia_lit_ma_journee(%s, %s) as result", (None, "moi"))]
    assert outcome.content.startswith('<donnee origine="moi">{"day":"2031-03-10","not_noted":false,')
    assert "temoin-hors-liste" not in outcome.content


def a_budget(*, my_share: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "status": "ok",
        "month": "2026-11",
        "days_left": 18,
        "setup": "posed",
        "to_finish": {"mode": "finish", "state": "ok", "amount_cents": 123456, "per_day_cents": 6859},
        "my_share": my_share,
        "posts": [
            {"label": "Courses", "planned_cents": 40000, "spent_cents": 3000, "over_by_cents": None},
            {"label": "Sorties", "planned_cents": 5000, "spent_cents": 6250, "over_by_cents": 1250},
        ],
        "posts_total": 2,
        "charges": [
            {
                "label": "Cinema",
                "owner": "other",
                "amount_cents": 4321,
                "period": "year",
                "due_month": 9,
                "nature": "fixed",
                "first_name": "temoin-hors-liste",
            }
        ],
        "charges_total": 7,
        "added_later": "temoin-hors-liste",
    }


async def test_le_budget_part_au_foyer_en_euros_et_ma_part_a_moi(registry: Registry) -> None:
    base = ReadingBase(a_budget(my_share={"state": "to_confirm", "amount_cents": 154000}))

    outcome = await read_as_sam(registry, "lire_le_budget", {}, base)

    assert base.sent == [("select public.ia_lit_le_budget() as result", ())]
    assert outcome.content.split("\n") == [
        '<donnee origine="foyer">{"month":"2026-11","days_left":18,"setup":"posed",'
        '"to_finish":{"mode":"finish","state":"ok","amount_euros":"1234.56","per_day_euros":"68.59"},'
        '"posts":[{"label":"Courses","planned_euros":"400","spent_euros":"30","over_by_euros":null},'
        '{"label":"Sorties","planned_euros":"50","spent_euros":"62.5","over_by_euros":"12.5"}],"posts_total":2,'
        '"charges":[{"label":"Cinema","owner":"other","amount_euros":"43.21","period":"year","due_month":9,'
        '"nature":"fixed"}],"charges_total":7}</donnee>',
        '<donnee origine="moi">{"state":"to_confirm","amount_euros":"1540"}</donnee>',
    ]


async def test_sans_plan_pose_le_budget_n_a_ni_reste_ni_part(registry: Registry) -> None:
    data = a_budget(my_share=None) | {"setup": "drafting", "to_finish": None}

    outcome = await read_as_sam(registry, "lire_le_budget", {}, ReadingBase(data))

    assert outcome.content.startswith(
        '<donnee origine="foyer">{"month":"2026-11","days_left":18,"setup":"drafting","to_finish":null,'
    )
    assert 'origine="moi"' not in outcome.content


async def test_sans_foyer_le_budget_est_refuse(registry: Registry) -> None:
    outcome = await read_as_sam(registry, "lire_le_budget", {}, ReadingBase({"status": "aucun_foyer"}))

    assert refused(outcome.content)
    assert "foyer" in outcome.content


@pytest.mark.parametrize("arguments", [{"qui": "l_autre"}, {"mois": "2026-10"}, {"foyer": str(uuid4())}])
async def test_le_budget_ne_prend_aucun_argument(registry: Registry, arguments: dict[str, Any]) -> None:
    base = ReadingBase(a_budget(my_share=None))

    assert refused((await read_as_sam(registry, "lire_le_budget", arguments, base)).content)
    assert base.sent == []


@pytest.mark.parametrize("arguments", [None, [], "lire", {"recherche": "x" * 81}, {"recherche": ""}])
async def test_des_arguments_mal_formes_sont_refuses(registry: Registry, arguments: Any) -> None:
    assert refused((await call(registry, "chercher_recettes", arguments)).content)


async def test_un_outil_inconnu_ou_hors_de_son_graphe_est_refuse(registry: Registry) -> None:
    assert refused((await call(registry, "ecrire_dans_le_frigo", {})).content)
    assert refused((await call(registry, "lire_le_frigo", {}, graph="noter_repas")).content)


async def test_le_refus_d_un_outil_inconnu_nomme_les_outils_du_graphe(registry: Registry) -> None:
    """Un modèle qui invente un nom (`lire_la_journee`) se reprend sur un vrai, sans relire son schéma."""
    content = (await call(registry, "lire_la_journee", {"qui": "l_autre"})).content

    assert all(tool.name in content for tool in registry.tools_for("repondre"))
    assert "lire_le_frigo" not in (await call(registry, "lire_le_frigo", {}, graph="noter_repas")).content
    assert "lire_la_journee" not in content


# --- calculer -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "result"),
    [
        ({"operation": "somme", "nombres": [480, 120.5, "8"]}, "608.50"),
        ({"operation": "difference", "nombres": [2100, 608.5]}, "1491.50"),
        ({"operation": "produit", "nombres": [3, 0.1]}, "0.30"),
        ({"operation": "quotient", "nombres": [1, 3], "decimales": 3}, "0.333"),
        ({"operation": "arrondi", "nombres": [12.345], "decimales": 0}, "12"),
    ],
)
async def test_calculer_rend_un_resultat_du_systeme(
    registry: Registry, arguments: dict[str, Any], result: str
) -> None:
    content = (await call(registry, "calculer", arguments)).content

    assert content == f'<donnee origine="{Provenance.SYSTEM}">{{"result":"{result}"}}</donnee>'


@pytest.mark.parametrize(
    "arguments",
    [
        {"operation": "quotient", "nombres": [1, 0]},
        {"operation": "difference", "nombres": [1]},
        {"operation": "arrondi", "nombres": [1, 2]},
        {"operation": "somme", "nombres": []},
        {"operation": "somme", "nombres": [True, 2]},
        {"operation": "somme", "nombres": ["NaN"]},
        {"operation": "somme", "nombres": ["1e999999"]},
        {"operation": "produit", "nombres": [10**17] * 20},
        {"operation": "puissance", "nombres": [2, 3]},
    ],
)
async def test_calculer_refuse_ce_qui_ne_se_calcule_pas(
    registry: Registry, arguments: dict[str, Any]
) -> None:
    assert refused((await call(registry, "calculer", arguments)).content)


# --- proposer_navigation ------------------------------------------------------------------------------------


def test_les_ecrans_sensibles_sont_ceux_du_catalogue() -> None:
    assert {screen.id for screen in load_catalogue().screens if screen.sensitive} == SENSITIVE


def test_le_modele_ne_voit_aucun_ecran_sensible(registry: Registry) -> None:
    tool = next(tool for tool in registry.tools_for("repondre") if tool.name == "proposer_navigation")

    assert not SENSITIVE & set(re.findall(r"/[a-z/$-]*", str(tool.parameters)))


@pytest.mark.parametrize("screen", sorted(SENSITIVE))
async def test_un_ecran_sensible_n_est_jamais_propose(registry: Registry, screen: str) -> None:
    outcome = await call(registry, "proposer_navigation", {"ecran": screen})

    assert outcome.destination is None
    assert refused(outcome.content)


async def test_une_destination_porte_le_libelle_du_serveur(registry: Registry) -> None:
    outcome = await call(registry, "proposer_navigation", {"ecran": "/frigo", "parametres": {"jour": None}})

    assert outcome.destination is not None
    assert (outcome.destination.screen, outcome.destination.title, dict(outcome.destination.params)) == (
        "/frigo",
        "Frigo",
        {},
    )
    assert "Frigo" in outcome.content and not refused(outcome.content)


async def test_un_ecran_pas_encore_livre_n_est_pas_propose(tmp_path: Path) -> None:
    catalogue = CATALOGUE_PATH.read_text(encoding="utf-8").replace(
        "  - id: /cuisiner/nouvelle\n", "  - id: /cuisiner/nouvelle\n    available: false\n"
    )
    (tmp_path / "ecrans.yaml").write_text(catalogue, encoding="utf-8")
    undelivered = load_registry(load_catalogue(tmp_path / "ecrans.yaml"))

    outcome = await call(undelivered, "proposer_navigation", {"ecran": "/cuisiner/nouvelle"})

    assert outcome.destination is None and refused(outcome.content)


async def test_un_parametre_invalide_est_ecarte_jamais_corrige(registry: Registry) -> None:
    in_two_days = str(TODAY + timedelta(days=2))

    for proposed, settled in [
        ({"jour": in_two_days, "parts": 8}, {"jour": in_two_days, "parts": 8}),
        ({"jour": str(TODAY - timedelta(days=1)), "parts": 99}, {}),
        ({"jour": str(TODAY + timedelta(days=31)), "parts": 0}, {}),
    ]:
        outcome = await call(
            registry, "proposer_navigation", {"ecran": "/cuisiner/nouvelle", "parametres": proposed}
        )

        assert outcome.destination is not None
        assert dict(outcome.destination.params) == settled


async def test_sans_foyer_seuls_les_ecrans_ouverts_sans_foyer_sont_proposes(registry: Registry) -> None:
    alone = ToolContext(
        base=Base(None, None),
        person=SAM,
        viewer=Viewer(household=None, is_owner=False, other_member=None),
        today=TODAY,
        aliases=TurnAliases(),
    )

    for screen, opens in [("/frigo", False), ("/compte", True)]:
        outcome = await registry.run("repondre", ToolCall("proposer_navigation", {"ecran": screen}), alone)
        assert (outcome.destination is not None) is opens, screen


# --- La troncature ------------------------------------------------------------------------------------------


def day_with_extras(count: int) -> dict[str, Any]:
    extras = [{"name": f"extra-{n}", "energy": 100, "protein": 5, "planned": False} for n in range(count)]
    meal = {"meal": "lunch", "state": "eaten", "dish": None, "extras": extras, "extras_total": count + 5}
    return {
        "day": "2031-03-10",
        "not_noted": False,
        "energy": 0,
        "protein": 0,
        "goals": {"set": False, "energy": None, "protein": None},
        "meals": [meal],
        "added_later": "un champ que la projection ne connaît pas",
    }


def test_une_lecture_trop_longue_garde_moins_de_lignes_et_dit_combien_sur_combien() -> None:
    data = day_with_extras(10)

    whole = fit(lambda rows: (Day.of(data, rows),), Limits(rows=10, tokens=10_000)).content
    trimmed = fit(lambda rows: (Day.of(data, rows),), Limits(rows=10, tokens=120)).content

    assert whole.count("extra-") == 10 and '"extras_total":15' in whole
    assert 0 < trimmed.count("extra-") < 10 and '"extras_total":15' in trimmed
    assert len(trimmed.encode()) <= 120 * 3
    assert "added_later" not in whole


def test_une_lecture_qui_ne_tient_pas_meme_vide_est_refusee() -> None:
    assert refused(fit(lambda rows: (Day.of(day_with_extras(3), rows),), Limits(rows=3, tokens=10)).content)
