"""La file d'envoi push (0190) : écrite dans la transaction de l'effet, sans contenu, essai borné."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import ADMIN_LOCAL, DSN_API, connecte
from _fabrique import Fabrique, Personne
from psycopg import errors

pytestmark = pytest.mark.integration

LOT = "Z" * 87
AUTH = "A" * 22
ROLES = ("anon", "authenticated", "service_role", "popote_api", "popote_internal")
COLONNES = {
    "id", "subscription_id", "person_id", "kind", "dedupe_key", "state", "send_at", "deadline_at", "attempts",
    "next_attempt_at", "claimed_until", "provider_status", "created_at", "sent_at", "ended_at",
}  # fmt: skip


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


def abonne(fabrique: Fabrique, personne: Personne, point: str | None = None) -> UUID:
    """Un abonnement sur une session neuve ; son identifiant."""
    session = fabrique.session(personne.id)
    (identifiant, etat), *_ = comme(
        personne.id,
        "select * from public.enregistre_mon_abonnement_push(%s, %s, %s, %s)",
        point or f"https://push.example.test/send/{uuid4().hex}",
        LOT,
        AUTH,
        session.id,
    )
    assert etat == "cree"
    assert isinstance(identifiant, UUID)
    return identifiant


def met_en_file(fabrique: Fabrique, personne: Personne, **choix: Any) -> int:
    parametres = {"kind": "test", "dedupe": None, "ttl": 300, "abonne": None} | choix
    ligne = fabrique.admin.execute(
        "select private.met_en_file_push(%s, %s, %s, now(), %s, %s)",
        (parametres["kind"], personne.id, parametres["dedupe"], parametres["ttl"], parametres["abonne"]),
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])


def file(fabrique: Fabrique, personne: Personne) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select subscription_id, kind, dedupe_key, state, attempts"
        " from public.push_outbox where person_id = %s",
        (personne.id,),
    ).fetchall()


def fait_echoir_la_session(fabrique: Fabrique, abonnement: UUID) -> None:
    """La session de l'abonnement est échue sans être fermée (le déclencheur de fermeture ne la voit pas)."""
    fabrique.admin.execute(
        "update public.login_session set created_at = now() - interval '2 days',"
        " expires_at = now() - interval '1 minute'"
        " where id = (select session_id from public.push_subscription where id = %s)",
        (abonnement,),
    )


def essai(personne: Personne, abonnement: UUID) -> tuple[str, int | None]:
    (etat, attente), *_ = comme(
        personne.id, "select * from public.met_en_file_mon_essai_push(%s)", abonnement
    )
    return etat, attente


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


class TestMiseEnFile:
    def test_une_ligne_par_abonne_actif_et_zero_sans_abonne(
        self, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        assert met_en_file(fabrique, lea) == 0
        a, b = abonne(fabrique, sam), abonne(fabrique, sam)
        assert met_en_file(fabrique, sam) == 2
        assert {ligne[0] for ligne in file(fabrique, sam)} == {a, b}
        assert file(fabrique, lea) == []

    def test_la_ligne_naitra_avec_la_transaction_de_l_effet(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        with connecte(ADMIN_LOCAL) as cx:
            cx.execute("select private.met_en_file_push('test', %s, null, now(), 300, null)", (sam.id,))
            cx.rollback()
        assert file(fabrique, sam) == []

    def test_la_meme_cle_n_ecrit_qu_une_fois_et_sans_cle_deux_fois(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        assert met_en_file(fabrique, sam, dedupe="k1") == 1
        assert met_en_file(fabrique, sam, dedupe="k1") == 0
        assert met_en_file(fabrique, sam, dedupe="k2") == 1
        assert met_en_file(fabrique, sam, kind="autre", dedupe="k1") == 1
        assert met_en_file(fabrique, sam) == 1
        assert met_en_file(fabrique, sam) == 1
        assert len(file(fabrique, sam)) == 5

    def test_on_peut_restreindre_a_un_seul_abonne(self, fabrique: Fabrique, sam: Personne) -> None:
        a, _ = abonne(fabrique, sam), abonne(fabrique, sam)
        assert met_en_file(fabrique, sam, abonne=a) == 1
        assert [ligne[0] for ligne in file(fabrique, sam)] == [a]

    def test_une_session_echue_n_a_pas_de_ligne(self, fabrique: Fabrique, sam: Personne) -> None:
        a = abonne(fabrique, sam)
        fait_echoir_la_session(fabrique, a)
        assert met_en_file(fabrique, sam) == 0

    @pytest.mark.parametrize("ttl", [None, 0, 59, 86401])
    def test_une_duree_de_vie_hors_bornes_est_refusee(
        self, fabrique: Fabrique, sam: Personne, ttl: int | None
    ) -> None:
        with pytest.raises(errors.InvalidParameterValue):
            met_en_file(fabrique, sam, ttl=ttl)

    @pytest.mark.parametrize("kind", [None, "", "X", "Majuscule", "a" * 42, "avec-tiret", "ab"])
    def test_un_type_invalide_est_une_erreur_et_non_un_silence(
        self, fabrique: Fabrique, sam: Personne, kind: str | None
    ) -> None:
        abonne(fabrique, sam)
        with pytest.raises((errors.CheckViolation, errors.InvalidParameterValue)):
            met_en_file(fabrique, sam, kind=kind)
        assert file(fabrique, sam) == []

    @pytest.mark.parametrize("cle", ["", "k" * 81])
    def test_une_cle_de_dedoublonnage_invalide_est_une_erreur(
        self, fabrique: Fabrique, sam: Personne, cle: str
    ) -> None:
        abonne(fabrique, sam)
        with pytest.raises(errors.CheckViolation):
            met_en_file(fabrique, sam, dedupe=cle)

    def test_une_personne_nulle_est_refusee_comme_un_type_nul(self, fabrique: Fabrique) -> None:
        with pytest.raises(errors.InvalidParameterValue):
            fabrique.admin.execute("select private.met_en_file_push('test', null, null, now(), 300, null)")

    @pytest.mark.parametrize(
        "envoi",
        ["null", "now() - interval '10 minutes'", "now() + interval '8 days'"],
    )
    def test_un_instant_d_envoi_absurde_est_refuse(
        self, fabrique: Fabrique, sam: Personne, envoi: str
    ) -> None:
        abonne(fabrique, sam)
        with pytest.raises(errors.InvalidParameterValue):
            fabrique.admin.execute(
                f"select private.met_en_file_push('test', %s, null, {envoi}, 300, null)", (sam.id,)
            )
        assert file(fabrique, sam) == []

    def test_un_envoi_differe_dans_la_semaine_passe(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        fabrique.admin.execute(
            "select private.met_en_file_push('test', %s, null, now() + interval '6 days', 300, null)",
            (sam.id,),
        )
        assert len(file(fabrique, sam)) == 1

    def test_les_bornes_de_la_duree_de_vie_passent(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        assert met_en_file(fabrique, sam, ttl=60) == 1
        assert met_en_file(fabrique, sam, ttl=86400, kind="autre") == 1

    def test_l_echeance_est_l_envoi_plus_la_duree_de_vie(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        met_en_file(fabrique, sam, ttl=600)
        ligne = fabrique.admin.execute(
            "select deadline_at - send_at, state, attempts, next_attempt_at = send_at from public.push_outbox"
            " where person_id = %s",
            (sam.id,),
        ).fetchone()
        assert ligne == (timedelta(seconds=600), "queued", 0, True)

    def test_une_ligne_ne_peut_pas_viser_l_abonne_d_un_autre(
        self, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        d_autrui = abonne(fabrique, lea)
        with pytest.raises(errors.ForeignKeyViolation):
            fabrique.admin.execute(
                "insert into public.push_outbox (subscription_id, person_id, kind, deadline_at)"
                " values (%s, %s, 'test', now() + interval '1 minute')",
                (d_autrui, sam.id),
            )

    def test_retirer_l_abonnement_emporte_ses_lignes(self, fabrique: Fabrique, sam: Personne) -> None:
        a, b = abonne(fabrique, sam), abonne(fabrique, sam)
        met_en_file(fabrique, sam)
        comme(sam.id, "select public.retire_mon_abonnement_push(%s)", a)
        assert [ligne[0] for ligne in file(fabrique, sam)] == [b]


class TestEssai:
    def test_le_mien_est_mis_en_file_et_compte(self, fabrique: Fabrique, sam: Personne) -> None:
        a = abonne(fabrique, sam)
        assert essai(sam, a) == ("ok", None)
        assert [(ligne[1], ligne[3]) for ligne in file(fabrique, sam)] == [("test", "queued")]
        assert fabrique.admin.execute(
            "select count(*) from public.push_essai where person_id = %s", (sam.id,)
        ).fetchone() == (1,)

    def test_celui_d_un_autre_ou_inconnu_est_introuvable_sans_rien_compter(
        self, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        d_autrui = abonne(fabrique, lea)
        assert essai(sam, d_autrui) == ("introuvable", None)
        assert essai(sam, uuid4()) == ("introuvable", None)
        assert file(fabrique, lea) == []
        assert fabrique.admin.execute(
            "select count(*) from public.push_essai where person_id in (%s, %s)", (sam.id, lea.id)
        ).fetchone() == (0,)

    def test_le_sixieme_en_une_heure_est_un_quota_avec_l_attente(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        a = abonne(fabrique, sam)
        for _ in range(5):
            assert essai(sam, a)[0] == "ok"
        etat, attente = essai(sam, a)
        assert etat == "quota"
        assert attente is not None and 3590 <= attente <= 3600
        assert len(file(fabrique, sam)) == 5

    def test_la_fenetre_est_glissante(self, fabrique: Fabrique, sam: Personne) -> None:
        a = abonne(fabrique, sam)
        fabrique.admin.execute(
            "insert into public.push_essai (person_id, essaye_le)"
            " select %s, now() - interval '59 minutes' from generate_series(1, 5)",
            (sam.id,),
        )
        etat, attente = essai(sam, a)
        assert etat == "quota" and attente is not None and 1 <= attente <= 61
        fabrique.admin.execute(
            "update public.push_essai set essaye_le = now() - interval '61 minutes' where person_id = %s",
            (sam.id,),
        )
        assert essai(sam, a)[0] == "ok"

    def test_se_desabonner_puis_se_reabonner_ne_remet_pas_le_compteur_a_zero(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        a = abonne(fabrique, sam)
        for _ in range(5):
            essai(sam, a)
        comme(sam.id, "select public.retire_mon_abonnement_push(%s)", a)
        assert file(fabrique, sam) == []
        assert essai(sam, abonne(fabrique, sam))[0] == "quota"

    def test_changer_de_session_ou_d_adresse_ne_remet_pas_le_compteur_a_zero(
        self, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        point = f"https://push.example.test/send/{uuid4().hex}"
        a = abonne(fabrique, sam, point)
        for _ in range(5):
            essai(sam, a)
        # La même adresse reprise sous une autre session de la même personne.
        meme = abonne(fabrique, sam, point)
        assert essai(sam, meme)[0] == "quota"
        # Un transfert d'adresse à une autre personne ne donne pas de place à l'ancienne.
        abonne(fabrique, lea, point)
        assert essai(sam, abonne(fabrique, sam))[0] == "quota"
        assert essai(lea, abonne(fabrique, lea))[0] == "ok"

    def test_deux_essais_simultanes_a_quatre_n_en_laissent_passer_qu_un(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        a = abonne(fabrique, sam)
        fabrique.admin.execute(
            "insert into public.push_essai (person_id) select %s from generate_series(1, 4)", (sam.id,)
        )
        with ThreadPoolExecutor(max_workers=4) as pool:
            etats = sorted(r[0] for r in pool.map(lambda _: essai(sam, a), range(4)))
        assert etats == ["ok", "quota", "quota", "quota"]
        assert fabrique.admin.execute(
            "select count(*) from public.push_essai where person_id = %s", (sam.id,)
        ).fetchone() == (5,)

    def test_le_quota_n_est_pas_consomme_si_rien_n_est_mis_en_file(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        a = abonne(fabrique, sam)
        fait_echoir_la_session(fabrique, a)
        assert essai(sam, a) == ("introuvable", None)
        assert fabrique.admin.execute(
            "select count(*) from public.push_essai where person_id = %s", (sam.id,)
        ).fetchone() == (0,)

    def test_sans_personne_dans_le_contexte_c_est_une_erreur(self, fabrique: Fabrique) -> None:
        with connecte(DSN_API) as cx, pytest.raises(errors.InvalidAuthorizationSpecification):
            cx.execute("set local role authenticated")
            cx.execute("select * from public.met_en_file_mon_essai_push(%s)", (uuid4(),))


class TestJourDeParis:
    @pytest.mark.parametrize(
        ("instant", "attendu"),
        [
            ("2026-07-14 21:30:00+00", "jour:2026-07-14"),
            ("2026-07-14 22:30:00+00", "jour:2026-07-15"),  # 23 h 30 UTC l'été : minuit passé à Paris
            ("2026-12-14 22:30:00+00", "jour:2026-12-14"),
            ("2026-12-14 23:30:00+00", "jour:2026-12-15"),
            ("2026-10-24 21:59:00+00", "jour:2026-10-24"),  # veille du passage à l'heure d'hiver
            ("2026-10-24 22:00:00+00", "jour:2026-10-25"),
            ("2026-10-25 22:59:00+00", "jour:2026-10-25"),  # le 25 octobre dure 25 heures
            ("2026-10-25 23:00:00+00", "jour:2026-10-26"),
            ("2027-03-27 22:59:00+00", "jour:2027-03-27"),
            ("2027-03-27 23:00:00+00", "jour:2027-03-28"),
            ("2027-03-28 21:59:00+00", "jour:2027-03-28"),  # le 28 mars dure 23 heures
            ("2027-03-28 22:00:00+00", "jour:2027-03-29"),
        ],
    )
    def test_la_cle_du_jour_est_celle_de_paris(self, fabrique: Fabrique, instant: str, attendu: str) -> None:
        assert fabrique.admin.execute(
            "select private.cle_du_jour(%s::timestamptz)", (instant,)
        ).fetchone() == (attendu,)

    def test_deux_mises_en_file_du_meme_jour_ne_font_qu_une_ligne_par_abonne(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam), abonne(fabrique, sam)
        for _ in range(2):
            fabrique.admin.execute(
                "select private.met_en_file_push('rappel', %s, private.cle_du_jour(), now(), 300, null)",
                (sam.id,),
            )
        assert len(file(fabrique, sam)) == 2

    def test_deja_du_jour_est_vrai_ensuite_et_faux_le_lendemain(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)

        def deja() -> bool:
            ligne = fabrique.admin.execute(
                "select private.push_deja_du_jour(%s, 'rappel')", (sam.id,)
            ).fetchone()
            assert ligne is not None
            return bool(ligne[0])

        assert not deja()
        fabrique.admin.execute(
            "select private.met_en_file_push('rappel', %s, private.cle_du_jour(), now(), 300, null)",
            (sam.id,),
        )
        assert deja()
        fabrique.admin.execute(
            "update public.push_outbox set dedupe_key = private.cle_du_jour(now() - interval '1 day')"
            " where person_id = %s",
            (sam.id,),
        )
        assert not deja()


class TestNotificationParUnService:
    def test_elle_met_en_file_pour_la_personne_donnee(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        with connecte(DSN_API) as cx:
            ligne = cx.execute(
                "select public.met_en_file_une_notification('rappel', %s, null, now(), 300)", (sam.id,)
            ).fetchone()
            cx.commit()
        assert ligne == (1,)
        assert [ligne[1] for ligne in file(fabrique, sam)] == ["rappel"]

    def test_une_duree_hors_bornes_est_refusee(self, fabrique: Fabrique, sam: Personne) -> None:
        with connecte(DSN_API) as cx, pytest.raises(errors.InvalidParameterValue):
            cx.execute("select public.met_en_file_une_notification('rappel', %s, null, now(), 5)", (sam.id,))


class TestSurface:
    def test_les_droits_d_execution(self, fabrique: Fabrique) -> None:
        attendu = {
            "public.met_en_file_mon_essai_push(uuid)": {"authenticated"},
            "public.met_en_file_une_notification(text, uuid, text, timestamptz, integer)": {"popote_api"},
            "private.met_en_file_push(text, uuid, text, timestamptz, integer, uuid)": set(),
            "private.cle_du_jour(timestamptz)": set(),
            "private.push_deja_du_jour(uuid, text)": set(),
            "private.efface_les_donnees_push(uuid)": set(),
        }
        obtenu = {
            fonction: {
                role
                for role in ROLES
                if fabrique.admin.execute(
                    "select has_function_privilege(%s, %s, 'execute')", (role, fonction)
                ).fetchone()
                == (True,)
            }
            for fonction in attendu
        }
        assert obtenu == attendu

    @pytest.mark.parametrize("table", ["push_outbox", "push_essai"])
    def test_les_tables_n_ont_aucun_droit_et_la_rls_est_forcee(self, fabrique: Fabrique, table: str) -> None:
        for role in ROLES:
            droits = fabrique.admin.execute(
                "select has_table_privilege(%s, %s, p)"
                " from unnest(array['select', 'insert', 'update', 'delete']) p",
                (role, f"public.{table}"),
            ).fetchall()
            assert droits == [(False,)] * 4, role
        assert fabrique.admin.execute(
            "select relrowsecurity, relforcerowsecurity from pg_class where oid = %s::regclass",
            (f"public.{table}",),
        ).fetchone() == (True, True)

    def test_la_file_n_a_aucune_colonne_de_contenu(self, fabrique: Fabrique) -> None:
        colonnes = fabrique.admin.execute(
            "select column_name from information_schema.columns where table_schema = 'public'"
            " and table_name = 'push_outbox'"
        ).fetchall()
        assert {c[0] for c in colonnes} == COLONNES
        libres = fabrique.admin.execute(
            "select column_name from information_schema.columns where table_schema = 'public'"
            " and table_name = 'push_outbox' and data_type in ('text', 'jsonb', 'json', 'bytea')"
        ).fetchall()
        assert {c[0] for c in libres} == {"kind", "dedupe_key", "state"}


class TestEffacementDuCompte:
    def test_supprimer_la_personne_emporte_abonnements_file_et_essais(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        a = abonne(fabrique, sam)
        essai(sam, a)
        fabrique.admin.execute("delete from auth.users where id = %s", (sam.id,))
        for table in ("push_subscription", "push_outbox", "push_essai"):
            assert fabrique.admin.execute(
                f"select count(*) from public.{table} where person_id = %s",  # noqa: S608
                (sam.id,),
            ).fetchone() == (0,), table

    def test_le_crochet_efface_les_essais_et_les_reglages(self, fabrique: Fabrique, sam: Personne) -> None:
        a = abonne(fabrique, sam)
        essai(sam, a)
        comme(sam.id, "select public.regle_mon_push('budget', false)")
        fabrique.admin.execute("select private.efface_les_donnees_push(%s)", (sam.id,))
        assert fabrique.admin.execute(
            "select count(*) from public.push_essai where person_id = %s", (sam.id,)
        ).fetchone() == (0,)
        assert fabrique.admin.execute(
            "select count(*) from public.push_setting where person_id = %s", (sam.id,)
        ).fetchone() == (0,)
