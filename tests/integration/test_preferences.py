"""Les préférences de la personne et de l'appareil, en base (0292, GM2, E-A5)."""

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


def preferences(personne: UUID, session: UUID) -> tuple[Any, ...]:
    (ligne,) = comme(personne, "select speak_replies, hands_free from public.mes_preferences(%s)", session)
    return ligne


def regle(personne: UUID, session: UUID, cle: str, valeur: bool) -> tuple[Any, ...]:
    (ligne,) = comme(
        personne, "select etat, enabled from public.regle_ma_preference(%s, %s, %s)", session, cle, valeur
    )
    return ligne


def regle_l_appareil(personne: UUID, session: UUID, cle: str, valeur: bool) -> tuple[Any, ...]:
    (ligne,) = comme(
        personne,
        "select etat, enabled from public.regle_la_preference_de_l_appareil(%s, %s, %s)",
        session,
        cle,
        valeur,
    )
    return ligne


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def test_tout_est_faux_par_defaut(fabrique: Fabrique, sam: Personne) -> None:
    assert preferences(sam.id, fabrique.session(sam.id).id) == (False, False)


def test_la_preference_de_la_personne_s_ecrit_puis_se_change_sur_une_seule_ligne(
    fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id).id
    assert regle(sam.id, session, "speak_replies", True) == ("ok", True)
    assert regle(sam.id, session, "speak_replies", True) == ("ok", True)
    assert preferences(sam.id, session) == (True, False)
    assert regle(sam.id, session, "speak_replies", False) == ("ok", False)
    assert preferences(sam.id, session) == (False, False)
    assert (
        nombre(fabrique.admin, "select count(*) from public.person_setting where person_id = %s", sam.id) == 1
    )


def test_la_preference_de_la_personne_vaut_sur_tous_ses_appareils(fabrique: Fabrique, sam: Personne) -> None:
    regle(sam.id, fabrique.session(sam.id).id, "speak_replies", True)
    assert preferences(sam.id, fabrique.session(sam.id).id) == (True, False)


def test_la_preference_de_l_appareil_est_celle_de_sa_session(fabrique: Fabrique, sam: Personne) -> None:
    telephone, ordinateur = fabrique.session(sam.id).id, fabrique.session(sam.id).id
    assert regle_l_appareil(sam.id, telephone, "hands_free", True) == ("ok", True)
    assert preferences(sam.id, telephone) == (False, True)
    assert preferences(sam.id, ordinateur) == (False, False)
    assert regle_l_appareil(sam.id, telephone, "hands_free", False) == ("ok", False)
    assert preferences(sam.id, telephone) == (False, False)


def test_la_preference_de_l_appareil_ne_survit_pas_a_sa_session(fabrique: Fabrique, sam: Personne) -> None:
    telephone = fabrique.session(sam.id).id
    regle_l_appareil(sam.id, telephone, "hands_free", True)
    fabrique.admin.execute("update public.login_session set revoked_at = now() where id = %s", (telephone,))
    assert preferences(sam.id, telephone) == (False, False)


def test_chacun_ne_lit_et_ne_regle_que_les_siennes(fabrique: Fabrique, sam: Personne, lea: Personne) -> None:
    session_de_sam, session_de_lea = fabrique.session(sam.id).id, fabrique.session(lea.id).id
    regle(sam.id, session_de_sam, "speak_replies", True)
    regle_l_appareil(sam.id, session_de_sam, "hands_free", True)
    assert preferences(lea.id, session_de_lea) == (False, False)
    # La session de Sam ne dit rien à Léa, et Léa ne la règle pas.
    assert preferences(lea.id, session_de_sam) == (False, False)
    assert regle_l_appareil(lea.id, session_de_sam, "hands_free", False) == ("session_inconnue", None)
    assert regle(lea.id, session_de_sam, "speak_replies", False) == ("session_inconnue", None)
    assert preferences(sam.id, session_de_sam) == (True, True)


@pytest.mark.parametrize(
    ("fonction", "cle"),
    [
        (regle, "hands_free"),
        (regle, "show_first_name"),
        (regle, ""),
        (regle_l_appareil, "speak_replies"),
        (regle_l_appareil, "by_mail"),
    ],
)
def test_une_cle_inconnue_ne_change_rien(fabrique: Fabrique, sam: Personne, fonction: Any, cle: str) -> None:
    session = fabrique.session(sam.id).id
    assert fonction(sam.id, session, cle, True) == ("preference_inconnue", None)
    assert preferences(sam.id, session) == (False, False)
    assert (
        nombre(fabrique.admin, "select count(*) from public.person_setting where person_id = %s", sam.id) == 0
    )


@pytest.mark.parametrize("etat", [{"revoquee": True}, {"echeance_dans": -timedelta(days=1)}])
def test_une_session_close_ne_regle_plus_rien(
    fabrique: Fabrique, sam: Personne, etat: dict[str, Any]
) -> None:
    session = fabrique.session(sam.id, **etat).id
    assert regle(sam.id, session, "speak_replies", True) == ("session_inconnue", None)
    assert regle_l_appareil(sam.id, session, "hands_free", True) == ("session_inconnue", None)
    assert (
        nombre(fabrique.admin, "select count(*) from public.person_setting where person_id = %s", sam.id) == 0
    )


@pytest.mark.parametrize(
    "appel",
    [
        "select public.mes_preferences(null)",
        "select public.regle_ma_preference(null, 'speak_replies', true)",
        "select public.regle_ma_preference(%(session)s, 'speak_replies', null)",
        "select public.regle_la_preference_de_l_appareil(%(session)s, 'hands_free', null)",
    ],
)
def test_un_appel_incomplet_est_refuse(fabrique: Fabrique, sam: Personne, appel: str) -> None:
    session = fabrique.session(sam.id).id
    with pytest.raises(errors.InvalidParameterValue), connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(sam.id), "role": "authenticated"}),),
        )
        cx.execute(appel, {"session": session})


def test_sans_personne_rien_ne_se_lit_ni_ne_s_ecrit(fabrique: Fabrique, sam: Personne) -> None:
    session = fabrique.session(sam.id).id
    for appel in (
        "select public.mes_preferences(%s)",
        "select public.regle_ma_preference(%s, 'speak_replies', true)",
        "select public.regle_la_preference_de_l_appareil(%s, 'hands_free', true)",
    ):
        with pytest.raises(errors.InvalidAuthorizationSpecification), connecte(DSN_API) as cx:
            cx.execute("set local role authenticated")
            cx.execute(appel, (session,))


@pytest.mark.parametrize(
    "ecriture",
    [
        "insert into public.person_setting (person_id, speak_replies) values (%(sam)s, true)",
        "update public.person_setting set speak_replies = true where person_id = %(sam)s",
        "update public.login_session set hands_free = true where id = %(session)s",
    ],
)
def test_authenticated_n_ecrit_rien_en_direct(fabrique: Fabrique, sam: Personne, ecriture: str) -> None:
    session = fabrique.session(sam.id).id
    with pytest.raises(errors.InsufficientPrivilege), connecte(DSN_API) as cx:
        en_tant_que(cx, sam.id)
        cx.execute(ecriture, {"sam": sam.id, "session": session})


def test_l_effacement_du_compte_emporte_la_preference_meme_si_auth_reste(
    fabrique: Fabrique, sam: Personne
) -> None:
    admin: Admin = fabrique.admin
    regle(sam.id, fabrique.session(sam.id).id, "speak_replies", True)
    with admin.transaction(force_rollback=True):
        en_tant_que(admin, sam.id)
        admin.execute("select public.efface_mes_donnees()")
        admin.execute("reset role")
        assert nombre(admin, "select count(*) from auth.users where id = %s", sam.id) == 1
        assert nombre(admin, "select count(*) from public.person_setting where person_id = %s", sam.id) == 0


@pytest.mark.parametrize(("fonction", "cle"), [(regle, "speak_replies"), (regle_l_appareil, "hands_free")])
async def test_une_ecriture_pendant_l_effacement_attend_puis_ne_recree_rien(
    fabrique: Fabrique, sam: Personne, fonction: Any, cle: str
) -> None:
    session = fabrique.session(sam.id).id

    def efface(a: Admin) -> None:
        en_tant_que(a, sam.id)
        a.execute("select public.efface_mes_donnees()")

    async def ecrit() -> tuple[Any, ...]:
        return await asyncio.to_thread(fonction, sam.id, session, cle, True)

    assert await course(fabrique.admin, efface, ecrit, "preference", dsn_de_a=DSN_ADMIN) == (
        "session_inconnue",
        None,
    )
    assert (
        nombre(fabrique.admin, "select count(*) from public.person_setting where person_id = %s", sam.id) == 0
    )


def test_une_personne_partie_regle_encore_ses_preferences(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    admin: Admin = fabrique.admin
    with admin.transaction():
        en_tant_que(admin, graine.a.id)
        assert admin.execute("select issue from public.quitte_le_foyer()").fetchone() == ("ok",)
    session = fabrique.session(graine.a.id).id
    assert regle(graine.a.id, session, "speak_replies", True) == ("ok", True)
    assert regle_l_appareil(graine.a.id, session, "hands_free", True) == ("ok", True)
    assert preferences(graine.a.id, session) == (True, True)
