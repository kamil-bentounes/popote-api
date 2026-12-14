"""G19 : « Quoi de neuf » d'À propos, lu de `news.json` au démarrage.

Trois nouveautés au plus, la plus récente d'abord ; un fichier invalide arrête le démarrage au lieu de se
replier en silence sur une liste vide.
"""

import json
from datetime import date
from pathlib import Path

import pytest
from _commun import reglages

from popote_api import main
from popote_api.domain.news import NEWS_FILE, latest_news


def _ecrit(tmp_path: Path, contenu: object) -> Path:
    fichier = tmp_path / "news.json"
    fichier.write_text(json.dumps(contenu, ensure_ascii=False), encoding="utf-8")
    return fichier


def _nouveaute(identifiant: str, jour: str, texte: str = "Une phrase.") -> dict[str, str]:
    return {"id": identifiant, "date": jour, "text": texte}


def test_le_fichier_livre_en_a_quatre_et_en_rend_les_trois_plus_recentes() -> None:
    livrees = json.loads(NEWS_FILE.read_text(encoding="utf-8"))
    assert len(livrees) == 4
    assert [n.id for n in latest_news(NEWS_FILE)] == [n["id"] for n in livrees[:3]]


def test_le_fichier_livre_ecrit_l_apostrophe_typographique_comme_les_ecrans() -> None:
    textes = [n["text"] for n in json.loads(NEWS_FILE.read_text(encoding="utf-8"))]
    assert [texte for texte in textes if "'" in texte] == []


def test_moins_de_trois_nouveautes_se_rendent_sans_erreur(tmp_path: Path) -> None:
    fichier = _ecrit(tmp_path, [_nouveaute("deux", "2026-12-12"), _nouveaute("une", "2026-12-01")])
    assert [(n.id, n.date) for n in latest_news(fichier)] == [
        ("deux", date(2026, 12, 12)),
        ("une", date(2026, 12, 1)),
    ]
    assert latest_news(_ecrit(tmp_path, [])) == ()


@pytest.mark.parametrize(
    "contenu",
    [
        {"id": "pas-une-liste", "date": "2026-12-12", "text": "Une phrase."},
        [_nouveaute("vieille", "2026-11-01"), _nouveaute("recente", "2026-12-01")],
        [_nouveaute("double", "2026-12-12"), _nouveaute("double", "2026-12-01")],
        [_nouveaute("vide", "2026-12-12", "")],
        [_nouveaute("longue", "2026-12-12", "a" * 201)],
        [_nouveaute("Majuscule", "2026-12-12")],
        [_nouveaute("jour", "12/12/2026")],
        [{"id": "sans-texte", "date": "2026-12-12"}],
        [_nouveaute("en-trop", "2026-12-12") | {"lien": "https://exemple.test"}],
        [{"id": 7, "date": "2026-12-12", "text": "Une phrase."}],
    ],
    ids=[
        "pas-une-liste",
        "dans-le-desordre",
        "identifiant-repete",
        "texte-vide",
        "texte-trop-long",
        "identifiant-mal-forme",
        "date-mal-formee",
        "champ-manquant",
        "champ-inconnu",
        "identifiant-nombre",
    ],
)
def test_un_fichier_invalide_est_une_erreur(tmp_path: Path, contenu: object) -> None:
    with pytest.raises(ValueError):
        latest_news(_ecrit(tmp_path, contenu))


def test_un_json_illisible_est_une_erreur(tmp_path: Path) -> None:
    fichier = tmp_path / "news.json"
    fichier.write_text("[{", encoding="utf-8")
    with pytest.raises(ValueError):
        latest_news(fichier)


def test_un_fichier_invalide_arrete_le_demarrage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "NEWS_FILE", _ecrit(tmp_path, [_nouveaute("vide", "2026-12-12", "")]))
    with pytest.raises(ValueError):
        main.create_app(reglages("local"))
