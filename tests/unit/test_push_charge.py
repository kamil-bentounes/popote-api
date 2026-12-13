"""La charge utile : le message déclaratif de WebKit, déterministe et bornée."""

import json

import pytest

from popote_api.push.charge import MAGIE_DECLARATIVE, TAILLE_MAX, charge_utile
from popote_api.push.types import DEFINITIONS, TypeDePush

ORIGINE = "https://notre-popote.fr"
ESSAI = DEFINITIONS[TypeDePush.ESSAI]


def test_la_forme_est_celle_du_message_declaratif() -> None:
    corps = json.loads(charge_utile(ESSAI.texte, ESSAI.chemin, ORIGINE))
    assert corps["web_push"] == MAGIE_DECLARATIVE == 8030
    assert set(corps) == {"web_push", "notification"}
    notification = corps["notification"]
    assert notification == {
        "title": "Popote",
        "body": ESSAI.texte,
        "navigate": f"{ORIGINE}{ESSAI.chemin}",
        "lang": "fr",
        "dir": "ltr",
        "silent": False,
    }


def test_l_adresse_a_suivre_est_absolue_et_de_l_origine() -> None:
    navigate = json.loads(charge_utile(ESSAI.texte, ESSAI.chemin, ORIGINE))["notification"]["navigate"]
    assert navigate.startswith(ORIGINE + "/")


def test_meme_entree_memes_octets() -> None:
    assert charge_utile(ESSAI.texte, ESSAI.chemin, ORIGINE) == charge_utile(
        ESSAI.texte, ESSAI.chemin, ORIGINE
    )


def test_elle_tient_largement_sous_la_limite() -> None:
    assert len(charge_utile(ESSAI.texte, ESSAI.chemin, ORIGINE)) < TAILLE_MAX


def test_les_accents_restent_lisibles() -> None:
    octets = charge_utile("Un été à Paris", ESSAI.chemin, ORIGINE)
    assert "Un été à Paris".encode() in octets


def test_une_charge_trop_grosse_est_une_faute_de_programmation() -> None:
    with pytest.raises(ValueError, match="trop grosse"):
        charge_utile("x" * TAILLE_MAX, ESSAI.chemin, ORIGINE)
