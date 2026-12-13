"""L'état des mondes de l'écran « Aujourd'hui » (0232, 0233) : ce que la composition attend des fournisseurs.

`public.aujourdhui_etat` les appelle tous avec la même signature ; un monde change de règles en remplaçant
sa fonction, jamais l'écran : ce test fige la signature, la forme et la volatilité. Depuis 0459, la tuile
et la chose du frigo ne font que déléguer aux fonctions du frigo (0275), qui comptent en jours (`due_on`) :
un fournisseur qui écrirait un seuil en dur dirait autre chose que le frigo. Le plan IA remplacera le corps de
`private.disponibilite_de_popote`, jamais sa signature : ce test la fige aussi.
"""

from datetime import timedelta

import pytest
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

SIGNATURE_DES_FOURNISSEURS = "(uuid, uuid, timestamp with time zone, date, text)"
FOURNISSEURS = (
    "private.etat_monde_semaine",
    "private.etat_monde_frigo",
    "private.etat_monde_cuisine",
    "private.chose_a_faire",
)
DELEGUES_DU_FRIGO = {
    "private.etat_monde_frigo": "private.etat_du_frigo(",
    "private.chose_a_faire": "private.chose_a_faire_du_foyer(",
}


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


@pytest.mark.parametrize(("lecteur", "delegue"), DELEGUES_DU_FRIGO.items())
def test_un_lecteur_du_frigo_delegue_au_frigo_sans_seuil_en_dur(
    lecteur: str, delegue: str, fabrique: Fabrique
) -> None:
    corps = fabrique.admin.execute(
        "select string_agg(prosrc, '') from pg_proc where oid = %s::regproc", (lecteur,)
    ).fetchone()
    assert corps is not None
    source = str(corps[0]).lower()
    assert "interval" not in source
    assert "hour" not in source
    assert delegue in source


@pytest.mark.parametrize(
    "fonction",
    [
        "private.repas_de_l_api(text)",
        "private.repas_de_la_base(text)",
        "private.nom_court(text)",
        "private.etats_de_session_en_cours()",
    ],
)
def test_les_conversions_sont_immuables(fonction: str, fabrique: Fabrique) -> None:
    assert fabrique.admin.execute(
        "select provolatile, proparallel from pg_proc where oid = %s::regprocedure", (fonction,)
    ).fetchone() == ("i", "s")


@pytest.mark.parametrize("fonction", ["private.disponibilite_de_popote", "private.popote_disponible"])
def test_la_disponibilite_de_popote_a_la_signature_figee_par_l_interface_avec_le_plan_ia(
    fonction: str, fabrique: Fabrique
) -> None:
    assert fabrique.admin.execute(
        "select pronargs, pg_get_function_identity_arguments(oid), pg_get_function_result(oid), prosecdef,"
        " provolatile from pg_proc where oid = %s::regprocedure",
        (fonction + "(uuid, timestamp with time zone)",),
    ).fetchone() == (
        2,
        "p_household uuid, p_now timestamp with time zone",
        "TABLE(available boolean, back_at timestamp with time zone)",
        False,
        "s",
    )


def test_l_ecran_entier_se_lit_avec_les_droits_de_son_proprietaire_et_se_borne_lui_meme(
    fabrique: Fabrique,
) -> None:
    assert fabrique.admin.execute(
        "select pg_get_function_identity_arguments(oid), pg_get_function_result(oid), prosecdef, provolatile,"
        " proconfig from pg_proc where oid = 'public.aujourdhui_etat(date, text)'::regprocedure"
    ).fetchone() == (
        "p_day date, p_meal text",
        "jsonb",
        True,
        "s",
        ["search_path=public, pg_temp"],
    )
