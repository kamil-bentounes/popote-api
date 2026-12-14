"""Les réglages du push : les clés vont ensemble, la paire se vérifie, aucun refus n'affiche une valeur."""

from typing import Any

import pytest
from _commun import reglages
from _vapid import paire_vapid
from pydantic import ValidationError

PRIVEE, PUBLIQUE = paire_vapid()
AUTRE_PRIVEE, AUTRE_PUBLIQUE = paire_vapid()
SUJET = "mailto:bonjour@notre-popote.fr"
COMPLET: dict[str, Any] = {"vapid_private_key": PRIVEE, "vapid_public_key": PUBLIQUE, "vapid_subject": SUJET}


def test_sans_cles_le_push_est_desactive() -> None:
    assert reglages("local").push_enabled is False


def test_avec_la_paire_et_le_sujet_le_push_est_actif() -> None:
    assert reglages("local", **COMPLET).push_enabled is True


def test_l_interrupteur_d_urgence_coupe_sans_toucher_aux_cles() -> None:
    coupe = reglages("local", **COMPLET, push_actif=False)
    assert coupe.push_enabled is False
    assert coupe.vapid_private_key is not None


@pytest.mark.parametrize("seule", ["vapid_private_key", "vapid_public_key"])
def test_une_cle_sans_l_autre_est_refusee(seule: str) -> None:
    with pytest.raises(ValidationError, match="vapid_private_key et vapid_public_key"):
        reglages("local", **{seule: COMPLET[seule]})


def test_la_publique_doit_etre_celle_de_la_privee() -> None:
    with pytest.raises(ValidationError, match="vapid_public_key"):
        reglages("local", vapid_private_key=PRIVEE, vapid_public_key=AUTRE_PUBLIQUE, vapid_subject=SUJET)


# Identifiants fixes : la clé engendrée change à chaque collecte ; pytest-xdist veut la même liste partout.
@pytest.mark.parametrize(
    "privee",
    ["pas-une-cle", "A" * 43, "é" * 43, "A" * 44, "+" * 43, PRIVEE + "A"],
    ids=["pas-une-cle", "43-A", "43-e-accent", "44-A", "43-plus", "cle-allongee"],
)
def test_une_privee_qui_n_est_pas_une_cle_est_refusee(privee: str) -> None:
    with pytest.raises(ValidationError, match="vapid_private_key"):
        reglages("local", vapid_private_key=privee, vapid_public_key=PUBLIQUE, vapid_subject=SUJET)


@pytest.mark.parametrize(
    "sujet",
    [
        None,
        "bonjour@notre-popote.fr",
        "http://notre-popote.fr",
        "ftp://x",
        "mailto:",
        "https://",
        "mailto:x y@z",
    ],
)
def test_le_sujet_est_un_mailto_ou_un_https(sujet: str | None) -> None:
    with pytest.raises(ValidationError, match="vapid_subject"):
        reglages("local", **{**COMPLET, "vapid_subject": sujet})


def test_un_sujet_https_est_accepte() -> None:
    assert reglages("local", **{**COMPLET, "vapid_subject": "https://notre-popote.fr"}).push_enabled


def test_une_valeur_vide_vaut_absente() -> None:
    assert (
        reglages("local", vapid_private_key="", vapid_public_key="", vapid_subject="").push_enabled is False
    )


@pytest.mark.parametrize("env", ["essai", "prod"])
def test_les_hotes_de_test_sont_refuses_hors_local(env: str) -> None:
    with pytest.raises(ValidationError, match="push_hotes_de_test"):
        reglages(env, push_hotes_de_test="127.0.0.1:9911")


@pytest.mark.parametrize(
    "hotes",
    [
        "fcm.googleapis.com:80",
        "10.0.0.5:80",
        "127.0.0.1:None",
        "127.0.0.1",
        "127.0.0.1:9911,x",
        "10.0.0.5",
        "localhost",
        "JMT17.google.com",
        "https://jmt17.google.com",
        "jmt17.google.com/fcm",
    ],
)
def test_un_hote_de_test_est_un_port_de_la_machine_locale(hotes: str) -> None:
    with pytest.raises(ValidationError, match="push_hotes_de_test"):
        reglages("local", push_hotes_de_test=hotes)


def test_les_hotes_de_test_se_lisent_en_local() -> None:
    assert reglages(
        "local", push_hotes_de_test="127.0.0.1:9911, 127.0.0.1:9912"
    ).push_hotes_de_test_poses == {
        "127.0.0.1:9911",
        "127.0.0.1:9912",
    }
    assert reglages("local").push_hotes_de_test_poses == frozenset()


def test_un_hote_de_test_peut_etre_un_service_reel_nomme_en_local() -> None:
    assert reglages("local", push_hotes_de_test="jmt17.google.com").push_hotes_de_test_poses == {
        "jmt17.google.com"
    }


@pytest.mark.parametrize(
    "refus",
    [
        {"vapid_private_key": PRIVEE},
        {"vapid_private_key": PRIVEE, "vapid_public_key": AUTRE_PUBLIQUE, "vapid_subject": SUJET},
        {**COMPLET, "vapid_subject": "pas-un-sujet"},
        {**COMPLET, "vapid_private_key": PRIVEE + "A"},
    ],
)
def test_aucun_refus_n_affiche_une_valeur(refus: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as erreur:
        reglages("local", **refus)
    # `errors()` et `json()` complets : c'est ce qu'un journal ou une trace recopierait. Seule la valeur
    # refusée elle-même s'y trouve, jamais celle d'un autre champ.
    texte = str(erreur.value) + repr(erreur.value.errors()) + erreur.value.json()
    if refus["vapid_private_key"] == PRIVEE:
        assert PRIVEE not in texte
    assert AUTRE_PUBLIQUE not in texte.replace(refus.get("vapid_public_key", ""), "")
