"""« Ce que je mange » en base : les goûts et les allergies de chacun (0350, amendement n° 14)."""

import asyncio
import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from _connexions import DSN_ADMIN, DSN_API, connecte
from _course import course
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre, seme_foyer
from psycopg import errors

pytestmark = pytest.mark.integration

Admin = psycopg.Connection[tuple[object, ...]]

COLONNES = "member_id, first_name, is_me, vegetarian, more_protein, consented, allergens"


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


def le_foyer(personne: UUID) -> list[tuple[Any, ...]]:
    return comme(personne, f"select {COLONNES} from public.ce_que_mange_le_foyer()")  # noqa: S608


def moi(personne: UUID) -> tuple[Any, ...]:
    (ligne,) = comme(personne, f"select {COLONNES} from public.ce_que_je_mange()")  # noqa: S608
    return ligne


def regle(personne: UUID, session: UUID, cle: str, valeur: bool) -> str:
    (ligne,) = comme(personne, "select public.regle_mon_gout(%s, %s, %s)", session, cle, valeur)
    return str(ligne[0])


def enregistre(personne: UUID, session: UUID, allergenes: list[str]) -> str:
    (ligne,) = comme(personne, "select public.enregistre_mes_allergies(%s, %s, true)", session, allergenes)
    return str(ligne[0])


def retire(personne: UUID, session: UUID) -> str:
    (ligne,) = comme(personne, "select public.retire_mes_allergies(%s)", session)
    return str(ligne[0])


def du_foyer(admin: Admin, foyer: UUID) -> tuple[list[str], bool]:
    allergenes = admin.execute(
        "select allergen from private.allergies_du_foyer(%s) order by allergen", (foyer,)
    ).fetchall()
    connues = admin.execute("select private.allergies_connues(%s)", (foyer,)).fetchone()
    assert connues is not None
    return [str(a[0]) for a in allergenes], bool(connues[0])


def prenom(admin: Admin, personne: UUID) -> str:
    requete = "select display_name from public.user_profile where id = %s"
    ligne = admin.execute(requete, (personne,)).fetchone()
    assert ligne is not None
    return str(ligne[0])


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def test_rien_n_est_dit_par_defaut(fabrique: Fabrique, sam: Personne) -> None:
    assert moi(sam.id) == (sam.id, prenom(fabrique.admin, sam.id), True, False, False, False, [])


def test_chacun_voit_ce_que_l_autre_a_dit_le_responsable_d_abord(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    assert graine.b is not None
    a, b = graine.a.id, graine.b.id
    regle(b, fabrique.session(b).id, "vegetarian", True)
    enregistre(b, fabrique.session(b).id, ["sesame", "peanut"])
    admin = fabrique.admin
    assert le_foyer(a) == [
        (a, prenom(admin, a), True, False, False, False, []),
        (b, prenom(admin, b), False, True, False, True, ["peanut", "sesame"]),
    ]
    assert [ligne[2] for ligne in le_foyer(b)] == [False, True]


def test_un_prenom_vide_devient_null(fabrique: Fabrique, sam: Personne) -> None:
    fabrique.admin.execute("update public.user_profile set display_name = '   ' where id = %s", (sam.id,))
    assert moi(sam.id)[1] is None
    assert le_foyer(sam.id)[0][1] is None


def test_un_gout_s_ecrit_puis_se_change_sur_une_seule_ligne(fabrique: Fabrique, sam: Personne) -> None:
    session = fabrique.session(sam.id).id
    assert regle(sam.id, session, "vegetarian", True) == "ok"
    assert regle(sam.id, session, "more_protein", True) == "ok"
    assert moi(sam.id)[3:5] == (True, True)
    assert regle(sam.id, session, "vegetarian", False) == "ok"
    assert moi(sam.id)[3:5] == (False, True)
    assert (
        nombre(
            fabrique.admin, "select count(*) from public.person_food_preference where person_id = %s", sam.id
        )
        == 1
    )


@pytest.mark.parametrize("cle", ["speak_replies", "vegan", "", "VEGETARIAN"])
def test_un_gout_inconnu_ne_change_rien(fabrique: Fabrique, sam: Personne, cle: str) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        regle(sam.id, fabrique.session(sam.id).id, cle, True)
    assert (
        nombre(
            fabrique.admin, "select count(*) from public.person_food_preference where person_id = %s", sam.id
        )
        == 0
    )


def test_les_allergies_s_enregistrent_sans_doublon_dans_l_ordre_du_reglement(
    fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id).id
    assert enregistre(sam.id, session, ["sulphite", "milk", "peanut", "milk"]) == "ok"
    assert moi(sam.id)[5:] == (True, ["peanut", "milk", "sulphite"])
    assert enregistre(sam.id, session, ["egg"]) == "ok"
    assert moi(sam.id)[5:] == (True, ["egg"])


def test_aucune_allergie_est_une_reponse(fabrique: Fabrique, sam: Personne) -> None:
    assert enregistre(sam.id, fabrique.session(sam.id).id, []) == "ok"
    assert moi(sam.id)[5:] == (True, [])


def test_chaque_enregistrement_horodate_l_accord(fabrique: Fabrique, sam: Personne) -> None:
    session = fabrique.session(sam.id).id
    admin = fabrique.admin
    enregistre(sam.id, session, ["egg"])
    admin.execute(
        "update public.person_allergy set consented_at = now() - interval '1 day' where person_id = %s",
        (sam.id,),
    )
    enregistre(sam.id, session, ["fish"])
    assert (
        nombre(
            admin,
            "select count(*) from public.person_allergy"
            " where person_id = %s and consented_at > now() - interval '1 minute'",
            sam.id,
        )
        == 1
    )


@pytest.mark.parametrize(
    ("allergenes", "accord"),
    [(["egg", "chocolate"], True), (["egg", None], True), (None, True), (["egg"], False), (["egg"], None)],
)
def test_sans_accord_ou_hors_de_la_liste_rien_ne_s_enregistre(
    fabrique: Fabrique, sam: Personne, allergenes: list[str] | None, accord: bool | None
) -> None:
    session = fabrique.session(sam.id).id
    with pytest.raises(errors.InvalidParameterValue):
        comme(sam.id, "select public.enregistre_mes_allergies(%s, %s, %s)", session, allergenes, accord)
    assert (
        nombre(fabrique.admin, "select count(*) from public.person_allergy where person_id = %s", sam.id) == 0
    )


def test_le_retrait_efface_les_allergies_et_l_accord(fabrique: Fabrique, sam: Personne) -> None:
    session = fabrique.session(sam.id).id
    enregistre(sam.id, session, ["egg"])
    regle(sam.id, session, "vegetarian", True)
    assert retire(sam.id, session) == "ok"
    assert moi(sam.id)[3:] == (True, False, False, [])
    assert (
        nombre(fabrique.admin, "select count(*) from public.person_allergy where person_id = %s", sam.id) == 0
    )
    assert retire(sam.id, session) == "ok"


def test_chacun_n_ecrit_que_les_siennes(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    assert graine.b is not None
    session_de_a = fabrique.session(graine.a.id).id
    enregistre(graine.a.id, session_de_a, ["egg"])
    # La session de A ne sert pas à B : rien ne change, ni chez l'un ni chez l'autre.
    assert regle(graine.b.id, session_de_a, "vegetarian", True) == "session_inconnue"
    assert enregistre(graine.b.id, session_de_a, ["fish"]) == "session_inconnue"
    assert retire(graine.b.id, session_de_a) == "session_inconnue"
    assert moi(graine.a.id)[3:] == (False, False, True, ["egg"])
    assert moi(graine.b.id)[3:] == (False, False, False, [])


@pytest.mark.parametrize("etat", [{"revoquee": True}, {"echeance_dans": -timedelta(days=1)}])
def test_une_session_close_n_ecrit_plus_rien(fabrique: Fabrique, sam: Personne, etat: dict[str, Any]) -> None:
    vivante, close = fabrique.session(sam.id).id, fabrique.session(sam.id, **etat).id
    enregistre(sam.id, vivante, ["egg"])
    assert regle(sam.id, close, "vegetarian", True) == "session_inconnue"
    assert enregistre(sam.id, close, ["fish"]) == "session_inconnue"
    assert retire(sam.id, close) == "session_inconnue"
    assert moi(sam.id)[3:] == (False, False, True, ["egg"])


@pytest.mark.parametrize(
    "appel",
    [
        "select public.regle_mon_gout(null, 'vegetarian', true)",
        "select public.regle_mon_gout(%(session)s, 'vegetarian', null)",
        "select public.enregistre_mes_allergies(null, '{egg}', true)",
        "select public.retire_mes_allergies(null)",
    ],
)
def test_un_appel_incomplet_est_refuse(fabrique: Fabrique, sam: Personne, appel: str) -> None:
    session = fabrique.session(sam.id).id
    with pytest.raises(errors.InvalidParameterValue), connecte(DSN_API) as cx:
        en_tant_que(cx, sam.id)
        cx.execute(appel, {"session": session})


@pytest.mark.parametrize(
    "appel",
    [
        "select * from public.ce_que_mange_le_foyer()",
        "select * from public.ce_que_je_mange()",
        "select public.regle_mon_gout(%(session)s, 'vegetarian', true)",
        "select public.enregistre_mes_allergies(%(session)s, '{egg}', true)",
        "select public.retire_mes_allergies(%(session)s)",
    ],
)
def test_sans_personne_rien_ne_se_lit_ni_ne_s_ecrit(fabrique: Fabrique, sam: Personne, appel: str) -> None:
    session = fabrique.session(sam.id).id
    with pytest.raises(errors.InvalidAuthorizationSpecification), connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(appel, {"session": session})


@pytest.mark.parametrize(
    "requete",
    [
        "select * from public.person_food_preference",
        "select * from public.person_allergy",
        "insert into public.person_food_preference (person_id, vegetarian) values (%(sam)s, true)",
        "insert into public.person_allergy (person_id, allergens) values (%(sam)s, '{egg}')",
        "delete from public.person_allergy where person_id = %(sam)s",
        "select * from private.allergies_du_foyer(%(foyer)s)",
        "select private.allergies_connues(%(foyer)s)",
    ],
)
def test_authenticated_ne_touche_rien_en_direct(fabrique: Fabrique, sam: Personne, requete: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege), connecte(DSN_API) as cx:
        en_tant_que(cx, sam.id)
        cx.execute(requete, {"sam": sam.id, "foyer": sam.foyer_id})


def test_les_allergies_du_foyer_sont_l_union_de_celles_de_ses_membres(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    assert graine.b is not None
    ailleurs = fabrique.personne(fabrique.foyer())
    enregistre(graine.a.id, fabrique.session(graine.a.id).id, ["egg", "milk"])
    enregistre(graine.b.id, fabrique.session(graine.b.id).id, ["milk", "fish"])
    enregistre(ailleurs.id, fabrique.session(ailleurs.id).id, ["peanut"])
    assert du_foyer(fabrique.admin, graine.foyer_id) == (["egg", "fish", "milk"], True)


def test_le_filtre_ne_sait_rien_tant_que_personne_n_a_repondu(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    assert du_foyer(fabrique.admin, graine.foyer_id) == ([], False)


def test_le_filtre_sait_quand_chacun_a_repondu_meme_sans_allergie(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    assert graine.b is not None
    enregistre(graine.a.id, fabrique.session(graine.a.id).id, [])
    assert du_foyer(fabrique.admin, graine.foyer_id) == ([], False)
    enregistre(graine.b.id, fabrique.session(graine.b.id).id, [])
    assert du_foyer(fabrique.admin, graine.foyer_id) == ([], True)


def test_une_allergie_dite_fait_toujours_filtrer_meme_si_l_autre_n_a_rien_dit(fabrique: Fabrique) -> None:
    # Le menu de « Cuisiner » ne filtre que si les allergies sont connues : une allergie enregistrée ne doit
    # jamais passer à travers parce que l'autre membre n'a pas encore répondu.
    graine = seme_foyer(fabrique, a_deux=True)
    enregistre(graine.a.id, fabrique.session(graine.a.id).id, ["gluten"])
    assert du_foyer(fabrique.admin, graine.foyer_id) == (["gluten"], True)


def test_un_retrait_rend_le_filtre_ignorant(fabrique: Fabrique, sam: Personne) -> None:
    session = fabrique.session(sam.id).id
    enregistre(sam.id, session, ["gluten"])
    retire(sam.id, session)
    assert du_foyer(fabrique.admin, sam.foyer_id) == ([], False)


def test_une_personne_partie_ne_compte_plus_chez_elle_et_retire_encore(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    assert graine.b is not None
    enregistre(graine.a.id, fabrique.session(graine.a.id).id, ["gluten"])
    regle(graine.a.id, fabrique.session(graine.a.id).id, "vegetarian", True)
    admin: Admin = fabrique.admin
    with admin.transaction():
        en_tant_que(admin, graine.a.id)
        assert admin.execute("select issue from public.quitte_le_foyer()").fetchone() == ("ok",)
    assert du_foyer(admin, graine.foyer_id) == ([], False)
    assert [ligne[0] for ligne in le_foyer(graine.b.id)] == [graine.b.id]
    session = fabrique.session(graine.a.id).id
    assert le_foyer(graine.a.id) == []
    assert moi(graine.a.id) == (graine.a.id, None, True, True, False, True, ["gluten"])
    assert retire(graine.a.id, session) == "ok"
    assert moi(graine.a.id)[5:] == (False, [])


def test_l_effacement_du_compte_emporte_gouts_et_allergies_meme_si_auth_reste(
    fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id).id
    regle(sam.id, session, "more_protein", True)
    enregistre(sam.id, session, ["egg"])
    admin: Admin = fabrique.admin
    with admin.transaction(force_rollback=True):
        en_tant_que(admin, sam.id)
        admin.execute("select public.efface_mes_donnees()")
        admin.execute("reset role")
        assert nombre(admin, "select count(*) from auth.users where id = %s", sam.id) == 1
        for table in ("person_food_preference", "person_allergy"):
            assert nombre(admin, f"select count(*) from public.{table} where person_id = %s", sam.id) == 0  # noqa: S608


@pytest.mark.parametrize(
    ("ecriture", "motif"),
    [
        (lambda personne, session: regle(personne, session, "vegetarian", True), "regle_mon_gout"),
        (lambda personne, session: enregistre(personne, session, ["egg"]), "enregistre_mes_allergies"),
    ],
)
async def test_une_ecriture_pendant_l_effacement_attend_puis_ne_recree_rien(
    fabrique: Fabrique, sam: Personne, ecriture: Any, motif: str
) -> None:
    session = fabrique.session(sam.id).id

    def efface(a: Admin) -> None:
        en_tant_que(a, sam.id)
        a.execute("select public.efface_mes_donnees()")

    async def ecrit() -> str:
        return str(await asyncio.to_thread(ecriture, sam.id, session))

    assert await course(fabrique.admin, efface, ecrit, motif, dsn_de_a=DSN_ADMIN) == "session_inconnue"
    for table in ("person_food_preference", "person_allergy"):
        requete = f"select count(*) from public.{table} where person_id = %s"  # noqa: S608
        assert nombre(fabrique.admin, requete, sam.id) == 0
