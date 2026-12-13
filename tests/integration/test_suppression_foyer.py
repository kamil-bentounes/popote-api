"""0.4ter F6 : supprimer son compte laisse le foyer à la personne qui reste et la prévient (migration 0251).

`efface_mes_donnees_avec_bilan()` a les verrous et les effets de `efface_mes_donnees()` (T14a, S14), rend le
bilan sans adresse et met en file le mail « départ de l'autre » pour la personne restée. Ce mail ne cite
personne (`concerned_persons` vide) : la personne qui part n'a plus de compte pour l'y retrouver. Données
inventées.
"""

# ruff: noqa: F811, F401

import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import psycopg.errors
import pytest
from _connexions import DSN_ADMIN
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre
from psycopg.rows import dict_row
from test_quitter_le_foyer_sql import duo, idempotence, lignes_de, quitte
from test_suppression_compte import nettoie_evenements

pytestmark = [pytest.mark.integration, pytest.mark.serie("compte toute la file des mails")]

Ligne = tuple[object, ...]


@pytest.fixture(autouse=True)
def journal_propre(fabrique: Fabrique) -> Iterator[None]:
    """`compte_supprime` s'écrit sans personne : retiré avant et après, comme dans T14a."""
    nettoie_evenements(fabrique.admin)
    yield
    nettoie_evenements(fabrique.admin)


def efface(admin: psycopg.Connection[Ligne], personne: UUID) -> dict[str, Any]:
    with admin.transaction(), admin.cursor(row_factory=dict_row) as curseur:
        en_tant_que(admin, personne)
        bilan = curseur.execute(
            "select *, pg_catalog.now() as maintenant from public.efface_mes_donnees_avec_bilan()"
        ).fetchall()
    assert len(bilan) == 1
    return bilan[0]


def prenom(admin: psycopg.Connection[Ligne], personne: UUID) -> str:
    ligne = admin.execute(
        "select display_name from public.user_profile where id = %s", (personne,)
    ).fetchone()
    assert ligne is not None
    return str(ligne[0])


def role(admin: psycopg.Connection[Ligne], personne: UUID) -> str | None:
    ligne = admin.execute("select role from public.user_profile where id = %s", (personne,)).fetchone()
    return None if ligne is None else str(ligne[0])


def mails_a(admin: psycopg.Connection[Ligne], personne: UUID) -> list[tuple[object, ...]]:
    return admin.execute(
        "select kind, concerned_persons, params, deadline_at, state, dedupe_key from public.mail_outbox"
        " where person_id = %s",
        (personne,),
    ).fetchall()


def mails_qui_citent(admin: psycopg.Connection[Ligne], personne: UUID) -> int:
    return nombre(
        admin,
        "select count(*) from public.mail_outbox where person_id = %s or %s = any(concerned_persons)"
        " or dedupe_key like '%%' || %s || '%%'",
        personne,
        personne,
        str(personne),
    )


def assert_avis_de_depart(
    admin: psycopg.Connection[Ligne], restant: UUID, partant: UUID, son_prenom: str, bilan: dict[str, Any]
) -> None:
    ((genre, cites, parametres, echeance, etat, cle),) = mails_a(admin, restant)
    assert (genre, cites, parametres, etat) == (
        "depart_de_l_autre",
        [],
        {"prenom_parti": son_prenom},
        "queued",
    )
    assert isinstance(echeance, datetime)
    assert echeance == bilan["maintenant"] + timedelta(days=7)
    # Rien dans la file ne mène plus à la personne effacée, pas même la clé de dédoublonnage.
    assert str(partant) not in str(cle)
    assert mails_qui_citent(admin, partant) == 0


class TestLeBilan:
    def test_le_responsable_supprime_son_compte_le_membre_devient_responsable_et_est_prevenu(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        son_prenom = prenom(admin, responsable.id)
        bilan = efface(admin, responsable.id)
        assert (bilan["restant_id"], bilan["partant_first_name"], bilan["seule"]) == (
            membre.id,
            son_prenom,
            False,
        )
        assert role(admin, membre.id) == "owner"
        assert role(admin, responsable.id) is None
        assert nombre(admin, "select count(*) from public.household where id = %s", membre.foyer_id) == 1
        assert_avis_de_depart(admin, membre.id, responsable.id, son_prenom, bilan)

    def test_le_membre_supprime_son_compte_le_responsable_reste_et_est_prevenu(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        son_prenom = prenom(admin, membre.id)
        bilan = efface(admin, membre.id)
        assert (bilan["restant_id"], bilan["partant_first_name"], bilan["seule"]) == (
            responsable.id,
            son_prenom,
            False,
        )
        assert role(admin, responsable.id) == "owner"
        assert_avis_de_depart(admin, responsable.id, membre.id, son_prenom, bilan)

    def test_seule_dans_le_foyer_le_foyer_part_sans_mail(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        seule = fabrique.personne(fabrique.foyer())
        son_prenom = prenom(admin, seule.id)
        avant = nombre(admin, "select count(*) from public.mail_outbox")
        bilan = efface(admin, seule.id)
        assert (bilan["restant_id"], bilan["partant_first_name"], bilan["seule"]) == (None, son_prenom, True)
        assert nombre(admin, "select count(*) from public.household where id = %s", seule.foyer_id) == 0
        assert nombre(admin, "select count(*) from public.mail_outbox") == avant

    def test_sans_foyer_la_ligne_de_depart_sa_copie_et_ses_traces_partent_sans_mail(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        quitte(admin, membre.id)
        idempotence(admin, membre.id)
        fabrique.session(membre.id)
        assert lignes_de(admin, membre.id)[0] == 1
        # Le mail de son départ attend encore : il cite son prénom, il part avec ses données.
        assert len(mails_a(admin, responsable.id)) == 1
        bilan = efface(admin, membre.id)
        assert (bilan["restant_id"], bilan["partant_first_name"], bilan["seule"]) == (None, None, None)
        assert lignes_de(admin, membre.id) == (0, 0)
        assert (
            nombre(admin, "select count(*) from public.idempotency_key where person_id = %s", membre.id) == 0
        )
        assert nombre(admin, "select count(*) from public.login_session where person_id = %s", membre.id) == 0
        assert mails_a(admin, responsable.id) == []
        assert (
            nombre(admin, "select count(*) from public.compte_a_supprimer where person_id = %s", membre.id)
            == 1
        )

    def test_une_seconde_suppression_ne_met_rien_en_file(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        efface(admin, membre.id)
        bilan = efface(admin, membre.id)
        assert (bilan["restant_id"], bilan["partant_first_name"], bilan["seule"]) == (None, None, None)
        assert len(mails_a(admin, responsable.id)) == 1

    def test_les_mails_qui_lui_sont_adresses_partent_sans_attendre_auth(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        admin.execute(
            "select private.met_en_file('retrait', %s, array[%s]::uuid[], '{\"prenom_reste\": \"Sam\"}',"
            " 'essai-f6', now() + interval '1 day')",
            (membre.id, responsable.id),
        )
        efface(admin, membre.id)
        assert mails_a(admin, membre.id) == []
        assert nombre(admin, "select count(*) from auth.users where id = %s", membre.id) == 1

    def test_efface_mes_donnees_garde_sa_forme_et_met_aussi_le_mail_en_file(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        forme = admin.execute(
            "select prorettype::regtype::text, has_function_privilege('authenticated', oid, 'execute')"
            " from pg_proc where oid = 'public.efface_mes_donnees()'::regprocedure"
        ).fetchone()
        assert forme == ("void", True)
        with admin.transaction():
            en_tant_que(admin, membre.id)
            admin.execute("select public.efface_mes_donnees()")
        ((genre, *_),) = mails_a(admin, responsable.id)
        assert genre == "depart_de_l_autre"
        assert role(admin, membre.id) is None


class TestLesDroits:
    def test_sans_identite_refusee(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute("set local role authenticated")
            admin.execute("select set_config('request.jwt.claims', '', true)")
            admin.execute("select * from public.efface_mes_donnees_avec_bilan()")

    def test_seul_authenticated_l_execute(self, fabrique: Fabrique) -> None:
        droits = fabrique.admin.execute(
            "select r.rolname from pg_roles r where r.rolname in"
            " ('public', 'anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal')"
            " and has_function_privilege(r.oid, 'public.efface_mes_donnees_avec_bilan()', 'execute')"
        ).fetchall()
        assert droits == [("authenticated",)]


def test_deux_membres_qui_suppriment_en_meme_temps_ne_laissent_ni_foyer_ni_mail(
    fabrique: Fabrique, duo: tuple[Personne, Personne]
) -> None:
    """Le second attend le foyer, se trouve seul et l'emporte ; l'avis que le premier lui avait laissé part
    avec ses données."""
    erreurs: list[BaseException] = []
    barriere = threading.Barrier(2)

    def part(personne: UUID) -> None:
        try:
            with psycopg.connect(DSN_ADMIN, autocommit=True) as connexion:
                connexion.execute("set statement_timeout = '20s'")
                barriere.wait(timeout=10)
                efface(connexion, personne)
        except BaseException as erreur:
            erreurs.append(erreur)

    fils = [threading.Thread(target=part, args=(p.id,)) for p in duo]
    for fil in fils:
        fil.start()
    for fil in fils:
        fil.join(timeout=60)
    assert erreurs == []
    admin = fabrique.admin
    foyer = duo[0].foyer_id
    assert nombre(admin, "select count(*) from public.household where id = %s", foyer) == 0
    for personne in duo:
        assert mails_qui_citent(admin, personne.id) == 0
        assert nombre(admin, "select count(*) from public.user_profile where id = %s", personne.id) == 0
        assert (
            nombre(admin, "select count(*) from public.account_departure where person_id = %s", personne.id)
            == 0
        )
