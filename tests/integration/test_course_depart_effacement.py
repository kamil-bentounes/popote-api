"""0.4ter F8a : l'effacement quotidien face aux gestes simultanés (S6), par le harnais de `_course.py`.

A (`service_role`, le rôle de la route interne) agit sans valider ; B attend le verrou de la personne sans
avoir rien écrit ; A valide ; on lit le sort de B. L'Edge Function `accept-invite` insère un profil en
`service_role` : B le fait de même. Le drapeau d'effacement est armé le temps de chaque test. Données
inventées.
"""

from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

import psycopg
import psycopg.errors
import pytest
from _connexions import DSN_INTERNAL
from _course import course
from _fabrique import Fabrique
from _suppression import nombre
from test_departs_sql import INSERE_LE_PROFIL, a_une_ligne_de_depart, drapeau, partie, rappels  # noqa: F401  # `drapeau` : fixture reprise
from test_quitter_le_foyer_sql import evenements

from popote_api.infra.db import Base

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("drapeau")]

Ligne = tuple[object, ...]


def en_service(requete: str, *parametres: object) -> Callable[[psycopg.Connection[Ligne]], None]:
    def joue(a: psycopg.Connection[Ligne]) -> None:
        a.execute("set local role service_role")
        a.execute(requete, parametres)

    return joue


async def par_le_service(base: Base, requete: str, *parametres: object) -> object:
    async with base.service() as curseur:
        await curseur.execute(requete, parametres)
        ligne = await curseur.fetchone() if curseur.description else None
    return None if ligne is None else next(iter(ligne.values()))


def inscrite(admin: psycopg.Connection[Ligne], personne: UUID) -> bool:
    return nombre(admin, "select count(*) from public.compte_a_supprimer where person_id = %s", personne) == 1


async def test_un_profil_cree_pendant_l_effacement_est_refuse(base: Base, fabrique: Fabrique) -> None:
    admin = fabrique.admin
    personne = partie(fabrique, -timedelta(minutes=1))
    foyer = fabrique.foyer()
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState):
        await course(
            admin,
            en_service("select public.efface_un_compte_expire(%s)", personne),
            lambda: par_le_service(base, INSERE_LE_PROFIL, personne, foyer),
            "insert into public.user_profile",
            dsn_de_a=DSN_INTERNAL,
        )
    assert nombre(admin, "select count(*) from public.user_profile where id = %s", personne) == 0
    assert inscrite(admin, personne)


async def test_un_compte_revenu_pendant_l_effacement_reste(base: Base, fabrique: Fabrique) -> None:
    admin = fabrique.admin
    personne = partie(fabrique, -timedelta(minutes=1))
    issue = await course(
        admin,
        en_service(INSERE_LE_PROFIL, personne, fabrique.foyer()),
        lambda: par_le_service(base, "select public.efface_un_compte_expire(%s)", personne),
        "efface_un_compte_expire",
        dsn_de_a=DSN_INTERNAL,
    )
    assert issue == "aucun_depart"
    assert not a_une_ligne_de_depart(admin, personne)
    assert not inscrite(admin, personne)
    assert evenements(admin, "depart_efface", personne) == 0


async def test_deux_effacements_en_meme_temps_un_seul_efface(base: Base, fabrique: Fabrique) -> None:
    admin = fabrique.admin
    personne = partie(fabrique, -timedelta(minutes=1))
    issue = await course(
        admin,
        en_service("select public.efface_un_compte_expire(%s)", personne),
        lambda: par_le_service(base, "select public.efface_un_compte_expire(%s)", personne),
        "efface_un_compte_expire",
        dsn_de_a=DSN_INTERNAL,
    )
    assert issue == "aucun_depart"
    assert evenements(admin, "depart_efface", personne) == 1
    assert evenements(admin, "compte_supprime", personne) == 1


async def test_deux_rappels_en_meme_temps_un_seul_mail(base: Base, fabrique: Fabrique) -> None:
    admin = fabrique.admin
    personne = partie(fabrique, timedelta(days=6))
    fait = await course(
        admin,
        en_service("select public.met_en_file_le_rappel_de_depart(%s)", personne),
        lambda: par_le_service(base, "select public.met_en_file_le_rappel_de_depart(%s)", personne),
        "met_en_file_le_rappel_de_depart",
        dsn_de_a=DSN_INTERNAL,
    )
    assert fait is False
    assert len(rappels(admin, personne)) == 1
    assert evenements(admin, "rappel_depart_envoye", personne) == 1
