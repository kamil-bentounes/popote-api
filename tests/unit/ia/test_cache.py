"""La clé du cache de résultats (plan 0.5 IA, I17c) : ce qui fait une lecture, et rien d'autre."""

import hashlib

import pytest
from pydantic import BaseModel

from popote_api.ia.cache import (
    CacheInput,
    canonical_url,
    normalized_page,
    normalized_photo,
    normalized_text,
    result_fingerprint,
    result_key,
)


class Recette(BaseModel):
    nom: str
    portions: int


class RecetteMinutee(BaseModel):
    nom: str
    portions: int
    minutes: int


LECTURE = CacheInput(prompt_version="v1", table_version="t1", normalized_input="https://exemple.fr/r\nabc")


def test_la_meme_lecture_donne_la_meme_cle() -> None:
    cle = result_key("lire_recette_texte", Recette, LECTURE)

    assert cle == result_key("lire_recette_texte", Recette, LECTURE)
    assert len(cle) == 64
    assert set(cle) <= set("0123456789abcdef")


REFERENCE = CacheInput(prompt_version="v1", table_version="t1", normalized_input="x")


@pytest.mark.parametrize(
    ("tache", "schema", "entree"),
    [
        ("lire_recette_photo", Recette, REFERENCE),
        ("lire_recette_texte", RecetteMinutee, REFERENCE),
        (
            "lire_recette_texte",
            Recette,
            CacheInput(prompt_version="v2", table_version="t1", normalized_input="x"),
        ),
        (
            "lire_recette_texte",
            Recette,
            CacheInput(prompt_version="v1", table_version="t2", normalized_input="x"),
        ),
        (
            "lire_recette_texte",
            Recette,
            CacheInput(prompt_version="v1", table_version="t1", normalized_input="y"),
        ),
    ],
    ids=["tache", "schema", "prompt", "table", "entree"],
)
def test_chaque_composant_change_la_cle(tache: str, schema: type[BaseModel], entree: CacheInput) -> None:
    assert result_key(tache, schema, entree) != result_key("lire_recette_texte", Recette, REFERENCE)


def test_les_composants_ne_se_confondent_pas_par_leur_separation() -> None:
    gauche = CacheInput(prompt_version="v1", table_version="t1|x", normalized_input="y")
    droite = CacheInput(prompt_version="v1", table_version="t1", normalized_input="x|y")

    assert result_key("lire_ticket", Recette, gauche) != result_key("lire_ticket", Recette, droite)


def test_un_texte_nettoye_ignore_les_espaces_et_la_forme_des_accents() -> None:
    compose = "  Pâtes\r\n\n au\tpistou  "
    decompose = "Pa\u0302tes au pistou"

    assert normalized_text(compose) == normalized_text(decompose) == "Pâtes au pistou"


def test_l_url_canonique_oublie_le_suivi_le_fragment_et_l_ordre_des_parametres() -> None:
    assert (
        canonical_url("HTTPS://Www.Exemple.FR:443/Recettes/Pates?utm_source=x&b=2&fbclid=y&a=1#etapes")
        == "https://www.exemple.fr/Recettes/Pates?a=1&b=2"
    )
    assert canonical_url("http://exemple.fr:80/") == "http://exemple.fr/"
    assert canonical_url("https://exemple.fr:8443/r") == "https://exemple.fr:8443/r"


def test_l_url_canonique_garde_les_crochets_d_une_adresse_ipv6_et_oublie_l_identifiant() -> None:
    assert canonical_url("http://[::1]:8080/a") == "http://[::1]:8080/a"
    assert canonical_url("http://[::1:8080]/a") == "http://[::1:8080]/a"
    assert canonical_url("https://sam:secret@exemple.fr/r") == "https://exemple.fr/r"


def test_l_url_canonique_refuse_ce_qui_n_est_pas_une_page_web() -> None:
    with pytest.raises(ValueError, match="page web"):
        canonical_url("file:///etc/passwd")
    with pytest.raises(ValueError, match="page web"):
        canonical_url("https:///sans-hote")


def test_une_page_est_son_url_canonique_et_l_empreinte_de_son_texte_rendu() -> None:
    page = normalized_page("https://exemple.fr/r?utm_medium=a", "  Pâtes  au pistou ")

    assert page == "https://exemple.fr/r\n" + hashlib.sha256("Pâtes au pistou".encode()).hexdigest()
    assert "Pâtes" not in page
    assert normalized_page("https://exemple.fr/r", "Pâtes au basilic") != page


def test_une_photo_est_l_empreinte_de_son_image_reencodee() -> None:
    image = b"\xff\xd8\xff\xe0photo"

    assert normalized_photo(image) == hashlib.sha256(image).hexdigest()


def test_l_empreinte_d_une_lecture_ignore_l_ordre_de_ses_champs_et_suit_ses_valeurs() -> None:
    lecture = {"nom": "pâtes", "portions": 4}

    assert result_fingerprint(lecture) == result_fingerprint({"portions": 4, "nom": "pâtes"})
    assert result_fingerprint(lecture) != result_fingerprint({"nom": "pâtes", "portions": 2})
    assert len(result_fingerprint(lecture)) == 64
