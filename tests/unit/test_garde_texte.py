"""Le texte d'une notification : un gabarit formé en mémoire, jamais un montant sur l'écran verrouillé."""

import pytest

from popote_api.push.garde_texte import (
    PARAMETRES_AUTORISES,
    TEXTE_MAX,
    TexteRefuseError,
    forme_le_texte,
    parametres_du_gabarit,
    verifie_le_texte,
)


@pytest.mark.parametrize(
    "texte",
    [
        "Sam a posé le budget. À toi de dire si ça te va !",
        "Pense à sortir les lasagnes.",
        "3 jours sans rien noté",
        "Le virement du 1er est en retard.",
        "Ton plat fête ses 2 ans d'Europe.",
        "Il est 8 h, l'heure de cuisiner.",
    ],
)
def test_un_texte_sans_montant_passe(texte: str) -> None:
    verifie_le_texte(texte)


@pytest.mark.parametrize(
    "texte",
    [
        "Sam a posé 1 250 €",
        "Sam a posé 1\u202f250\u00a0€",
        "12,50€ de courses",
        "12.5 EUR de courses",
        "3 euros de plus",
        "1 euro de plus",
        "Ça fait 40 Eur.",
        "Il manque €12.",
        "Il manque EUR 40.",
        "Il manque \uff14\uff12 €.",  # des chiffres pleine chasse
    ],
)
def test_un_montant_est_refuse(texte: str) -> None:
    with pytest.raises(TexteRefuseError) as refus:
        verifie_le_texte(texte)

    assert str(refus.value) == "montant"


def test_les_parametres_d_un_gabarit_sont_ses_noms() -> None:
    assert parametres_du_gabarit("Bonjour {prenom}, {plat} attend.") == {"prenom", "plat"}
    assert parametres_du_gabarit("Quelqu'un a rejoint ton foyer.") == frozenset()


def test_seuls_prenom_plat_et_jours_sont_autorises() -> None:
    assert PARAMETRES_AUTORISES == {"prenom", "plat", "jours"}


def test_le_gabarit_est_forme_avec_ses_parametres() -> None:
    texte = forme_le_texte(
        "{prenom}, {plat} attend depuis {jours} jours.", {"prenom": "Sam", "plat": "Le chili", "jours": 3}
    )

    assert texte == "Sam, Le chili attend depuis 3 jours."


def test_un_montant_ou_un_libelle_de_banque_rendus_par_la_base_sont_ignores() -> None:
    rendus = {"prenom": "Sam", "montant": "1 250 €", "libelle_banque": "CB CARREFOUR 12/11"}

    assert forme_le_texte("{prenom} a posé le budget.", rendus) == "Sam a posé le budget."


def test_un_gabarit_qui_demande_un_parametre_non_autorise_est_refuse() -> None:
    with pytest.raises(TexteRefuseError) as refus:
        forme_le_texte("{prenom} a posé {montant}.", {"prenom": "Sam", "montant": "1 250 €"})

    assert str(refus.value) == "parametre_manquant"


def test_un_parametre_absent_est_refuse_plutot_que_de_laisser_un_trou() -> None:
    with pytest.raises(TexteRefuseError) as refus:
        forme_le_texte("{prenom} a posé le budget.", {})

    assert str(refus.value) == "parametre_manquant"


def test_un_montant_apporte_par_un_parametre_est_refuse() -> None:
    with pytest.raises(TexteRefuseError):
        forme_le_texte("Pense à sortir {plat}.", {"plat": "les lasagnes à 12 €"})


def test_une_valeur_n_est_jamais_relue_comme_un_gabarit() -> None:
    texte = forme_le_texte("Pense à sortir {plat}.", {"plat": "{prenom.__class__}", "prenom": "Sam"})

    assert texte == "Pense à sortir {prenom.__class__}."


def test_un_texte_forme_trop_long_est_refuse() -> None:
    with pytest.raises(TexteRefuseError) as refus:
        forme_le_texte("{plat}", {"plat": "x" * (TEXTE_MAX + 1)})

    assert str(refus.value) == "texte_trop_long"


def test_le_refus_ne_porte_jamais_le_texte() -> None:
    with pytest.raises(TexteRefuseError) as refus:
        forme_le_texte("{prenom} a posé {plat}.", {"prenom": "Zébulon", "plat": "1 250 €"})

    assert "Zébulon" not in repr(refus.value) and "250" not in repr(refus.value)
