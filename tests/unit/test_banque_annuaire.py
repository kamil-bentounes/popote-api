"""L'annuaire des banques : regroupement, recherche sans accent ni casse, pages par clé, liste blanche."""

import pytest

from popote_api.domain.banque.annuaire import NOM_MAX, Entree, entrees, page
from popote_api.errors import Probleme
from popote_api.infra.banque import BanqueDeLaListe


def banque(nom: str, groupe: str | None = None, pays: str = "FR") -> BanqueDeLaListe:
    return BanqueDeLaListe(nom, pays, groupe, 15_552_000, ("PSU-IP-ADDRESS",))


LISTE = (
    banque("Banque d'exemple"),
    banque("Caisse d\u2019Épargne Île-de-France", "Caisse d'Épargne"),
    banque("Caisse d'Épargne Bretagne", "Caisse d'Épargne"),
    banque("Crédit Exemple"),
)


def noms(liste: list[Entree]) -> list[str]:
    return [entree.name for entree in liste]


def test_un_groupe_tient_en_une_entree_qui_compte_ses_caisses() -> None:
    racine = entrees(LISTE, groupe=None, recherche=None)
    assert noms(racine) == ["Caisse d'Épargne", "Banque d'exemple", "Crédit Exemple"]
    groupe = racine[0]
    assert (groupe.group, groupe.entities_count) == ("Caisse d'Épargne", 2)
    assert (racine[1].group, racine[1].entities_count) == (None, 1)


def test_les_caisses_d_un_groupe_se_listent_et_se_filtrent() -> None:
    caisses = entrees(LISTE, groupe="Caisse d'Épargne", recherche=None)
    assert noms(caisses) == ["Caisse d'Épargne Bretagne", "Caisse d\u2019Épargne Île-de-France"]
    assert {(c.group, c.entities_count) for c in caisses} == {("Caisse d'Épargne", 1)}
    assert noms(entrees(LISTE, groupe="Caisse d'Épargne", recherche="ILE DE")) == [
        "Caisse d\u2019Épargne Île-de-France"
    ]
    assert entrees(LISTE, groupe="Inconnu", recherche=None) == []


def test_la_recherche_ignore_accents_casse_et_ponctuation() -> None:
    # L'apostrophe typographique du prestataire (U+2019) vaut celle du clavier.
    assert noms(entrees(LISTE, groupe=None, recherche="CREDIT")) == ["Crédit Exemple"]
    # Un groupe se trouve par son nom ou par celui d'une de ses caisses.
    assert noms(entrees(LISTE, groupe=None, recherche="caisse d'epargne")) == ["Caisse d'Épargne"]
    assert noms(entrees(LISTE, groupe=None, recherche="bretagne")) == ["Caisse d'Épargne"]
    assert noms(entrees(LISTE, groupe=None, recherche="  ")) == noms(
        entrees(LISTE, groupe=None, recherche=None)
    )


def test_une_banque_qu_on_ne_peut_pas_garder_n_est_jamais_proposee() -> None:
    trop_long = "B" * (NOM_MAX + 1)
    liste = (*LISTE, banque(trop_long), banque("Banque d'ailleurs", pays="DE"))
    assert noms(entrees(liste, groupe=None, recherche=None)) == noms(
        entrees(LISTE, groupe=None, recherche=None)
    )
    # Un groupe au nom trop long ne se désigne pas : ses caisses restent, chacune pour elle-même.
    long_groupe = entrees((banque("Caisse seule", "G" * (NOM_MAX + 1)),), groupe=None, recherche=None)
    assert [(e.name, e.group) for e in long_groupe] == [("Caisse seule", None)]


def test_un_groupe_d_une_seule_caisse_se_montre_sous_le_nom_de_la_caisse() -> None:
    # L'écran saute l'étape « Et ta caisse ? » : l'entrée porte le nom que le départ de l'accord attend.
    racine = entrees((banque("Caisse unique Nord", "Groupe unique"),), groupe=None, recherche="groupe")
    assert [(e.name, e.group, e.entities_count) for e in racine] == [
        ("Caisse unique Nord", "Groupe unique", 1)
    ]


def test_une_banque_et_un_groupe_du_meme_nom_restent_deux_lignes() -> None:
    liste = (banque("Exemple"), banque("Exemple Nord", "Exemple"), banque("Exemple Sud", "Exemple"))
    racine = entrees(liste, groupe=None, recherche=None)
    assert sorted((e.name, e.group or "") for e in racine) == [("Exemple", ""), ("Exemple", "Exemple")]
    assert racine[0].identifiant != racine[1].identifiant


def test_une_entree_repetee_par_le_prestataire_ne_compte_qu_une_fois() -> None:
    liste = (*LISTE, *LISTE)
    assert entrees(liste, groupe=None, recherche=None) == entrees(LISTE, groupe=None, recherche=None)


def test_les_pages_suivent_le_curseur_jusqu_au_bout() -> None:
    liste = tuple(banque(f"Banque {rang:02d}") for rang in range(25))
    premiere = page(entrees(liste, groupe=None, recherche=None), None, 10, groupe=None)
    assert noms(premiere.items) == [f"Banque {rang:02d}" for rang in range(10)]
    assert premiere.next_cursor is not None
    seconde = page(entrees(liste, groupe=None, recherche=None), premiere.next_cursor, 10, groupe=None)
    troisieme = page(entrees(liste, groupe=None, recherche=None), seconde.next_cursor, 10, groupe=None)
    assert noms(troisieme.items) == [f"Banque {rang:02d}" for rang in range(20, 25)]
    assert troisieme.next_cursor is None


def test_une_banque_ajoutee_entre_deux_pages_ne_fait_ni_sauter_ni_repeter_une_ligne() -> None:
    avant = tuple(banque(f"Banque {rang:02d}") for rang in range(0, 20, 2))
    premiere = page(entrees(avant, groupe=None, recherche=None), None, 4, groupe=None)
    assert noms(premiere.items) == ["Banque 00", "Banque 02", "Banque 04", "Banque 06"]
    # Une banque arrive avant la position de la page lue, une autre après : la suite ne bouge pas d'un rang.
    apres = (*avant, banque("Banque 01"), banque("Banque 07"))
    seconde = page(entrees(apres, groupe=None, recherche=None), premiere.next_cursor, 4, groupe=None)
    assert noms(seconde.items) == ["Banque 07", "Banque 08", "Banque 10", "Banque 12"]


def test_le_curseur_d_une_liste_ne_sert_pas_a_une_autre() -> None:
    liste = (*(banque(f"Caisse {rang:02d}", "G") for rang in range(5)), banque("Seule"))
    du_groupe = page(entrees(liste, groupe="G", recherche=None), None, 2, groupe="G")
    assert du_groupe.next_cursor is not None
    with pytest.raises(Probleme) as refus:
        page(entrees(liste, groupe=None, recherche=None), du_groupe.next_cursor, 2, groupe=None)
    assert refus.value.code == "curseur_invalide"


def test_les_banques_courantes_viennent_d_abord_puis_l_ordre_alphabetique() -> None:
    # Le web montre les premières : l'ordre est celui de l'API. Une caisse vaut son groupe, un nom suivi d'un
    # mot vaut la banque (« LCL Particuliers »), un nom qui la prolonge sans espace non (« CICERO »).
    liste = (
        banque("Banque d'exemple"),
        banque("LCL Particuliers"),
        banque("CICERO Finance"),
        banque("Crédit Agricole Alpes", "Crédit Agricole"),
        banque("Crédit Agricole Midi", "Crédit Agricole"),
        banque("Boursorama"),
        banque("BNP Paribas"),
        banque("Caisse d'Épargne Bretagne", "Caisse d'Épargne"),
        banque("Aéro Banque"),
    )
    assert noms(entrees(liste, groupe=None, recherche=None)) == [
        "Crédit Agricole",
        "BNP Paribas",
        "Caisse d'Épargne Bretagne",
        "LCL Particuliers",
        "Boursorama",
        "Aéro Banque",
        "Banque d'exemple",
        "CICERO Finance",
    ]
    assert noms(entrees(liste, groupe=None, recherche="banque")) == ["Aéro Banque", "Banque d'exemple"]
    assert noms(entrees(liste, groupe=None, recherche="a"))[:2] == ["Crédit Agricole", "BNP Paribas"]


def test_les_pages_suivent_l_ordre_des_courantes_sans_sauter_ni_repeter() -> None:
    liste = (
        *(banque(f"Banque {rang:02d}") for rang in range(6)),
        banque("Société Générale"),
        banque("La Banque Postale"),
        banque("CIC"),
    )
    retenues = entrees(liste, groupe=None, recherche=None)
    lues: list[str] = []
    curseur = None
    while True:
        lue = page(retenues, curseur, 2, groupe=None)
        lues += noms(lue.items)
        if lue.next_cursor is None:
            break
        curseur = lue.next_cursor
    assert lues == [
        "Société Générale",
        "CIC",
        "La Banque Postale",
        *(f"Banque {rang:02d}" for rang in range(6)),
    ]


def test_les_caisses_sans_groupe_d_une_banque_courante_tiennent_en_une_entree() -> None:
    # Le prestataire en production rend `group` nul pour chaque caisse : chacune prenait le rang de sa banque,
    # et 40 caisses du Crédit Agricole repoussaient BNP Paribas au 41e rang.
    liste = (
        banque("Crédit Agricole Alpes Provence"),
        banque("Crédit Agricole Alsace Vosges"),
        banque("Caisse d'Epargne CEPAC"),
        banque("Caisse d'Epargne Bretagne Pays de Loire"),
        banque("Société Générale Professionnels"),
        banque("BNP Paribas"),
        banque("Banque d'exemple"),
    )
    assert [(e.name, e.group, e.entities_count) for e in entrees(liste, groupe=None, recherche=None)] == [
        ("Crédit Agricole", "Crédit Agricole", 2),
        ("BNP Paribas", None, 1),
        ("Société Générale Professionnels", None, 1),
        ("Caisse d'Épargne", "Caisse d'Épargne", 2),
        ("Banque d'exemple", None, 1),
    ]
    assert noms(entrees(liste, groupe="Crédit Agricole", recherche=None)) == [
        "Crédit Agricole Alpes Provence",
        "Crédit Agricole Alsace Vosges",
    ]
    assert noms(entrees(liste, groupe=None, recherche="cepac")) == ["Caisse d'Épargne"]


def test_une_caisse_sans_groupe_rejoint_le_groupe_que_le_prestataire_donne_a_sa_banque() -> None:
    liste = (banque("Crédit Agricole Alpes", "Crédit Agricole"), banque("Crédit Agricole Midi"))
    assert [(e.name, e.entities_count) for e in entrees(liste, groupe=None, recherche=None)] == [
        ("Crédit Agricole", 2)
    ]
