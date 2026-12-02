"""Les réglages push par monde et le crochet d'effacement (0174)."""

import json
from typing import Any
from uuid import UUID

import pytest
from _connexions import DSN_API, connecte
from _fabrique import Fabrique, Personne
from psycopg import errors

pytestmark = pytest.mark.integration


def comme(personne: UUID, texte: str, *parametres: Any) -> list[tuple[Any, ...]]:
    """Une fonction publique comme l'API l'appelle : rôle `authenticated`, identité de la personne."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        lignes = cx.execute(texte, parametres).fetchall()
        cx.commit()
    return lignes


def regle(personne: Personne, monde: str, allume: bool) -> None:
    comme(personne.id, "select public.regle_mon_push(%s, %s)", monde, allume)


def reglages(personne: Personne) -> list[tuple[Any, ...]]:
    return comme(personne.id, "select world, enabled from public.mes_reglages_push()")


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def test_regler_un_monde_l_insere_puis_le_met_a_jour(fabrique: Fabrique, sam: Personne) -> None:
    regle(sam, "budget", False)
    regle(sam, "frigo", True)
    regle(sam, "budget", True)
    assert reglages(sam) == [("budget", True), ("frigo", True)]
    assert fabrique.admin.execute(
        "select count(*) from public.push_setting where person_id = %s and world = 'budget'", (sam.id,)
    ).fetchone() == (1,)


def test_on_ne_lit_et_on_ne_regle_que_les_siens(sam: Personne, lea: Personne) -> None:
    regle(sam, "budget", False)
    regle(lea, "budget", True)
    assert reglages(sam) == [("budget", False)]
    assert reglages(lea) == [("budget", True)]


@pytest.mark.parametrize("monde", ["Budget", "b", "1budget", "budget-2", "x" * 42, "", "budget "])
def test_un_nom_de_monde_mal_forme_est_refuse(fabrique: Fabrique, sam: Personne, monde: str) -> None:
    with pytest.raises(errors.CheckViolation):
        regle(sam, monde, True)
    assert reglages(sam) == []


def test_un_reglage_sans_personne_ou_sans_valeur_est_refuse(sam: Personne) -> None:
    with pytest.raises(errors.NotNullViolation):
        comme(sam.id, "select public.regle_mon_push('budget', null)")
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        with pytest.raises(errors.InvalidAuthorizationSpecification):
            cx.execute("select public.regle_mon_push('budget', true)")


def test_le_crochet_d_effacement_supprime_les_reglages_de_la_personne_seulement(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    regle(sam, "budget", True)
    regle(lea, "budget", True)
    fabrique.admin.execute("select private.efface_les_donnees_push(%s)", (sam.id,))
    assert reglages(sam) == []
    assert reglages(lea) == [("budget", True)]


def test_la_suppression_du_compte_emporte_les_reglages(fabrique: Fabrique) -> None:
    personne = fabrique.personne(fabrique.foyer())
    regle(personne, "budget", True)
    fabrique.admin.execute("delete from auth.users where id = %s", (personne.id,))
    assert fabrique.admin.execute(
        "select count(*) from public.push_setting where person_id = %s", (personne.id,)
    ).fetchone() == (0,)


def test_la_surface_est_fermee_et_les_fonctions_sont_a_leur_seul_role(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    droits = admin.execute(
        "select has_table_privilege(r, 'public.push_setting', 'select,insert,update,delete')"
        " from unnest(array['anon','authenticated','service_role','popote_api','popote_internal']) r"
    ).fetchall()
    assert droits == [(False,)] * 5
    assert admin.execute(
        "select relrowsecurity, relforcerowsecurity from pg_class where oid = 'public.push_setting'::regclass"
    ).fetchone() == (True, True)
    roles = "unnest(array['anon','authenticated','service_role','popote_api','popote_internal','public']) r"
    for fonction, ouverts in (
        ("public.mes_reglages_push()", {"authenticated"}),
        ("public.regle_mon_push(text, boolean)", {"authenticated"}),
        ("private.efface_les_donnees_push(uuid)", set()),
    ):
        accordes = {
            role
            for role, accorde in admin.execute(
                f"select r, has_function_privilege(r, %s, 'execute') from {roles}",  # noqa: S608
                (fonction,),
            ).fetchall()
            if accorde
        }
        assert accordes == ouverts, fonction
