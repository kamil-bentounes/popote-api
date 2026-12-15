"""Le catalogue des écrans (plan 0.5 IA, I10) : un fichier cohérent, l'accès de chacun, la recherche."""

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from pydantic import ValidationError

from popote_api.ia.outils.ecrans import (
    CATALOGUE_PATH,
    SCREEN_IDS_PATH,
    Catalogue,
    Screen,
    Viewer,
    load_catalogue,
    render_screen_ids,
)

FOYER = UUID("00000000-0000-4000-8000-0000000000f0")
AUTRE = UUID("00000000-0000-4000-8000-0000000000b2")
RESPONSABLE = Viewer(household=FOYER, is_owner=True, other_member=AUTRE)
MEMBRE = Viewer(household=FOYER, is_owner=False, other_member=AUTRE)
SEUL = Viewer(household=FOYER, is_owner=True, other_member=None)
SANS_FOYER = Viewer(household=None, is_owner=False, other_member=None)

CATALOGUE = load_catalogue()


def ecran(id: str, title: str, **reste: Any) -> dict[str, Any]:
    return {"id": id, "title": title, "summary": f"L'écran {title}.", **reste}


def catalogue(*ecrans: dict[str, Any], chemin: Path) -> Catalogue:
    chemin.write_text(yaml.safe_dump({"screens": list(ecrans)}, allow_unicode=True), encoding="utf-8")
    return load_catalogue(chemin)


@pytest.mark.parametrize(
    ("ecrans", "motif"),
    [
        ([ecran("/frigo", "Frigo"), ecran("/frigo", "Réfrigérateur")], "/frigo"),
        # Une demande qui n'est que « frigo » ne peut mener qu'à un écran.
        ([ecran("/frigo", "Frigo"), ecran("/semaine", "Semaine", synonyms=["le frigo"])], "frigo"),
        ([ecran("/frigo", "Frigo", synonyms=["Frigo"])], "frigo"),
        ([ecran("/frigo", "Frigo", synonyms=["le"])], "« le »"),
        ([ecran("/a", "A", keywords=["bug"]), ecran("/b", "B", keywords=["Bug"])], "bug"),
        ([ecran("/foyer/retirer/$id", "Retirer")], "$id"),
        ([ecran("/foyer", "Foyer", params=[{"name": "id", "kind": "other_member"}])], "id"),
        ([ecran("/a", "A", params=[{"name": "n", "kind": "integer", "minimum": 5, "maximum": 1}])], "5"),
        (
            [
                ecran(
                    "/a",
                    "A",
                    params=[
                        {"name": "n", "kind": "integer", "minimum": 1, "maximum": 2},
                        {"name": "n", "kind": "date", "max_days_ahead": 3},
                    ],
                )
            ],
            "n",
        ),
        # Un même nom de paramètre a un seul sens : le modèle le remplit dans une sortie commune.
        (
            [
                ecran("/a", "A", params=[{"name": "n", "kind": "integer", "minimum": 1, "maximum": 2}]),
                ecran("/b", "B", params=[{"name": "n", "kind": "date", "max_days_ahead": 3}]),
            ],
            "n",
        ),
        ([ecran("frigo", "Frigo")], "id"),
        ([ecran("/frigo", "Frigo", couleur="bleu")], "couleur"),
    ],
)
def test_un_catalogue_incoherent_ne_se_charge_pas(
    ecrans: list[dict[str, Any]], motif: str, tmp_path: Path
) -> None:
    with pytest.raises(ValidationError, match=motif.replace("$", r"\$")):
        catalogue(*ecrans, chemin=tmp_path / "ecrans.yaml")


def test_l_enumeration_des_ecrans_suit_le_catalogue() -> None:
    assert SCREEN_IDS_PATH.read_text(encoding="utf-8") == render_screen_ids(CATALOGUE), (
        "lancer `uv run python scripts/genere_ecrans.py`"
    )
    assert CATALOGUE_PATH.is_file()


@pytest.mark.parametrize(
    ("viewer", "ouverts"),
    [
        (SANS_FOYER, {"/compte", "/compte/supprimer"}),
        (MEMBRE, {"/", "/frigo", "/foyer", "/compte/quitter"}),
        (RESPONSABLE, {"/", "/foyer", "/foyer/retirer/$id", "/cuisiner/nouvelle"}),
    ],
)
def test_un_ecran_s_ouvre_selon_la_personne(viewer: Viewer, ouverts: set[str]) -> None:
    for screen_id in ouverts:
        assert CATALOGUE.screen(screen_id).opens_for(viewer)


@pytest.mark.parametrize(
    ("viewer", "fermes"),
    [
        (SANS_FOYER, {"/", "/semaine", "/budget", "/foyer", "/compte/quitter", "/compte/partir"}),
        (MEMBRE, {"/foyer/retirer/$id"}),
        # Retirer qui ? Seul dans le foyer, il n'y a personne.
        (SEUL, {"/foyer/retirer/$id"}),
    ],
)
def test_un_ecran_reste_ferme_a_qui_n_y_a_pas_acces(viewer: Viewer, fermes: set[str]) -> None:
    for screen_id in fermes:
        assert not CATALOGUE.screen(screen_id).opens_for(viewer)


def test_tant_que_l_ecran_n_existe_pas_dans_le_front_personne_n_y_va() -> None:
    bientot = Screen(
        id="/bientot", title="Bientôt", summary="Un écran que le front n'a pas encore.", available=False
    )
    assert not any(bientot.opens_for(viewer) for viewer in (RESPONSABLE, MEMBRE, SEUL, SANS_FOYER))


@pytest.mark.parametrize(
    ("viewer", "demande", "trouves"),
    [
        (MEMBRE, "j'ai envie de cuisiner", ["/cuisiner"]),
        (MEMBRE, "Où est le FRIGO ?", ["/frigo"]),
        (MEMBRE, "le budget et le frigo", ["/frigo", "/budget"]),
        # Ce qu'on tape dans une barre de recherche : un début de mot.
        (MEMBRE, "notif", ["/reglages/notifications"]),
        (MEMBRE, "réfrigé", ["/frigo"]),
        (MEMBRE, "bonjour", []),
        (SANS_FOYER, "compte", ["/compte", "/compte/supprimer"]),
        (MEMBRE, "retirer du foyer", ["/foyer"]),
        (RESPONSABLE, "retirer du foyer", ["/foyer", "/foyer/retirer/$id"]),
    ],
)
def test_la_recherche_ne_rend_que_les_ecrans_ouverts(
    viewer: Viewer, demande: str, trouves: list[str]
) -> None:
    assert [screen.id for screen in CATALOGUE.search(demande, viewer)] == trouves


def test_sans_demande_la_recherche_rend_tous_les_ecrans_ouverts() -> None:
    assert [screen.id for screen in CATALOGUE.search("", SANS_FOYER)] == [
        "/compte",
        "/compte/supprimer",
        "/reglages/aide/bug",
    ]
