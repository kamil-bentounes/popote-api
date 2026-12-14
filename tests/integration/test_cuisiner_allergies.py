"""Les allergies qu'une invention doit tenir (0500) : celles du foyer de l'appelant, connues ou non, et ses
goûts (0620)."""

import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_API, connecte
from _fabrique import Fabrique

pytestmark = pytest.mark.integration


def comme(personne: UUID, texte: str, *parametres: Any) -> Any:
    """Une fonction publique comme l'API l'appelle : rôle `authenticated`, identité de la personne."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        ligne = cx.execute(texte, parametres).fetchone()
        cx.commit()
    assert ligne is not None
    return ligne[0]


def allergies(personne: UUID) -> Any:
    return comme(personne, "select public.cuisiner_allergies_du_foyer()")


NO_TASTE = {"vegetarian": False, "more_protein": False}


def enregistre(fabrique: Fabrique, personne: UUID, allergenes: list[str]) -> None:
    session = fabrique.session(personne).id
    sql = "select public.enregistre_mes_allergies(%s, %s, true)"
    assert comme(personne, sql, session, allergenes) == "ok"


def regle(fabrique: Fabrique, personne: UUID, gout: str) -> None:
    session = fabrique.session(personne).id
    assert comme(personne, "select public.regle_mon_gout(%s, %s, true)", session, gout) == "ok"


def test_inconnues_tant_que_personne_n_a_repondu(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer)
    fabrique.personne(foyer)
    assert allergies(sam.id) == {"status": "ok", "known": False, "allergens": [], **NO_TASTE}


def test_un_allergene_dit_par_l_un_vaut_pour_tout_le_foyer_meme_avant_la_reponse_de_l_autre(
    fabrique: Fabrique,
) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    enregistre(fabrique, lea.id, ["sulphite", "peanut"])
    assert allergies(sam.id) == {
        "status": "ok",
        "known": True,
        "allergens": ["peanut", "sulphite"],
        **NO_TASTE,
    }


def test_l_union_sans_doublon_dans_l_ordre_du_reglement(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    enregistre(fabrique, sam.id, ["sesame", "milk"])
    enregistre(fabrique, lea.id, ["milk", "peanut"])
    assert allergies(sam.id)["allergens"] == ["peanut", "milk", "sesame"]


def test_aucune_allergie_dite_par_chacun_est_connue(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    enregistre(fabrique, sam.id, [])
    enregistre(fabrique, lea.id, [])
    assert allergies(sam.id) == {"status": "ok", "known": True, "allergens": [], **NO_TASTE}


def test_les_allergies_d_un_autre_foyer_ne_comptent_pas(fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer())
    voisin = fabrique.personne(fabrique.foyer())
    enregistre(fabrique, voisin.id, ["fish"])
    assert allergies(sam.id) == {"status": "ok", "known": False, "allergens": [], **NO_TASTE}


def test_sans_foyer() -> None:
    assert allergies(uuid4()) == {"status": "aucun_foyer"}


def test_les_gouts_sont_l_union_des_membres_presents(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    regle(fabrique, lea.id, "vegetarian")
    regle(fabrique, sam.id, "more_protein")
    assert allergies(sam.id) == {
        "status": "ok",
        "known": False,
        "allergens": [],
        "vegetarian": True,
        "more_protein": True,
    }


def test_les_gouts_d_un_autre_foyer_ne_comptent_pas(fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer())
    voisin = fabrique.personne(fabrique.foyer())
    regle(fabrique, voisin.id, "vegetarian")
    assert allergies(sam.id) == {"status": "ok", "known": False, "allergens": [], **NO_TASTE}
