"""0.4bis S13b (base) : la migration 0168, `accepte_invitation`, éprouvée sans la route.

Chaque refus, l'ordre des refus, l'atomicité, la liaison stricte de l'adresse et les courses, contre la base locale.
Données inventées.
"""

# ruff: noqa: E501

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique, Personne
from _liens import Lien, adresse, octets
from psycopg import errors

pytestmark = pytest.mark.integration

ACCEPTE = "select * from private.accepte_invitation(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
PROFIL = "select household_id, display_name, password_set, entre_le from public.user_profile where id = %s"
LIGNE_DU_LIEN = (
    "select accepted_at, accepted_by, invited_email, revoked_at from public.invite_link where id = %s"
)
SESSION = "select opened_with, reauth_at, revoked_at from public.login_session where id = %s"
EVENEMENTS = "select kind from public.security_event where person_id = %s order by id"


class Acceptation:
    """Un foyer, un hôte, un lien, et les comptes qu'on y fait accepter."""

    def __init__(self, fabrique: Fabrique, hote: Personne, **colonnes: Any) -> None:
        self.fabrique = fabrique
        self.hote = hote
        self.lien = Lien(fabrique, hote.foyer_id, hote.id, **colonnes)
        self.comptes: list[UUID] = []

    def compte(self, *, courriel: str | None = None, **colonnes: Any) -> UUID:
        """Un compte sans profil (ce qu'Auth laisse avant l'acceptation)."""
        identifiant = uuid4()
        valeurs = {"email": courriel or self.lien.adresse} | colonnes
        self.fabrique.admin.execute(
            f"insert into auth.users (instance_id, id, aud, role, email_confirmed_at, created_at, updated_at, {', '.join(valeurs)})"  # noqa: S608
            f" values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated', now(), now(),"
            f" now(), {', '.join(['%s'] * len(valeurs))})",
            (identifiant, *valeurs.values()),
        )
        self.comptes.append(identifiant)
        return identifiant

    def accepte(
        self,
        personne: UUID,
        *,
        prenom: str | None = None,
        reprise: bool = False,
        code: tuple[UUID, bytes] | None = None,
        empreinte_de_session: bytes | None = None,
        ancienne: bytes | None = None,
        connexion: psycopg.Connection[tuple[object, ...]] | None = None,
    ) -> tuple[str, UUID | None]:
        ligne = (
            (connexion or self.fabrique.admin)
            .execute(
                ACCEPTE,
                (
                    self.lien.empreinte,
                    personne,
                    prenom,
                    empreinte_de_session or octets(),
                    "autre",
                    "autre",
                    ancienne,
                    code[0] if code else None,
                    self.lien.cle if code else None,
                    code[1] if code else None,
                    reprise,
                    None,
                    datetime.now(UTC),
                ),
            )
            .fetchone()
        )
        assert ligne is not None
        return ligne[0], ligne[1]

    def code(self) -> tuple[UUID, bytes]:
        """Un code d'invitation demandé pour ce lien : l'identifiant de demande et son empreinte."""
        empreinte = octets()
        _, demande, *_ = self.lien.demande(code_hash=empreinte)
        return demande, empreinte

    def ligne_du_lien(self) -> tuple[Any, ...]:
        ligne = self.fabrique.admin.execute(LIGNE_DU_LIEN, (self.lien.id,)).fetchone()
        assert ligne is not None
        return ligne

    def nettoie(self) -> None:
        self.fabrique.admin.execute(
            "delete from public.security_event where person_id = any(%s)", (self.comptes,)
        )
        self.fabrique.admin.execute("delete from public.user_profile where id = any(%s)", (self.comptes,))
        self.fabrique.admin.execute("delete from auth.users where id = any(%s)", (self.comptes,))


@pytest.fixture
def hote(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def accord(fabrique: Fabrique, hote: Personne) -> Iterator[Acceptation]:
    acceptation = Acceptation(fabrique, hote)
    yield acceptation
    acceptation.nettoie()


@pytest.fixture
def secours(fabrique: Fabrique, hote: Personne) -> Iterator[Acceptation]:
    acceptation = Acceptation(fabrique, hote, delivered_by_host=True)
    yield acceptation
    acceptation.nettoie()


def aucun_effet(accord: Acceptation, personne: UUID) -> None:
    """Le lien est intact, la personne n'a ni profil ni session."""
    accepte_a, accepte_par, *_ = accord.ligne_du_lien()
    assert (accepte_a, accepte_par) == (None, None)
    assert accord.fabrique.admin.execute(PROFIL, (personne,)).fetchone() is None
    assert accord.fabrique.admin.execute(
        "select count(*) from public.login_session where person_id = %s", (personne,)
    ).fetchone() == (0,)


class TestSucces:
    def test_le_lien_du_mail_suffit_et_tout_se_fait_en_un_appel(self, accord: Acceptation) -> None:
        personne = accord.compte()
        etat, session = accord.accepte(personne)
        assert etat == "acceptee"
        profil = accord.fabrique.admin.execute(PROFIL, (personne,)).fetchone()
        assert profil is not None
        assert profil[:3] == (accord.hote.foyer_id, "Léa", True)
        assert accord.fabrique.admin.execute(
            "select %s = (date_trunc('month', now() at time zone 'Europe/Paris') + interval '1 month')::date",
            (profil[3],),
        ).fetchone() == (True,)
        accepte_a, accepte_par, adresse_du_lien, revoque_a = accord.ligne_du_lien()
        assert (accepte_a is not None, accepte_par, adresse_du_lien, revoque_a) == (
            True,
            personne,
            None,
            None,
        )
        ouverte = accord.fabrique.admin.execute(SESSION, (session,)).fetchone()
        assert ouverte is not None
        assert ouverte[0] == "invitation"
        assert abs((ouverte[1] - datetime.now(UTC)).total_seconds()) < 5  # preuve fraîche
        assert ouverte[2] is None

    def test_le_prenom_corrige_prime_puis_celui_de_l_invitation_puis_vide(
        self, fabrique: Fabrique, hote: Personne
    ) -> None:
        for prenom, invite, attendu in [("Zoé", "Léa", "Zoé"), (None, "Léa", "Léa"), (None, None, "")]:
            accord = Acceptation(fabrique, hote, invited_first_name=invite)
            try:
                personne = accord.compte()
                assert accord.accepte(personne, prenom=prenom)[0] == "acceptee"
                profil = fabrique.admin.execute(PROFIL, (personne,)).fetchone()
                assert profil is not None
                assert profil[1] == attendu
            finally:
                accord.nettoie()
                fabrique.admin.execute(
                    "delete from public.user_profile where household_id = %s and id <> %s",
                    (hote.foyer_id, hote.id),
                )

    def test_les_evenements_connexion_et_acceptation_sont_ecrits_et_la_reprise_aussi(
        self, accord: Acceptation
    ) -> None:
        neuf = accord.compte()
        accord.accepte(neuf)
        assert accord.fabrique.admin.execute(EVENEMENTS, (neuf,)).fetchall() == [
            ("connexion_reussie",),
            ("invitation_acceptee",),
        ]

    def test_une_reprise_ecrit_compte_repris(self, accord: Acceptation) -> None:
        personne = accord.compte()
        accord.accepte(personne, reprise=True)
        assert accord.fabrique.admin.execute(EVENEMENTS, (personne,)).fetchall() == [
            ("connexion_reussie",),
            ("compte_repris",),
            ("invitation_acceptee",),
        ]

    def test_une_reprise_ferme_les_sessions_d_auth_et_une_creation_n_y_touche_pas(
        self, accord: Acceptation
    ) -> None:
        repris, neuf = accord.compte(), accord.compte(courriel=adresse())
        for personne in (repris, neuf):
            accord.fabrique.admin.execute(
                "insert into auth.sessions (id, user_id) values (%s, %s)", (uuid4(), personne)
            )
        accord.accepte(repris, reprise=True)
        assert accord.fabrique.admin.execute(
            "select count(*) from auth.sessions where user_id = %s", (repris,)
        ).fetchone() == (0,)
        assert accord.fabrique.admin.execute(
            "select count(*) from auth.sessions where user_id = %s", (neuf,)
        ).fetchone() == (1,)

    def test_l_adresse_du_compte_se_compare_sans_la_casse(self, accord: Acceptation) -> None:
        personne = accord.compte(courriel=accord.lien.adresse.upper())
        assert accord.accepte(personne)[0] == "acceptee"

    def test_la_session_presentee_est_revoquee(self, fabrique: Fabrique, accord: Acceptation) -> None:
        personne = accord.compte()
        autre = fabrique.personne(fabrique.foyer())
        presentee = fabrique.session(autre.id)
        etat, _ = accord.accepte(personne, ancienne=presentee.empreinte)
        assert etat == "acceptee"
        assert fabrique.admin.execute(
            "select revoked_at is not null from public.login_session where id = %s", (presentee.id,)
        ).fetchone() == (True,)


class TestRefusDuLien:
    @pytest.mark.parametrize(
        ("colonnes", "attendu"),
        [
            ({"accepted_at": datetime.now(UTC)}, "utilisee"),
            ({"revoked_at": datetime.now(UTC)}, "revoquee"),
            (
                {
                    "created_at": datetime.now(UTC) - timedelta(days=2),
                    "expires_at": datetime.now(UTC) - timedelta(seconds=1),
                },
                "expiree",
            ),
            ({"invited_email": None}, "inconnue"),
        ],
    )
    def test_un_lien_refuse_ne_cree_rien(
        self, fabrique: Fabrique, hote: Personne, colonnes: dict[str, Any], attendu: str
    ) -> None:
        accord = Acceptation(fabrique, hote, **colonnes)
        try:
            personne = accord.compte()
            assert accord.accepte(personne) == (attendu, None)
            assert fabrique.admin.execute(PROFIL, (personne,)).fetchone() is None
            assert fabrique.admin.execute(EVENEMENTS, (personne,)).fetchall() == []
        finally:
            accord.nettoie()

    def test_un_jeton_inconnu_est_refuse(self, accord: Acceptation, fabrique: Fabrique) -> None:
        personne = accord.compte()
        ligne = fabrique.admin.execute(
            ACCEPTE,
            (
                octets(),
                personne,
                None,
                octets(),
                "a",
                "b",
                None,
                None,
                None,
                None,
                False,
                None,
                datetime.now(UTC),
            ),
        ).fetchone()
        assert ligne == ("inconnue", None)


class TestLeCodeQuandLHoteDetientLeJeton:
    def test_sans_code_le_refus_est_un_code_incorrect_et_rien_ne_change(self, secours: Acceptation) -> None:
        personne = secours.compte()
        assert secours.accepte(personne) == ("code_incorrect", None)
        aucun_effet(secours, personne)

    def test_un_faux_code_compte_un_essai_et_se_valide(self, secours: Acceptation) -> None:
        personne = secours.compte()
        demande, _ = secours.code()
        assert secours.accepte(personne, code=(demande, octets())) == ("code_incorrect", None)
        assert secours.fabrique.admin.execute(
            "select attempts from public.login_code where id = %s", (demande,)
        ).fetchone() == (1,)
        aucun_effet(secours, personne)

    def test_le_bon_code_accepte_et_se_consomme(self, secours: Acceptation) -> None:
        personne = secours.compte()
        code = secours.code()
        assert secours.accepte(personne, code=code)[0] == "acceptee"
        assert secours.fabrique.admin.execute(
            "select used_at is not null from public.login_code where id = %s", (code[0],)
        ).fetchone() == (True,)

    def test_un_empreinte_de_code_nulle_n_est_jamais_un_bon_code(self, secours: Acceptation) -> None:
        personne = secours.compte()
        demande, _ = secours.code()
        ligne = secours.fabrique.admin.execute(
            ACCEPTE,
            (
                secours.lien.empreinte,
                personne,
                None,
                octets(),
                "autre",
                "autre",
                None,
                demande,
                secours.lien.cle,
                None,
                False,
                None,
                datetime.now(UTC),
            ),
        ).fetchone()
        assert ligne == ("code_incorrect", None)
        aucun_effet(secours, personne)

    def test_le_code_d_un_autre_lien_ne_sert_pas(
        self, fabrique: Fabrique, secours: Acceptation, hote: Personne
    ) -> None:
        autre = Acceptation(fabrique, hote, delivered_by_host=True)
        try:
            personne = secours.compte()
            assert secours.accepte(personne, code=autre.code())[0] == "code_incorrect"
        finally:
            autre.nettoie()

    def test_un_code_dit_avant_tout_refus_qui_parlerait_du_compte(
        self, fabrique: Fabrique, secours: Acceptation
    ) -> None:
        # Un profil existe déjà ET le foyer est complet : sans le bon code, rien de cela ne se dit.
        membre = fabrique.personne(secours.hote.foyer_id)
        courriel = fabrique.admin.execute(
            "select email from auth.users where id = %s", (membre.id,)
        ).fetchone()
        assert courriel is not None
        assert secours.accepte(membre.id) == ("code_incorrect", None)

    def test_un_refus_apres_le_code_ne_le_brule_pas(self, fabrique: Fabrique, secours: Acceptation) -> None:
        fabrique.personne(secours.hote.foyer_id)  # le foyer est complet
        personne = secours.compte()
        code = secours.code()
        assert secours.accepte(personne, code=code)[0] == "foyer_complet"
        assert fabrique.admin.execute(
            "select used_at, attempts from public.login_code where id = %s", (code[0],)
        ).fetchone() == (None, 0)

    def test_le_cinquieme_faux_essai_tue_le_code_meme_pour_le_bon(self, secours: Acceptation) -> None:
        personne = secours.compte()
        demande, bon = secours.code()
        for _ in range(5):
            assert secours.accepte(personne, code=(demande, octets()))[0] == "code_incorrect"
        assert secours.accepte(personne, code=(demande, bon))[0] == "code_incorrect"


class TestRefusDuFoyerEtDuCompte:
    def test_un_foyer_complet_refuse_sans_consommer_le_lien(
        self, fabrique: Fabrique, accord: Acceptation
    ) -> None:
        fabrique.personne(accord.hote.foyer_id)
        personne = accord.compte()
        assert accord.accepte(personne) == ("foyer_complet", None)
        aucun_effet(accord, personne)

    def test_une_personne_deja_membre_d_un_foyer_est_refusee(
        self, fabrique: Fabrique, accord: Acceptation
    ) -> None:
        autre_foyer = fabrique.personne(fabrique.foyer())
        courriel = fabrique.admin.execute(
            "select email from auth.users where id = %s", (autre_foyer.id,)
        ).fetchone()
        assert courriel is not None
        fabrique.admin.execute(
            "update public.invite_link set invited_email = %s where id = %s", (courriel[0], accord.lien.id)
        )
        assert accord.accepte(autre_foyer.id) == ("a_deja_un_profil", None)
        assert accord.ligne_du_lien()[0] is None

    def test_une_adresse_differente_est_refusee_et_le_lien_reste_valable(self, accord: Acceptation) -> None:
        personne = accord.compte(courriel=adresse())
        assert accord.accepte(personne) == ("adresse_differente", None)
        aucun_effet(accord, personne)

    def test_une_personne_inconnue_est_refusee(self, accord: Acceptation) -> None:
        assert accord.accepte(uuid4()) == ("adresse_differente", None)

    @pytest.mark.parametrize(
        "colonnes",
        [
            {"deleted_at": datetime(2026, 1, 1, tzinfo=UTC)},
            {"banned_until": datetime(2999, 1, 1, tzinfo=UTC)},
        ],
    )
    def test_un_compte_banni_ou_supprime_est_refuse_avant_toute_ecriture(
        self, accord: Acceptation, colonnes: dict[str, Any]
    ) -> None:
        personne = accord.compte(**colonnes)
        assert accord.accepte(personne) == ("compte_refuse", None)
        aucun_effet(accord, personne)


class TestCompteExterne:
    def test_une_identite_d_un_autre_fournisseur_ajoutee_apres_la_lecture_est_refusee(
        self, accord: Acceptation
    ) -> None:
        personne = accord.compte()
        accord.fabrique.admin.execute(
            "insert into auth.identities (provider_id, user_id, identity_data, provider)"
            " values (%s, %s, '{}'::jsonb, 'google')",
            (uuid4().hex, personne),
        )
        assert accord.accepte(personne) == ("compte_refuse", None)
        aucun_effet(accord, personne)


class TestAtomicite:
    def test_une_erreur_de_la_base_annule_tout_et_le_lien_reste_valable(self, secours: Acceptation) -> None:
        personne = secours.compte()
        code = secours.code()
        with pytest.raises(errors.CheckViolation):
            secours.accepte(personne, code=code, empreinte_de_session=b"trop court")
        aucun_effet(secours, personne)
        assert secours.fabrique.admin.execute(
            "select used_at from public.login_code where id = %s", (code[0],)
        ).fetchone() == (None,)
        assert secours.accepte(personne, code=code)[0] == "acceptee"  # la tentative suivante réussit

    @pytest.mark.parametrize("prenom", ["", "Léa2", "Lé@", "a" * 31, "Léa", " ", "Léa‮"])
    def test_un_prenom_indigne_est_refuse_par_la_base_et_rien_ne_change(
        self, accord: Acceptation, prenom: str
    ) -> None:
        personne = accord.compte()
        with pytest.raises(errors.InvalidParameterValue):
            accord.accepte(personne, prenom=prenom)
        aucun_effet(accord, personne)

    def test_des_octets_de_mauvaise_taille_sont_refuses(
        self, accord: Acceptation, fabrique: Fabrique
    ) -> None:
        personne = accord.compte()
        with pytest.raises(errors.InvalidParameterValue):
            fabrique.admin.execute(
                ACCEPTE,
                (
                    accord.lien.empreinte,
                    personne,
                    None,
                    octets(),
                    "a",
                    "b",
                    None,
                    None,
                    b"court",
                    None,
                    False,
                    None,
                    datetime.now(UTC),
                ),
            )


class TestCourses:
    async def test_deux_acceptations_du_meme_lien_n_en_font_qu_une(self, accord: Acceptation) -> None:
        personne = accord.compte()

        def lance() -> tuple[str, UUID | None]:
            with connecte(DSN_ADMIN) as cx:
                resultat = accord.accepte(personne, connexion=cx)
                cx.commit()
                return resultat

        etats = await asyncio.gather(*(asyncio.to_thread(lance) for _ in range(2)))
        assert sorted(e[0] for e in etats) == ["acceptee", "utilisee"]
        assert accord.fabrique.admin.execute(
            "select count(*) from public.login_session where person_id = %s", (personne,)
        ).fetchone() == (1,)

    async def test_le_foyer_garde_ses_deux_places_sous_deux_acceptations_simultanees(
        self, fabrique: Fabrique, hote: Personne
    ) -> None:
        """Foyer d'un membre, deux liens, deux acceptations en même temps : une seule passe."""
        accords = [Acceptation(fabrique, hote), Acceptation(fabrique, hote)]
        try:
            personnes = [a.compte() for a in accords]

            def lance(i: int) -> tuple[str, UUID | None]:
                with connecte(DSN_ADMIN) as cx:
                    resultat = accords[i].accepte(personnes[i], connexion=cx)
                    cx.commit()
                    return resultat

            etats = await asyncio.gather(*(asyncio.to_thread(lance, i) for i in range(2)))
            assert sorted(e[0] for e in etats) == ["acceptee", "foyer_complet"]
            assert fabrique.admin.execute(
                "select count(*) from public.user_profile where household_id = %s", (hote.foyer_id,)
            ).fetchone() == (2,)
        finally:
            for a in accords:
                a.nettoie()


class TestAdresseDuLien:
    def adresse_de(self, accord: Acceptation) -> object:
        ligne = accord.fabrique.admin.execute(
            "select public.adresse_d_une_invitation(%s)", (accord.lien.empreinte,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]

    def test_un_lien_valide_rend_son_adresse(self, accord: Acceptation) -> None:
        assert self.adresse_de(accord) == accord.lien.adresse

    def test_un_lien_accepte_ne_rend_plus_rien_et_l_adresse_est_effacee(self, accord: Acceptation) -> None:
        accord.accepte(accord.compte())
        assert self.adresse_de(accord) is None

    @pytest.mark.parametrize("colonne", ["revoked_at = now()", "expires_at = now() - interval '1 second'"])
    def test_un_lien_fini_ne_rend_rien(self, accord: Acceptation, colonne: str) -> None:
        accord.fabrique.admin.execute(
            f"update public.invite_link set created_at = now() - interval '2 days', {colonne} where id = %s",  # noqa: S608
            (accord.lien.id,),
        )
        assert self.adresse_de(accord) is None

    def test_un_jeton_inconnu_ne_rend_rien(self, accord: Acceptation) -> None:
        ligne = accord.fabrique.admin.execute(
            "select public.adresse_d_une_invitation(%s)", (octets(),)
        ).fetchone()
        assert ligne == (None,)
