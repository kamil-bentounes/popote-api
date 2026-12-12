"""Les phrases que la voix de Popote peut dire : aucun montant à voix haute (plan 0.6, J2)."""

import pytest

from popote_api.ia.parlable import SHOWN_INSTEAD, SpeakableSentences


def dites(*morceaux: str) -> list[str]:
    phrases = SpeakableSentences()
    dites = [phrase for morceau in morceaux for phrase in phrases.feed(morceau)]
    return dites + phrases.close()


@pytest.mark.parametrize(
    "phrase",
    [
        "Tu as payé 12,50 € au marché.",
        "Ça fait 45€ ce mois-ci.",
        "Il te reste 1 234,56 sur le compte.",
        "Le total est de 12.50 !",
        "Compte vingt euros pour la semaine.",
        "Un euro de plus que prévu.",
        "Le loyer passe à 900 EUR.",
        "Ajoute 3 centimes.",
        "Ton abonnement coûte $5.",
        "Ça fait 10 USD.",
        "Ça fait 3 dollars.",
        "Le livre coûte £8.",
        "J'ai filé 20 balles à Léa.",
        "Le budget est de 2 k€.",
        "Ça fait 45EUR.",
        "Ça fait 45euros.",
        "Ça fait 10USD.",
        "Ça coûte 99 cents.",
        "Ça fait 12 CHF.",
        "Ça fait 30 francs.",
        "Ça fait ¥500.",
        "Ça fait ₹500.",
        "Ça fait 5 ¢.",
        "Ça fait \uff045.",
        "Ça fait 45 E\u200bUR.",
        "Tu as dépensé 20 boules.",
        "Le budget est de 2k.",
        "Il te reste 450 sur ton compte.",
        "Tu as dépensé 3 000 ce mois-ci.",
        "Tu as payé 12",
        "Le loyer passe à 950.",
    ],
)
def test_une_phrase_qui_porte_un_montant_n_est_jamais_dite(phrase: str) -> None:
    assert dites(phrase) == [SHOWN_INSTEAD]


@pytest.mark.parametrize(
    "phrase",
    [
        "Ajoute 3 œufs et 250 g de farine.",
        "Cuis 1,5 heure à 180 °C.",
        "Des pâtes à l'européenne ce soir ?",
        "Compte 10 minutes de cuisson.",
        "Ajoute deux cents grammes de farine.",
        "Fais trois boules de pâte.",
    ],
)
def test_une_phrase_sans_montant_est_dite_telle_quelle(phrase: str) -> None:
    assert dites(phrase) == [phrase]


def test_les_phrases_sont_dites_une_par_une_et_seule_celle_du_montant_est_remplacee() -> None:
    assert dites("Bonne idée ! Tu as dépensé 32 € en courses. Il reste des pâtes… Bonne soirée.") == [
        "Bonne idée !",
        SHOWN_INSTEAD,
        "Il reste des pâtes…",
        "Bonne soirée.",
    ]


def test_des_montants_qui_se_suivent_ne_disent_qu_une_fois_je_te_l_affiche() -> None:
    assert dites("Courses : 32 €. Essence : 60 €.\nLoyer : 900 €. Voilà.") == [SHOWN_INSTEAD, "Voilà."]


@pytest.mark.parametrize(
    "reponse",
    [
        "Tes dépenses en euros :\n- Courses : 32\n- Essence : 60",
        "| Poste | Montant (€) |\n|---|---|\n| Courses | 32 |\n| Essence | 60 |",
        "Combien d'euros il te reste ? 450, pile.",
    ],
)
def test_un_chiffre_qui_suit_un_montant_dans_la_reponse_n_est_plus_dit(reponse: str) -> None:
    assert not [phrase for phrase in dites(reponse) if any(signe.isdigit() for signe in phrase)]


def test_apres_un_montant_une_phrase_sans_chiffre_reste_dite() -> None:
    assert dites("Courses : 32 €. Bonne soirée.") == [SHOWN_INSTEAD, "Bonne soirée."]


def test_une_phrase_est_dite_des_qu_elle_est_finie_sans_attendre_la_fin_de_la_reponse() -> None:
    phrases = SpeakableSentences()

    assert phrases.feed("Coupe les oignons. Fais") == ["Coupe les oignons."]
    assert phrases.feed(" revenir.") == []
    assert phrases.close() == ["Fais revenir."]


def test_un_montant_coupe_entre_deux_morceaux_du_flux_n_est_pas_dit() -> None:
    texte = "Tu as payé 12,50 € hier. Bonne soirée."

    assert dites(*texte) == dites(texte) == [SHOWN_INSTEAD, "Bonne soirée."]


def test_une_reponse_vide_ne_dit_rien() -> None:
    assert dites("", "  \n ") == []
