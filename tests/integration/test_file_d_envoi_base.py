"""0.4ter F1b (base) : la migration 0181, la file d'envoi des mails qui comptent, contre la base locale."""

# ruff: noqa: E501

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique, Personne
from psycopg import errors

from popote_api.infra.mails import TypeDeMail
from popote_api.security.journal_securite import Evenement

pytestmark = pytest.mark.integration

PRISE = "select * from private.prend_les_mails(%s, %s, %s)"
MET_EN_FILE = "select private.met_en_file(%s, %s, %s, %s::jsonb, %s, %s)"
ETAT = "select state, attempts, next_attempt_at, claimed_until, provider_id, params, deadline_at, requeued_at from public.mail_outbox where id = %s"


@pytest.fixture
def maintenant() -> datetime:
    """L'instant que le test donne aux fonctions de la file : après les `now()` des lignes qu'il écrit."""
    return datetime.now(UTC) + timedelta(minutes=1)


@pytest.fixture
def destinataire(fabrique: Fabrique) -> Iterator[Personne]:
    personne = fabrique.personne(fabrique.foyer())
    yield personne
    fabrique.admin.execute("delete from public.mail_outbox where person_id = %s", (personne.id,))
    fabrique.admin.execute("delete from public.security_event where person_id = %s", (personne.id,))


def adresse_de(fabrique: Fabrique, personne: Personne) -> str:
    ligne = fabrique.admin.execute("select email from auth.users where id = %s", (personne.id,)).fetchone()
    assert ligne is not None
    return str(ligne[0])


def en_file(
    fabrique: Fabrique,
    destinataire: Personne,
    *,
    kind: str = "retrait",
    params: dict[str, str] | None = None,
    cle: str | None = None,
    concerne: list[UUID] | None = None,
    echeance: datetime | None = None,
) -> UUID:
    params = params if params is not None else {"prenom_reste": "Sam"}
    ligne = fabrique.admin.execute(
        MET_EN_FILE,
        (
            kind,
            destinataire.id,
            concerne or [],
            json.dumps(params),
            cle or uuid4().hex,
            echeance or datetime.now(UTC) + timedelta(days=7),
        ),
    ).fetchone()
    assert ligne is not None and ligne[0] is not None
    return UUID(str(ligne[0]))


def etat(fabrique: Fabrique, ligne: UUID) -> tuple[object, ...]:
    resultat = fabrique.admin.execute(ETAT, (ligne,)).fetchone()
    assert resultat is not None
    return resultat


class TestMiseEnFile:
    def test_la_ligne_est_ecrite_dans_la_transaction_de_l_effet_et_part_avec_son_annulation(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        with connecte(DSN_ADMIN) as connexion:
            connexion.execute(
                MET_EN_FILE, ("retrait", destinataire.id, [], '{"prenom_reste": "Sam"}', "annule", maintenant)
            )
            connexion.rollback()
        compte = fabrique.admin.execute(
            "select count(*) from public.mail_outbox where dedupe_key = 'annule'"
        ).fetchone()
        assert compte == (0,)

    def test_une_seconde_mise_en_file_de_meme_cle_ne_met_rien_en_file(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        en_file(fabrique, destinataire, cle="meme")
        ligne = fabrique.admin.execute(
            MET_EN_FILE, ("retrait", destinataire.id, [], '{"prenom_reste": "Sam"}', "meme", maintenant)
        ).fetchone()
        assert ligne == (None,)
        assert fabrique.admin.execute(
            "select count(*) from public.mail_outbox where dedupe_key = 'meme'"
        ).fetchone() == (1,)

    def test_aucune_adresse_n_est_stockee(self, fabrique: Fabrique, destinataire: Personne) -> None:
        identifiant = en_file(fabrique, destinataire)
        ligne = fabrique.admin.execute(
            "select m::text from public.mail_outbox m where id = %s", (identifiant,)
        ).fetchone()
        assert ligne is not None and adresse_de(fabrique, destinataire) not in ligne[0]
        colonnes = {
            c
            for (c,) in fabrique.admin.execute(
                "select column_name from information_schema.columns where table_name = 'mail_outbox'"
            )
        }
        assert not {"email", "adresse", "address", "to"} & colonnes

    @pytest.mark.parametrize(
        ("kind", "params"),
        [
            ("retrait", {"prenom_parti": "Sam"}),  # la clé d'un autre genre
            ("retrait", {}),  # il en manque une
            ("demande_de_lien", {"prenom_demandeur": "Léa", "adresse": "x@y.fr"}),  # une clé de trop
            ("rappel_d_effacement", {"efface_le": "x" * 3000}),  # plus de 2 Kio
            ("inconnu", {"prenom_reste": "Sam"}),
        ],
    )
    def test_les_parametres_n_ont_que_les_cles_de_leur_genre_et_2_kio_au_plus(
        self, fabrique: Fabrique, destinataire: Personne, kind: str, params: dict[str, str]
    ) -> None:
        with pytest.raises(errors.CheckViolation):
            en_file(fabrique, destinataire, kind=kind, params=params)

    def test_les_genres_de_la_file_sont_ceux_de_type_de_mail_sauf_code_invitation_et_avis(
        self, fabrique: Fabrique
    ) -> None:
        (definition,) = fabrique.admin.execute(
            "select pg_get_constraintdef(oid) from pg_constraint where conname = 'mail_outbox_kind_check'"
        ).fetchone() or ("",)
        genres = {g for g in (t.value for t in TypeDeMail) if f"'{g}'" in str(definition)}
        assert genres == {"demande_de_lien", "retrait", "depart_de_l_autre", "rappel_d_effacement"}
        assert {t.value for t in TypeDeMail} - genres == {"code", "invitation", "avis"}

    def test_le_journal_connait_mail_abandonne(self, fabrique: Fabrique) -> None:
        (definition,) = fabrique.admin.execute(
            "select pg_get_constraintdef(oid) from pg_constraint where conname = 'security_event_kind_check'"
        ).fetchone() or ("",)
        assert {e.value for e in Evenement} == {
            v for v in (e.value for e in Evenement) if f"'{v}'" in str(definition)
        }


class TestPrise:
    def test_la_prise_rend_l_adresse_lue_chez_auth_et_les_parametres(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        lignes = fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        (prise,) = [ligne for ligne in lignes if ligne[0] == identifiant]
        assert prise[:4] == (
            identifiant,
            "retrait",
            adresse_de(fabrique, destinataire),
            {"prenom_reste": "Sam"},
        )
        assert prise[4] is not None
        assert etat(fabrique, identifiant)[:2] == ("sending", 1)

    def test_la_prise_est_globale_et_les_indices_passent_en_tete(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        ancienne = en_file(fabrique, destinataire)
        recente = en_file(fabrique, destinataire)
        fabrique.admin.execute(
            "update public.mail_outbox set next_attempt_at = %s where id = %s",
            (maintenant - timedelta(hours=2), ancienne),
        )
        fabrique.admin.execute(
            "update public.mail_outbox set next_attempt_at = %s where id = %s",
            (maintenant - timedelta(hours=1), recente),
        )
        # Un indice qui nomme la plus récente la sert d'abord ; l'autre, que personne ne nomme, est prise ensuite.
        fabrique.admin.execute(
            "update public.mail_outbox set state = 'sent' where state = 'queued' and id not in (%s, %s)",
            (ancienne, recente),
        )
        lignes = fabrique.admin.execute(PRISE, (2, [recente], maintenant)).fetchall()
        assert [ligne[0] for ligne in lignes] == [recente, ancienne]

    def test_deux_travailleurs_ne_prennent_jamais_la_meme_ligne(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        for _ in range(3):
            en_file(fabrique, destinataire)
        fabrique.admin.execute(
            "update public.mail_outbox set state = 'sent' where state = 'queued' and person_id <> %s",
            (destinataire.id,),
        )
        with connecte(DSN_ADMIN) as a, connecte(DSN_ADMIN) as b:
            premiers = {ligne[0] for ligne in a.execute(PRISE, (2, None, maintenant)).fetchall()}
            seconds = {ligne[0] for ligne in b.execute(PRISE, (2, None, maintenant)).fetchall()}
            assert len(premiers) == 2 and len(seconds) == 1 and not premiers & seconds
            a.rollback()
            b.rollback()

    def test_une_ligne_non_due_n_est_pas_prise(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        fabrique.admin.execute(
            "update public.mail_outbox set next_attempt_at = %s where id = %s",
            (maintenant + timedelta(minutes=1), identifiant),
        )
        assert identifiant not in {
            ligne[0] for ligne in fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        }

    def test_un_processus_mort_apres_la_prise_est_repris_une_fois_la_reservation_passee(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        fabrique.admin.execute(PRISE, (1, None, maintenant)).fetchall()
        encore = fabrique.admin.execute(PRISE, (1, None, maintenant + timedelta(minutes=1))).fetchall()
        assert identifiant not in {ligne[0] for ligne in encore}
        apres = fabrique.admin.execute(PRISE, (1, None, maintenant + timedelta(minutes=3))).fetchall()
        assert identifiant in {ligne[0] for ligne in apres}
        assert etat(fabrique, identifiant)[1] == 2

    @pytest.mark.parametrize("limite", [0, -1, 101, None])
    def test_la_limite_est_entre_1_et_100(
        self, fabrique: Fabrique, limite: int | None, maintenant: datetime
    ) -> None:
        with pytest.raises(errors.InvalidParameterValue):
            fabrique.admin.execute(PRISE, (limite, None, maintenant))


class TestEcheance:
    def test_une_ligne_echue_est_abandonnee_avant_tout_envoi_et_l_evenement_est_ecrit(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire, echeance=maintenant - timedelta(seconds=1))
        lignes = fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        assert identifiant not in {ligne[0] for ligne in lignes}
        assert etat(fabrique, identifiant)[0] == "abandoned"
        evenement = fabrique.admin.execute(
            "select count(*) from public.security_event where kind = 'mail_abandonne' and person_id = %s",
            (destinataire.id,),
        ).fetchone()
        assert evenement == (1,)

    def test_l_avis_de_depart_d_une_suppression_de_compte_passe_a_dropped_sans_evenement(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(
            fabrique,
            destinataire,
            kind="depart_de_l_autre",
            params={"prenom_parti": "Léa"},
            echeance=maintenant - timedelta(seconds=1),
        )
        fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        assert etat(fabrique, identifiant)[0] == "dropped"
        assert etat(fabrique, identifiant)[5] == {}
        assert fabrique.admin.execute(
            "select count(*) from public.security_event where kind = 'mail_abandonne' and person_id = %s",
            (destinataire.id,),
        ).fetchone() == (0,)

    def test_le_depart_d_une_personne_partie_citee_est_abandonne_et_alerte(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        partie = fabrique.personne(destinataire.foyer_id)
        identifiant = en_file(
            fabrique,
            destinataire,
            kind="depart_de_l_autre",
            params={"prenom_parti": "Léa"},
            concerne=[partie.id],
            echeance=maintenant - timedelta(seconds=1),
        )
        fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        assert etat(fabrique, identifiant)[0] == "abandoned"

    def test_une_ligne_prise_dont_l_echeance_passe_pendant_la_reservation_est_abandonnee_pas_reprise(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire, echeance=maintenant + timedelta(minutes=1))
        fabrique.admin.execute(PRISE, (1, None, maintenant)).fetchall()
        apres = fabrique.admin.execute(PRISE, (1, None, maintenant + timedelta(minutes=5))).fetchall()
        assert identifiant not in {ligne[0] for ligne in apres}
        assert etat(fabrique, identifiant)[0] == "abandoned"


class TestConfirmationEtEchec:
    def prise(self, fabrique: Fabrique, identifiant: UUID, maintenant: datetime) -> UUID:
        lignes = fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        (jeton,) = [ligne[4] for ligne in lignes if ligne[0] == identifiant]
        return UUID(str(jeton))

    def test_confirmer_marque_envoye_garde_l_identifiant_et_efface_les_parametres(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        jeton = self.prise(fabrique, identifiant, maintenant)
        assert fabrique.admin.execute(
            "select public.confirme_l_envoi(%s, %s, 'tem-123')", (identifiant, jeton)
        ).fetchone() == (True,)
        statut, _, _, reserve, fournisseur, params, *_ = etat(fabrique, identifiant)
        assert (statut, reserve, fournisseur, params) == ("sent", None, "tem-123", {})
        assert fabrique.admin.execute(
            "select public.confirme_l_envoi(%s, %s, 'autre')", (identifiant, jeton)
        ).fetchone() == (False,)

    def test_on_ne_confirme_pas_une_ligne_non_prise_ni_avec_un_autre_jeton(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        assert fabrique.admin.execute(
            "select public.confirme_l_envoi(%s, %s, null)", (identifiant, uuid4())
        ).fetchone() == (False,)
        self.prise(fabrique, identifiant, maintenant)
        assert fabrique.admin.execute(
            "select public.confirme_l_envoi(%s, %s, null)", (identifiant, uuid4())
        ).fetchone() == (False,)
        assert etat(fabrique, identifiant)[0] == "sending"

    def test_un_travailleur_dont_la_reservation_a_expire_ne_touche_pas_la_ligne_reprise(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        ancien = self.prise(fabrique, identifiant, maintenant)
        nouveau = self.prise(fabrique, identifiant, maintenant + timedelta(minutes=10))
        assert nouveau != ancien
        assert fabrique.admin.execute(
            "select private.echec_d_envoi(%s, %s, %s)", (identifiant, ancien, maintenant)
        ).fetchone() == (False,)
        assert fabrique.admin.execute(
            "select public.confirme_l_envoi(%s, %s, 'tard')", (identifiant, ancien)
        ).fetchone() == (False,)
        assert etat(fabrique, identifiant)[0] == "sending"
        assert fabrique.admin.execute(
            "select public.confirme_l_envoi(%s, %s, 'ok')", (identifiant, nouveau)
        ).fetchone() == (True,)

    def test_la_reservation_couvre_un_lot_envoye_un_par_un(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        self.prise(fabrique, identifiant, maintenant)
        (reserve,) = fabrique.admin.execute(
            "select claimed_until from public.mail_outbox where id = %s", (identifiant,)
        ).fetchone() or (None,)
        assert reserve == maintenant + timedelta(minutes=1) + 10 * timedelta(seconds=25)

    @pytest.mark.parametrize(("tentative", "minutes"), [(1, 1), (2, 5), (3, 30), (4, 360), (9, 360)])
    def test_les_reprises_se_font_a_1_5_30_minutes_puis_toutes_les_6_heures(
        self, fabrique: Fabrique, destinataire: Personne, tentative: int, minutes: int, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire, echeance=maintenant + timedelta(days=30))
        jeton = uuid4()
        fabrique.admin.execute(
            "update public.mail_outbox set state = 'sending', attempts = %s, claimed_until = %s, claim = %s"
            " where id = %s",
            (tentative, maintenant, jeton, identifiant),
        )
        assert fabrique.admin.execute(
            "select private.echec_d_envoi(%s, %s, %s)", (identifiant, jeton, maintenant)
        ).fetchone() == (True,)
        statut, _, prochaine, reserve, *_ = etat(fabrique, identifiant)
        assert (statut, prochaine, reserve) == ("queued", maintenant + timedelta(minutes=minutes), None)

    def test_plus_de_cent_lignes_echues_n_en_laissent_aucune_a_la_prise(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        lignes = [
            en_file(fabrique, destinataire, echeance=maintenant - timedelta(seconds=1)) for _ in range(102)
        ]
        pris = {ligne[0] for ligne in fabrique.admin.execute(PRISE, (100, None, maintenant)).fetchall()}
        assert not pris & set(lignes)


class TestRemiseEnFile:
    def abandonnee(self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime) -> UUID:
        identifiant = en_file(fabrique, destinataire, echeance=maintenant - timedelta(days=1))
        fabrique.admin.execute(
            "update public.mail_outbox set created_at = %s where id = %s",
            (maintenant - timedelta(days=8), identifiant),
        )
        fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        assert etat(fabrique, identifiant)[0] == "abandoned"
        return identifiant

    def test_seule_une_ligne_abandonnee_repasse_en_file_avec_une_echeance_de_meme_duree(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = self.abandonnee(fabrique, destinataire, maintenant)
        assert fabrique.admin.execute(
            "select private.remet_en_file(%s, %s)", (identifiant, maintenant)
        ).fetchone() == (True,)
        statut, tentatives, prochaine, _, _, params, echeance, remise = etat(fabrique, identifiant)
        assert (statut, tentatives, prochaine, remise, params) == (
            "queued",
            0,
            maintenant,
            maintenant,
            {"prenom_reste": "Sam"},
        )
        assert echeance == maintenant + timedelta(days=7)

    def test_une_ligne_dropped_ou_envoyee_ou_en_file_n_est_jamais_remise(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        dropped = en_file(
            fabrique,
            destinataire,
            kind="depart_de_l_autre",
            params={"prenom_parti": "Léa"},
            echeance=maintenant - timedelta(seconds=1),
        )
        fabrique.admin.execute(PRISE, (10, None, maintenant)).fetchall()
        en_attente = en_file(fabrique, destinataire)
        for ligne in (dropped, en_attente):
            assert fabrique.admin.execute(
                "select private.remet_en_file(%s, %s)", (ligne, maintenant)
            ).fetchone() == (False,)
        assert etat(fabrique, dropped)[0] == "dropped"
        assert fabrique.admin.execute(
            "select private.remet_en_file_les_abandonnes(%s, %s, 50)",
            (maintenant - timedelta(days=1), maintenant),
        ).fetchone() == (0,)
        assert etat(fabrique, dropped)[0] == "dropped"

    def test_la_remise_par_lot_compte_les_lignes_abandonnees_depuis_la_date_et_est_bornee(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        lignes = [self.abandonnee(fabrique, destinataire, maintenant) for _ in range(3)]
        depuis = maintenant - timedelta(minutes=1)
        assert fabrique.admin.execute(
            "select private.remet_en_file_les_abandonnes(%s, %s, 2)", (depuis, maintenant)
        ).fetchone() == (2,)
        assert fabrique.admin.execute(
            "select private.remet_en_file_les_abandonnes(%s, %s, 2)", (depuis, maintenant)
        ).fetchone() == (1,)
        assert fabrique.admin.execute(
            "select private.remet_en_file_les_abandonnes(%s, %s, 2)", (depuis, maintenant)
        ).fetchone() == (0,)
        assert {etat(fabrique, ligne)[0] for ligne in lignes} == {"queued"}


class TestPurgeEtEffacement:
    def test_une_ligne_envoyee_part_apres_7_jours(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        fabrique.admin.execute(
            "update public.mail_outbox set state = 'sent', sent_at = %s where id = %s",
            (maintenant - timedelta(days=8), identifiant),
        )
        neuve = en_file(fabrique, destinataire)
        fabrique.admin.execute(
            "update public.mail_outbox set state = 'sent', sent_at = %s where id = %s",
            (maintenant - timedelta(days=6), neuve),
        )
        fabrique.admin.execute("select private.purge_mail_outbox(%s, 1000)", (maintenant,))
        restantes = {
            ligne[0]
            for ligne in fabrique.admin.execute(
                "select id from public.mail_outbox where person_id = %s", (destinataire.id,)
            )
        }
        assert restantes == {neuve}

    def test_une_ligne_remise_en_file_le_jour_29_n_est_pas_purgee_le_jour_30(
        self, fabrique: Fabrique, destinataire: Personne, maintenant: datetime
    ) -> None:
        identifiant = en_file(fabrique, destinataire)
        fabrique.admin.execute(
            "update public.mail_outbox set state = 'abandoned', created_at = %s, requeued_at = %s where id = %s",
            (maintenant - timedelta(days=31), maintenant - timedelta(days=2), identifiant),
        )
        ancienne = en_file(fabrique, destinataire)
        fabrique.admin.execute(
            "update public.mail_outbox set state = 'abandoned', created_at = %s where id = %s",
            (maintenant - timedelta(days=31), ancienne),
        )
        fabrique.admin.execute("select private.purge_mail_outbox(%s, 1000)", (maintenant,))
        restantes = {
            ligne[0]
            for ligne in fabrique.admin.execute(
                "select id from public.mail_outbox where person_id = %s", (destinataire.id,)
            )
        }
        assert restantes == {identifiant}

    def test_effacer_un_compte_supprime_les_lignes_dont_il_est_destinataire_ou_cite(
        self, fabrique: Fabrique, destinataire: Personne
    ) -> None:
        partie = fabrique.personne(destinataire.foyer_id)
        pour_elle = en_file(
            fabrique, partie, kind="rappel_d_effacement", params={"efface_le": "2027-01-01T00:00:00+00:00"}
        )
        citee = en_file(
            fabrique,
            destinataire,
            kind="depart_de_l_autre",
            params={"prenom_parti": "Léa"},
            concerne=[partie.id],
        )
        autre = en_file(fabrique, destinataire)
        assert fabrique.admin.execute("select private.efface_les_mails_de(%s)", (partie.id,)).fetchone() == (
            2,
        )
        restantes = {
            ligne[0]
            for ligne in fabrique.admin.execute(
                "select id from public.mail_outbox where id in (%s, %s, %s)", (pour_elle, citee, autre)
            )
        }
        assert restantes == {autre}

    def test_la_suppression_d_un_compte_supprime_ses_mails_en_cascade(
        self, fabrique: Fabrique, destinataire: Personne
    ) -> None:
        autre = fabrique.personne(destinataire.foyer_id)
        identifiant = en_file(fabrique, autre)
        fabrique.admin.execute("delete from public.user_profile where id = %s", (autre.id,))
        fabrique.admin.execute("delete from auth.users where id = %s", (autre.id,))
        assert fabrique.admin.execute(
            "select count(*) from public.mail_outbox where id = %s", (identifiant,)
        ).fetchone() == (0,)
