"""0.4ter F3b : le départ du foyer face aux gestes simultanés (S6), par le harnais de `_course.py`.

A (la connexion de `course`) quitte le foyer sans valider ; B attend un verrou sans avoir rien écrit ; A
valide ; on lit le sort de B. Données inventées.
"""

from collections.abc import Callable
from secrets import token_bytes
from uuid import UUID, uuid4

import psycopg
import psycopg.errors
import pytest
from _course import course
from _fabrique import Fabrique, Personne
from _liens import octets
from _suppression import en_tant_que, nombre
from test_accepte_invitation_base import Acceptation
from test_suppression_acces import OUVRE

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]


def depart_de(personne: UUID) -> Callable[[psycopg.Connection[Ligne]], None]:
    def joue(a: psycopg.Connection[Ligne]) -> None:
        en_tant_que(a, personne)
        a.execute("select public.quitte_le_foyer()")

    return joue


async def issue_du_depart(base: Base, personne: UUID) -> str:
    async with base.personne(personne) as curseur:
        await curseur.execute("select issue from public.quitte_le_foyer()")
        ligne = await curseur.fetchone()
    assert ligne is not None
    return str(ligne["issue"])


def foyer_a_deux(fabrique: Fabrique) -> tuple[Personne, Personne]:
    foyer = fabrique.foyer()
    return fabrique.personne(foyer), fabrique.personne(foyer)


def departs(admin: psycopg.Connection[Ligne], *personnes: UUID) -> int:
    return nombre(
        admin, "select count(*) from public.account_departure where person_id = any(%s)", list(personnes)
    )


async def test_deux_departs_en_meme_temps_un_seul_part(base: Base, fabrique: Fabrique) -> None:
    admin = fabrique.admin
    a, b = foyer_a_deux(fabrique)
    issue = await course(admin, depart_de(a.id), lambda: issue_du_depart(base, b.id), "quitte_le_foyer")
    assert issue == "seule_dans_le_foyer"
    assert departs(admin, a.id, b.id) == 1
    assert nombre(admin, "select count(*) from public.user_profile where id = %s", b.id) == 1


async def test_la_meme_personne_deux_fois_ne_part_qu_une_fois(base: Base, fabrique: Fabrique) -> None:
    admin = fabrique.admin
    a, _ = foyer_a_deux(fabrique)
    issue = await course(admin, depart_de(a.id), lambda: issue_du_depart(base, a.id), "quitte_le_foyer")
    assert issue == "aucun_foyer"
    assert departs(admin, a.id) == 1
    assert (
        nombre(
            admin,
            "select count(*) from public.security_event where kind = 'foyer_quitte' and person_id = %s",
            a.id,
        )
        == 1
    )


async def test_un_lien_cree_pendant_le_depart_de_l_hote_n_existe_pas(base: Base, fabrique: Fabrique) -> None:
    admin = fabrique.admin
    hote, _ = foyer_a_deux(fabrique)
    adresse = f"{uuid4().hex[:12]}@test.local"

    async def creation() -> str:
        try:
            async with base.personne(hote.id) as curseur:
                await curseur.execute(
                    "select etat from public.cree_invitation_par_mail(%s, 'Camille', %s)",
                    (token_bytes(32), adresse),
                )
                ligne = await curseur.fetchone()
        except psycopg.errors.ForeignKeyViolation:
            return "refusee"  # le profil a disparu entre la lecture du foyer et l'insertion du lien
        assert ligne is not None
        return str(ligne["etat"])

    assert await course(admin, depart_de(hote.id), creation, "cree_invitation_par_mail") in {
        "aucun_foyer",
        "refusee",
    }
    assert nombre(admin, "select count(*) from public.invite_link where invited_email = %s", adresse) == 0


async def test_un_lien_de_l_hote_accepte_pendant_son_depart_est_revoque(
    base: Base, fabrique: Fabrique
) -> None:
    """Sans attendre, l'acceptation lirait un foyer plein ; elle attend le départ et voit le lien révoqué."""
    admin = fabrique.admin
    hote, _ = foyer_a_deux(fabrique)
    accord = Acceptation(fabrique, hote)
    invitee = accord.compte()

    async def acceptation() -> str:
        async with base.service() as curseur:
            await curseur.execute(
                "select etat from public.accepte_invitation(%s, %s, null, %s, 'autre', 'autre', null, null,"
                " null, null, false)",
                (accord.lien.empreinte, invitee, octets()),
            )
            ligne = await curseur.fetchone()
        assert ligne is not None
        return str(ligne["etat"])

    try:
        assert await course(admin, depart_de(hote.id), acceptation, "accepte_invitation") == "revoquee"
        assert nombre(admin, "select count(*) from public.user_profile where id = %s", invitee) == 0
    finally:
        accord.nettoie()


async def test_une_connexion_par_code_en_vol_attend_puis_reussit(base: Base, fabrique: Fabrique) -> None:
    """Elle garde son compte : la session s'ouvre, sans accès au foyer."""
    admin = fabrique.admin
    partante, _ = foyer_a_deux(fabrique)
    cle_de_compte, empreinte, code = token_bytes(32), token_bytes(32), uuid4()
    admin.execute(
        "insert into public.login_code (id, account_key, person_id, code_hash) values (%s, %s, %s, %s)",
        (code, cle_de_compte, partante.id, empreinte),
    )

    async def connexion() -> tuple[object, ...]:
        async with base.connexion() as curseur:
            await curseur.execute(
                OUVRE, (code, cle_de_compte, empreinte, token_bytes(32), "chrome", "linux", None, None)
            )
            ligne = await curseur.fetchone()
        assert ligne is not None
        return ligne["ouverte"], ligne["personne"]

    assert await course(admin, depart_de(partante.id), connexion, "ouvre_une_session_par_code") == (
        True,
        partante.id,
    )
    assert departs(admin, partante.id) == 1
