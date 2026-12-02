"""Les abonnements push en base (0179) : rattachés à la session, bornés, jamais repris sans preuve."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_API, connecte
from _fabrique import Fabrique, Personne
from psycopg import errors

pytestmark = pytest.mark.integration

ENREGISTRE = "select * from public.enregistre_mon_abonnement_push(%s, %s, %s, %s)"
LISTE = "select id, session_id, created_at, browser, os from public.mes_abonnements_push(%s, %s, %s)"
RETIRE = "select public.retire_mon_abonnement_push(%s)"
LOT = "Z" * 87
AUTH = "A" * 22


def adresse(n: int | str = 1) -> str:
    return f"https://push.example.test/send/{n}-{uuid4().hex}"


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


def enregistre(
    personne: Personne,
    session: UUID,
    point: str | None = None,
    cles: tuple[str, str] = (LOT, AUTH),
) -> tuple[UUID | None, str]:
    (identifiant, etat), *reste = comme(
        personne.id, ENREGISTRE, point or adresse(), cles[0], cles[1], session
    )
    assert not reste
    return identifiant, etat


def lignes(fabrique: Fabrique, personne: Personne) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select id, session_id, endpoint from public.push_subscription where person_id = %s", (personne.id,)
    ).fetchall()


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def test_enregistrer_cree_puis_remet_a_jour_la_meme_adresse(fabrique: Fabrique, sam: Personne) -> None:
    session, autre = fabrique.session(sam.id), fabrique.session(sam.id)
    point = adresse()
    premier, etat = enregistre(sam, session.id, point)
    assert (etat, premier is not None) == ("cree", True)
    meme_session, _ = enregistre(sam, session.id, point, ("Y" * 87, "B" * 22))
    nouvelle_session, _ = enregistre(sam, autre.id, point)
    assert meme_session == nouvelle_session == premier
    assert [(ligne[0], ligne[1]) for ligne in lignes(fabrique, sam)] == [(premier, autre.id)]
    assert fabrique.admin.execute(
        "select p256dh, auth from public.push_subscription where id = %s", (premier,)
    ).fetchone() == (LOT, AUTH)


def test_une_adresse_reprise_avec_le_meme_triplet_change_de_main(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    point = adresse()
    ancien, _ = enregistre(sam, fabrique.session(sam.id).id, point)
    nouveau, etat = enregistre(lea, fabrique.session(lea.id).id, point)
    assert (etat, nouveau != ancien) == ("cree", True)
    assert lignes(fabrique, sam) == []
    assert [ligne[0] for ligne in lignes(fabrique, lea)] == [nouveau]


def test_une_adresse_demandee_avec_d_autres_cles_est_un_conflit_qui_ne_supprime_rien(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    point = adresse()
    ancien, _ = enregistre(sam, fabrique.session(sam.id).id, point)
    assert enregistre(lea, fabrique.session(lea.id).id, point, ("Y" * 87, AUTH)) == (None, "conflit")
    assert enregistre(lea, fabrique.session(lea.id).id, point, (LOT, "B" * 22)) == (None, "conflit")
    assert [ligne[0] for ligne in lignes(fabrique, sam)] == [ancien]
    assert lignes(fabrique, lea) == []


def test_le_sixieme_abonnement_est_refuse_et_le_cinquieme_passe(fabrique: Fabrique, sam: Personne) -> None:
    for _ in range(5):
        assert enregistre(sam, fabrique.session(sam.id).id)[1] == "cree"
    assert enregistre(sam, fabrique.session(sam.id).id) == (None, "limite")
    assert len(lignes(fabrique, sam)) == 5


def test_a_cinq_on_ne_reprend_pas_l_adresse_d_un_autre_et_on_ne_lui_supprime_rien(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    for _ in range(5):
        enregistre(sam, fabrique.session(sam.id).id)
    point = adresse()
    celle_de_lea, _ = enregistre(lea, fabrique.session(lea.id).id, point)
    assert enregistre(sam, fabrique.session(sam.id).id, point) == (None, "limite")
    assert [ligne[0] for ligne in lignes(fabrique, lea)] == [celle_de_lea]
    assert len(lignes(fabrique, sam)) == 5


def test_une_session_n_a_qu_un_abonnement_et_une_autre_adresse_le_remplace(
    fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    premier, _ = enregistre(sam, session.id)
    second, _ = enregistre(sam, session.id)
    assert second != premier
    assert [ligne[0] for ligne in lignes(fabrique, sam)] == [second]


def test_a_cinq_la_session_remplace_son_propre_abonnement(fabrique: Fabrique, sam: Personne) -> None:
    sessions = [fabrique.session(sam.id) for _ in range(5)]
    for session in sessions:
        enregistre(sam, session.id)
    assert enregistre(sam, sessions[0].id)[1] == "cree"
    assert len(lignes(fabrique, sam)) == 5


def test_une_session_fermee_echue_ou_d_un_autre_n_enregistre_pas(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    echue, absolue = fabrique.session(sam.id), fabrique.session(sam.id)
    fabrique.admin.execute(
        "update public.login_session set created_at = now() - interval '3 days',"
        " last_seen_at = now() - interval '3 days',"
        " expires_at = now() - interval '1 day' where id = %s",
        (echue.id,),
    )
    fabrique.admin.execute(
        "update public.login_session set created_at = now() - interval '3 days',"
        " last_seen_at = now() - interval '3 days',"
        " absolute_expires_at = now() - interval '1 day', expires_at = now() - interval '1 day'"
        " where id = %s",
        (absolue.id,),
    )
    for session in (fabrique.session(sam.id, revoquee=True), echue, absolue, fabrique.session(lea.id)):
        assert enregistre(sam, session.id) == (None, "session_inconnue")
    assert enregistre(sam, uuid4()) == (None, "session_inconnue")
    assert lignes(fabrique, sam) == []


@pytest.mark.parametrize(
    "fermeture",
    [
        "select public.ferme_un_appareil(%(s)s, null)",
        "select public.ferme_les_autres_appareils(%(autre)s)",
        "select private.ferme_les_autres_sessions(%(p)s, %(autre)s, now())",
        "select public.efface_mes_donnees()",
        "update public.login_session set revoked_at = now() where id = %(s)s",
    ],
)
def test_toute_fermeture_de_session_retire_son_abonnement(
    fabrique: Fabrique, sam: Personne, fermeture: str
) -> None:
    session, autre = fabrique.session(sam.id), fabrique.session(sam.id)
    enregistre(sam, session.id)
    restant, _ = enregistre(sam, autre.id)
    parametres = {"s": session.id, "autre": autre.id, "p": sam.id}
    if fermeture.startswith("select public"):
        with connecte(DSN_API) as cx:
            cx.execute("set local role authenticated")
            cx.execute(
                "select set_config('request.jwt.claims', %s, true)",
                (json.dumps({"sub": str(sam.id), "role": "authenticated"}),),
            )
            cx.execute(fermeture, parametres)  # type: ignore[arg-type]
            cx.commit()
    else:
        fabrique.admin.execute(fermeture, parametres)  # type: ignore[arg-type]
    attendu = [] if "efface_mes_donnees" in fermeture else [restant]
    assert [ligne[0] for ligne in lignes(fabrique, sam)] == attendu


def test_la_liste_ne_montre_que_les_miens_du_plus_recent_au_plus_ancien_sans_trou(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    enregistre(lea, fabrique.session(lea.id).id)
    cree = [enregistre(sam, fabrique.session(sam.id).id)[0] for _ in range(4)]
    for rang, identifiant in enumerate(cree):
        fabrique.admin.execute(
            "update public.push_subscription set created_at = '2026-11-01 10:00:00+00'::timestamptz"
            " + make_interval(mins => %s) where id = %s",
            (rang if rang < 2 else 0, identifiant),
        )
    page, suite = comme(sam.id, LISTE, 3, None, None), None
    assert len(page) == 3
    dernier = page[-1]
    suite = comme(sam.id, LISTE, 3, dernier[2], dernier[0])
    vus = [ligne[0] for ligne in page + suite]
    attendu = [
        ligne[0]
        for ligne in fabrique.admin.execute(
            "select id from public.push_subscription where person_id = %s order by created_at desc, id desc",
            (sam.id,),
        ).fetchall()
    ]
    assert vus == attendu
    assert sorted(vus) == sorted(cree)


def test_un_curseur_a_moitie_nul_ou_une_page_trop_grande_est_refuse(
    fabrique: Fabrique, sam: Personne
) -> None:
    for parametres in (
        (20, None, uuid4()),
        (20, "2026-11-01 10:00:00+00", None),
        (0, None, None),
        (102, None, None),
    ):
        with pytest.raises(errors.InvalidParameterValue):
            comme(sam.id, LISTE, *parametres)


def test_retirer_son_abonnement_dit_vrai_pour_le_sien_et_faux_pour_un_autre_ou_un_inconnu(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    le_sien, _ = enregistre(sam, fabrique.session(sam.id).id)
    celui_de_lea, _ = enregistre(lea, fabrique.session(lea.id).id)
    assert comme(sam.id, RETIRE, celui_de_lea) == [(False,)]
    assert comme(sam.id, RETIRE, uuid4()) == [(False,)]
    assert comme(sam.id, RETIRE, le_sien) == [(True,)]
    assert [ligne[0] for ligne in lignes(fabrique, lea)] == [celui_de_lea]


@pytest.mark.parametrize(
    ("point", "cle", "auth"),
    [
        ("http://push.example.test/x" + "y" * 20, LOT, AUTH),
        ("https://push.example.test", LOT, AUTH),
        ("https://u@push.example.test/" + "y" * 20, LOT, AUTH),
        ("https://push.example.test/" + "y" * 2100, LOT, AUTH),
        (None, "court", AUTH),
        (None, LOT[:-1] + "+", AUTH),
        (None, LOT, AUTH[:-1]),
        (None, LOT, AUTH + "="),
    ],
)
def test_une_adresse_ou_des_cles_mal_formees_sont_refusees(
    fabrique: Fabrique, sam: Personne, point: str | None, cle: str, auth: str
) -> None:
    session = fabrique.session(sam.id)
    with pytest.raises((errors.CheckViolation, errors.InvalidParameterValue)):
        comme(sam.id, ENREGISTRE, point or adresse(), cle, auth, session.id)
    assert lignes(fabrique, sam) == []


def test_la_surface_est_fermee_et_les_fonctions_sont_a_authenticated_seul(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    droits = admin.execute(
        "select r, has_table_privilege(r, 'public.push_subscription', 'select,insert,update,delete')"
        " from unnest(array['anon','authenticated','service_role','popote_api','popote_internal']) r"
    ).fetchall()
    assert all(not accorde for _, accorde in droits)
    assert admin.execute(
        "select relrowsecurity, relforcerowsecurity from pg_class"
        " where oid = 'public.push_subscription'::regclass"
    ).fetchone() == (True, True)
    for fonction in (
        "public.enregistre_mon_abonnement_push(text, text, text, uuid)",
        "public.mes_abonnements_push(integer, timestamptz, uuid)",
        "public.retire_mon_abonnement_push(uuid)",
    ):
        acces = admin.execute(
            "select r, has_function_privilege(r, %s, 'execute')"
            " from unnest(array['anon','authenticated','service_role','popote_api','public']) r",
            (fonction,),
        ).fetchall()
        assert dict(acces) == {
            "anon": False, "authenticated": True, "service_role": False, "popote_api": False, "public": False,
        }  # fmt: skip


def test_les_unicites_de_la_table_existent(fabrique: Fabrique) -> None:
    colonnes = {
        tuple(ligne[0])
        for ligne in fabrique.admin.execute(
            "select array_agg(a.attname order by a.attname) from pg_constraint c"
            " join pg_attribute a on a.attrelid = c.conrelid and a.attnum = any(c.conkey)"
            " where c.conrelid = 'public.push_subscription'::regclass"
            " and c.contype in ('u', 'p') group by c.oid"
        ).fetchall()
    }
    assert {("id", "person_id"), ("session_id",), ("endpoint_sha256",)} <= colonnes


def test_la_suppression_du_compte_emporte_les_abonnements(fabrique: Fabrique) -> None:
    personne = fabrique.personne(fabrique.foyer())
    enregistre(personne, fabrique.session(personne.id).id)
    fabrique.admin.execute("delete from auth.users where id = %s", (personne.id,))
    assert fabrique.admin.execute(
        "select count(*) from public.push_subscription where person_id = %s", (personne.id,)
    ).fetchone() == (0,)


def test_des_inscriptions_simultanees_ne_depassent_jamais_cinq_et_ne_doublent_jamais_une_adresse(
    fabrique: Fabrique, sam: Personne
) -> None:
    for _ in range(3):
        enregistre(sam, fabrique.session(sam.id).id)
    sessions = [fabrique.session(sam.id).id for _ in range(6)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        etats = [etat for _, etat in pool.map(lambda s: enregistre(sam, s), sessions)]
    assert sorted(etats) == ["cree", "cree", "limite", "limite", "limite", "limite"]
    assert len(lignes(fabrique, sam)) == 5

    point = adresse()
    autres = [fabrique.session(sam.id).id for _ in range(3)]
    fabrique.admin.execute("delete from public.push_subscription where person_id = %s", (sam.id,))
    with ThreadPoolExecutor(max_workers=3) as pool:
        resultats = list(pool.map(lambda s: enregistre(sam, s, point), autres))
    assert all(etat == "cree" for _, etat in resultats)
    assert len(lignes(fabrique, sam)) == 1


def test_une_fermeture_de_session_qui_arrive_pendant_l_enregistrement_ne_laisse_aucun_abonnement(
    fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    with connecte(DSN_API) as fermeture:
        fermeture.execute("set local role authenticated")
        fermeture.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(sam.id), "role": "authenticated"}),),
        )
        fermeture.execute("select public.ferme_un_appareil(%s, null)", (session.id,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            tentative = pool.submit(enregistre, sam, session.id)
            time.sleep(0.4)
            fermeture.commit()
            assert tentative.result(timeout=10) == (None, "session_inconnue")
    assert lignes(fabrique, sam) == []


def test_des_cles_nulles_ne_contournent_pas_la_preuve_de_possession(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    point = adresse()
    ancien, _ = enregistre(sam, fabrique.session(sam.id).id, point)
    session = fabrique.session(lea.id)
    for cles in ((None, AUTH), (LOT, None), (None, None)):
        assert comme(lea.id, ENREGISTRE, point, cles[0], cles[1], session.id) == [(None, "conflit")]
    assert [ligne[0] for ligne in lignes(fabrique, sam)] == [ancien]
