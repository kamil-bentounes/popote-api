"""0.4ter F3a : la ligne de départ et ce qui l'entoure (migration 0184), contre la base locale.

`account_departure` garde 30 jours une personne partie du foyer : la date d'effacement, la copie de ses
données (`account_departure_archive`). Elle entre encore (code, clé), et son effacement emporte tout.
`quitte_le_foyer`, qui pose la ligne, est F3b : ici la ligne est posée en direct. Données inventées.
"""

from datetime import datetime
from secrets import token_bytes
from uuid import UUID

import psycopg
import psycopg.errors
import pytest
from _fabrique import Fabrique, Personne
from _suppression import nombre

pytestmark = pytest.mark.integration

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
