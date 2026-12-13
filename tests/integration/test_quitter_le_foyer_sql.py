"""0.4ter F3 : quitter le foyer, la base (migrations 0184 et 0185), contre la base locale.

`account_departure` garde 30 jours une personne partie du foyer : la date d'effacement, la copie de ses
données (`account_departure_archive`). Elle entre encore (code, clé), et son effacement emporte tout (F3a :
la ligne y est posée en direct). `quitte_le_foyer()` pose la ligne en un appel, `ma_sortie()` la relit, et un
profil recréé l'efface (F3b). Données inventées.
"""

import time
from datetime import datetime, timedelta
from secrets import token_bytes
from typing import Any
from uuid import UUID, uuid4

import psycopg
import psycopg.errors
import pytest
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre, seme_foyer
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_export_de_la_personne import MARQUES_A, seme_les_donnees_de, seme_trois_ans

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("lit l'état de ses mails, qu'une passe parallèle enverrait"),
]

Ligne = tuple[object, ...]
# Deux semaines avant le passage à l'heure d'hiver du 25/10/2026 : 30 jours à Paris font 721 heures.
AVANT_LE_CHANGEMENT_D_HEURE = datetime.fromisoformat("2026-10-10T12:00:00+02:00")


def pose_un_depart(
    admin: psycopg.Connection[Ligne],
    personne: UUID,
    *,
    restant: UUID | None = None,
    raison: str = "left",
    retiree_par: UUID | None = None,
    duree: str = "720 hours",
    le: datetime | None = None,
) -> None:
    """Un départ, par défaut à l'instant de la base."""
    admin.execute(
        "insert into public.account_departure (person_id, first_name, left_at, scheduled_deletion_at,"
        " other_member_id, left_reason, removed_by)"
        " select %(p)s, 'Alix', t, t + %(d)s::interval, %(r)s, %(raison)s, %(par)s"
        "   from coalesce(%(t)s::timestamptz, now()) t",
        {
            "p": personne,
            "t": le,
            "d": duree,
            "r": restant,
            "raison": raison,
            "par": retiree_par,
        },
    )


def archive(admin: psycopg.Connection[Ligne], personne: UUID, section: str = "revenu") -> None:
    admin.execute(
        "insert into public.account_departure_archive (person_id, section, seq, payload)"
        " values (%s, %s, 1, '{\"net_mensuel_cents\": 412301}')",
        (personne, section),
    )


def lignes_de(admin: psycopg.Connection[Ligne], personne: UUID) -> tuple[int, int]:
    return (
        nombre(admin, "select count(*) from public.account_departure where person_id = %s", personne),
        nombre(admin, "select count(*) from public.account_departure_archive where person_id = %s", personne),
    )


def idempotence(admin: psycopg.Connection[Ligne], personne: UUID) -> None:
    admin.execute(
        "insert into public.idempotency_key (person_id, key, method, path, fingerprint, status, body)"
        " values (%s, 'cle-un', 'POST', '/api/v1/x', %s, 201, '\\x00')",
        (personne, "0" * 64),
    )


def comptes_supprimes(admin: psycopg.Connection[Ligne], personne: UUID) -> int:
    return nombre(
        admin,
        "select count(*) from public.security_event where kind = 'compte_supprime' and person_id = %s",
        personne,
    )


@pytest.fixture
def partie(fabrique: Fabrique) -> UUID:
    """Une personne partie : un compte Auth sans profil, et sa ligne de départ."""
    personne = fabrique.compte()
    pose_un_depart(fabrique.admin, personne)
    return personne


class TestLaLigneDeDepart:
    def test_l_effacement_tombe_720_heures_apres_le_depart_meme_au_changement_d_heure(
        self, fabrique: Fabrique
    ) -> None:
        admin = fabrique.admin
        personne = fabrique.compte()
        with pytest.raises(psycopg.errors.CheckViolation), admin.transaction():
            admin.execute("set local timezone = 'Europe/Paris'")
            pose_un_depart(admin, personne, duree="30 days", le=AVANT_LE_CHANGEMENT_D_HEURE)
        with admin.transaction():
            admin.execute("set local timezone = 'Europe/Paris'")
            pose_un_depart(admin, personne, le=AVANT_LE_CHANGEMENT_D_HEURE)
            admin.execute(
                "update public.account_departure set reminder_queued_at = now() where person_id = %s",
                (personne,),
            )
        ecart = admin.execute(
            "select scheduled_deletion_at - left_at from public.account_departure where person_id = %s",
            (personne,),
        ).fetchone()
        assert ecart is not None and ecart[0].total_seconds() == 720 * 3600

    def test_seule_une_personne_retiree_porte_qui_l_a_retiree(self, fabrique: Fabrique) -> None:
        foyer = fabrique.foyer()
        responsable = fabrique.personne(foyer)
        with pytest.raises(psycopg.errors.CheckViolation), fabrique.admin.transaction():
            pose_un_depart(fabrique.admin, fabrique.compte(), retiree_par=responsable.id)
        with pytest.raises(psycopg.errors.CheckViolation), fabrique.admin.transaction():
            pose_un_depart(fabrique.admin, fabrique.compte(), raison="parti")
        pose_un_depart(fabrique.admin, fabrique.compte(), raison="removed", retiree_par=responsable.id)

    def test_la_personne_restee_qui_s_en_va_laisse_la_ligne_sans_elle(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        foyer = fabrique.foyer()
        restante = fabrique.personne(foyer)
        partie = fabrique.compte()
        pose_un_depart(admin, partie, restant=restante.id, raison="removed", retiree_par=restante.id)
        admin.execute("delete from public.user_profile where id = %s", (restante.id,))
        ligne = admin.execute(
            "select other_member_id, removed_by from public.account_departure where person_id = %s", (partie,)
        ).fetchone()
        assert ligne == (None, None)

    def test_la_copie_part_avec_la_ligne_et_la_ligne_avec_le_compte_auth(
        self, fabrique: Fabrique, partie: UUID
    ) -> None:
        admin = fabrique.admin
        archive(admin, partie)
        admin.execute("delete from public.account_departure where person_id = %s", (partie,))
        assert lignes_de(admin, partie) == (0, 0)
        pose_un_depart(admin, partie)
        archive(admin, partie)
        admin.execute("delete from auth.users where id = %s", (partie,))
        assert lignes_de(admin, partie) == (0, 0)

    def test_pas_de_copie_sans_ligne_de_depart(self, fabrique: Fabrique) -> None:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            archive(fabrique.admin, fabrique.compte())


class TestUnePersonnePartieEntre:
    def test_une_personne_partie_entre(self, fabrique: Fabrique, partie: UUID) -> None:
        assert fabrique.admin.execute("select private.personne_peut_entrer(%s)", (partie,)).fetchone() == (
            True,
        )

    def test_un_compte_sans_profil_ni_depart_n_entre_pas(self, fabrique: Fabrique) -> None:
        compte = fabrique.compte()
        assert fabrique.admin.execute("select private.personne_peut_entrer(%s)", (compte,)).fetchone() == (
            False,
        )

    def test_une_personne_partie_et_bannie_n_entre_pas(self, fabrique: Fabrique, partie: UUID) -> None:
        admin = fabrique.admin
        admin.execute(
            "update auth.users set banned_until = now() + interval '1 day' where id = %s", (partie,)
        )
        assert admin.execute("select private.personne_peut_entrer(%s)", (partie,)).fetchone() == (False,)

    def test_une_personne_partie_dont_le_compte_est_a_supprimer_n_entre_pas(
        self, fabrique: Fabrique, partie: UUID
    ) -> None:
        admin = fabrique.admin
        admin.execute("insert into public.compte_a_supprimer (person_id) values (%s)", (partie,))
        assert admin.execute("select private.personne_peut_entrer(%s)", (partie,)).fetchone() == (False,)

    def test_une_personne_partie_n_entre_plus_apres_l_echeance(self, fabrique: Fabrique) -> None:
        """Si la tâche quotidienne prend du retard, l'échéance promise tient quand même."""
        admin = fabrique.admin
        en_retard = fabrique.compte()
        pose_un_depart(admin, en_retard, le=AVANT_LE_CHANGEMENT_D_HEURE)
        assert admin.execute("select private.personne_peut_entrer(%s)", (en_retard,)).fetchone() == (False,)


class TestLIdempotenceSansProfil:
    def test_une_personne_partie_garde_ses_reponses_rejouables(
        self, fabrique: Fabrique, partie: UUID
    ) -> None:
        idempotence(fabrique.admin, partie)
        assert (
            nombre(fabrique.admin, "select count(*) from public.idempotency_key where person_id = %s", partie)
            == 1
        )

    def test_ses_reponses_partent_avec_le_compte_auth(self, fabrique: Fabrique, partie: UUID) -> None:
        admin = fabrique.admin
        idempotence(admin, partie)
        admin.execute("delete from auth.users where id = %s", (partie,))
        assert nombre(admin, "select count(*) from public.idempotency_key where person_id = %s", partie) == 0

    def test_une_cle_pour_un_inconnu_est_refusee(self, fabrique: Fabrique) -> None:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            idempotence(fabrique.admin, UUID(int=1))


class TestLEffacementDUnePersonnePartie:
    def test_tout_part_et_le_compte_supprime_est_journalise_une_fois(
        self, fabrique: Fabrique, partie: UUID
    ) -> None:
        admin = fabrique.admin
        archive(admin, partie)
        idempotence(admin, partie)
        fabrique.session(partie)
        admin.execute(
            "insert into public.login_code (account_key, person_id, code_hash) values (%s, %s, %s)",
            (token_bytes(32), partie, token_bytes(32)),
        )
        for _ in range(2):
            admin.execute("select private.efface_le_compte(%s, false)", (partie,))
        assert lignes_de(admin, partie) == (0, 0)
        restantes = admin.execute(
            "select (select count(*) from public.idempotency_key where person_id = %(p)s),"
            " (select count(*) from public.login_session where person_id = %(p)s),"
            " (select count(*) from public.login_code where person_id = %(p)s),"
            " (select count(*) from public.compte_a_supprimer where person_id = %(p)s)",
            {"p": partie},
        ).fetchone()
        assert restantes == (0, 0, 0, 1)
        assert comptes_supprimes(admin, partie) == 1

    def test_par_efface_mes_donnees(self, fabrique: Fabrique, partie: UUID) -> None:
        """Le chemin de `DELETE /me` : une personne sans foyer efface son compte, la copie part."""
        admin = fabrique.admin
        archive(admin, partie)
        with admin.transaction():
            admin.execute("set local role authenticated")
            admin.execute(
                "select set_config('request.jwt.claims', json_build_object('sub', %s::text)::text, true)",
                (partie,),
            )
            admin.execute("select public.efface_mes_donnees()")
        assert lignes_de(admin, partie) == (0, 0)
        assert (
            nombre(admin, "select count(*) from public.compte_a_supprimer where person_id = %s", partie) == 1
        )

    def test_un_membre_present_efface_son_compte_comme_avant(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        membre: Personne = fabrique.personne(fabrique.foyer())
        admin.execute("select private.sort_du_foyer(%s)", (membre.id,))
        admin.execute("select private.efface_le_compte(%s, true)", (membre.id,))
        assert comptes_supprimes(admin, membre.id) == 1


# ── F3b : quitter le foyer ────────────────────────────────────────────────────────────────────────


def quitte(admin: psycopg.Connection[Ligne], personne: UUID) -> dict[str, Any]:
    with admin.transaction(), admin.cursor(row_factory=dict_row) as curseur:
        en_tant_que(admin, personne)
        ligne = curseur.execute("select * from public.quitte_le_foyer()").fetchone()
    assert ligne is not None
    return ligne


def ma_sortie(admin: psycopg.Connection[Ligne], personne: UUID) -> list[dict[str, Any]]:
    with admin.transaction(), admin.cursor(row_factory=dict_row) as curseur:
        en_tant_que(admin, personne)
        return curseur.execute("select * from public.ma_sortie()").fetchall()


def prenom(admin: psycopg.Connection[Ligne], personne: UUID) -> str:
    ligne = admin.execute(
        "select display_name from public.user_profile where id = %s", (personne,)
    ).fetchone()
    assert ligne is not None
    return str(ligne[0])


def evenements(admin: psycopg.Connection[Ligne], genre: str, personne: UUID) -> int:
    return nombre(
        admin,
        "select count(*) from public.security_event where kind = %s and person_id = %s",
        genre,
        personne,
    )


def a_un_profil(admin: psycopg.Connection[Ligne], personne: UUID) -> bool:
    return nombre(admin, "select count(*) from public.user_profile where id = %s", personne) == 1


def creation_de_foyer(admin: psycopg.Connection[Ligne], *, ouverte: bool) -> None:
    admin.execute(
        "insert into public.instance_setting (key, value) values ('allow_household_creation', %s)"
        " on conflict (key) do update set value = excluded.value",
        (Jsonb({"enabled": ouverte}),),
    )


@pytest.fixture
def duo(fabrique: Fabrique) -> tuple[Personne, Personne]:
    """Le responsable (le premier profil du foyer), puis le membre."""
    foyer = fabrique.foyer()
    return fabrique.personne(foyer), fabrique.personne(foyer)


class TestQuitterLeFoyer:
    def test_un_membre_part_et_son_compte_est_garde_trente_jours(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        son_prenom = prenom(admin, membre.id)
        issue = quitte(admin, membre.id)
        assert (issue["issue"], issue["restant_id"], issue["partant_first_name"], issue["etait_owner"]) == (
            "ok",
            responsable.id,
            son_prenom,
            False,
        )
        assert issue["scheduled_deletion_at"] - issue["left_at"] == timedelta(hours=720)
        ligne = admin.execute(
            "select first_name, left_at, scheduled_deletion_at, other_member_id, left_reason, removed_by,"
            " reminder_queued_at from public.account_departure where person_id = %s",
            (membre.id,),
        ).fetchone()
        assert ligne == (
            son_prenom,
            issue["left_at"],
            issue["scheduled_deletion_at"],
            responsable.id,
            "left",
            None,
            None,
        )
        assert not a_un_profil(admin, membre.id)
        assert lignes_de(admin, membre.id)[1] > 0, "la copie de ses données est rangée"
        assert evenements(admin, "foyer_quitte", membre.id) == 1
        assert admin.execute("select private.personne_peut_entrer(%s)", (membre.id,)).fetchone() == (True,)

    def test_elle_reste_connectee_seules_ses_reponses_rejouables_partent(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        _, membre = duo
        session = fabrique.session(membre.id)
        cle = fabrique.cle(membre.id)
        admin.execute(
            "insert into public.login_code (account_key, person_id, code_hash) values (%s, %s, %s)",
            (token_bytes(32), membre.id, token_bytes(32)),
        )
        idempotence(admin, membre.id)
        quitte(admin, membre.id)
        assert admin.execute(
            "select (select revoked_at from public.login_session where id = %(s)s),"
            " (select count(*) from public.webauthn_credential where id = %(c)s),"
            " (select count(*) from public.login_code where person_id = %(p)s),"
            " (select count(*) from public.idempotency_key where person_id = %(p)s)",
            {"s": session.id, "c": cle, "p": membre.id},
        ).fetchone() == (None, 1, 1, 0)

    def test_le_responsable_qui_part_passe_la_main(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        issue = quitte(admin, responsable.id)
        assert (issue["issue"], issue["restant_id"], issue["etait_owner"]) == ("ok", membre.id, True)
        assert admin.execute(
            "select role from public.user_profile where id = %s", (membre.id,)
        ).fetchone() == ("owner",)
        assert evenements(admin, "role_transfere", membre.id) == 1

    def test_seule_dans_le_foyer_rien_ne_change(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        seule = fabrique.personne(fabrique.foyer())
        issue = quitte(admin, seule.id)
        assert issue == {
            "issue": "seule_dans_le_foyer",
            "scheduled_deletion_at": None,
            "left_at": None,
            "restant_id": None,
            "partant_first_name": None,
            "etait_owner": None,
        }
        assert a_un_profil(admin, seule.id)
        assert lignes_de(admin, seule.id) == (0, 0)
        assert nombre(admin, "select count(*) from public.security_event where person_id = %s", seule.id) == 0

    def test_sans_profil_aucun_foyer(self, fabrique: Fabrique, partie: UUID) -> None:
        assert quitte(fabrique.admin, partie)["issue"] == "aucun_foyer"
        assert quitte(fabrique.admin, fabrique.compte())["issue"] == "aucun_foyer"

    def test_sans_identite_refusee(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
            admin.execute("set local role authenticated")
            admin.execute("select * from public.quitte_le_foyer()")

    def test_le_mail_du_depart_est_mis_en_file_pour_la_personne_restee(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        son_prenom = prenom(admin, membre.id)
        issue = quitte(admin, membre.id)
        assert admin.execute(
            "select person_id, concerned_persons, params, deadline_at, state from public.mail_outbox"
            " where kind = 'depart_de_l_autre' and %s = any(concerned_persons)",
            (membre.id,),
        ).fetchall() == [
            (
                responsable.id,
                [membre.id],
                {"prenom_parti": son_prenom},
                issue["left_at"] + timedelta(days=7),
                "queued",
            )
        ]

    def test_ses_liens_en_attente_sont_revoques_sans_prenom_ni_adresse(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        _, membre = duo
        lien = admin.execute(
            "insert into public.invite_link (household_id, created_by, token_hash, invited_email,"
            " invited_first_name) values (%s, %s, %s, 'camille@test.local', 'Camille') returning id",
            (membre.foyer_id, membre.id, token_bytes(32)),
        ).fetchone()
        assert lien is not None
        quitte(admin, membre.id)
        assert admin.execute(
            "select revoked_at is not null, invited_email, invited_first_name from public.invite_link"
            " where id = %s",
            (lien[0],),
        ).fetchone() == (True, None, None)

    def test_la_copie_porte_ses_revenus_et_rien_de_l_autre(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        graine = seme_foyer(fabrique, a_deux=True)
        assert graine.b is not None
        admin.execute(
            "update public.revenu set net_mensuel_cents = 512345 where user_profile_id = %s", (graine.b.id,)
        )
        prenom_de_b = prenom(admin, graine.b.id)
        quitte(admin, graine.a.id)
        revenus = admin.execute(
            "select payload ->> 'net_mensuel_cents' from public.account_departure_archive"
            " where person_id = %s and section = 'revenu'",
            (graine.a.id,),
        ).fetchall()
        assert revenus == [("400000",)]
        copie = admin.execute(
            "select string_agg(payload::text, '') from public.account_departure_archive where person_id = %s",
            (graine.a.id,),
        ).fetchone()
        assert copie is not None
        for trace_de_b in (str(graine.b.id), prenom_de_b, "512345"):
            assert trace_de_b not in str(copie[0])

    def test_une_erreur_au_milieu_annule_tout(self, fabrique: Fabrique) -> None:
        """La panne frappe la mise en file du mail, après la sortie du foyer : rien n'en reste."""
        admin = fabrique.admin
        graine = seme_foyer(fabrique, a_deux=True)
        charges = nombre(admin, "select count(*) from public.charge where household_id = %s", graine.foyer_id)
        with admin.transaction(force_rollback=True):
            admin.execute(
                "create function public.panne_injectee() returns trigger language plpgsql"
                " as $$ begin raise exception 'panne injectée'; end $$"
            )
            admin.execute(
                "create trigger panne_injectee before insert on public.mail_outbox"
                " for each row execute function public.panne_injectee()"
            )
            with pytest.raises(psycopg.errors.RaiseException):
                quitte(admin, graine.a.id)
            assert a_un_profil(admin, graine.a.id)
            assert lignes_de(admin, graine.a.id) == (0, 0)
            assert (
                nombre(admin, "select count(*) from public.charge where household_id = %s", graine.foyer_id)
                == charges
            )
            assert evenements(admin, "foyer_quitte", graine.a.id) == 0

    def test_le_depart_d_un_foyer_de_trois_ans_prend_moins_de_quinze_secondes(
        self, fabrique: Fabrique
    ) -> None:
        admin = fabrique.admin
        _, a, _ = seme_trois_ans(fabrique)
        debut = time.perf_counter()
        assert quitte(admin, a.id)["issue"] == "ok"
        duree = time.perf_counter() - debut
        assert lignes_de(admin, a.id)[1] > 8_000
        assert duree < 15, f"départ en {duree:.2f} s"


class TestLAuteureDUneRecette:
    """La recette reste au foyer, sans auteure (`on delete set null`) : la garde du propriétaire ne bloque
    plus la sortie d'un profil (avant 0185, le départ et l'effacement d'une auteure échouaient)."""

    @pytest.mark.parametrize(
        "geste", ["select public.quitte_le_foyer()", "select public.efface_mes_donnees()"]
    )
    def test_elle_part_et_sa_recette_reste_au_foyer(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne], geste: str
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        recette = fabrique.recette(responsable.foyer_id, auteur=membre.id)
        with admin.transaction():
            en_tant_que(admin, membre.id)
            admin.execute(geste)
        assert admin.execute(
            "select owner_household_id, created_by from public.recipe where id = %s", (recette,)
        ).fetchone() == (responsable.foyer_id, None)

    def test_un_membre_ne_retire_pas_l_auteure_d_une_recette_du_catalogue(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        """L'auteure est d'un autre foyer : la RLS la cache au membre, l'exception ne vaut pas pour autant."""
        admin = fabrique.admin
        _, membre = duo
        ailleurs = fabrique.personne(fabrique.foyer())
        recette = uuid4()
        admin.execute(
            "insert into public.recipe (id, owner_household_id, origin, visibility, title, created_by)"
            " values (%s, null, 'importee', 'publique', 'Catalogue signé', %s)",
            (recette, ailleurs.id),
        )
        try:
            with pytest.raises(psycopg.errors.CheckViolation), admin.transaction():
                en_tant_que(admin, membre.id)
                admin.execute("update public.recipe set created_by = null where id = %s", (recette,))
        finally:
            admin.execute("delete from public.recipe where id = %s", (recette,))


class TestMaSortie:
    def test_elle_lit_sa_sortie_et_le_prenom_de_la_personne_restee(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        issue = quitte(admin, membre.id)
        assert ma_sortie(admin, membre.id) == [
            {
                "left_at": issue["left_at"],
                "scheduled_deletion_at": issue["scheduled_deletion_at"],
                "left_reason": "left",
                "other_first_name": prenom(admin, responsable.id),
            }
        ]

    def test_le_prenom_de_la_personne_restee_disparait_avec_elle(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        responsable, membre = duo
        quitte(admin, membre.id)
        admin.execute("delete from public.user_profile where id = %s", (responsable.id,))
        assert [ligne["other_first_name"] for ligne in ma_sortie(admin, membre.id)] == [None]

    def test_une_personne_dans_un_foyer_n_a_pas_de_sortie(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        assert ma_sortie(fabrique.admin, duo[0].id) == []


class TestLeRetourDansUnFoyer:
    def test_un_profil_recree_efface_la_ligne_et_la_copie(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        _, membre = duo
        quitte(admin, membre.id)
        admin.execute(
            "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'De retour')",
            (membre.id, fabrique.foyer()),
        )
        assert lignes_de(admin, membre.id) == (0, 0)

    def test_creer_un_foyer_est_ferme_a_la_personne_partie(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        admin = fabrique.admin
        _, membre = duo
        quitte(admin, membre.id)
        with admin.transaction(force_rollback=True):
            creation_de_foyer(admin, ouverte=False)
            with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
                en_tant_que(admin, membre.id)
                admin.execute("select public.create_household('Le sien')")
        assert lignes_de(admin, membre.id)[0] == 1

    def test_quand_la_creation_est_ouverte_le_foyer_cree_efface_aussi_la_ligne(
        self, fabrique: Fabrique, duo: tuple[Personne, Personne]
    ) -> None:
        """Ce cas à part ne prouve que le chemin : le déclencheur de retour vaut pour `create_household`."""
        admin = fabrique.admin
        _, membre = duo
        quitte(admin, membre.id)
        with admin.transaction(force_rollback=True):
            creation_de_foyer(admin, ouverte=True)
            with admin.transaction():
                en_tant_que(admin, membre.id)
                admin.execute("select public.create_household('Le sien')")
            admin.execute("reset role")
            assert lignes_de(admin, membre.id) == (0, 0)

    def test_revenue_ailleurs_elle_ne_touche_plus_ses_versements_de_l_ancien_foyer(
        self, fabrique: Fabrique
    ) -> None:
        """Ses versements restent à l'ancien foyer, à son identifiant (C4) : ni effacés, ni modifiés depuis le
        nouveau."""
        admin = fabrique.admin
        graine = seme_foyer(fabrique, a_deux=True)
        seme_les_donnees_de(fabrique, graine.foyer_id, graine.a, MARQUES_A, 1)
        quitte(admin, graine.a.id)
        admin.execute(
            "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Ailleurs')",
            (graine.a.id, fabrique.foyer()),
        )
        versements = (
            "select count(*), sum(montant_cents) from public.versement_epargne where user_profile_id = %s"
        )
        avant = admin.execute(versements, (graine.a.id,)).fetchone()
        assert avant is not None and avant[0] > 0
        with admin.transaction():
            en_tant_que(admin, graine.a.id)
            assert admin.execute("delete from public.versement_epargne").rowcount == 0
            assert admin.execute("update public.versement_epargne set montant_cents = 1").rowcount == 0
        assert admin.execute(versements, (graine.a.id,)).fetchone() == avant
