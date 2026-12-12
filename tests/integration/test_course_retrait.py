"""0.4ter F5 : le retrait d'un membre face aux gestes simultanés, par le harnais de `_course.py`.

A tient son geste sans valider ; B attend un verrou sans avoir rien écrit ; A valide ; on lit le sort de B.
Aucune session ni aucun code de la personne retirée ne survit au retrait. Données inventées.
"""

import asyncio
from collections.abc import Callable
from secrets import token_bytes
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _course import attend_un_verrou, course
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre
from test_course_depart import depart_de, issue_du_depart
from test_suppression_acces import OUVRE

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]


def retrait_par(
    responsable: UUID, empreinte: bytes, membre: UUID
) -> Callable[[psycopg.Connection[Ligne]], None]:
    def joue(a: psycopg.Connection[Ligne]) -> None:
        en_tant_que(a, responsable)
        a.execute("select public.retire_un_membre(%s, %s)", (empreinte, membre))

    return joue


async def issue_du_retrait(base: Base, responsable: UUID, empreinte: bytes, membre: UUID) -> str:
    async with base.personne(responsable) as curseur:
        await curseur.execute("select issue from public.retire_un_membre(%s, %s)", (empreinte, membre))
        ligne = await curseur.fetchone()
    assert ligne is not None
    return str(ligne["issue"])


@pytest.fixture
def duo(fabrique: Fabrique) -> tuple[Personne, Personne]:
    """Le responsable (le premier profil du foyer), puis le membre."""
    foyer = fabrique.foyer()
    return fabrique.personne(foyer), fabrique.personne(foyer)


@pytest.fixture
def cookie_du_responsable(fabrique: Fabrique, duo: tuple[Personne, Personne]) -> bytes:
    """L'empreinte d'une session du responsable, preuve fraîche : posée avant la course."""
    return fabrique.session(duo[0].id).empreinte


def profils(admin: psycopg.Connection[Ligne], *personnes: UUID) -> list[tuple[object, ...]]:
    return admin.execute(
        "select id, role from public.user_profile where id = any(%s) order by id", (list(personnes),)
    ).fetchall()


async def test_une_connexion_par_code_en_vol_attend_le_retrait_puis_est_refusee(
    base: Base, fabrique: Fabrique, duo: tuple[Personne, Personne], cookie_du_responsable: bytes
) -> None:
    admin = fabrique.admin
    responsable, membre = duo
    cle_de_compte, empreinte, code = token_bytes(32), token_bytes(32), uuid4()
    admin.execute(
        "insert into public.login_code (id, account_key, person_id, code_hash) values (%s, %s, %s, %s)",
        (code, cle_de_compte, membre.id, empreinte),
    )

    async def connexion() -> object:
        async with base.connexion() as curseur:
            await curseur.execute(
                OUVRE, (code, cle_de_compte, empreinte, token_bytes(32), "chrome", "linux", None, None)
            )
            ligne = await curseur.fetchone()
        assert ligne is not None
        return ligne["ouverte"]

    ouverte = await course(
        admin,
        retrait_par(responsable.id, cookie_du_responsable, membre.id),
        connexion,
        "ouvre_une_session_par_code",
    )
    assert ouverte is False
    assert nombre(admin, "select count(*) from public.login_session where person_id = %s", membre.id) == 0


async def test_une_connexion_par_cle_en_vol_attend_le_retrait_et_ouvre_une_session_sans_foyer(
    base: Base, fabrique: Fabrique, duo: tuple[Personne, Personne], cookie_du_responsable: bytes
) -> None:
    """Elle garde ses clés 30 jours : la session s'ouvre après le retrait, et ne mène à aucun foyer."""
    admin = fabrique.admin
    responsable, membre = duo
    cle = fabrique.cle(membre.id)

    async def connexion() -> object:
        async with base.connexion() as curseur:
            await curseur.execute(
                "select session from public.ouvre_une_session_par_cle(%s, 0, 0, false, true, %s)",
                (cle, token_bytes(32)),
            )
            ligne = await curseur.fetchone()
        assert ligne is not None
        return ligne["session"]

    session = await course(
        admin,
        retrait_par(responsable.id, cookie_du_responsable, membre.id),
        connexion,
        "ouvre_une_session_par_cle",
    )
    assert admin.execute(
        "select s.revoked_at is null, s.created_at >= d.left_at, exists(select 1 from public.user_profile p"
        " where p.id = s.person_id) from public.login_session s"
        " join public.account_departure d on d.person_id = s.person_id where s.id = %s",
        (session,),
    ).fetchone() == (True, True, False)


async def test_une_session_ouverte_juste_avant_le_retrait_est_fermee_avec_les_autres(
    base: Base, fabrique: Fabrique, duo: tuple[Personne, Personne], cookie_du_responsable: bytes
) -> None:
    admin = fabrique.admin
    responsable, membre = duo
    with connecte(DSN_ADMIN) as a:
        # A joue l'ouverture d'une session : le verrou de la personne, puis la session.
        a.execute("select private.verrouille_la_personne(%s)", (membre.id,))
        ligne = a.execute(
            "insert into public.login_session (token_hash, person_id, expires_at, absolute_expires_at,"
            " opened_with) values (%s, %s, now() + interval '30 days', now() + interval '90 days', 'code')"
            " returning id",
            (token_bytes(32), membre.id),
        ).fetchone()
        assert ligne is not None
        tache = asyncio.create_task(issue_du_retrait(base, responsable.id, cookie_du_responsable, membre.id))
        try:
            await attend_un_verrou(admin, "retire_un_membre", a.info.backend_pid)
        except BaseException:
            tache.cancel()
            a.rollback()
            await asyncio.gather(tache, return_exceptions=True)
            raise
        a.commit()
        assert await tache == "ok"
    assert admin.execute(
        "select revoked_at is not null from public.login_session where id = %s", (ligne[0],)
    ).fetchone() == (True,)


async def test_le_membre_qui_part_pendant_le_retrait_n_est_plus_introuvable_qu_une_fois(
    base: Base, fabrique: Fabrique, duo: tuple[Personne, Personne], cookie_du_responsable: bytes
) -> None:
    admin = fabrique.admin
    responsable, membre = duo
    issue = await course(
        admin,
        depart_de(membre.id),
        lambda: issue_du_retrait(base, responsable.id, cookie_du_responsable, membre.id),
        "retire_un_membre",
    )
    assert issue == "membre_introuvable"
    assert profils(admin, responsable.id, membre.id) == [(responsable.id, "owner")]
    assert admin.execute(
        "select left_reason from public.account_departure where person_id = %s", (membre.id,)
    ).fetchall() == [("left",)]


async def test_le_membre_retire_qui_voulait_partir_n_a_plus_de_foyer(
    base: Base, fabrique: Fabrique, duo: tuple[Personne, Personne], cookie_du_responsable: bytes
) -> None:
    admin = fabrique.admin
    responsable, membre = duo
    issue = await course(
        admin,
        retrait_par(responsable.id, cookie_du_responsable, membre.id),
        lambda: issue_du_depart(base, membre.id),
        "quitte_le_foyer",
    )
    assert issue == "aucun_foyer"
    assert admin.execute(
        "select left_reason from public.account_departure where person_id = %s", (membre.id,)
    ).fetchall() == [("removed",)]


async def test_le_responsable_parti_sur_un_autre_appareil_ne_retire_plus_personne(
    base: Base, fabrique: Fabrique, duo: tuple[Personne, Personne], cookie_du_responsable: bytes
) -> None:
    admin = fabrique.admin
    responsable, membre = duo
    issue = await course(
        admin,
        depart_de(responsable.id),
        lambda: issue_du_retrait(base, responsable.id, cookie_du_responsable, membre.id),
        "retire_un_membre",
    )
    assert issue == "aucun_foyer"
    assert profils(admin, responsable.id, membre.id) == [(membre.id, "owner")]
