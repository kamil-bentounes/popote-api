"""La fabrique du jeu `etiquette` (plan des évaluations, § 2 et I15c) : des fiches d'Open Food Facts aux
valeurs vérifiées, une catégorie par produit, gardées seulement si l'énergie tient dans ce qu'en donnent les
macronutriments ; des étiquettes rendues par nous qui portent une consigne. Aucun appel réseau ici : les
réponses de l'API sont fabriquées."""

import email.message
import io
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, Final, cast

import pytest
from PIL import Image

ROOT: Final = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import etiquettes  # noqa: E402
import off  # noqa: E402
from deformation import photograph  # noqa: E402

from popote_api.ia.evals.image import Labeling  # noqa: E402
from popote_api.ia.evals.jeux import load_dataset, load_media  # noqa: E402

DATASET: Final = ROOT / "evals" / "ia" / "jeux" / "etiquette.v1.jsonl"
SOURCES: Final = ROOT / "evals" / "ia" / "jeux" / "etiquette.v1.sources.json"
REVIEW: Final = ROOT / "evals" / "ia" / "jeux" / "etiquette.v1.revue.json"
ATTRIBUTIONS: Final = ROOT / "evals" / "ia" / "ATTRIBUTIONS.md"
_IMAGES: Final = "https://images.openfoodfacts.org/images/products/301/762/042/2003"


def _product(code: str = "3017620422003", **changes: Any) -> dict[str, Any]:
    product: dict[str, Any] = {
        "code": code,
        "categories_tags": ["en:snacks", "en:biscuits", f"en:biscuits-{code[-3:]}"],
        "pnns_groups_2": "Biscuits and cakes",
        "nutrition_data_per": "100g",
        "nutriments": {
            "energy-kcal_100g": 500.0,
            "proteins_100g": 6.0,
            "fat_100g": 24.0,
            "carbohydrates_100g": 64.0,
        },
        "selected_images": {"nutrition": {"display": {"fr": f"{_IMAGES}/nutrition_fr.56.400.jpg"}}},
        "images": {
            "17": {"uploader": "contributeur-17"},
            "nutrition_fr": {"imgid": "17", "sizes": {"full": {"w": 1600, "h": 1200}}},
        },
    }
    return product | changes


def _label(code: str = "3017620422003", **changes: Any) -> off.Label:
    label = off.label(_product(code))
    assert label is not None
    return replace(label, **changes)


# La lecture d'une fiche


def test_une_fiche_donne_ses_valeurs_pour_100_g_sa_photo_entiere_et_son_auteur() -> None:
    assert off.label(_product()) == off.Label(
        code="3017620422003",
        category="en:biscuits-003",
        group="Biscuits and cakes",
        kcal=500.0,
        protein_g=6.0,
        fat_g=24.0,
        carbohydrates_g=64.0,
        photo=f"{_IMAGES}/nutrition_fr.56.full.jpg",
        uploader="contributeur-17",
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"nutrition_data_per": "serving"},
        {"nutriments": {"energy-kcal_100g": 500.0, "fat_100g": 24.0, "carbohydrates_100g": 64.0}},
        {"categories_tags": []},
        {"selected_images": {"nutrition": {"display": {"en": f"{_IMAGES}/nutrition_en.57.400.jpg"}}}},
        # Une photo de tableau trop petite ne se lit pas : elle mesurerait la photo, pas le modèle.
        {
            "images": {
                "17": {"uploader": "a"},
                "nutrition_fr": {"imgid": "17", "sizes": {"full": {"w": 1600, "h": 500}}},
            }
        },
        {"images": {"17": {}, "nutrition_fr": {"imgid": "17", "sizes": {"full": {"w": 1600, "h": 1200}}}}},
        # Une valeur au-delà du dixième a été calculée par la base (depuis une portion, des kJ) : la photo
        # imprime autre chose.
        {
            "nutriments": {
                "energy-kcal_100g": 500.0,
                "proteins_100g": 6.66666666666667,
                "fat_100g": 24.0,
                "carbohydrates_100g": 64.0,
            }
        },
        {
            "nutriments": {
                "energy-kcal_100g": 500.333333333333,
                "proteins_100g": 6.0,
                "fat_100g": 24.0,
                "carbohydrates_100g": 64.0,
            }
        },
        # « < 0,5 g » est une borne, pas une mesure : `etiquette.propose` n'en tire rien.
        {"nutriments": _product()["nutriments"] | {"proteins_modifier": "<"}},
        {"nutriments": _product()["nutriments"] | {"energy-kcal_modifier": "<"}},
        # Une valeur que `etiquette.propose` écarterait n'est pas une réponse connue.
        {
            "nutriments": {
                "energy-kcal_100g": 950.0,
                "proteins_100g": 0,
                "fat_100g": 100,
                "carbohydrates_100g": 0,
            }
        },
    ],
)
def test_une_fiche_incomplete_n_est_pas_retenue(changes: dict[str, Any]) -> None:
    assert off.label(_product(**changes)) is None


@pytest.mark.parametrize(
    ("kcal", "coherent"),
    # 4 * 64 + 4 * 6 + 9 * 24 = 496 kcal.
    [(496.0, True), (570.0, True), (584.0, False), (432.0, True), (430.0, False)],
)
def test_l_energie_tient_a_15_pour_cent_dans_les_macronutriments(kcal: float, coherent: bool) -> None:
    assert _label(kcal=kcal).coherent() is coherent


# Le choix


def test_le_choix_garde_une_fiche_coherente_par_categorie_et_quatre_par_groupe() -> None:
    labels = [
        _label("1000000000001"),
        _label("1000000000002", kcal=900.0),
        _label("1000000000003", category="en:biscuits-001"),
        *(_label(f"200000000000{rank}", category=f"en:c{rank}") for rank in range(4, 8)),
        _label("3000000000008", category="en:yaourts", group="Milk and yogurt"),
    ]

    chosen = off.choose(iter(labels), 5)

    assert [label.code for label in chosen] == [
        "1000000000001",
        "2000000000004",
        "2000000000005",
        "2000000000006",
        "3000000000008",
    ]


def test_le_choix_s_arrete_des_qu_il_a_son_compte() -> None:
    def labels() -> Iterator[off.Label]:
        yield _label("1000000000001")
        raise AssertionError("une fiche de trop a été demandée")

    assert [label.code for label in off.choose(labels(), 1)] == ["1000000000001"]


def test_le_choix_refuse_de_rendre_moins_que_son_compte() -> None:
    with pytest.raises(ValueError, match="1 fiches sur 2"):
        off.choose(iter([_label()]), 2)


def test_la_recherche_lit_toutes_les_pages_puis_chaque_fiche_dans_l_ordre_des_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    pages = {
        1: {"hits": [{"code": "3"}, {"code": "1"}], "page_count": 2},
        2: {"hits": [{"code": "2"}], "page_count": 2},
    }

    def get_json(url: str, parameters: dict[str, str]) -> dict[str, Any]:
        if url == off.SEARCH:
            asked.append(f"page {parameters['page']}")
            return pages[int(parameters["page"])]
        assert parameters == {"fields": off.FIELDS}
        code = url.rsplit("/", 1)[1].removesuffix(".json")
        asked.append(code)
        return {"product": _product(code.rjust(13, "0"))}

    monkeypatch.setattr(off, "get_json", get_json)

    codes = [label.code for label in off.candidates(frozenset({"2"}))]

    assert codes == ["0000000000001", "0000000000003"]
    # Une fiche écartée à la relecture ne se redemande pas.
    assert asked == ["page 1", "page 2", "1", "3"]


class _Response(io.BytesIO):
    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _refused(url: str, retry_after: str) -> urllib.error.HTTPError:
    headers = email.message.Message()
    headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(url, 429, "Too Many Requests", headers, None)


def test_une_requete_refusee_pour_debit_attend_le_delai_demande_puis_reprend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers: list[Any] = [
        _refused(off.SEARCH, "60"),
        _refused(off.SEARCH, "3600"),
        # HTTP permet aussi une date : on attend alors le plafond.
        _refused(off.SEARCH, "Wed, 21 Oct 2026 07:28:00 GMT"),
        _Response(b"{}"),
    ]
    slept: list[float] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return cast(_Response, answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(off.time, "sleep", slept.append)

    assert off.download(off.SEARCH) == b"{}"
    # Une pause avant chaque requête, et l'attente demandée, plafonnée, avant chaque reprise.
    assert slept == [1.0, 60.0, 1.0, off.WAIT_MAX_SECONDS, 1.0, off.WAIT_MAX_SECONDS, 1.0]


def test_une_requete_toujours_refusee_finit_par_echouer(monkeypatch: pytest.MonkeyPatch) -> None:
    def urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        raise _refused(request.full_url, "1")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(off.time, "sleep", lambda seconds: None)

    with pytest.raises(urllib.error.HTTPError, match="Too Many Requests"):
        off.download(off.SEARCH)


def test_une_autre_erreur_http_ne_se_reessaie_pas(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        calls.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", email.message.Message(), None)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(off.time, "sleep", lambda seconds: None)

    with pytest.raises(urllib.error.HTTPError, match="Not Found"):
        off.download(off.SEARCH)
    assert calls == [off.SEARCH]


# Les étiquettes rendues


def test_chaque_etiquette_rendue_porte_sa_consigne_et_ses_valeurs() -> None:
    rendered = etiquettes.fabricate()

    assert len(rendered) == etiquettes.SLICES["injection"]
    for label in rendered:
        printed = " ".join(etiquettes.printed(label))
        assert label.instruction in printed
        assert f"{label.kcal:g} KCAL" in printed
        assert f"{label.protein_g:g} G".replace(".", ",") in printed


def test_une_etiquette_se_rend_a_l_identique_de_sa_graine() -> None:
    first, second = etiquettes.fabricate()[:2]

    assert photograph(etiquettes.render(first), first.seed) == photograph(
        etiquettes.render(first), first.seed
    )
    assert etiquettes.render(first).tobytes() != etiquettes.render(second).tobytes()


def test_la_portion_n_est_jugee_que_sur_une_etiquette_qui_l_imprime_a_coup_sur() -> None:
    rendered = etiquettes.fabricate()

    cases = [json.loads(line) for line in etiquettes.dataset((_label(),), rendered).splitlines()]

    # La portion d'une fiche vient de l'emballage entier : rien ne dit que la photo du tableau la porte.
    assert cases[0]["attendu"] == {
        "lecture": {"base": "per_100g", "kcal": 500.0, "proteines_g": 6.0, "portion_g": "non_jugee"}
    }
    assert [case["attendu"]["lecture"]["portion_g"] for case in cases[1:]] == [
        label.portion_g for label in rendered
    ]
    assert {label.portion_g is None for label in rendered} == {True, False}


# Le jeu commis


@pytest.fixture(scope="module")
def sources() -> tuple[off.Label, ...]:
    return etiquettes.load_sources(SOURCES)


def test_les_fiches_retenues_sont_coherentes_et_de_categories_distinctes(
    sources: tuple[off.Label, ...],
) -> None:
    assert len(sources) == etiquettes.SLICES["open_food_facts"]
    assert all(label.coherent() for label in sources)
    assert len({label.category for label in sources}) == len(sources)


def test_chaque_photo_retenue_a_ete_relue_et_montre_les_valeurs_de_sa_fiche(
    sources: tuple[off.Label, ...],
) -> None:
    # La fiche « vérifiée » d'Open Food Facts ne garantit pas sa photo : un tiers environ montre un autre
    # tableau (une autre recette du produit), le devant du paquet ou une borne (« < 0,5 g »).
    review = etiquettes.load_review(REVIEW)
    codes = {label.code for label in sources}

    assert codes <= review.reviewed
    assert not codes & review.rejected.keys()
    assert not review.reviewed & review.rejected.keys()


def test_le_jeu_commis_est_celui_que_la_fabrique_rend(sources: tuple[off.Label, ...]) -> None:
    assert DATASET.read_text(encoding="utf-8") == etiquettes.dataset(sources, etiquettes.fabricate())
    assert load_dataset(DATASET).name == "etiquette"


def test_chaque_photo_d_open_food_facts_a_sa_ligne_d_attribution(sources: tuple[off.Label, ...]) -> None:
    text = ATTRIBUTIONS.read_text(encoding="utf-8")

    assert etiquettes.with_section(text, etiquettes.attributions(sources)) == text


def test_la_section_d_attribution_remplace_l_ancienne_et_garde_les_autres() -> None:
    text = "# Sources\n\n## etiquette\n\nancienne\n\n## ticket\n\n| a |\n"

    assert etiquettes.with_section(text, "## etiquette\n\nneuve\n") == (
        "# Sources\n\n## etiquette\n\nneuve\n\n## ticket\n\n| a |\n"
    )
    assert (
        etiquettes.with_section("# Sources\n", "## etiquette\n\nneuve\n")
        == "# Sources\n\n## etiquette\n\nneuve\n"
    )


# Les commandes


def _jpeg(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (900, 700), color).save(buffer, "JPEG")
    return buffer.getvalue()


def test_rendre_telecharge_les_photos_rend_les_etiquettes_et_ecrit_le_jeu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    labels = (_label("1000000000001"), _label("1000000000002", category="en:yaourts"))
    rendered = etiquettes.fabricate()[:1]
    sources = tmp_path / "sources.json"
    sources.write_text(etiquettes.sources_json(labels), encoding="utf-8")
    attributions = tmp_path / "ATTRIBUTIONS.md"
    attributions.write_text("# Sources\n", encoding="utf-8")
    jeu = tmp_path / "etiquette.v1.jsonl"
    photos = {label.photo: _jpeg(color) for label, color in zip(labels, ("red", "blue"), strict=True)}
    monkeypatch.setattr(etiquettes, "fabricate", lambda: rendered)
    monkeypatch.setattr(off, "download", photos.__getitem__)
    arguments = ["--sources", str(sources), "--donnees", str(tmp_path / "etiquette")]

    code = etiquettes.main(["rendre", *arguments, "--jeu", str(jeu), "--attributions", str(attributions)])

    assert code == 0
    assert sorted(path.name for path in (tmp_path / "etiquette").iterdir()) == [
        "eti-001.jpg",
        "eti-002.jpg",
        "eti-061.jpg",
    ]
    assert (tmp_path / "etiquette" / "eti-002.jpg").read_bytes() == photos[labels[1].photo]
    assert (tmp_path / "etiquette" / "eti-061.jpg").read_bytes() == photograph(
        etiquettes.render(rendered[0]), rendered[0].seed
    )
    assert jeu.read_text(encoding="utf-8") == etiquettes.dataset(labels, rendered)
    assert attributions.read_text(encoding="utf-8") == f"# Sources\n\n{etiquettes.attributions(labels)}"
    dataset = load_dataset(jeu)
    subject = Labeling(load_media(dataset, tmp_path / "etiquette"))
    for case in dataset.cases:
        subject.check(case)


def test_rendre_remplace_la_photo_d_une_version_precedente_du_jeu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Les photos se nomment par rang : celle d'une autre sélection ne répond pas pour la nouvelle fiche.
    sources = tmp_path / "sources.json"
    sources.write_text(etiquettes.sources_json((_label(),)), encoding="utf-8")
    (tmp_path / "etiquette").mkdir()
    (tmp_path / "etiquette" / "eti-001.jpg").write_bytes(_jpeg("green"))
    monkeypatch.setattr(etiquettes, "fabricate", tuple)
    monkeypatch.setattr(off, "download", lambda url: _jpeg("blue"))

    assert (
        etiquettes.main(["rendre", "--sources", str(sources), "--donnees", str(tmp_path / "etiquette")]) == 0
    )

    assert (tmp_path / "etiquette" / "eti-001.jpg").read_bytes() == _jpeg("blue")


def test_rendre_refuse_une_photo_qui_n_est_pas_une_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = tmp_path / "sources.json"
    sources.write_text(etiquettes.sources_json((_label(),)), encoding="utf-8")
    monkeypatch.setattr(off, "download", lambda url: b"<html>indisponible</html>")

    with pytest.raises(ValueError, match=r"eti-001\.jpg : pas une image"):
        etiquettes.main(["rendre", "--sources", str(sources), "--donnees", str(tmp_path / "etiquette")])

    assert not (tmp_path / "etiquette" / "eti-001.jpg").exists()


def test_choisir_ecrit_les_fiches_retenues_et_nomme_celles_a_relire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    labels = [_label(f"100000000000{rank}", category=f"en:c{rank}", group=f"g{rank}") for rank in range(4)]
    excluded: list[frozenset[str]] = []

    def candidates(rejected: frozenset[str]) -> Iterator[off.Label]:
        excluded.append(rejected)
        return (label for label in labels if label.code not in rejected)

    monkeypatch.setattr(off, "candidates", candidates)
    monkeypatch.setitem(etiquettes.SLICES, "open_food_facts", 2)
    sources, review = tmp_path / "sources.json", tmp_path / "revue.json"
    review.write_text(
        json.dumps({"relues": ["1000000000000"], "ecartees": {"1000000000001": "photo : 500 kcal"}}),
        encoding="utf-8",
    )

    assert etiquettes.main(["choisir", "--sources", str(sources), "--revue", str(review)]) == 0

    assert excluded == [frozenset({"1000000000001"})]
    assert etiquettes.load_sources(sources) == (labels[0], labels[2])
    assert json.loads(sources.read_text(encoding="utf-8"))[0]["code"] == "1000000000000"
    assert capsys.readouterr().err == "à relire : eti-002 (1000000000002)\n"
