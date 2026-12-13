"""0.4ter F5 : retirer l'autre personne du foyer, la base (migration 0250), contre la base locale.

`retire_un_membre` fait partir la personne retirée comme un départ (ligne `removed`, copie, liens, réponses
gardées, sortie) et ferme en plus toutes ses sessions et ses codes, dans la même transaction. Réservé au
responsable. Données inventées.
"""

from datetime import timedelta
from secrets import token_bytes
from typing import Any
from uuid import UUID, uuid4

import psycopg
import psycopg.errors
import pytest
from _course import ne_fait_pas_attendre
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre
from psycopg.rows import dict_row
from test_quitter_le_foyer_sql import a_un_profil, evenements, idempotence, lignes_de, ma_sortie, prenom

from popote_api.infra.db import Base

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("lit l'état de ses mails, qu'une passe parallèle enverrait"),
]

Ligne = tuple[object, ...]


def retire(
    fabrique: Fabrique, responsable: UUID, membre: UUID, *, empreinte: bytes | None = None
) -> dict[str, Any]:
    """Sous l'identité du responsable, avec l'empreinte d'une de ses sessions (sans elle : une neuve)."""
    admin = fabrique.admin
    if empreinte is None:
        empreinte = fabrique.session(responsable).empreinte
    with admin.transaction(), admin.cursor(row_factory=dict_row) as curseur:
        en_tant_que(admin, responsable)
        ligne = curseur.execute(
            "select * from public.retire_un_membre(%s, %s)", (empreinte, membre)
        ).fetchone()
    assert ligne is not None
    return ligne


def code_en_attente(admin: psycopg.Connection[Ligne], personne: UUID, *, utilise: bool = False) -> UUID:
    ligne = admin.execute(
        "insert into public.login_code (account_key, person_id, code_hash, used_at)"
        " values (%s, %s, %s, case when %s then now() end) returning id",
        (token_bytes(32), personne, token_bytes(32), utilise),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def session_auth(admin: psycopg.Connection[Ligne], personne: UUID) -> None:
    session = uuid4()
    admin.execute("insert into auth.sessions (id, user_id) values (%s, %s)", (session, personne))
    admin.execute(
        "insert into auth.refresh_tokens (instance_id, token, user_id, session_id)"
        " values ('00000000-0000-0000-0000-000000000000', %s, %s, %s)",
        (uuid4().hex, str(personne), session),
    )


@pytest.fixture
def duo(fabrique: Fabrique) -> tuple[Personne, Personne]:
    """Le responsable (le premier profil du foyer), puis le membre."""
    foyer = fabrique.foyer()
    return fabrique.personne(foyer), fabrique.personne(foyer)


class TestRetirer:
    def test_le_responsable_retire_le_membre_qui_garde_son_compte_trente_jours(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        son_prenom = prenom(admin, membre.id)
        issue = retire(fabrique, responsable.id, membre.id)
        assert issue["issue"] == "ok"
        ligne = admin.execute(
            "select first_name, scheduled_deletion_at - left_at, scheduled_deletion_at, other_member_id,"
            " left_reason, removed_by from public.account_departure where person_id = %s",
            (membre.id,),
        ).fetchone()
        assert ligne == (
            son_prenom,
            timedelta(hours=720),
            issue["scheduled_deletion_at"],
            responsable.id,
            "removed",
            responsable.id,
        )
        assert not a_un_profil(admin, membre.id)
        assert lignes_de(admin, membre.id)[1] > 0, "la copie de ses données est rangée"
        assert evenements(admin, "membre_retire", membre.id) == 1
        assert admin.execute("select private.personne_peut_entrer(%s)", (membre.id,)).fetchone() == (True,)
        sortie = ma_sortie(admin, membre.id)
        assert [(s["left_reason"], s["other_first_name"]) for s in sortie] == [
            ("removed", prenom(admin, responsable.id))
        ]

    def test_toutes_ses_sessions_et_ses_codes_en_attente_sont_fermes_pas_ses_cles(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        sessions = [fabrique.session(membre.id).id, fabrique.session(membre.id).id]
        celle_du_responsable = fabrique.session(responsable.id).id
        en_attente, utilise = (
            code_en_attente(admin, membre.id),
            code_en_attente(admin, membre.id, utilise=True),
        )
        cle = fabrique.cle(membre.id)
        session_auth(admin, membre.id)
        retire(fabrique, responsable.id, membre.id)
        assert admin.execute(
            "select count(*) filter (where revoked_at is null) from public.login_session where id = any(%s)",
            (sessions,),
        ).fetchone() == (0,)
        assert admin.execute(
            "select revoked_at is null from public.login_session where id = %s", (celle_du_responsable,)
        ).fetchone() == (True,)
        assert evenements(admin, "session_fermee", membre.id) == 2
        assert admin.execute(
            "select id, revoked_at is not null from public.login_code where id = any(%s) order by id = %s",
            ([en_attente, utilise], en_attente),
        ).fetchall() == [(utilise, False), (en_attente, True)]
        assert admin.execute(
            "select (select count(*) from auth.sessions where user_id = %(p)s),"
            " (select count(*) from auth.refresh_tokens where user_id = %(p)s::text),"
            " (select count(*) from public.webauthn_credential where id = %(c)s)",
            {"p": membre.id, "c": cle},
        ).fetchone() == (0, 0, 1)

    def test_ses_liens_et_ses_reponses_gardees_partent(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        lien = admin.execute(
            "insert into public.invite_link (household_id, created_by, token_hash, invited_email,"
            " invited_first_name) values (%s, %s, %s, 'camille@test.local', 'Camille') returning id",
            (membre.foyer_id, membre.id, token_bytes(32)),
        ).fetchone()
        assert lien is not None
        idempotence(admin, membre.id)
        retire(fabrique, responsable.id, membre.id)
        assert admin.execute(
            "select revoked_at is not null, invited_email, invited_first_name from public.invite_link"
            " where id = %s",
            (lien[0],),
        ).fetchone() == (True, None, None)
        assert (
            nombre(admin, "select count(*) from public.idempotency_key where person_id = %s", membre.id) == 0
        )

    def test_le_mail_du_retrait_est_mis_en_file_pour_la_personne_retiree(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        retire(fabrique, responsable.id, membre.id)
        assert admin.execute(
            "select m.person_id, m.concerned_persons, m.params, m.deadline_at - d.left_at, m.state"
            " from public.mail_outbox m join public.account_departure d on d.person_id = m.person_id"
            " where m.kind = 'retrait' and m.person_id = %s",
            (membre.id,),
        ).fetchall() == [
            (
                membre.id,
                [responsable.id],
                {"prenom_reste": prenom(admin, responsable.id)},
                timedelta(days=7),
                "queued",
            )
        ]


class TestLesRefus:
    def test_le_membre_ne_retire_pas_le_responsable(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        assert retire(fabrique, membre.id, responsable.id)["issue"] == "reserve_au_responsable"
        assert a_un_profil(admin, responsable.id)
        assert lignes_de(admin, responsable.id) == (0, 0)

    def test_le_responsable_ne_se_retire_pas_lui_meme(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, _ = duo
        assert retire(fabrique, responsable.id, responsable.id)["issue"] == "retrait_de_soi"
        assert a_un_profil(fabrique.admin, responsable.id)

    def test_un_inconnu_et_la_personne_d_un_autre_foyer_sont_introuvables(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, _ = duo
        ailleurs = fabrique.personne(fabrique.foyer())
        assert retire(fabrique, responsable.id, ailleurs.id) == {
            "issue": "membre_introuvable",
            "scheduled_deletion_at": None,
        }
        assert retire(fabrique, responsable.id, uuid4())["issue"] == "membre_introuvable"
        assert a_un_profil(admin, ailleurs.id)
        assert (
            nombre(admin, "select count(*) from public.security_event where person_id = %s", ailleurs.id) == 0
        )

    async def test_la_personne_d_un_autre_foyer_n_est_pas_verrouillee(
        self, base: Base, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, _ = duo
        ailleurs = fabrique.personne(fabrique.foyer())

        empreinte = fabrique.session(responsable.id).empreinte

        async def retrait() -> str:
            async with base.personne(responsable.id) as curseur:
                await curseur.execute(
                    "select issue from public.retire_un_membre(%s, %s)", (empreinte, ailleurs.id)
                )
                ligne = await curseur.fetchone()
            assert ligne is not None
            return str(ligne["issue"])

        def tient_la_personne_d_ailleurs(a: psycopg.Connection[Ligne]) -> None:
            a.execute("select public.verrouille_la_personne(%s)", (ailleurs.id,))

        assert await ne_fait_pas_attendre(tient_la_personne_d_ailleurs, retrait) == "membre_introuvable"

    def test_sans_profil_aucun_foyer(self, fabrique: Fabrique, duo: tuple[Personne, Personne]) -> None:
        assert retire(fabrique, fabrique.compte(), duo[1].id)["issue"] == "aucun_foyer"

    def test_sans_identite_refusee(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute("set local role authenticated")
            admin.execute("select * from public.retire_un_membre(%s, %s)", (token_bytes(32), uuid4()))


class TestLaSessionDuResponsable:
    """Relue en base : appelée sans l'API (`/rest/v1/rpc/`), la fonction exige elle aussi le cookie d'une
    session ouverte du responsable et une preuve de moins de 5 minutes."""

    def test_une_preuve_de_plus_de_cinq_minutes_ne_retire_personne(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        responsable, membre = duo
        vieille = fabrique.session(responsable.id, preuve_il_y_a=timedelta(seconds=301)).empreinte
        assert retire(fabrique, responsable.id, membre.id, empreinte=vieille) == {
            "issue": "preuve_perimee",
            "scheduled_deletion_at": None,
        }
        assert a_un_profil(fabrique.admin, membre.id)

    @pytest.mark.parametrize(
        "session_presentee",
        ["celle du membre", "fermee", "echue", "inconnue"],
    )
    def test_sans_une_session_ouverte_du_responsable_personne_n_est_retire(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne], session_presentee: str
    ) -> None:
        responsable, membre = duo
        empreinte = {
            "celle du membre": lambda: fabrique.session(membre.id).empreinte,
            "fermee": lambda: fabrique.session(responsable.id, revoquee=True).empreinte,
            "echue": lambda: (
                fabrique.session(
                    responsable.id, vue_il_y_a=timedelta(days=2), echeance_dans=timedelta(seconds=-1)
                ).empreinte
            ),
            "inconnue": lambda: token_bytes(32),
        }[session_presentee]()
        assert retire(fabrique, responsable.id, membre.id, empreinte=empreinte)["issue"] == "session_perimee"
        assert a_un_profil(fabrique.admin, membre.id)


def test_seul_authenticated_retire_et_personne_ne_ferme_les_sessions_d_un_autre(fabrique: Fabrique) -> None:
    droits = fabrique.admin.execute(
        "select r, has_function_privilege(r, 'public.retire_un_membre(bytea, uuid)', 'execute'),"
        " has_function_privilege(r, 'private.ferme_toutes_les_sessions_de(uuid)', 'execute')"
        " from unnest(array['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']) r"
    ).fetchall()
    assert droits == [
        ("anon", False, False),
        ("authenticated", True, False),
        ("service_role", False, False),
        ("popote_api", False, False),
        ("popote_internal", False, False),
    ]
