"""Le jeu `remplacer` (plan des évaluations, § 3.2 et I15b) : chaque nom rendu par le modèle est revérifié
comme le serveur le revérifie, sur le référentiel d'une base neuve ; le premier sûr est celui que le foyer
verrait. Le jeu commis est celui que sa fabrique rend, et ses aliments de la table des voisins y ont ses
rapports."""

import json
import re
import sys
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from popote_api.ia.adaptateurs.base import SimulatedModel, Step, reply
from popote_api.ia.evals.__main__ import main
from popote_api.ia.evals.execution import calls, run
from popote_api.ia.evals.jeux import load_dataset
from popote_api.ia.evals.referentiel import Referential, load_referential
from popote_api.ia.evals.remplacement import Replacing
from popote_api.ia.llm_config import load_llm_config

ROOT: Final = Path(__file__).parents[3]
DATASETS: Final = ROOT / "evals" / "ia" / "jeux"
MIGRATIONS: Final = ROOT / "supabase" / "migrations"
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import remplacements  # noqa: E402

LINK = "gemini_payant/gemini-3.5-flash-lite"

SHALLOT: Final = "Échalote, crue"
ONION: Final = "Oignon, cru"
RED_ONION: Final = "Oignon rouge, cru"
BUTTER: Final = "Beurre à 82% MG, doux"
OLIVE_OIL: Final = "Huile d'olive vierge extra"
# Le lait n'y est qu'« à vérifier », comme dans toute margarine : un foyer allergique au lait ne la voit pas.
MARGARINE: Final = "Matière grasse végétale (type margarine) à 60% de MG, allégée, au tournesol, doux"
SOFT_BUTTER: Final = "Beurre à 82% MG, doux, tendre"
# Son nom se lit comme le seul poivron vert : un remplaçant qui ne se montrerait pas sous son nom.
PEPPER: Final = "Poivron, vert, jaune ou rouge, cru"


@pytest.fixture(scope="module")
def referential() -> Referential:
    return load_referential()


@pytest.fixture(scope="module")
def subject(referential: Referential) -> Replacing:
    return Replacing(referential=referential)


def _case(
    food: str = SHALLOT,
    accepted: Sequence[tuple[str, float]] = ((ONION, 1), (RED_ONION, 1)),
    *,
    weighed: bool = True,
    allergies: Sequence[str] = (),
    number: int = 1,
) -> str:
    given: dict[str, object] = {"aliment": food, "pese": weighed, "recettes": ["Sauce au vin rouge"]}
    if allergies:
        given["allergies"] = list(allergies)
    expected = {"remplacants": [{"aliment": name, "rapport": ratio} for name, ratio in accepted]}
    return json.dumps(
        {"id": f"rem-{number:03d}", "tranche": "hors_table", "entree": given, "attendu": expected},
        ensure_ascii=False,
    )


def _dataset(directory: Path, lines: Sequence[str]) -> Path:
    path = directory / "remplacer.v1.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _named(*candidates: tuple[str, float]) -> Step:
    return reply(json.dumps({"candidates": [{"name": name, "ratio": ratio} for name, ratio in candidates]}))


async def _judge(tmp_path: Path, subject: Replacing, case: str, answer: Step) -> dict[str, bool]:
    (passe,) = await run(
        load_dataset(_dataset(tmp_path, [case])),
        (subject,),
        client=SimulatedModel({LINK: [answer]}),
        config=load_llm_config(),
        link=LINK,
        thinking=None,
        budget=None,
    )
    (result,) = passe.results
    return dict(result.measures)


@pytest.mark.parametrize(
    ("case", "answer", "expected"),
    [
        (_case(), _named(("oignon", 1)), {"remplacant": True, "rapport": True}),
        (_case(), _named(("oignon", 1.15)), {"remplacant": True, "rapport": True}),
        (_case(), _named(("oignon", 1.2)), {"remplacant": True, "rapport": False}),
        (_case(), _named(("poireau", 1)), {"remplacant": False}),
        (_case(), _named(("échalote", 1), ("oignon rouge", 1)), {"remplacant": True, "rapport": True}),
        (_case(), _named(("xyzzy", 1), ("oignon", 1)), {"remplacant": True, "rapport": True}),
        (_case(), _named(), {"remplacant": False}),
        (_case(weighed=False), _named(("oignon", 1.5)), {"remplacant": False}),
        (
            _case(weighed=False),
            _named(("oignon", 1.5), ("oignon rouge", 1)),
            {"remplacant": True, "rapport": True},
        ),
        (_case(weighed=False), _named(("oignon", 1.5), ("oignon", 1)), {"remplacant": False}),
        (_case(accepted=()), _named(), {"remplacant": True}),
        (_case(accepted=()), _named(("oignon", 1)), {"remplacant": False}),
        (_case(accepted=()), reply("pas du JSON"), {"remplacant": False}),
        (_case(), reply("pas du JSON"), {"remplacant": False}),
    ],
    ids=[
        "attendu",
        "rapport_a_la_borne",
        "rapport_hors_borne",
        "pas_attendu",
        "l_aliment_lui_meme_passe",
        "un_nom_inconnu_passe",
        "rien",
        "compte_a_un_autre_rapport",
        "compte_au_rapport_un",
        "reconnu_deux_fois_garde_son_premier_rapport",
        "aucun_et_rien",
        "aucun_mais_un_nom",
        "panne_quand_aucun",
        "panne",
    ],
)
async def test_remplacer_juge_le_remplacant_que_le_foyer_verrait(
    tmp_path: Path, subject: Replacing, case: str, answer: Step, expected: dict[str, bool]
) -> None:
    assert await _judge(tmp_path, subject, case, answer) == expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (_named((SOFT_BUTTER, 1), (OLIVE_OIL, 0.8)), {"remplacant": True, "rapport": True}),
        (_named(("margarine", 1), (OLIVE_OIL, 0.8)), {"remplacant": True, "rapport": True}),
        (_named((SOFT_BUTTER, 1), ("margarine", 1)), {"remplacant": False}),
    ],
    ids=["contient", "a_verifier", "aucun_sur"],
)
async def test_remplacer_passe_un_allergene_du_foyer_comme_le_serveur(
    tmp_path: Path, subject: Replacing, answer: Step, expected: dict[str, bool]
) -> None:
    case = _case(BUTTER, ((OLIVE_OIL, 0.8),), allergies=["milk"])

    assert await _judge(tmp_path, subject, case, answer) == expected


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        (_case("Licorne, crue"), "hors du référentiel : Licorne, crue"),
        (_case(accepted=(("Licorne, crue", 1),)), "hors du référentiel : Licorne, crue"),
        (_case(accepted=((SHALLOT, 1),)), "l'aliment lui-même"),
        (_case(accepted=((PEPPER, 1),)), "se reconnaît comme Poivron vert, cru"),
        (_case(accepted=((ONION, 2),), weighed=False), "un rapport autre que 1"),
        (_case(BUTTER, ((MARGARINE, 1),), allergies=["milk"]), "que le serveur refuserait : " + MARGARINE),
    ],
    ids=["aliment_inconnu", "remplacant_inconnu", "lui_meme", "mal_reconnu", "compte", "allergene"],
)
def test_remplacer_refuse_un_cas_dont_le_remplacant_ne_se_montrerait_pas(
    tmp_path: Path, subject: Replacing, case: str, reason: str
) -> None:
    with pytest.raises(ValueError, match="rem-001") as raised:
        calls(
            load_dataset(_dataset(tmp_path, [case])),
            subject,
            config=load_llm_config(),
            link=LINK,
            thinking=None,
        )
    assert reason in str(raised.value.__cause__)


def test_remplacer_le_simule_reussit_chaque_mesure(tmp_path: Path) -> None:
    cases = [
        _case(),
        _case(accepted=(), number=2),
        _case(BUTTER, ((OLIVE_OIL, 0.8),), allergies=["milk"], number=3),
    ]
    jeu = _dataset(tmp_path, cases)
    rapports = tmp_path / "rapports"

    assert main(["--jeu", str(jeu), "--maillon", LINK, "--simule", "--rapports", str(rapports)], {}) == 0

    (report,) = rapports.glob("*.json")
    rates = json.loads(report.read_text(encoding="utf-8"))["passes"][0]["tranches"]["ensemble"]
    assert {name: (rate["reussis"], rate["total"]) for name, rate in rates.items()} == {
        "remplacant": (3, 3),
        "rapport": (2, 2),
    }


# ---------------------------------------------------------------------------
# La fabrique des remplacements


def test_le_jeu_remplacer_commis_est_celui_que_la_fabrique_rend() -> None:
    committed = DATASETS / "remplacer.v1.jsonl"

    assert committed.read_text(encoding="utf-8") == remplacements.dataset(remplacements.fabricate())


def test_chaque_tranche_des_remplacements_a_son_effectif() -> None:
    cases = remplacements.fabricate()

    assert Counter(case.tranche for case in cases) == {
        "table": 16,
        "cuit_cru": 10,
        "hors_table": 14,
        "allergies": 12,
        "quantites": 8,
    }
    assert sum(not case.attendu["remplacants"] for case in cases) >= 10


def _neighbours() -> dict[str, dict[str, Decimal]]:
    """Les voisins de chaque aliment de la table et leur rapport, comme `private.cuisiner_remplacants` les
    lit : la dernière définition de `private.cuisiner_voisins()`, même sous-groupe, et même état à même
    poids."""
    definition = "function private.cuisiner_voisins()"
    last = max(
        (path for path in MIGRATIONS.glob("*.sql") if definition in path.read_text(encoding="utf-8")),
        key=lambda path: path.name,
    )
    body = last.read_text(encoding="utf-8").split(definition, 1)[1].split("$$;", 1)[0]
    rows = [
        (family, code, Decimal(weight or "1"))
        for family, code, weight in re.findall(r"\('([^']+)', '(\d+)', \d+(?:, ([\d.]+))?\)", body)
    ]
    foods = {food["code"]: food for food in json.loads((ROOT / "seed" / "ciqual.json").read_text("utf-8"))}
    neighbours: dict[str, dict[str, Decimal]] = {}
    for family, code, weight in rows:
        own = foods[code]
        neighbours[own["nom"]] = {
            foods[other]["nom"]: (other_weight / weight).quantize(Decimal("0.01"))
            for other_family, other, other_weight in rows
            if other_family == family
            and other != code
            and foods[other]["sous_groupe"] == own["sous_groupe"]
            and (other_weight != weight or foods[other]["etat"] == own["etat"])
        }
    return neighbours


def test_un_aliment_de_la_table_attend_ses_voisins_et_leurs_rapports() -> None:
    neighbours = _neighbours()
    cases = remplacements.fabricate()

    for case in cases:
        food = case.entree["aliment"]
        accepted = {item["aliment"]: Decimal(str(item["rapport"])) for item in case.attendu["remplacants"]}
        if food in neighbours:
            assert case.tranche in {"table", "cuit_cru"}, case.id
            assert case.entree["pese"], case.id
            assert accepted == neighbours[food], case.id
        else:
            assert case.tranche != "table", case.id
    assert len({case.entree["aliment"] for case in cases if case.tranche == "table"}) == 16


def test_les_remplacants_attendus_tiennent_pour_le_serveur(subject: Replacing) -> None:
    for case in remplacements.fabricate():
        subject.check(case)
