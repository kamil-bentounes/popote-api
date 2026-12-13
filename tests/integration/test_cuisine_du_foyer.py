"""La cuisine du foyer, en base (0293, G7) : ses appareils, son complément, ses produits corrigés ou retirés.

Les repas à remplir ne sont pas ici : ils sont à la personne (amendement transverse n° 1, plan Semaine-frigo).
Données inventées.
"""

import asyncio
import json
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_API, connecte
from _course import attend_un_verrou, course
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre, seme_foyer
from psycopg import errors

pytestmark = pytest.mark.integration

Admin = psycopg.Connection[tuple[object, ...]]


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


def cuisine(personne: UUID) -> Any:
    ((etat,),) = comme(personne, "select public.ma_cuisine()")
    return etat


def regle_un_appareil(personne: UUID, code: str, owned: bool, capacity: int | None, version: int) -> Any:
    (ligne,) = comme(
        personne,
        "select etat, version from public.regle_un_appareil(%s, %s, %s, %s)",
        code,
        owned,
        capacity,
        version,
    )
    return ligne


def regle_le_complement(personne: UUID, aliment: UUID | None, version: int) -> Any:
    (ligne,) = comme(
        personne, "select etat, version from public.regle_le_complement(%s, %s)", aliment, version
    )
    return ligne


def corrige_un_produit(personne: UUID, aliment: UUID, patch: dict[str, Any], version: int) -> Any:
    (ligne,) = comme(
        personne,
        "select etat, version from public.corrige_un_produit(%s, %s, %s)",
        aliment,
        json.dumps(patch),
        version,
    )
    return ligne


def retire_un_produit(personne: UUID, aliment: UUID, version: int) -> Any:
    (ligne,) = comme(personne, "select etat, version from public.retire_un_produit(%s, %s)", aliment, version)
    return ligne


def produit(admin: Admin, foyer: UUID, label: str, *, protein_100g: int = 12) -> UUID:
    ligne = admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
        " values (%s, %s, 95, %s, 'pot', 125) returning id",
        (foyer, label, protein_100g),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def catalogue(admin: Admin) -> dict[str, int]:
    lignes = admin.execute("select code, default_capacity from public.appliance_catalog").fetchall()
    assert lignes, "le catalogue des appareils est vide : lancer `npm run seed`"
    return {str(code): int(str(capacite)) for code, capacite in lignes}


def appareils_choisis(admin: Admin, foyer: UUID) -> dict[str, int]:
    lignes = admin.execute(
        "select appliance_code, capacity from public.household_appliance where household_id = %s", (foyer,)
    ).fetchall()
    return {str(code): int(str(capacite)) for code, capacite in lignes}


def version_du_produit(admin: Admin, aliment: UUID) -> int:
    return nombre(admin, "select version from public.aliment where id = %s", aliment)


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique, sam: Personne) -> Personne:
    return fabrique.personne(sam.foyer_id)


# ── La cuisine et ses appareils ─────────────────────────────────────────────


def test_la_cuisine_non_configuree_a_la_version_zero_et_tout_le_catalogue(
    fabrique: Fabrique, sam: Personne
) -> None:
    attendu = catalogue(fabrique.admin)
    etat = cuisine(sam.id)
    assert etat["version"] == 0
    assert etat["configured"] is False
    assert etat["supplement"] is None
    assert {a["code"]: (a["owned"], a["capacity"], a["default_capacity"]) for a in etat["appliances"]} == {
        code: (True, defaut, defaut) for code, defaut in attendu.items()
    }
    assert [a["code"] for a in etat["appliances"]] == sorted(attendu)


def test_la_premiere_ecriture_recopie_le_catalogue_et_porte_la_version_a_un(
    fabrique: Fabrique, sam: Personne
) -> None:
    attendu = catalogue(fabrique.admin)
    assert regle_un_appareil(sam.id, "four", False, None, 0) == ("ok", 1)
    assert (
        nombre(
            fabrique.admin,
            "select version from public.household_kitchen where household_id = %s",
            sam.foyer_id,
        )
        == 1
    )
    # Éteindre le four n'éteint pas le reste (D5) : « éteint » = la ligne absente.
    assert appareils_choisis(fabrique.admin, sam.foyer_id) == {
        c: d for c, d in attendu.items() if c != "four"
    }
    etat = cuisine(sam.id)
    assert (etat["version"], etat["configured"]) == (1, True)
    four = next(a for a in etat["appliances"] if a["code"] == "four")
    assert four == {"code": "four", "owned": False, "capacity": None, "default_capacity": attendu["four"]}


def test_une_version_perimee_rend_la_courante_et_n_ecrit_rien(fabrique: Fabrique, sam: Personne) -> None:
    catalogue(fabrique.admin)
    assert regle_un_appareil(sam.id, "four", True, 3, 0) == ("ok", 1)
    assert regle_un_appareil(sam.id, "four", True, 4, 0) == ("version_perimee", 1)
    assert regle_un_appareil(sam.id, "plaques", False, None, 2) == ("version_perimee", 1)
    assert appareils_choisis(fabrique.admin, sam.foyer_id)["four"] == 3
    assert "plaques" in appareils_choisis(fabrique.admin, sam.foyer_id)


def test_sans_cuisine_la_seule_version_valable_est_zero(fabrique: Fabrique, sam: Personne) -> None:
    catalogue(fabrique.admin)
    assert regle_un_appareil(sam.id, "four", False, None, 1) == ("version_perimee", 0)
    assert regle_le_complement(sam.id, None, 1) == ("version_perimee", 0)
    assert (
        nombre(
            fabrique.admin,
            "select count(*) from public.household_kitchen where household_id = %s",
            sam.foyer_id,
        )
        == 0
    )


def test_un_geste_qui_ne_change_rien_garde_la_version(fabrique: Fabrique, sam: Personne) -> None:
    defaut = catalogue(fabrique.admin)["four"]
    assert regle_un_appareil(sam.id, "four", True, defaut, 0) == ("ok", 1)
    assert regle_un_appareil(sam.id, "four", True, defaut, 1) == ("ok", 1)
    assert regle_un_appareil(sam.id, "four", True, None, 1) == ("ok", 1)
    assert regle_un_appareil(sam.id, "four", False, None, 1) == ("ok", 2)
    assert regle_un_appareil(sam.id, "four", False, None, 2) == ("ok", 2)
    # Rallumé sans capacité : celle du catalogue.
    assert regle_un_appareil(sam.id, "four", True, None, 2) == ("ok", 3)
    assert appareils_choisis(fabrique.admin, sam.foyer_id)["four"] == defaut


def test_l_appareil_inconnu_passe_avant_la_version(fabrique: Fabrique, sam: Personne) -> None:
    catalogue(fabrique.admin)
    assert regle_un_appareil(sam.id, "four-a-bois", True, 1, 7) == ("appareil_inconnu", None)
    assert (
        nombre(
            fabrique.admin,
            "select count(*) from public.household_kitchen where household_id = %s",
            sam.foyer_id,
        )
        == 0
    )


@pytest.mark.parametrize("capacite", [1, 8])
def test_la_capacite_va_de_un_a_huit(fabrique: Fabrique, sam: Personne, capacite: int) -> None:
    catalogue(fabrique.admin)
    assert regle_un_appareil(sam.id, "plaques", True, capacite, 0) == ("ok", 1)
    assert appareils_choisis(fabrique.admin, sam.foyer_id)["plaques"] == capacite


@pytest.mark.parametrize("capacite", [0, 9])
def test_une_capacite_hors_bornes_est_refusee(fabrique: Fabrique, sam: Personne, capacite: int) -> None:
    catalogue(fabrique.admin)
    with pytest.raises(errors.CheckViolation):
        regle_un_appareil(sam.id, "plaques", True, capacite, 0)
    assert (
        nombre(
            fabrique.admin,
            "select count(*) from public.household_kitchen where household_id = %s",
            sam.foyer_id,
        )
        == 0
    )


def test_une_capacite_pour_un_appareil_eteint_est_refusee(fabrique: Fabrique, sam: Personne) -> None:
    catalogue(fabrique.admin)
    with pytest.raises(errors.InvalidParameterValue):
        regle_un_appareil(sam.id, "four", False, 2, 0)


def test_eteindre_le_four_ne_touche_pas_la_session_en_cours(fabrique: Fabrique, sam: Personne) -> None:
    admin = fabrique.admin
    catalogue(admin)
    cycle = admin.execute(
        "insert into public.cycle (household_id, week_of, state) values (%s, '2026-11-16', 'en_cuisine')"
        " returning id",
        (sam.foyer_id,),
    ).fetchone()
    assert cycle is not None
    admin.execute(
        "insert into public.session_appliance (cycle_id, household_id, appliance_code, capacity)"
        " values (%s, %s, 'four', 2)",
        (cycle[0], sam.foyer_id),
    )
    assert regle_un_appareil(sam.id, "four", False, None, 0) == ("ok", 1)
    assert admin.execute(
        "select appliance_code, capacity from public.session_appliance where cycle_id = %s", (cycle[0],)
    ).fetchall() == [("four", 2)]


def test_l_autre_membre_voit_ce_que_le_premier_a_ecrit(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    catalogue(fabrique.admin)
    yaourt = produit(fabrique.admin, sam.foyer_id, "Yaourt protéiné")
    assert regle_un_appareil(lea.id, "four", True, 3, 0) == ("ok", 1)
    assert regle_le_complement(lea.id, yaourt, 1) == ("ok", 2)
    etat = cuisine(sam.id)
    assert etat["version"] == 2
    assert next(a for a in etat["appliances"] if a["code"] == "four")["capacity"] == 3
    assert etat["supplement"] == {"food_id": str(yaourt), "name": "Yaourt protéiné", "protein_100g": 12}


def test_un_autre_foyer_ne_voit_ni_n_ecrit_la_cuisine(fabrique: Fabrique, sam: Personne) -> None:
    catalogue(fabrique.admin)
    assert regle_un_appareil(sam.id, "four", False, None, 0) == ("ok", 1)
    autre = fabrique.personne(fabrique.foyer())
    assert cuisine(autre.id)["version"] == 0
    assert comme(autre.id, "select count(*) from public.household_kitchen") == [(0,)]
    assert comme(autre.id, "select count(*) from public.household_appliance") == [(0,)]


def test_une_personne_sans_foyer_n_a_pas_de_cuisine(fabrique: Fabrique) -> None:
    catalogue(fabrique.admin)
    sans_foyer = fabrique.compte()
    assert cuisine(sans_foyer) is None
    assert regle_un_appareil(sans_foyer, "four", False, None, 0) == ("aucun_foyer", None)
    assert regle_le_complement(sans_foyer, None, 0) == ("aucun_foyer", None)
    assert corrige_un_produit(sans_foyer, uuid4(), {"label": "Skyr"}, 1) == ("aucun_foyer", None)
    assert retire_un_produit(sans_foyer, uuid4(), 1) == ("aucun_foyer", None)


@pytest.mark.parametrize(
    "ecriture",
    [
        "insert into public.household_kitchen (household_id) values (public.current_household())",
        "update public.household_kitchen set version = 99",
        "delete from public.household_kitchen",
        "insert into public.household_appliance (household_id, appliance_code, capacity)"
        " values (public.current_household(), 'four', 1)",
        "update public.household_appliance set capacity = 8",
        "delete from public.household_appliance",
    ],
)
def test_authenticated_n_ecrit_aucune_table_neuve(fabrique: Fabrique, sam: Personne, ecriture: str) -> None:
    catalogue(fabrique.admin)
    assert regle_un_appareil(sam.id, "four", False, None, 0) == ("ok", 1)
    with pytest.raises(errors.InsufficientPrivilege):
        comme(sam.id, ecriture)


def test_les_appareils_du_foyer_suivent_la_cuisine_ou_tout_le_catalogue(
    fabrique: Fabrique, sam: Personne
) -> None:
    admin = fabrique.admin
    attendu = catalogue(admin)

    def lus() -> dict[str, int]:
        lignes = admin.execute(
            "select appliance_code, capacity from private.appareils_du_foyer(%s)", (sam.foyer_id,)
        ).fetchall()
        return {str(code): int(str(capacite)) for code, capacite in lignes}

    assert lus() == attendu
    assert regle_un_appareil(sam.id, "four", False, None, 0) == ("ok", 1)
    assert regle_un_appareil(sam.id, "plaques", True, 2, 1) == ("ok", 2)
    assert lus() == {**{c: d for c, d in attendu.items() if c != "four"}, "plaques": 2}


def test_la_signature_des_appareils_du_foyer_est_figee(fabrique: Fabrique) -> None:
    """« Cuisiner » et « Semaine et Frigo » la lisent : la changer casse leurs mondes."""
    assert fabrique.admin.execute(
        "select pg_get_function_identity_arguments(p.oid), pg_get_function_result(p.oid)"
        " from pg_proc p where p.oid = 'private.appareils_du_foyer(uuid)'::regprocedure"
    ).fetchall() == [("p_household uuid", "TABLE(appliance_code text, capacity smallint)")]


# ── Le complément ───────────────────────────────────────────────────────────


def test_le_complement_se_choisit_puis_se_retire(fabrique: Fabrique, sam: Personne) -> None:
    yaourt = produit(fabrique.admin, sam.foyer_id, "Yaourt protéiné")
    assert regle_le_complement(sam.id, None, 0) == ("ok", 1)
    assert regle_le_complement(sam.id, yaourt, 1) == ("ok", 2)
    assert regle_le_complement(sam.id, yaourt, 2) == ("ok", 2)
    assert cuisine(sam.id)["supplement"]["food_id"] == str(yaourt)
    assert regle_le_complement(sam.id, None, 2) == ("ok", 3)
    assert cuisine(sam.id)["supplement"] is None


def test_un_produit_sans_proteines_n_est_pas_un_complement(fabrique: Fabrique, sam: Personne) -> None:
    pomme = produit(fabrique.admin, sam.foyer_id, "Compote", protein_100g=0)
    assert regle_le_complement(sam.id, pomme, 0) == ("complement_sans_proteines", None)
    assert (
        nombre(
            fabrique.admin,
            "select count(*) from public.household_kitchen where household_id = %s",
            sam.foyer_id,
        )
        == 0
    )


def test_le_produit_d_un_autre_foyer_est_introuvable(fabrique: Fabrique, sam: Personne) -> None:
    ailleurs = produit(fabrique.admin, fabrique.foyer(), "Skyr")
    assert regle_le_complement(sam.id, ailleurs, 0) == ("produit_introuvable", None)
    assert regle_le_complement(sam.id, uuid4(), 0) == ("produit_introuvable", None)
    # Le produit est la ressource du chemin : introuvable avant la version périmée.
    assert regle_le_complement(sam.id, ailleurs, 5) == ("produit_introuvable", None)


def test_le_nom_du_complement_est_rendu_tel_quel(fabrique: Fabrique, sam: Personne) -> None:
    nom = "<b>Skyr</b> & 'fromage blanc'"
    skyr = produit(fabrique.admin, sam.foyer_id, nom)
    assert regle_le_complement(sam.id, skyr, 0) == ("ok", 1)
    assert cuisine(sam.id)["supplement"]["name"] == nom


def test_ce_qui_change_le_complement_affiche_monte_la_version_de_la_cuisine(
    fabrique: Fabrique, sam: Personne
) -> None:
    """La cuisine rend le nom et les protéines du complément : son `ETag` est sa version, qui doit suivre."""
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    autre = produit(fabrique.admin, sam.foyer_id, "Fromage blanc")
    assert regle_le_complement(sam.id, skyr, 0) == ("ok", 1)
    assert corrige_un_produit(sam.id, skyr, {"label": "Skyr nature"}, 1) == ("ok", 2)
    assert cuisine(sam.id)["version"] == 2
    comme(sam.id, "update public.aliment set protein_100g = 11 where id = %s returning id", skyr)
    assert cuisine(sam.id)["version"] == 3
    # Ni ce que la cuisine ne montre pas, ni un autre produit.
    assert corrige_un_produit(sam.id, skyr, {"kcal_100g": 80}, 3)[0] == "ok"
    assert corrige_un_produit(sam.id, autre, {"label": "Faisselle"}, 1)[0] == "ok"
    comme(sam.id, "update public.aliment set label = label where id = %s returning id", skyr)
    etat = cuisine(sam.id)
    assert etat["version"] == 3
    assert etat["supplement"] == {"food_id": str(skyr), "name": "Skyr nature", "protein_100g": 11}


def test_l_ancienne_appli_supprime_le_complement_et_la_cuisine_change_de_version(
    fabrique: Fabrique, sam: Personne
) -> None:
    yaourt = produit(fabrique.admin, sam.foyer_id, "Yaourt protéiné")
    assert regle_le_complement(sam.id, yaourt, 0) == ("ok", 1)
    comme(sam.id, "delete from public.aliment where id = %s returning id", yaourt)
    etat = cuisine(sam.id)
    assert (etat["version"], etat["supplement"]) == (2, None)


# ── Corriger et retirer un produit ──────────────────────────────────────────


def test_corriger_un_produit_ecrit_le_patch_et_monte_la_version(fabrique: Fabrique, sam: Personne) -> None:
    admin = fabrique.admin
    skyr = produit(admin, sam.foyer_id, "Skyr")
    assert version_du_produit(admin, skyr) == 1
    assert corrige_un_produit(sam.id, skyr, {"label": "  Skyr nature ", "protein_100g": 11.5}, 1) == ("ok", 2)
    assert admin.execute(
        "select label, protein_100g, kcal_100g from public.aliment where id = %s", (skyr,)
    ).fetchone() == ("Skyr nature", 11.5, 95)
    # Rien ne change : la version reste.
    assert corrige_un_produit(sam.id, skyr, {"label": "Skyr nature"}, 2) == ("ok", 2)
    assert corrige_un_produit(sam.id, skyr, {}, 2) == ("ok", 2)


def test_corriger_un_produit_avec_une_version_perimee_n_ecrit_rien(fabrique: Fabrique, sam: Personne) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    assert corrige_un_produit(sam.id, skyr, {"label": "Skyr nature"}, 1) == ("ok", 2)
    assert corrige_un_produit(sam.id, skyr, {"label": "Skyr vanille"}, 1) == ("version_perimee", 2)
    assert fabrique.admin.execute("select label from public.aliment where id = %s", (skyr,)).fetchone() == (
        "Skyr nature",
    )


def test_l_ancienne_appli_qui_corrige_un_produit_monte_sa_version(fabrique: Fabrique, sam: Personne) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    comme(sam.id, "update public.aliment set kcal_100g = 60 where id = %s returning id", skyr)
    assert version_du_produit(fabrique.admin, skyr) == 2
    comme(sam.id, "update public.aliment set kcal_100g = 60 where id = %s returning id", skyr)
    assert version_du_produit(fabrique.admin, skyr) == 2
    # Une version écrite à la main ne recule pas : un `If-Match: 1` déjà périmé le reste.
    comme(sam.id, "update public.aliment set version = 1 where id = %s returning id", skyr)
    assert version_du_produit(fabrique.admin, skyr) == 2
    # Ni ne saute : à la borne de `integer`, plus aucune correction ne passerait.
    comme(sam.id, "update public.aliment set version = 2147483647 where id = %s returning id", skyr)
    assert version_du_produit(fabrique.admin, skyr) == 3
    assert corrige_un_produit(sam.id, skyr, {"kcal_100g": 70}, 3) == ("ok", 4)


def test_l_ancienne_appli_qui_ajoute_un_produit_ne_choisit_pas_sa_version(
    fabrique: Fabrique, sam: Personne
) -> None:
    [(skyr,)] = comme(
        sam.id,
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g, version)"
        " values (%s, 'Skyr', 95, 12, 'pot', 125, 2147483647) returning id",
        sam.foyer_id,
    )
    assert version_du_produit(fabrique.admin, skyr) == 1


def test_corriger_le_produit_d_un_autre_foyer_est_introuvable(fabrique: Fabrique, sam: Personne) -> None:
    ailleurs = produit(fabrique.admin, fabrique.foyer(), "Skyr")
    assert corrige_un_produit(sam.id, ailleurs, {"label": "Volé"}, 1) == ("produit_introuvable", None)
    assert corrige_un_produit(sam.id, uuid4(), {"label": "Volé"}, 1) == ("produit_introuvable", None)
    assert fabrique.admin.execute(
        "select label from public.aliment where id = %s", (ailleurs,)
    ).fetchone() == ("Skyr",)


@pytest.mark.parametrize(
    "patch",
    [
        {"kcal_100g": 901},
        {"protein_100g": -1},
        {"fiber_100g": 101},
        {"unite_g": 0},
        {"unite_g": 5001},
        {"label": "   "},
        {"label": "x" * 81},
        {"unite": ""},
        {"protein_100g": 60, "carb_100g": 50},
    ],
)
def test_corriger_un_produit_respecte_les_bornes_de_0124(
    fabrique: Fabrique, sam: Personne, patch: dict[str, Any]
) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    with pytest.raises(errors.CheckViolation):
        corrige_un_produit(sam.id, skyr, patch, 1)
    assert version_du_produit(fabrique.admin, skyr) == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"household_id": str(uuid4())},
        {"version": 7},
        {"code_barres": "3033490004743"},
        {"kcal_100g": "95"},
        {"kcal_100g": None},
        {"label": 12},
        {"label": "Skyr\u0007"},
        {"label": "Skyr\nnature"},
    ],
)
def test_corriger_un_produit_refuse_une_cle_ou_une_valeur_hors_contrat(
    fabrique: Fabrique, sam: Personne, patch: dict[str, Any]
) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    with pytest.raises(errors.InvalidParameterValue):
        corrige_un_produit(sam.id, skyr, patch, 1)
    assert version_du_produit(fabrique.admin, skyr) == 1


def test_un_nom_deja_pris_dans_le_foyer_est_refuse(fabrique: Fabrique, sam: Personne) -> None:
    produit(fabrique.admin, sam.foyer_id, "Yaourt")
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    assert corrige_un_produit(sam.id, skyr, {"label": "YAOURT "}, 1) == ("aliment_existe", None)
    assert version_du_produit(fabrique.admin, skyr) == 1


def test_le_complement_ne_perd_pas_ses_proteines(fabrique: Fabrique, sam: Personne) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    assert regle_le_complement(sam.id, skyr, 0) == ("ok", 1)
    assert corrige_un_produit(sam.id, skyr, {"protein_100g": 0}, 1) == ("complement_sans_proteines", None)
    assert corrige_un_produit(sam.id, skyr, {"protein_100g": 9}, 1) == ("ok", 2)


def test_retirer_le_complement_est_refuse_avant_tout_effacement(fabrique: Fabrique, sam: Personne) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    assert regle_le_complement(sam.id, skyr, 0) == ("ok", 1)
    assert retire_un_produit(sam.id, skyr, 2) == ("version_perimee", 1)
    assert retire_un_produit(sam.id, skyr, 1) == ("produit_complement", None)
    assert nombre(fabrique.admin, "select count(*) from public.aliment where id = %s", skyr) == 1
    assert cuisine(sam.id)["version"] == 1


def test_retirer_un_produit_garde_les_extras_copies(fabrique: Fabrique, sam: Personne) -> None:
    admin = fabrique.admin
    skyr = produit(admin, sam.foyer_id, "Skyr")
    repas = admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
        " values (%s, %s, '2026-11-16', 'diner', 'prevu') returning id",
        (sam.foyer_id, sam.id),
    ).fetchone()
    assert repas is not None
    admin.execute(
        "insert into public.meal_extra (household_id, meal_slot_id, aliment_id, label, grams, kcal,"
        " protein_g, fiber_g, carb_g, fat_g) values (%s, %s, %s, 'Skyr', 125, 119, 15, 0, 5, 0)",
        (sam.foyer_id, repas[0], skyr),
    )
    assert retire_un_produit(sam.id, skyr, 2) == ("version_perimee", 1)
    assert retire_un_produit(sam.id, skyr, 1) == ("ok", None)
    assert nombre(admin, "select count(*) from public.aliment where id = %s", skyr) == 0
    assert admin.execute(
        "select aliment_id, label, kcal, protein_g from public.meal_extra where meal_slot_id = %s",
        (repas[0],),
    ).fetchall() == [(None, "Skyr", 119, 15)]


def test_retirer_le_produit_d_un_autre_foyer_est_introuvable(fabrique: Fabrique, sam: Personne) -> None:
    ailleurs = produit(fabrique.admin, fabrique.foyer(), "Skyr")
    assert retire_un_produit(sam.id, ailleurs, 1) == ("produit_introuvable", None)
    assert nombre(fabrique.admin, "select count(*) from public.aliment where id = %s", ailleurs) == 1


# ── Les courses ─────────────────────────────────────────────────────────────


def ouvre_comme(personne: UUID, texte: str, *parametres: Any) -> Any:
    """Le geste de A dans la course : joué sans valider."""

    def ouvre(cx: psycopg.Connection[tuple[object, ...]]) -> None:
        en_tant_que(cx, personne)
        cx.execute(texte, parametres)

    return ouvre


async def test_renommer_le_produit_pendant_qu_il_devient_le_complement(
    fabrique: Fabrique, sam: Personne
) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    a = ouvre_comme(sam.id, "select * from public.regle_le_complement(%s, 0)", skyr)

    async def b() -> Any:
        return await asyncio.to_thread(corrige_un_produit, sam.id, skyr, {"label": "Skyr nature"}, 1)

    assert await course(fabrique.admin, a, b, "corrige_un_produit") == ("ok", 2)
    assert cuisine(sam.id)["supplement"]["name"] == "Skyr nature"


async def test_choisir_le_complement_pendant_qu_on_le_renomme(fabrique: Fabrique, sam: Personne) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    a = ouvre_comme(
        sam.id, "select * from public.corrige_un_produit(%s, %s, 1)", skyr, json.dumps({"protein_100g": 0})
    )

    async def b() -> Any:
        return await asyncio.to_thread(regle_le_complement, sam.id, skyr, 0)

    # A a mis les protéines à zéro : B le voit une fois A validé.
    assert await course(fabrique.admin, a, b, "regle_le_complement") == ("complement_sans_proteines", None)


async def test_choisir_le_complement_attend_l_ancienne_appli_qui_le_renomme(
    fabrique: Fabrique, sam: Personne
) -> None:
    """Sans cette attente, le choix validé après le renommage garderait la version qu'il a lue avant."""
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    a = ouvre_comme(sam.id, "update public.aliment set label = 'Skyr grec' where id = %s", skyr)

    async def b() -> Any:
        return await asyncio.to_thread(regle_le_complement, sam.id, skyr, 0)

    assert await course(fabrique.admin, a, b, "regle_le_complement") == ("ok", 1)
    etat = cuisine(sam.id)
    assert (etat["version"], etat["supplement"]["name"]) == (1, "Skyr grec")


async def test_l_ancienne_appli_supprime_le_produit_pendant_qu_il_devient_le_complement(
    fabrique: Fabrique, sam: Personne
) -> None:
    """Sans `course` : l'ancienne appli ne prend pas le verrou du foyer, elle attend en tenant sa ligne."""
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    assert regle_le_complement(sam.id, None, 0) == ("ok", 1)
    with connecte(DSN_API) as a:
        ouvre_comme(sam.id, "select * from public.regle_le_complement(%s, 1)", skyr)(a)
        supprime = asyncio.create_task(
            asyncio.to_thread(comme, sam.id, "delete from public.aliment where id = %s returning id", skyr)
        )
        try:
            await attend_un_verrou(fabrique.admin, "delete from public.aliment", a.info.backend_pid)
        except BaseException:
            a.rollback()
            await asyncio.gather(supprime, return_exceptions=True)
            raise
        a.commit()
    assert await supprime == [(skyr,)]
    etat = cuisine(sam.id)
    assert (etat["version"], etat["supplement"]) == (3, None)


async def test_le_produit_choisi_comme_complement_pendant_que_l_ancienne_appli_le_supprime(
    fabrique: Fabrique, sam: Personne
) -> None:
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    assert regle_le_complement(sam.id, None, 0) == ("ok", 1)
    a = ouvre_comme(sam.id, "delete from public.aliment where id = %s", skyr)

    async def b() -> Any:
        return await asyncio.to_thread(regle_le_complement, sam.id, skyr, 1)

    assert await course(fabrique.admin, a, b, "regle_le_complement") == ("produit_introuvable", None)
    assert cuisine(sam.id)["version"] == 1


async def test_choisir_le_complement_prend_le_produit_avant_la_cuisine(
    fabrique: Fabrique, sam: Personne
) -> None:
    """L'ancienne appli qui supprime le complément tient le produit, puis sa clé étrangère écrit la cuisine :
    tenir la cuisine en attendant le produit s'interbloquerait avec elle."""
    skyr = produit(fabrique.admin, sam.foyer_id, "Skyr")
    assert regle_le_complement(sam.id, skyr, 0) == ("ok", 1)
    with connecte(DSN_API) as produit_tenu:
        ouvre_comme(sam.id, "select id from public.aliment where id = %s for update", skyr)(produit_tenu)
        choisit = asyncio.create_task(asyncio.to_thread(regle_le_complement, sam.id, skyr, 1))
        try:
            await attend_un_verrou(fabrique.admin, "regle_le_complement", produit_tenu.info.backend_pid)
            # La cuisine reste libre pendant que le choix attend le produit.
            fabrique.admin.execute(
                "select 1 from public.household_kitchen where household_id = %s for update nowait",
                (sam.foyer_id,),
            )
        finally:
            produit_tenu.rollback()
    assert await choisit == ("ok", 1)


async def test_un_depart_pendant_le_reglage_rend_aucun_foyer(fabrique: Fabrique) -> None:
    catalogue(fabrique.admin)
    graine = seme_foyer(fabrique, a_deux=True)
    a = ouvre_comme(graine.a.id, "select public.quitte_le_foyer()")

    async def b() -> Any:
        return await asyncio.to_thread(regle_un_appareil, graine.a.id, "four", False, None, 0)

    assert await course(fabrique.admin, a, b, "regle_un_appareil") == ("aucun_foyer", None)
    assert (
        nombre(
            fabrique.admin,
            "select count(*) from public.household_kitchen where household_id = %s",
            graine.foyer_id,
        )
        == 0
    )
