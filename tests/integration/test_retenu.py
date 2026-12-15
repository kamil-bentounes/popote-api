"""« Ce que j'ai retenu », en base (0294, G9a, 0752) : les genres du foyer, l'oubli et son annulation.

Les poids d'une pièce ou d'un contenant (appris des pesées, `household_unit_weight`, ou dits par le foyer,
`household_declared_weight` et `household_container_weight`), l'aliment d'un mot (`household_term_food`),
les durées des gestes (`duration_observation`, une seule ligne) et l'ordre des rayons (`aisle_order`, une
ligne par magasin).
Les faits et les habitudes (G9b) : `test_retenu_de_la_personne.py`. Données inventées.
"""

import asyncio
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, connecte
from _course import attend_un_verrou, course
from _fabrique import Fabrique, Personne
from _retenu import (
    FENETRE,
    Admin,
    Aliments,
    annule,
    comme,
    durees,
    lignes,
    magasin,
    maintenant,
    oublie,
    page,
    pese,
    resume,
    un_seul,
)
from _suppression import en_tant_que, nombre, seme_foyer
from psycopg import errors

from popote_api.domain.recipes.quantity import Container, container_of

pytestmark = pytest.mark.integration


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique, sam: Personne) -> Personne:
    return fabrique.personne(sam.foyer_id)


@pytest.fixture
def aliment(fabrique: Fabrique) -> Iterator[Callable[[str], UUID]]:
    aliments = Aliments(fabrique.admin)
    yield aliments
    aliments.retire()


# ── Lire ────────────────────────────────────────────────────────────────────


def test_le_resume_compte_par_genre_dans_l_ordre_de_la_page(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    assert resume(sam.id) == {"total": 0, "genres": []}
    pese(fabrique.admin, sam.foyer_id, aliment("Oignon jaune"), "oignon", 110)
    pese(fabrique.admin, sam.foyer_id, aliment("Yaourt nature"), "pot de yaourt", 125)
    durees(fabrique.admin, sam.foyer_id, 3)
    magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais", "Épicerie")
    assert resume(sam.id) == {
        "total": 4,
        "genres": [
            {"genre": "unit_weight", "count": 2, "can_forget_all": False},
            {"genre": "step_duration", "count": 1, "can_forget_all": True},
            {"genre": "aisle_order", "count": 1, "can_forget_all": True},
        ],
    }


def test_un_poids_dit_piece_ou_contenant_et_garde_le_nom_tel_quel(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    oignon = aliment("<b>Oignon</b> jaune")
    yaourt = aliment("Yaourt nature")
    pese(fabrique.admin, sam.foyer_id, oignon, "oignon", 100, 110, 120)
    pese(fabrique.admin, sam.foyer_id, yaourt, "Pot de yaourt", 125)
    etat, items, suivant = page(sam.id, "unit_weight")
    assert (etat, suivant) == ("ok", None)
    assert {k: v for k, v in un_seul(items, food_id=str(oignon)).items() if k != "id"} == {
        "food_id": str(oignon),
        "food_name": "<b>Oignon</b> jaune",
        "unit": "oignon",
        "grams": 110,
        "kind": "piece",
        "in_use": False,
    }
    # Une pesée seule n'est pas encore utilisée (seuil de 0025), mais Popote la garde : elle se voit.
    assert un_seul(items, food_id=str(yaourt))["kind"] == "container"


@pytest.mark.parametrize(
    ("unite", "contenant"),
    [
        ("Pots de crème", True),
        ("bocaux de confiture", True),
        ("Boites de thon", True),
        ("boîte", True),
        ("oignon", False),
        ("gousses", False),
    ],
)
def test_un_contenant_se_reconnait_au_pluriel_et_sans_accent(
    fabrique: Fabrique, unite: str, contenant: bool
) -> None:
    ligne = fabrique.admin.execute("select private.unite_est_un_contenant(%s)", (unite,)).fetchone()
    assert ligne == (contenant,)


def test_la_page_suit_son_curseur_sans_doublon_ni_trou(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    for nom in ("Ail", "Banane", "Céleri", "Datte", "Échalote"):
        pese(fabrique.admin, sam.foyer_id, aliment(nom), "pièce", 50)
    vus: list[str] = []
    apres: str | None = None
    pages = 0
    while True:
        etat, items, apres = page(sam.id, "unit_weight", apres, 2)
        assert etat == "ok"
        vus += [i["food_name"] for i in items]
        pages += 1
        if apres is None:
            break
    assert pages == 3
    assert sorted(vus) == ["Ail", "Banane", "Céleri", "Datte", "Échalote"]
    assert len(set(vus)) == 5


def test_le_curseur_reste_court_quel_que_soit_le_nom(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    # Le curseur de l'API garde 200 caractères de clé : un nom ou une unité sans borne ne doit pas l'allonger.
    commun = "Pâte à tartiner " * 20
    for fin in ("aux noisettes", "au cacao"):
        pese(fabrique.admin, sam.foyer_id, aliment(commun + fin), "pot " * 100, 400)
        magasin(fabrique.admin, sam.foyer_id, commun + fin, "Frais")
    for genre, nom in (("unit_weight", "food_name"), ("aisle_order", "store_name")):
        vus: list[str] = []
        apres: str | None = None
        while True:
            etat, items, apres = page(sam.id, genre, apres, 1)
            assert etat == "ok"
            vus += [i[nom] for i in items]
            if apres is None:
                break
            assert len(apres) <= 200
        assert sorted(vus) == [commun + "au cacao", commun + "aux noisettes"]


@pytest.mark.parametrize("limite", [0, 101])
def test_une_limite_hors_bornes_est_refusee(sam: Personne, limite: int) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        page(sam.id, "unit_weight", None, limite)


def test_les_durees_sont_une_seule_ligne(fabrique: Fabrique, sam: Personne) -> None:
    assert page(sam.id, "step_duration") == ("ok", [], None)
    durees(fabrique.admin, sam.foyer_id, 3)
    etat, items, suivant = page(sam.id, "step_duration")
    assert (etat, suivant, len(items)) == ("ok", None, 1)
    assert items[0]["observations"] == 3


def test_l_ordre_des_rayons_est_une_ligne_par_magasin(fabrique: Fabrique, sam: Personne) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "<i>Le marché</i>", "Frais", "Épicerie", "Boissons")
    fabrique.admin.execute(
        "update public.aisle_order set position = 9 where store_id = %s and aisle = 'Frais'", (marche,)
    )
    _, items, _ = page(sam.id, "aisle_order")
    assert items == [
        {"id": str(marche), "store_name": "<i>Le marché</i>", "aisles": ["Épicerie", "Boissons", "Frais"]}
    ]


def test_un_genre_inconnu_est_refuse(sam: Personne) -> None:
    assert page(sam.id, "bank_label") == ("genre_inconnu", None, None)
    assert oublie(sam.id, uuid4(), "bank_label", uuid4()) == ("genre_inconnu", None, None)


def test_une_personne_sans_foyer_n_a_rien_retenu(fabrique: Fabrique) -> None:
    sans_foyer = fabrique.compte()
    assert resume(sans_foyer) is None
    assert page(sans_foyer, "unit_weight") == ("aucun_foyer", None, None)
    assert oublie(sans_foyer, uuid4(), "aisle_order", None, tout=True) == ("aucun_foyer", None, None)
    assert annule(sans_foyer, uuid4()) == "aucun_foyer"


# ── Oublier, puis annuler ───────────────────────────────────────────────────


def test_une_croix_oublie_le_poids_et_ses_pesees_et_annuler_le_rend_tel_quel(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    oignon = aliment("Oignon jaune")
    pese(fabrique.admin, sam.foyer_id, oignon, "oignon", 100, 110, 120)
    poids_avant = lignes(fabrique.admin, "household_unit_weight", sam.foyer_id, sans=("updated_at",))
    pesees_avant = lignes(fabrique.admin, "weighing", sam.foyer_id)
    (item,) = page(sam.id, "unit_weight")[1]
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, "unit_weight", UUID(item["id"]), a=t0) == ("ok", 1, t0 + FENETRE)
    assert lignes(fabrique.admin, "household_unit_weight", sam.foyer_id) == []
    assert lignes(fabrique.admin, "weighing", sam.foyer_id) == []
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=9)) == "ok"
    assert lignes(fabrique.admin, "household_unit_weight", sam.foyer_id, sans=("updated_at",)) == poids_avant
    assert lignes(fabrique.admin, "weighing", sam.foyer_id) == pesees_avant
    # Rejoué, l'annulation rend la même réponse sans rien restaurer deux fois.
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=9)) == "ok"
    assert lignes(fabrique.admin, "weighing", sam.foyer_id) == pesees_avant


def test_un_poids_oublie_repart_de_zero_a_la_pesee_suivante(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    """Sans les pesées, la suivante recalculerait la médiane de toutes : le poids oublié reviendrait."""
    oignon = aliment("Oignon jaune")
    pese(fabrique.admin, sam.foyer_id, oignon, "oignon", 100, 110, 120)
    (item,) = page(sam.id, "unit_weight")[1]
    assert oublie(sam.id, uuid4(), "unit_weight", UUID(item["id"]))[0] == "ok"
    pese(fabrique.admin, sam.foyer_id, oignon, "oignon", 150)
    assert (
        nombre(
            fabrique.admin,
            "select observations from public.household_unit_weight where household_id = %s",
            sam.foyer_id,
        )
        == 1
    )


def test_un_poids_ecrit_sans_pesee_s_oublie_et_revient_aussi(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    """L'ancienne appli écrit `household_unit_weight` en direct, sans pesée."""
    oignon = aliment("Oignon jaune")
    fabrique.admin.execute(
        "insert into public.household_unit_weight"
        " (household_id, food_id, unit_label, grams, observations, seuil, actif)"
        " values (%s, %s, 'oignon', 110, 3, 3, true)",
        (sam.foyer_id, oignon),
    )
    avant = lignes(fabrique.admin, "household_unit_weight", sam.foyer_id, sans=("updated_at",))
    (item,) = page(sam.id, "unit_weight")[1]
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, "unit_weight", UUID(item["id"]), a=t0)[0] == "ok"
    assert lignes(fabrique.admin, "household_unit_weight", sam.foyer_id) == []
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "ok"
    assert lignes(fabrique.admin, "household_unit_weight", sam.foyer_id, sans=("updated_at",)) == avant


# ── Ce que le foyer a dit (0266) ────────────────────────────────────────────


def dit_le_poids(personne: UUID, aliment: UUID, grammes: int) -> None:
    ((rendu,),) = comme(personne, "select public.cuisiner_dit_le_poids_d_une_piece(%s, %s)", aliment, grammes)
    assert rendu == {"status": "ok"}


def dit_le_contenant(personne: UUID, aliment: UUID, contenant: str, grammes: int) -> None:
    ((rendu,),) = comme(
        personne, "select public.cuisiner_apprend_un_contenant(%s, %s, %s)", aliment, contenant, grammes
    )
    assert rendu == {"status": "ok"}


def dit_l_aliment(personne: UUID, mot: str, aliment: UUID) -> None:
    ((rendu,),) = comme(personne, "select public.cuisiner_choisit_un_aliment(%s, %s)", mot, aliment)
    assert rendu["status"] == "ok"


def test_ce_que_le_foyer_a_dit_se_compte_et_se_lit(sam: Personne, aliment: Callable[[str], UUID]) -> None:
    oeuf, creme = aliment("Œuf de poule"), aliment("Crème liquide 30 %")
    dit_le_poids(sam.id, oeuf, 55)
    dit_le_contenant(sam.id, creme, "pot", 125)
    dit_l_aliment(sam.id, "Crème", creme)

    assert resume(sam.id) == {
        "total": 3,
        "genres": [
            {"genre": "unit_weight", "count": 2, "can_forget_all": False},
            {"genre": "ingredient_word", "count": 1, "can_forget_all": False},
        ],
    }
    poids = page(sam.id, "unit_weight")[1]
    sans_id = [{k: v for k, v in item.items() if k != "id"} for item in poids]
    assert sans_id == [
        {
            "food_id": str(creme),
            "food_name": "Crème liquide 30 %",
            "unit": "pot",
            "grams": 125,
            "kind": "container",
            "in_use": True,
        },
        {
            "food_id": str(oeuf),
            "food_name": "Œuf de poule",
            "unit": "pièce",
            "grams": 55,
            "kind": "piece",
            "in_use": True,
        },
    ]
    (mot,) = page(sam.id, "ingredient_word")[1]
    assert {k: v for k, v in mot.items() if k != "id"} == {
        "term": "creme",
        "word": "Crème",
        "food_id": str(creme),
        "food_name": "Crème liquide 30 %",
    }


def test_un_mot_se_lit_tel_qu_il_a_ete_redit_ses_blancs_resserres(
    sam: Personne, lea: Personne, aliment: Callable[[str], UUID]
) -> None:
    creme = aliment("Crème liquide 30 %")
    dit_l_aliment(sam.id, "creme", creme)
    dit_l_aliment(lea.id, "  Crème\u00a0 fraîche ", creme)
    dit_l_aliment(lea.id, "CRÈME", creme)

    mots = page(sam.id, "ingredient_word")[1]

    assert [(mot["term"], mot["word"]) for mot in mots] == [
        ("creme fraiche", "Crème fraîche"),
        ("creme", "CRÈME"),
    ]


def test_un_mot_appris_avant_qu_on_garde_son_ecriture_se_lit_sous_sa_forme_rangee(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    fabrique.admin.execute(
        "insert into public.household_term_food (household_id, term, food_id) values (%s, 'creme', %s)",
        (sam.foyer_id, aliment("Crème liquide 30 %")),
    )

    (mot,) = page(sam.id, "ingredient_word")[1]

    assert (mot["term"], mot["word"]) == ("creme", "creme")


@pytest.mark.parametrize("ecrit", ["Lait", "", "Crème" + " " * 80])
def test_la_table_refuse_une_ecriture_qui_ne_donne_pas_son_mot(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID], ecrit: str
) -> None:
    with pytest.raises(errors.CheckViolation):
        fabrique.admin.execute(
            "insert into public.household_term_food (household_id, term, word, food_id)"
            " values (%s, 'creme', %s, %s)",
            (sam.foyer_id, ecrit, aliment("Crème liquide 30 %")),
        )


def test_un_poids_dit_et_un_poids_appris_du_meme_aliment_sont_deux_lignes(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    oignon = aliment("Oignon jaune")
    pese(fabrique.admin, sam.foyer_id, oignon, "pièce", 100, 110, 120)
    dit_le_poids(sam.id, oignon, 130)

    poids = page(sam.id, "unit_weight")[1]

    assert sorted(item["grams"] for item in poids) == [110, 130]
    assert len({item["id"] for item in poids}) == 2


@pytest.mark.parametrize("contenant", list(Container))
def test_un_contenant_dit_se_lit_sous_le_mot_que_la_recette_reconnait(
    sam: Personne, aliment: Callable[[str], UUID], contenant: Container
) -> None:
    dit_le_contenant(sam.id, aliment("Haricots rouges"), contenant.value, 400)

    (item,) = page(sam.id, "unit_weight")[1]

    assert (container_of(item["unit"]), item["kind"]) == (contenant, "container")


@pytest.mark.parametrize(
    ("genre", "table", "dit"),
    [
        ("unit_weight", "household_declared_weight", lambda p, a: dit_le_poids(p, a, 55)),
        ("unit_weight", "household_container_weight", lambda p, a: dit_le_contenant(p, a, "jar", 370)),
        ("ingredient_word", "household_term_food", lambda p, a: dit_l_aliment(p, "Crème", a)),
    ],
)
def test_une_croix_oublie_ce_qui_a_ete_dit_et_annuler_le_rend_tel_quel(
    fabrique: Fabrique,
    sam: Personne,
    aliment: Callable[[str], UUID],
    genre: str,
    table: str,
    dit: Callable[[UUID, UUID], None],
) -> None:
    dit(sam.id, aliment("Crème liquide 30 %"))
    avant = lignes(fabrique.admin, table, sam.foyer_id)
    (item,) = page(sam.id, genre)[1]
    t0 = maintenant()
    oubli = uuid4()

    assert oublie(sam.id, oubli, genre, UUID(item["id"]), a=t0) == ("ok", 1, t0 + FENETRE)
    assert lignes(fabrique.admin, table, sam.foyer_id) == []
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=9)) == "ok"
    assert lignes(fabrique.admin, table, sam.foyer_id) == avant


@pytest.mark.parametrize(
    ("genre", "dit"),
    [
        ("unit_weight", lambda p, a: dit_le_poids(p, a, 55)),
        ("unit_weight", lambda p, a: dit_le_contenant(p, a, "jar", 370)),
        ("ingredient_word", lambda p, a: dit_l_aliment(p, "Crème", a)),
    ],
)
def test_annuler_ce_que_le_foyer_a_redit_entre_temps_ne_l_ecrase_pas(
    sam: Personne,
    lea: Personne,
    aliment: Callable[[str], UUID],
    genre: str,
    dit: Callable[[UUID, UUID], None],
) -> None:
    creme = aliment("Crème liquide 30 %")
    dit(sam.id, creme)
    (item,) = page(sam.id, genre)[1]
    oubli = uuid4()
    assert oublie(sam.id, oubli, genre, UUID(item["id"]))[0] == "ok"
    dit(lea.id, creme)

    assert annule(sam.id, oubli) == "deja_reappris"
    assert len(page(sam.id, genre)[1]) == 1


def test_annuler_l_oubli_d_un_mot_dont_l_aliment_a_disparu_ne_remet_rien(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    creme = aliment("Crème liquide 30 %")
    dit_l_aliment(sam.id, "Crème", creme)
    (item,) = page(sam.id, "ingredient_word")[1]
    oubli = uuid4()
    assert oublie(sam.id, oubli, "ingredient_word", UUID(item["id"]))[0] == "ok"
    fabrique.admin.execute("delete from public.food where id = %s", (creme,))

    assert annule(sam.id, oubli) == "source_disparue"
    assert lignes(fabrique.admin, "household_term_food", sam.foyer_id) == []


def test_une_pesee_revient_sans_la_recette_ni_le_cycle_supprimes_entre_temps(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    oignon = aliment("Oignon jaune")
    recette = fabrique.recette(sam.foyer_id)
    ligne = fabrique.admin.execute(
        "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text)"
        " values (%s, 1, '1 oignon') returning id",
        (recette,),
    ).fetchone()
    cycle = fabrique.admin.execute(
        "insert into public.cycle (household_id, week_of, state)"
        " values (%s, '2026-11-16', 'en_cuisine') returning id",
        (sam.foyer_id,),
    ).fetchone()
    assert ligne is not None and cycle is not None
    fabrique.admin.execute(
        "insert into public.weighing (household_id, food_id, recipe_ingredient_id, cycle_id, qty_observed,"
        " unit_observed, grams) values (%s, %s, %s, %s, 1, 'oignon', 110)",
        (sam.foyer_id, oignon, ligne[0], cycle[0]),
    )
    (item,) = page(sam.id, "unit_weight")[1]
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "unit_weight", UUID(item["id"]), a=t0)
    fabrique.admin.execute("delete from public.recipe_ingredient where id = %s", (ligne[0],))
    fabrique.admin.execute("delete from public.cycle where id = %s", (cycle[0],))
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "ok"
    (pesee,) = lignes(fabrique.admin, "weighing", sam.foyer_id)
    assert (pesee["recipe_ingredient_id"], pesee["cycle_id"], pesee["grams"]) == (None, None, 110)


def test_annuler_apres_dix_secondes_est_trop_tard(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    pese(fabrique.admin, sam.foyer_id, aliment("Oignon jaune"), "oignon", 110)
    (item,) = page(sam.id, "unit_weight")[1]
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "unit_weight", UUID(item["id"]), a=t0)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=11)) == "annulation_expiree"
    assert lignes(fabrique.admin, "weighing", sam.foyer_id) == []


@pytest.mark.parametrize("reapprend", ["pesee", "ecriture_directe"])
def test_annuler_ce_qui_a_ete_reappris_entre_temps_ne_l_ecrase_pas(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID], reapprend: str
) -> None:
    """Réappris par une pesée, ou écrit en direct par l'ancienne appli (une ligne sans pesée)."""
    oignon = aliment("Oignon jaune")
    pese(fabrique.admin, sam.foyer_id, oignon, "oignon", 100, 110, 120)
    (item,) = page(sam.id, "unit_weight")[1]
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "unit_weight", UUID(item["id"]), a=t0)
    if reapprend == "pesee":
        pese(fabrique.admin, sam.foyer_id, oignon, "oignon", 150)
    else:
        fabrique.admin.execute(
            "insert into public.household_unit_weight"
            " (household_id, food_id, unit_label, grams, observations, seuil, actif)"
            " values (%s, %s, 'oignon', 150, 1, 3, false)",
            (sam.foyer_id, oignon),
        )
    apres = lignes(fabrique.admin, "household_unit_weight", sam.foyer_id)
    pesees = lignes(fabrique.admin, "weighing", sam.foyer_id)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=2)) == "deja_reappris"
    assert lignes(fabrique.admin, "household_unit_weight", sam.foyer_id) == apres
    assert lignes(fabrique.admin, "weighing", sam.foyer_id) == pesees


@pytest.mark.parametrize("genre", ["step_duration", "aisle_order"])
def test_annuler_tout_oublier_apres_un_nouvel_apprentissage_ne_l_ecrase_pas(
    fabrique: Fabrique, sam: Personne, genre: str
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais", "Épicerie")
    durees(fabrique.admin, sam.foyer_id, 2)
    table = "duration_observation" if genre == "step_duration" else "aisle_order"
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, genre, None, tout=True, a=t0)
    if genre == "step_duration":
        durees(fabrique.admin, sam.foyer_id, 1)
    else:
        fabrique.admin.execute(
            "insert into public.aisle_order (household_id, store_id, aisle, position)"
            " values (%s, %s, 'Frais', 3)",
            (sam.foyer_id, marche),
        )
    apres = lignes(fabrique.admin, table, sam.foyer_id)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=2)) == "deja_reappris"
    assert lignes(fabrique.admin, table, sam.foyer_id) == apres


def test_un_poids_ne_s_oublie_pas_tout_d_un_coup(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    pese(fabrique.admin, sam.foyer_id, aliment("Oignon jaune"), "oignon", 110)
    assert oublie(sam.id, uuid4(), "unit_weight", None, tout=True) == ("oubli_total_impossible", None, None)
    assert (
        nombre(fabrique.admin, "select count(*) from public.weighing where household_id = %s", sam.foyer_id)
        == 1
    )


def test_tout_oublier_vide_les_durees_et_annuler_les_rend(fabrique: Fabrique, sam: Personne) -> None:
    durees(fabrique.admin, sam.foyer_id, 3)
    avant = lignes(fabrique.admin, "duration_observation", sam.foyer_id)
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, "step_duration", None, tout=True, a=t0) == ("ok", 1, t0 + FENETRE)
    assert lignes(fabrique.admin, "duration_observation", sam.foyer_id) == []
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=5)) == "ok"
    assert lignes(fabrique.admin, "duration_observation", sam.foyer_id) == avant


@pytest.mark.serie("ajoute puis retire un appareil du catalogue commun, que toute nouvelle cuisine recopie")
def test_une_duree_revient_sans_l_appareil_retire_du_catalogue_entre_temps(
    fabrique: Fabrique, sam: Personne
) -> None:
    code = f"test-{uuid4().hex[:8]}"
    fabrique.admin.execute(
        "insert into public.appliance_catalog (code, label) values (%s, 'Gaufrier')", (code,)
    )
    try:
        fabrique.admin.execute(
            "insert into public.duration_observation"
            " (household_id, verb, appliance_code, planned_min, actual_min)"
            " values (%s, 'cuire', %s, 5, 6)",
            (sam.foyer_id, code),
        )
        t0 = maintenant()
        oubli = uuid4()
        oublie(sam.id, oubli, "step_duration", None, tout=True, a=t0)
        fabrique.admin.execute("delete from public.appliance_catalog where code = %s", (code,))
        assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "ok"
        (duree,) = lignes(fabrique.admin, "duration_observation", sam.foyer_id)
        assert (duree["appliance_code"], duree["actual_min"]) == (None, 6)
    finally:
        fabrique.admin.execute("delete from public.appliance_catalog where code = %s", (code,))


def test_la_ligne_des_durees_s_oublie_aussi_par_sa_croix(fabrique: Fabrique, sam: Personne) -> None:
    durees(fabrique.admin, sam.foyer_id, 2)
    (item,) = page(sam.id, "step_duration")[1]
    assert oublie(sam.id, uuid4(), "step_duration", UUID(item["id"]))[:2] == ("ok", 1)
    assert lignes(fabrique.admin, "duration_observation", sam.foyer_id) == []


def test_oublier_un_magasin_lui_rend_l_ordre_de_depart_et_laisse_les_autres(
    fabrique: Fabrique, sam: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais", "Épicerie")
    magasin(fabrique.admin, sam.foyer_id, "La supérette", "Boissons")
    avant = lignes(fabrique.admin, "aisle_order", sam.foyer_id)
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, "aisle_order", marche, a=t0) == ("ok", 1, t0 + FENETRE)
    assert [ligne["aisle"] for ligne in lignes(fabrique.admin, "aisle_order", sam.foyer_id)] == ["Boissons"]
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=3)) == "ok"
    assert lignes(fabrique.admin, "aisle_order", sam.foyer_id) == avant


def test_tout_oublier_des_rayons_remet_l_ordre_de_depart_partout(fabrique: Fabrique, sam: Personne) -> None:
    magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais", "Épicerie")
    magasin(fabrique.admin, sam.foyer_id, "La supérette", "Boissons")
    avant = lignes(fabrique.admin, "aisle_order", sam.foyer_id)
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, "aisle_order", None, tout=True, a=t0) == ("ok", 2, t0 + FENETRE)
    assert lignes(fabrique.admin, "aisle_order", sam.foyer_id) == []
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=3)) == "ok"
    assert lignes(fabrique.admin, "aisle_order", sam.foyer_id) == avant


def test_tout_oublier_quand_rien_n_est_retenu_ne_compte_rien(sam: Personne) -> None:
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, "aisle_order", None, tout=True, a=t0) == ("ok", 0, t0 + FENETRE)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "ok"


def test_annuler_l_oubli_d_un_magasin_supprime_depuis_ne_restaure_rien(
    fabrique: Fabrique, sam: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "aisle_order", marche, a=t0)
    fabrique.admin.execute("delete from public.store where id = %s", (marche,))
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "source_disparue"
    assert lignes(fabrique.admin, "aisle_order", sam.foyer_id) == []


def test_oublier_n_agit_que_sur_ce_qui_est_a_venir(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    """Rien d'autre du foyer ne bouge : ni recette, ni session, ni repas noté, ni barquette."""
    graine = seme_foyer(fabrique, a_deux=False)
    moi = graine.a.id
    fabrique.recette(graine.foyer_id, titre="Lasagnes")
    pese(fabrique.admin, graine.foyer_id, aliment("Oignon jaune"), "oignon", 110)
    durees(fabrique.admin, graine.foyer_id, 2)
    magasin(fabrique.admin, graine.foyer_id, "Le marché", "Frais")
    fabrique.session(moi)
    colonnes = [
        (str(table), str(colonne))
        for table, colonne in fabrique.admin.execute(
            "select c.table_name, c.column_name from information_schema.columns c"
            " join information_schema.tables t using (table_schema, table_name)"
            " where c.table_schema = 'public' and t.table_type = 'BASE TABLE'"
            " and c.column_name in ('household_id', 'owner_household_id')"
        ).fetchall()
    ]
    oubliees = {"household_unit_weight", "weighing", "duration_observation", "aisle_order"}

    def le_reste() -> dict[str, list[Any]]:
        reste = {
            f"{table}.{colonne}": lignes(fabrique.admin, table, graine.foyer_id, colonne=colonne)
            for table, colonne in colonnes
            if table not in oubliees
        }
        reste["login_session"] = lignes(fabrique.admin, "login_session", moi, colonne="person_id")
        assert reste["login_session"] and reste["recipe.owner_household_id"]
        return reste

    avant = le_reste()
    (poids,) = page(moi, "unit_weight")[1]
    assert oublie(moi, uuid4(), "unit_weight", UUID(poids["id"]))[0] == "ok"
    assert oublie(moi, uuid4(), "step_duration", None, tout=True)[0] == "ok"
    assert oublie(moi, uuid4(), "aisle_order", None, tout=True)[0] == "ok"
    assert le_reste() == avant
    for table in oubliees:
        assert lignes(fabrique.admin, table, graine.foyer_id) == []


# ── L'identifiant de l'oubli, les autres, les instantanés ───────────────────


def test_rejouer_un_oubli_rend_la_meme_reponse_sans_rien_oublier_de_plus(
    fabrique: Fabrique, sam: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    t0 = maintenant()
    oubli = uuid4()
    premiere = oublie(sam.id, oubli, "aisle_order", marche, a=t0)
    magasin(fabrique.admin, sam.foyer_id, "La supérette", "Boissons")
    assert oublie(sam.id, oubli, "aisle_order", marche, a=t0 + timedelta(seconds=2)) == premiere
    assert oublie(sam.id, oubli, "aisle_order", None, tout=True) == ("identifiant_pris", None, None)
    assert oublie(sam.id, oubli, "step_duration", None, tout=True) == ("identifiant_pris", None, None)
    assert [ligne["aisle"] for ligne in lignes(fabrique.admin, "aisle_order", sam.foyer_id)] == ["Boissons"]
    assert nombre(fabrique.admin, "select count(*) from private.retenu_oubli where id = %s", oubli) == 1


def test_l_identifiant_d_un_autre_n_est_ni_rejoue_ni_annule(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "aisle_order", marche, a=t0)
    assert oublie(lea.id, oubli, "aisle_order", marche, a=t0) == ("identifiant_pris", None, None)
    assert annule(lea.id, oubli, a=t0 + timedelta(seconds=1)) == "oubli_introuvable"
    assert annule(sam.id, uuid4(), a=t0 + timedelta(seconds=1)) == "oubli_introuvable"
    assert lignes(fabrique.admin, "aisle_order", sam.foyer_id) == []


def test_l_autre_membre_lit_et_oublie_ce_que_le_foyer_a_appris(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    assert resume(lea.id) == resume(sam.id)
    assert oublie(lea.id, uuid4(), "aisle_order", marche)[:2] == ("ok", 1)
    assert page(sam.id, "aisle_order") == ("ok", [], None)


def test_ce_qu_a_appris_un_autre_foyer_est_introuvable(fabrique: Fabrique, sam: Personne) -> None:
    autre = fabrique.personne(fabrique.foyer())
    chez_lui = magasin(fabrique.admin, autre.foyer_id, "Chez lui", "Frais")
    durees(fabrique.admin, autre.foyer_id, 2)
    durees(fabrique.admin, sam.foyer_id, 1)
    (sa_ligne,) = page(autre.id, "step_duration")[1]
    assert page(sam.id, "aisle_order") == ("ok", [], None)
    assert oublie(sam.id, uuid4(), "aisle_order", chez_lui) == ("element_introuvable", None, None)
    assert oublie(sam.id, uuid4(), "step_duration", UUID(sa_ligne["id"])) == (
        "element_introuvable",
        None,
        None,
    )
    assert oublie(sam.id, uuid4(), "aisle_order", uuid4()) == ("element_introuvable", None, None)
    assert len(lignes(fabrique.admin, "aisle_order", autre.foyer_id)) == 1
    assert len(lignes(fabrique.admin, "duration_observation", autre.foyer_id)) == 2
    assert len(lignes(fabrique.admin, "duration_observation", sam.foyer_id)) == 1
    assert (
        nombre(fabrique.admin, "select count(*) from private.retenu_oubli where person_id = %s", sam.id) == 0
    )


@pytest.mark.serie("lance une purge globale")
def test_chaque_appel_de_la_personne_efface_ses_instantanes_de_plus_de_quinze_secondes(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    t0 = maintenant()
    a_sam, a_lea = uuid4(), uuid4()
    oublie(sam.id, a_sam, "aisle_order", None, tout=True, a=t0)
    oublie(lea.id, a_lea, "step_duration", None, tout=True, a=t0)
    resume(sam.id, a=t0 + timedelta(seconds=15))
    assert nombre(fabrique.admin, "select count(*) from private.retenu_oubli where id = %s", a_sam) == 1
    resume(sam.id, a=t0 + timedelta(seconds=16))
    assert nombre(fabrique.admin, "select count(*) from private.retenu_oubli where id = %s", a_sam) == 0
    assert annule(sam.id, a_sam, a=t0 + timedelta(seconds=16)) == "oubli_introuvable"
    # Celui de Léa attend son prochain appel, ou la purge quotidienne.
    assert nombre(fabrique.admin, "select count(*) from private.retenu_oubli where id = %s", a_lea) == 1
    with fabrique.admin.transaction():
        fabrique.admin.execute(
            "select set_config('popote.maintenant', %s, true)", ((t0 + timedelta(seconds=16)).isoformat(),)
        )
        fabrique.admin.execute("select private.purge_retenu_oubli()")
    assert nombre(fabrique.admin, "select count(*) from private.retenu_oubli where id = %s", a_lea) == 0


def test_la_purge_quotidienne_est_planifiee(fabrique: Fabrique) -> None:
    ligne = fabrique.admin.execute(
        "select schedule, command, active from cron.job where jobname = 'retenu-purge'"
    ).fetchone()
    assert ligne == ("17 3 * * *", "select private.purge_retenu_oubli()", True)


def test_les_instantanes_partent_avec_le_compte(fabrique: Fabrique, sam: Personne) -> None:
    oublie(sam.id, uuid4(), "aisle_order", None, tout=True)
    assert fabrique.admin.execute(
        "select col from private.efface_registre where tab = 'private.retenu_oubli'::regclass"
    ).fetchall() == [("person_id",)]
    fabrique.admin.execute("select private.efface_les_donnees_reglages(%s)", (sam.id,))
    assert (
        nombre(fabrique.admin, "select count(*) from private.retenu_oubli where person_id = %s", sam.id) == 0
    )


# ── Le registre des genres ──────────────────────────────────────────────────


def test_chaque_genre_declare_a_ses_trois_fonctions(fabrique: Fabrique) -> None:
    genres = [
        str(ligne[0]) for ligne in fabrique.admin.execute("select genre from private.retenu_genre").fetchall()
    ]
    assert sorted(genres) == [
        "aisle_order",
        "fact",
        "habit",
        "household_fact",
        "ingredient_word",
        "step_duration",
        "unit_weight",
    ]
    for genre in genres:
        for signature in (
            f"private.retenu_lit_{genre}(uuid, uuid, text, integer)",
            f"private.retenu_oublie_{genre}(uuid, uuid, uuid)",
            f"private.retenu_restaure_{genre}(uuid, uuid, jsonb)",
        ):
            assert fabrique.admin.execute("select to_regprocedure(%s)", (signature,)).fetchone() != (None,), (
                signature
            )


def test_un_genre_sans_ses_fonctions_ne_se_declare_pas(fabrique: Fabrique) -> None:
    with pytest.raises(errors.UndefinedFunction), fabrique.admin.transaction(force_rollback=True):
        fabrique.admin.execute("select private.declare_un_genre_retenu('bank_label', false, 20)")


# ── Les courses ─────────────────────────────────────────────────────────────


def ouvre_comme(personne: UUID, texte: str, *parametres: Any) -> Callable[[Admin], None]:
    def ouvre(cx: Admin) -> None:
        en_tant_que(cx, personne)
        cx.execute(texte, parametres)

    return ouvre


async def test_deux_croix_sur_le_meme_magasin_n_en_oublient_qu_un(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    a = ouvre_comme(
        sam.id, "select * from public.retenu_oublie(%s, 'aisle_order', %s, false)", uuid4(), marche
    )

    async def b() -> Any:
        return await asyncio.to_thread(oublie, lea.id, uuid4(), "aisle_order", marche)

    assert await course(fabrique.admin, a, b, "retenu_oublie") == ("element_introuvable", None, None)
    assert (
        nombre(fabrique.admin, "select count(*) from private.retenu_oubli where person_id = %s", lea.id) == 0
    )


async def test_un_depart_pendant_l_oubli_rend_aucun_foyer(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    magasin(fabrique.admin, graine.foyer_id, "Le marché", "Frais")
    a = ouvre_comme(graine.a.id, "select public.quitte_le_foyer()")

    async def b() -> Any:
        return await asyncio.to_thread(oublie, graine.a.id, uuid4(), "aisle_order", None, tout=True)

    assert await course(fabrique.admin, a, b, "retenu_oublie") == ("aucun_foyer", None, None)
    assert len(lignes(fabrique.admin, "aisle_order", graine.foyer_id)) == 1


async def test_un_rayon_appris_pendant_l_annulation_rend_deja_reappris(
    fabrique: Fabrique, sam: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "aisle_order", marche, a=t0)
    # L'ancienne appli apprend un rayon en cochant, sans le verrou du foyer : l'annulation bute sur sa ligne.
    with connecte(DSN_ADMIN) as appli:
        appli.execute(
            "insert into public.aisle_order (household_id, store_id, aisle, position)"
            " values (%s, %s, 'Frais', 1)",
            (sam.foyer_id, marche),
        )
        tache = asyncio.create_task(asyncio.to_thread(annule, sam.id, oubli, a=t0 + timedelta(seconds=1)))
        try:
            await attend_un_verrou(fabrique.admin, "retenu_annule_l_oubli", appli.info.backend_pid)
        except BaseException:
            appli.rollback()
            await asyncio.gather(tache, return_exceptions=True)
            raise
        appli.commit()
    assert await tache == "deja_reappris"
    assert [r["position"] for r in lignes(fabrique.admin, "aisle_order", sam.foyer_id)] == [1]
