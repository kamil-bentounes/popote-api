"""L'état des mondes de l'écran « Aujourd'hui » (0232) : ce que la composition attend des fournisseurs.

`public.aujourdhui_etat` (A5) les appelle tous avec la même signature ; un monde change de règles en
remplaçant sa fonction, jamais l'écran : ce test fige la signature, la forme et la volatilité. Les seuils
du frigo sont provisoires (C5) et ne vivent que dans `private.seuils_du_frigo()` : un fournisseur qui en
écrirait un en dur échapperait au parcours du frigo qui les reprendra.
"""

from datetime import timedelta

import pytest
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

SIGNATURE_DES_FOURNISSEURS = "(uuid, uuid, timestamp with time zone, date, text)"
FOURNISSEURS = ("private.etat_monde_semaine", "private.etat_monde_frigo", "private.chose_a_faire")
LECTEURS_DU_FRIGO = ("private.parts_du_frigo", "private.etat_monde_frigo", "private.chose_a_faire")


@pytest.mark.parametrize("fournisseur", FOURNISSEURS)
def test_un_fournisseur_a_la_signature_commune_et_lit_avec_les_droits_de_l_appelant(
    fournisseur: str, fabrique: Fabrique
) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_identity_arguments(oid), pg_get_function_result(oid), prosecdef, provolatile,"
        " proconfig from pg_proc where oid = %s::regprocedure",
        (fournisseur + SIGNATURE_DES_FOURNISSEURS,),
    ).fetchone() == (
        "p_person uuid, p_household uuid, p_now timestamp with time zone, p_day date, p_meal text",
        "jsonb",
        False,
        "s",
        ["search_path=public, pg_temp"],
    )


def test_les_seuils_du_frigo_sont_24_h_pour_sortir_et_l_echeance_pour_jeter(fabrique: Fabrique) -> None:
    assert fabrique.admin.execute("select * from private.seuils_du_frigo()").fetchall() == [
        (timedelta(hours=24), timedelta(0))
    ]
    assert fabrique.admin.execute(
        "select provolatile from pg_proc where oid = 'private.seuils_du_frigo()'::regprocedure"
    ).fetchone() == ("i",)


@pytest.mark.parametrize("lecteur", LECTEURS_DU_FRIGO)
def test_un_lecteur_du_frigo_n_ecrit_aucun_seuil_en_dur(lecteur: str, fabrique: Fabrique) -> None:
    corps = fabrique.admin.execute(
        "select string_agg(prosrc, '') from pg_proc where oid = %s::regproc", (lecteur,)
    ).fetchone()
    assert corps is not None
    source = str(corps[0]).lower()
    assert "interval" not in source
    assert "hour" not in source
    assert "seuils_du_frigo" in source or "parts_du_frigo" in source


@pytest.mark.parametrize(
    "fonction", ["private.repas_de_l_api(text)", "private.repas_de_la_base(text)", "private.nom_court(text)"]
)
def test_les_conversions_sont_immuables(fonction: str, fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select provolatile, proparallel from pg_proc where oid = %s::regprocedure", (fonction,)
    ).fetchone() == ("i", "s")
