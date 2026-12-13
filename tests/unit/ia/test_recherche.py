"""La mesure de la recherche floue (plan 0.5 IA, I23) : trois méthodes sur le jeu `recherche`, une règle de
décision, et des empreintes payantes qui ne se calculent qu'avec l'accord et le plafond de la passe."""

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from popote_api.ia.evals.jeux import Case
from popote_api.ia.evals.recherche import vecteurs
from popote_api.ia.evals.recherche.__main__ import main
from popote_api.ia.evals.recherche.corpus import Recipe
from popote_api.ia.evals.recherche.fusion import fuse
from popote_api.ia.evals.recherche.mesure import (
    Answer,
    Method,
    MethodScore,
    Search,
    SearchCase,
    decide,
    measure,
    score,
    search_case,
    targets,
)
from popote_api.ia.evals.recherche.vecteurs import (
    VectorIndex,
    append_embeddings,
    read_embeddings,
    text_key,
)

DAHL = Recipe(
    id="00000000-0000-4000-8000-000000000001",
    title="Dahl de lentilles corail",
    ingredients=("Lentille corail, sèche", "Lait de coco"),
)
GRATIN = Recipe(id="00000000-0000-4000-8000-000000000002", title="Gratin dauphinois", ingredients=())
GRATIN_JAMBON = Recipe(
    id="00000000-0000-4000-8000-000000000003", title="Gratin de pâtes au jambon", ingredients=()
)
SOUPE = Recipe(id="00000000-0000-4000-8000-000000000004", title="Soupe à l'oignon", ingredients=())
GRATINEE = Recipe(id="00000000-0000-4000-8000-000000000005", title="Gratinée lyonnaise", ingredients=())
CORPUS = (DAHL, GRATIN, GRATIN_JAMBON, SOUPE, GRATINEE)


def _case(identifier: str, terms: Sequence[str], excluded: Sequence[str] = ()) -> SearchCase:
    return SearchCase(
        id=identifier, tranche="sens", request="peu importe", terms=tuple(terms), excluded=tuple(excluded)
    )


def test_la_fusion_classe_par_rangs_reciproques() -> None:
    # a : 1/61 + 1/62, c : 1/63 + 1/61, b : 1/62 seul.
    assert fuse([["a", "b", "c"], ["c", "a"]]) == ["a", "c", "b"]


def test_la_fusion_prefere_ce_que_les_deux_classements_trouvent_haut() -> None:
    assert fuse([["seul", "commun"], ["commun"]]) == ["commun", "seul"]
    assert fuse([[], []]) == []


def test_une_cible_est_un_titre_qui_porte_un_terme_et_aucun_exclu() -> None:
    assert targets(_case("c", ["gratin"]), CORPUS) == {GRATIN.id, GRATIN_JAMBON.id}
    assert targets(_case("c", ["gratin"], ["jambon"]), CORPUS) == {GRATIN.id}
    # Accents et casse ne comptent pas ; un terme est un mot entier, pas un morceau de mot.
    assert targets(_case("c", ["PATES"]), CORPUS) == {GRATIN_JAMBON.id}
    assert targets(_case("c", ["oignon"]), CORPUS) == {SOUPE.id}
    assert targets(_case("c", ["gratinée"]), CORPUS) == {GRATINEE.id}
    assert targets(_case("c", ["lentilles corail"]), CORPUS) == {DAHL.id}
    # Un exclu se cherche aussi dans les ingrédients : « sans coco » écarte le dahl.
    assert targets(_case("c", ["lentilles corail"], ["coco"]), CORPUS) == set()
    assert targets(_case("c", ["oeufs"]), [Recipe(id="o", title="Œufs mimosa", ingredients=())]) == {"o"}


def test_le_score_compte_les_3_premieres_et_les_rien_trouve_a_tort() -> None:
    wanted = {
        "trouve": frozenset({GRATIN.id}),
        "quatrieme": frozenset({DAHL.id}),
        "vide": frozenset({SOUPE.id}),
    }
    answers = {
        "trouve": Answer(ranking=(SOUPE.id, DAHL.id, GRATIN.id), seconds=0.010),
        "quatrieme": Answer(ranking=(SOUPE.id, GRATIN.id, GRATIN_JAMBON.id, DAHL.id), seconds=0.020),
        "vide": Answer(ranking=(), seconds=0.030),
    }

    scored = score(wanted, answers)

    assert scored.top_three == pytest.approx(1 / 3)
    assert scored.missed == ("quatrieme", "vide")
    assert scored.wrongly_empty == ("vide",)
    assert scored.median_ms == pytest.approx(20)
    assert scored.slowest_ms == pytest.approx(30)


def _scored(top_three: float, wrongly_empty: Sequence[str] = ()) -> MethodScore:
    wanted = {f"c{index}": frozenset({"x"}) for index in range(20)}
    found = round(top_three * 20)
    answers = {
        identifier: Answer(
            ranking=("x",) if index < found else (() if identifier in wrongly_empty else ("y",)),
            seconds=0.001,
        )
        for index, identifier in enumerate(wanted)
    }
    return score(wanted, answers)


def test_on_adopte_la_methode_la_moins_couteuse_qui_tient_la_regle() -> None:
    assert decide(
        {Method.FULL_TEXT: _scored(0.95), Method.VECTORS: _scored(1), Method.FUSION: _scored(1)}, ()
    ) == (Method.FULL_TEXT)
    # 95 % dans les 3 premières ne suffit pas avec un seul « rien trouvé » à tort.
    assert decide(
        {Method.FULL_TEXT: _scored(0.95, ["c19"]), Method.VECTORS: _scored(0.9), Method.FUSION: _scored(1)},
        (),
    ) == (Method.FUSION)
    assert (
        decide(
            {Method.FULL_TEXT: _scored(0.9), Method.VECTORS: _scored(0.9), Method.FUSION: _scored(0.9)}, ()
        )
        is None
    )


def test_un_cas_sans_cible_dans_le_corpus_rend_la_decision_impossible() -> None:
    perfect = _scored(1)

    assert decide({method: perfect for method in Method}, ("rch-001",)) is None


async def test_la_mesure_passe_chaque_demande_par_chaque_methode() -> None:
    cases = (_case("cherche-gratin", ["gratin"], ["jambon"]), _case("introuvable", ["blanquette"]))
    asked: list[tuple[Method, str]] = []

    def method(name: Method, ranking: tuple[str, ...]) -> Search:
        async def search(query: str) -> list[str]:
            asked.append((name, query))
            return list(ranking)

        return search

    measured = await measure(
        cases,
        CORPUS,
        {
            Method.FULL_TEXT: method(Method.FULL_TEXT, (GRATIN_JAMBON.id, GRATIN.id)),
            Method.VECTORS: method(Method.VECTORS, ()),
            Method.FUSION: method(Method.FUSION, (SOUPE.id,)),
        },
    )

    assert measured.untargeted == ("introuvable",)
    assert measured.scores[Method.FULL_TEXT].top_three == 1
    assert measured.scores[Method.VECTORS].wrongly_empty == ("cherche-gratin",)
    assert measured.scores[Method.FUSION].missed == ("cherche-gratin",)
    assert len(asked) == 3
    assert measured.adopted is None


def test_l_index_classe_par_cosinus_quelle_que_soit_la_longueur() -> None:
    # Le plus long l'emporterait au produit scalaire brut : seule la direction compte.
    index = VectorIndex({"long": (10.0, 10.0), "proche": (2.0, 0.1), "loin": (0.0, 3.0)})

    assert index.search((5.0, 0.0), limit=2) == ["proche", "long"]


def test_les_empreintes_se_relisent_par_le_texte_et_le_modele(tmp_path: Path) -> None:
    path = tmp_path / "empreintes.jsonl"
    append_embeddings(path, {"Dahl": (0.5, 0.25)})
    append_embeddings(path, {"Gratin": (1.0, 0.0)})

    assert read_embeddings(path) == {text_key("Dahl"): (0.5, 0.25), text_key("Gratin"): (1.0, 0.0)}
    assert read_embeddings(tmp_path / "absent.jsonl") == {}
    assert text_key("Dahl") != text_key("dahl")


def test_une_autre_dimension_recalcule_les_empreintes(monkeypatch: pytest.MonkeyPatch) -> None:
    before = text_key("Dahl")
    monkeypatch.setattr(vecteurs, "DIMENSIONS", 1536)

    assert text_key("Dahl") != before


def test_un_cas_du_jeu_se_lit_en_demande_et_termes() -> None:
    case = Case(
        id="rch-001", tranche="fautes", entree={"demande": "gratin dofinoi"}, attendu={"titres": ["gratin"]}
    )

    assert search_case(case) == SearchCase(
        id="rch-001", tranche="fautes", request="gratin dofinoi", terms=("gratin",)
    )
    with pytest.raises(ValueError, match="terme"):
        search_case(case.model_copy(update={"attendu": {"titres": []}}))


def _files(tmp_path: Path) -> list[str]:
    jeu = tmp_path / "recherche.v1.jsonl"
    jeu.write_text(
        json.dumps(
            {
                "id": "rch-001",
                "tranche": "sens",
                "entree": {"demande": "un gratin"},
                "attendu": {"titres": ["gratin"]},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(
        "".join(
            json.dumps({"id": r.id, "titre": r.title, "ingredients": list(r.ingredients)}) + "\n"
            for r in CORPUS
        ),
        encoding="utf-8",
    )
    # Une adresse injoignable : un départ refusé ne doit l'avoir jamais essayée.
    return [
        "--jeu",
        str(jeu),
        "--corpus",
        str(corpus),
        "--empreintes",
        str(tmp_path / "e.jsonl"),
        "--dsn",
        "postgresql://127.0.0.1:1/x",
    ]


@pytest.mark.parametrize(
    ("extra", "environ", "message"),
    [
        (["--budget-usd", "1"], {}, "POPOTE_EVAL_REEL=1"),
        ([], {"POPOTE_EVAL_REEL": "1"}, "--budget-usd"),
        (["--budget-usd", "0.000001"], {"POPOTE_EVAL_REEL": "1"}, "dépasse le plafond"),
        (["--budget-usd", "1"], {"POPOTE_EVAL_REEL": "1"}, "aucune clé"),
    ],
)
def test_le_calcul_des_empreintes_refuse_de_demarrer_sans_accord_ni_budget(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
    environ: dict[str, str],
    message: str,
) -> None:
    assert main([*_files(tmp_path), *extra], environ) == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "e.jsonl").exists()


def test_la_mesure_ne_vise_qu_une_base_locale(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    arguments = [
        *_files(tmp_path)[:-1],
        "postgresql://postgres@db.exemple.supabase.co:5432/postgres",
        "--budget-usd",
        "1",
    ]

    assert main(arguments, {"POPOTE_EVAL_REEL": "1", "POPOTE_GEMINI_API_KEY_PAYANT": "cle"}) == 2
    assert "base locale" in capsys.readouterr().err
