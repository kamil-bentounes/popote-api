"""0.4ter F8a : la tâche quotidienne des départs, la base (migration 0186), contre la base locale.

Une personne partie garde son compte 30 jours (`account_departure`). À J-7, un rappel est mis en file ; à J,
son compte s'efface, si le drapeau `efface_les_departs` est armé. Les fonctions ne s'exécutent qu'en
`service_role` (la route interne de F8b) ; `appelle_les_departs()` est celle de `pg_cron`. Les échéances se
posent en direct, relativement à l'horloge de la base. Données inventées.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from secrets import token_hex
from typing import Any
from uuid import UUID

import psycopg
import psycopg.errors
import pytest
from _fabrique import Fabrique
from _suppression import nombre
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_quitter_le_foyer_sql import evenements, pose_un_depart

from popote_api.security import signature

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("relève les départs et lit les passes de toute la base"),
]

Ligne = tuple[object, ...]
TRENTE_JOURS = timedelta(hours=720)
CHEMIN = "/internal/departures/processing"
INSERE_LE_PROFIL = "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Alix')"


def en_service(admin: psycopg.Connection[Ligne], requete: str, *parametres: object) -> list[dict[str, Any]]:
    """La requête en `service_role`, le rôle que `base.service()` emprunte, dans sa propre transaction. Le
    fuseau n'est pas UTC : rien de ce que les fonctions écrivent ne doit en dépendre."""
    with admin.transaction(), admin.cursor(row_factory=dict_row) as curseur:
        curseur.execute("set local role service_role")
        curseur.execute("set local timezone = 'Europe/Paris'")
        return curseur.execute(requete, parametres).fetchall()


def partie(fabrique: Fabrique, echeance_dans: timedelta) -> UUID:
    """Un compte sans profil dont la ligne de départ arrive à échéance dans `echeance_dans`."""
    personne = fabrique.compte()
    pose_un_depart(fabrique.admin, personne, le=datetime.now(UTC) + echeance_dans - TRENTE_JOURS)
    return personne


def a_traiter(admin: psycopg.Connection[Ligne], limite: int = 100) -> dict[UUID, str]:
    lignes = en_service(admin, "select person_id, action from public.departs_a_traiter(%s)", limite)
    return {ligne["person_id"]: ligne["action"] for ligne in lignes}


def rappelle(admin: psycopg.Connection[Ligne], personne: UUID) -> bool:
    (ligne,) = en_service(admin, "select public.met_en_file_le_rappel_de_depart(%s) as fait", personne)
    return bool(ligne["fait"])


def efface(admin: psycopg.Connection[Ligne], personne: UUID) -> str:
    (ligne,) = en_service(admin, "select public.efface_un_compte_expire(%s) as issue", personne)
    return str(ligne["issue"])


def rappels(admin: psycopg.Connection[Ligne], personne: UUID) -> list[dict[str, Any]]:
    with admin.cursor(row_factory=dict_row) as curseur:
        return curseur.execute(
            "select concerned_persons, params, deadline_at from public.mail_outbox"
            " where kind = 'rappel_d_effacement' and person_id = %s",
            (personne,),
        ).fetchall()


def echeance(admin: psycopg.Connection[Ligne], personne: UUID) -> datetime:
    ligne = admin.execute(
        "select scheduled_deletion_at from public.account_departure where person_id = %s", (personne,)
    ).fetchone()
    assert ligne is not None
    assert isinstance(ligne[0], datetime)
    return ligne[0]


def a_une_ligne_de_depart(admin: psycopg.Connection[Ligne], personne: UUID) -> bool:
    return nombre(admin, "select count(*) from public.account_departure where person_id = %s", personne) == 1


def inscrite(admin: psycopg.Connection[Ligne], personne: UUID) -> bool:
    return nombre(admin, "select count(*) from public.compte_a_supprimer where person_id = %s", personne) == 1


@pytest.fixture
def drapeau(fabrique: Fabrique) -> Iterator[None]:
    """Le drapeau armé le temps du test, désarmé ensuite (sa valeur de migration)."""
    pose = "update public.instance_setting set value = %s where key = 'efface_les_departs'"
    fabrique.admin.execute(pose, (Jsonb({"enabled": True}),))
    try:
        yield
    finally:
        fabrique.admin.execute(pose, (Jsonb({"enabled": False}),))


def test_le_drapeau_est_desarme_a_la_migration(fabrique: Fabrique) -> None:
    ligne = fabrique.admin.execute(
        "select value from public.instance_setting where key = 'efface_les_departs'"
    ).fetchone()
    assert ligne == ({"enabled": False},)


class TestCeQuiEstATraiter:
    def test_a_j_moins_huit_rien(self, fabrique: Fabrique) -> None:
        personne = partie(fabrique, timedelta(days=8))
        assert personne not in a_traiter(fabrique.admin)

    def test_a_j_moins_sept_un_rappel(self, fabrique: Fabrique) -> None:
        personne = partie(fabrique, timedelta(days=7) - timedelta(minutes=1))
        assert a_traiter(fabrique.admin)[personne] == "rappel"

    def test_un_rappel_deja_mis_en_file_n_est_plus_a_traiter(self, fabrique: Fabrique) -> None:
        personne = partie(fabrique, timedelta(days=6))
        assert rappelle(fabrique.admin, personne)
        assert personne not in a_traiter(fabrique.admin)

    def test_un_compte_echu_ne_s_efface_que_drapeau_arme(self, fabrique: Fabrique) -> None:
        personne = partie(fabrique, -timedelta(minutes=1))
        assert personne not in a_traiter(fabrique.admin)

    @pytest.mark.usefixtures("drapeau")
    def test_drapeau_arme_un_compte_echu_est_a_effacer(self, fabrique: Fabrique) -> None:
        personne = partie(fabrique, -timedelta(minutes=1))
        assert a_traiter(fabrique.admin)[personne] == "effacement"

    @pytest.mark.usefixtures("drapeau")
    def test_les_rappels_passent_avant_les_effacements(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        rappel = partie(fabrique, timedelta(days=6))
        echue = partie(fabrique, -timedelta(days=400))  # avant toute autre ligne échue de la base
        lignes = en_service(admin, "select person_id, action from public.departs_a_traiter(100)")
        rangs = {ligne["person_id"]: rang for rang, ligne in enumerate(lignes)}
        assert rangs[rappel] < rangs[echue]
        assert all(ligne["action"] == "rappel" for ligne in lignes[: rangs[rappel]])

    def test_la_fonction_rend_des_identifiants_jamais_une_adresse(self, fabrique: Fabrique) -> None:
        partie(fabrique, timedelta(days=6))
        with fabrique.admin.transaction(), fabrique.admin.cursor() as curseur:
            curseur.execute("set local role service_role")
            curseur.execute("select * from public.departs_a_traiter(1)")
            assert [colonne.name for colonne in curseur.description or []] == ["person_id", "action"]

    @pytest.mark.parametrize("limite", [0, 101, None])
    def test_la_limite_est_bornee(self, fabrique: Fabrique, limite: int | None) -> None:
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            en_service(fabrique.admin, "select * from public.departs_a_traiter(%s)", limite)

    def test_une_personne_revenue_dans_un_foyer_n_est_plus_a_traiter(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, timedelta(days=6))
        admin.execute(INSERE_LE_PROFIL, (personne, fabrique.foyer()))
        assert personne not in a_traiter(admin)


class TestLeRappel:
    def test_a_j_moins_sept_un_rappel_est_mis_en_file(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, timedelta(days=7) - timedelta(minutes=1))
        assert rappelle(admin, personne)
        efface_le = echeance(admin, personne)
        (rappel,) = rappels(admin, personne)
        assert (rappel["concerned_persons"], rappel["deadline_at"]) == ([], efface_le)
        # Écrite en UTC quel que soit le fuseau de la session qui l'a mise en file.
        assert list(rappel["params"]) == ["efface_le"]
        assert rappel["params"]["efface_le"].endswith("+00:00")
        assert datetime.fromisoformat(rappel["params"]["efface_le"]) == efface_le
        ligne = admin.execute(
            "select reminder_queued_at is not null from public.account_departure where person_id = %s",
            (personne,),
        ).fetchone()
        assert ligne == (True,)
        assert evenements(admin, "rappel_depart_envoye", personne) == 1

    def test_le_lendemain_pas_de_second_rappel(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, timedelta(days=6))
        assert rappelle(admin, personne)
        admin.execute(
            "update public.account_departure set left_at = left_at - interval '1 day',"
            " scheduled_deletion_at = scheduled_deletion_at - interval '1 day' where person_id = %s",
            (personne,),
        )
        assert not rappelle(admin, personne)
        assert len(rappels(admin, personne)) == 1
        assert evenements(admin, "rappel_depart_envoye", personne) == 1

    @pytest.mark.parametrize(
        "echeance_dans", [timedelta(days=7, minutes=1), -timedelta(minutes=1)], ids=["j-8", "echu"]
    )
    def test_hors_de_la_semaine_rien(self, fabrique: Fabrique, echeance_dans: timedelta) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, echeance_dans)
        assert not rappelle(admin, personne)
        assert rappels(admin, personne) == []
        assert evenements(admin, "rappel_depart_envoye", personne) == 0

    def test_sans_ligne_de_depart_rien(self, fabrique: Fabrique) -> None:
        personne = fabrique.compte()
        assert not rappelle(fabrique.admin, personne)
        assert rappels(fabrique.admin, personne) == []

    def test_un_second_depart_a_son_propre_rappel(self, fabrique: Fabrique) -> None:
        """Partie, revenue, repartie : la clé du mail porte l'instant du départ, pas la seule personne."""
        admin = fabrique.admin
        personne = partie(fabrique, timedelta(days=6))
        assert rappelle(admin, personne)
        admin.execute("delete from public.account_departure where person_id = %s", (personne,))
        pose_un_depart(admin, personne, le=datetime.now(UTC) + timedelta(days=5) - TRENTE_JOURS)
        assert rappelle(admin, personne)
        assert len(rappels(admin, personne)) == 2

    def test_la_personne_est_obligatoire(self, fabrique: Fabrique) -> None:
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            rappelle(fabrique.admin, None)  # type: ignore[arg-type]

    def test_un_rappel_encore_en_file_ne_part_plus_quand_un_profil_revient(self, fabrique: Fabrique) -> None:
        """Un envoi raté reste en file jusqu'à l'échéance : revenue dans un foyer, elle ne le reçoit plus."""
        admin = fabrique.admin
        personne = partie(fabrique, timedelta(days=6))
        assert rappelle(admin, personne)
        admin.execute(INSERE_LE_PROFIL, (personne, fabrique.foyer()))
        ligne = admin.execute(
            "select state, params from public.mail_outbox"
            " where kind = 'rappel_d_effacement' and person_id = %s",
            (personne,),
        ).fetchone()
        assert ligne == ("dropped", {})


class TestLEffacement:
    def test_drapeau_desarme_rien_ne_s_efface(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, -timedelta(days=1))
        assert efface(admin, personne) == "desarme"
        assert a_une_ligne_de_depart(admin, personne)
        assert not inscrite(admin, personne)

    @pytest.mark.usefixtures("drapeau")
    def test_un_jour_avant_l_echeance_rien_ne_s_efface(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, timedelta(days=1))
        assert efface(admin, personne) == "pas_echu"
        assert a_une_ligne_de_depart(admin, personne)
        assert not inscrite(admin, personne)

    @pytest.mark.usefixtures("drapeau")
    def test_a_l_echeance_tout_l_acces_part_et_la_personne_est_inscrite(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, -timedelta(minutes=1))
        admin.execute(
            "insert into public.account_departure_archive (person_id, section, seq, payload)"
            " values (%s, 'revenu', 1, '{}')",
            (personne,),
        )
        fabrique.session(personne, ouverte_par="cle", ouverte_avec_la_cle=fabrique.cle(personne))
        admin.execute(
            "insert into public.login_code (id, account_key, person_id, code_hash)"
            " values (gen_random_uuid(), %s, %s, %s)",
            (bytes(32), personne, bytes.fromhex(token_hex(32))),
        )
        admin.execute(
            "insert into public.idempotency_key (person_id, key, method, path, fingerprint, status, body)"
            " values (%s, 'cle-un', 'POST', '/api/v1/x', %s, 201, '\\x00')",
            (personne, "0" * 64),
        )
        assert efface(admin, personne) == "efface"
        restantes = admin.execute(
            "select (select count(*) from public.account_departure where person_id = %(p)s),"
            " (select count(*) from public.account_departure_archive where person_id = %(p)s),"
            " (select count(*) from public.login_session where person_id = %(p)s),"
            " (select count(*) from public.login_code where person_id = %(p)s),"
            " (select count(*) from public.webauthn_credential where person_id = %(p)s),"
            " (select count(*) from public.webauthn_user where person_id = %(p)s),"
            " (select count(*) from public.idempotency_key where person_id = %(p)s)",
            {"p": personne},
        ).fetchone()
        assert restantes == (0, 0, 0, 0, 0, 0, 0)
        assert inscrite(admin, personne)
        assert evenements(admin, "depart_efface", personne) == 1
        assert evenements(admin, "compte_supprime", personne) == 1
        # Auth se vide ensuite, par la route (F8b) : le compte est encore là, la ligne d'inscription le dit.
        assert nombre(admin, "select count(*) from auth.users where id = %s", personne) == 1

    @pytest.mark.usefixtures("drapeau")
    def test_le_lendemain_deja_fait_rien_de_plus(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, -timedelta(minutes=1))
        assert efface(admin, personne) == "efface"
        assert efface(admin, personne) == "aucun_depart"
        assert evenements(admin, "depart_efface", personne) == 1
        assert evenements(admin, "compte_supprime", personne) == 1

    @pytest.mark.usefixtures("drapeau")
    def test_une_personne_qui_a_un_profil_ne_s_efface_jamais(self, fabrique: Fabrique) -> None:
        """La ligne de départ tombe quand un profil naît ; posée à côté d'un profil, elle n'efface rien."""
        admin = fabrique.admin
        membre = fabrique.personne(fabrique.foyer())
        pose_un_depart(admin, membre.id, le=datetime.now(UTC) - TRENTE_JOURS - timedelta(days=1))
        assert efface(admin, membre.id) == "aucun_depart"
        assert not inscrite(admin, membre.id)
        assert nombre(admin, "select count(*) from public.user_profile where id = %s", membre.id) == 1

    @pytest.mark.usefixtures("drapeau")
    def test_la_personne_est_obligatoire(self, fabrique: Fabrique) -> None:
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            efface(fabrique.admin, None)  # type: ignore[arg-type]


class TestLEtat:
    def etat(self, admin: psycopg.Connection[Ligne]) -> dict[str, Any]:
        (ligne,) = en_service(admin, "select * from public.etat_des_departs()")
        return ligne

    def test_chaque_compte_ajoute_un_au_bon_compteur(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        avant = self.etat(admin)
        partie(fabrique, timedelta(days=6))
        partie(fabrique, timedelta(days=20))
        partie(fabrique, -timedelta(days=2))
        apres = self.etat(admin)
        assert apres["efface_arme"] is False
        assert apres["a_rappeler"] - avant["a_rappeler"] == 1
        assert apres["echus"] - avant["echus"] == 1
        assert apres["a_vider"] == avant["a_vider"]

    @pytest.mark.usefixtures("drapeau")
    def test_un_compte_efface_passe_des_echus_aux_comptes_a_vider(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        personne = partie(fabrique, -timedelta(days=2))
        avant = self.etat(admin)
        assert avant["efface_arme"] is True
        assert efface(admin, personne) == "efface"
        apres = self.etat(admin)
        assert apres["echus"] - avant["echus"] == -1
        assert apres["a_vider"] - avant["a_vider"] == 1


class TestLAppelQuotidien:
    def test_la_signature_calculee_en_sql_est_celle_de_l_api(self, fabrique: Fabrique) -> None:
        secret = token_hex(32)
        ligne = fabrique.admin.execute(
            "select private.signe_interne('POST', %s, convert_to('{}', 'utf8'), %s, 1700000000)",
            (CHEMIN, secret),
        ).fetchone()
        assert ligne == (signature.signe(secret.encode(), "POST", CHEMIN.encode(), b"{}", 1_700_000_000),)

    def test_sans_secret_au_coffre_l_appel_n_a_pas_lieu_et_le_dit(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        with admin.transaction(force_rollback=True):
            admin.execute(
                "delete from vault.secrets where name in ('popote_api_url', 'popote_internal_secret')"
            )
            admin.execute("select public.appelle_les_departs()")
            derniere = admin.execute(
                "select outcome, request_id from public.depart_passe order by id desc limit 1"
            ).fetchone()
        assert derniere == ("sans_secret", None)

    def test_une_erreur_de_l_appel_est_notee_avec_son_code_sans_lever(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        with admin.transaction(force_rollback=True):
            admin.execute(
                "delete from vault.secrets where name in ('popote_api_url', 'popote_internal_secret')"
            )
            admin.execute("select vault.create_secret('pas une adresse', 'popote_api_url')")
            admin.execute("select vault.create_secret(%s, 'popote_internal_secret')", (token_hex(32),))
            admin.execute("select public.appelle_les_departs()")
            derniere = admin.execute(
                "select outcome, request_id, error_code from public.depart_passe order by id desc limit 1"
            ).fetchone()
        assert derniere == ("erreur", None, "XX000")

    def test_l_appel_porte_le_corps_signe_que_l_api_accepte(self, fabrique: Fabrique) -> None:
        """La requête reste dans la file de `pg_net`, annulée avec la transaction : rien ne part."""
        admin = fabrique.admin
        secret = token_hex(32)
        with admin.transaction(force_rollback=True):
            admin.execute(
                "delete from vault.secrets where name in ('popote_api_url', 'popote_internal_secret')"
            )
            admin.execute("select vault.create_secret('http://127.0.0.1:9/', 'popote_api_url')")
            admin.execute("select vault.create_secret(%s, 'popote_internal_secret')", (secret,))
            admin.execute("select public.appelle_les_departs()")
            passe = admin.execute(
                "select outcome, request_id from public.depart_passe order by id desc limit 1"
            ).fetchone()
            assert passe is not None
            requete = admin.execute(
                "select method::text, url, headers, body from net.http_request_queue where id = %s",
                (passe[1],),
            ).fetchone()
        assert passe[0] == "appelee"
        assert requete is not None
        methode, url, en_tetes, corps = requete
        assert (methode, url, corps) == ("POST", "http://127.0.0.1:9" + CHEMIN, b"{}")
        assert isinstance(en_tetes, dict)
        assert en_tetes["Content-Type"] == "application/json"
        lu = signature.lit_l_en_tete(en_tetes[signature.EN_TETE], datetime.now(UTC).timestamp())
        signature.verifie([secret.encode()], lu, "POST", CHEMIN.encode(), corps)

    def test_le_releve_note_la_reponse_d_un_appel_precedent(self, fabrique: Fabrique) -> None:
        """`pg_net` ne garde ses réponses que 6 heures : un second job les relève après l'appel."""
        admin = fabrique.admin
        with admin.transaction(force_rollback=True):
            requete = admin.execute(
                "insert into net._http_response (id, status_code, timed_out, created)"
                " values ((select coalesce(max(id), 0) + 1000000 from net._http_response), 503, false,"
                " now() + interval '2 seconds') returning id, created"
            ).fetchone()
            assert requete is not None
            passe = admin.execute(
                "insert into public.depart_passe (outcome, request_id) values ('appelee', %s) returning id",
                (requete[0],),
            ).fetchone()
            assert passe is not None
            admin.execute("select private.releve_les_departs()")
            releve = admin.execute(
                "select response_status, responded_at from public.depart_passe where id = %s", (passe[0],)
            ).fetchone()
        assert releve == (503, requete[1])

    def test_les_passes_de_plus_de_120_jours_s_effacent(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        with admin.transaction(force_rollback=True):
            vieille = admin.execute(
                "insert into public.depart_passe (called_at, outcome)"
                " values (now() - interval '121 days', 'sans_secret') returning id"
            ).fetchone()
            assert vieille is not None
            admin.execute("select public.appelle_les_departs()")
            restantes = nombre(admin, "select count(*) from public.depart_passe where id = %s", vieille[0])
        assert restantes == 0

    @pytest.mark.parametrize(
        ("job", "quand", "commande"),
        [
            ("departs-quotidiens", "11 4 * * *", "select public.appelle_les_departs()"),
            ("departs-releve", "41 4 * * *", "select private.releve_les_departs()"),
        ],
    )
    def test_les_deux_jobs_sont_planifies(
        self, fabrique: Fabrique, job: str, quand: str, commande: str
    ) -> None:
        ligne = fabrique.admin.execute(
            "select schedule, command from cron.job where jobname = %s", (job,)
        ).fetchone()
        assert ligne == (quand, commande)
