"""0.4bis S13a (base) : la migration 0167, éprouvée sans la route.

La lecture d'un lien sans effet, le code d'invitation (demande, vérification), le compte de l'adresse, contre la
base locale. Données inventées.
"""

# ruff: noqa: E501

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique, Personne
from _liens import DEMANDE, LIT, VERIFIE, Lien, adresse, octets
from psycopg import errors

pytestmark = pytest.mark.integration


CODE = "select attempts, used_at, revoked_at, person_id, invitation_id, purpose from public.login_code where id = %s"
LIEN = "select opened_at, accepted_at, revoked_at, resend_count from public.invite_link where id = %s"


@pytest.fixture
def hote(fabrique: Fabrique) -> Iterator[Personne]:
    personne = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute(
        "update public.user_profile set display_name = 'Camille' where id = %s", (personne.id,)
    )
    yield personne
    fabrique.admin.execute("delete from public.security_event where person_id = %s", (personne.id,))


@pytest.fixture
def lien(fabrique: Fabrique, hote: Personne) -> Lien:
    return Lien(fabrique, hote.foyer_id, hote.id)


class TestLecture:
    def test_un_lien_valide_rend_le_foyer_et_les_prenoms_sans_rien_ecrire(
        self, fabrique: Fabrique, hote: Personne, lien: Lien
    ) -> None:
        etat, id_, foyer, nom_de_l_hote, prenom, par_l_hote, complet = lien.lit()
        assert (etat, id_, foyer, nom_de_l_hote, prenom, par_l_hote, complet) == (
            "valide",
            lien.id,
            hote.foyer_id,
            "Camille",
            "Léa",
            False,
            False,
        )
        assert fabrique.admin.execute(LIEN, (lien.id,)).fetchone() == (None, None, None, 0)

    def test_la_lecture_ne_rend_jamais_l_adresse(self, lien: Lien) -> None:
        assert lien.adresse not in repr(lien.lit())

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
    def test_les_etats_d_un_lien_refuse(
        self, fabrique: Fabrique, hote: Personne, colonnes: dict[str, Any], attendu: str
    ) -> None:
        assert Lien(fabrique, hote.foyer_id, hote.id, **colonnes).lit()[0] == attendu

    def test_un_jeton_inconnu_rend_une_seule_ligne_vide(self, fabrique: Fabrique) -> None:
        lignes = fabrique.admin.execute(LIT, (octets(), datetime.now(UTC))).fetchall()
        assert lignes == [("inconnue", None, None, None, None, False, False)]

    def test_le_prenom_de_l_hote_se_rend_pour_un_lien_echu_depuis_moins_de_sept_jours(
        self, fabrique: Fabrique, hote: Personne
    ) -> None:
        en_grace = Lien(
            fabrique,
            hote.foyer_id,
            hote.id,
            created_at=datetime.now(UTC) - timedelta(days=10),
            expires_at=datetime.now(UTC) - timedelta(days=3),
        )
        assert en_grace.lit()[:4:3] == ("expiree", "Camille")
        trop_ancien = Lien(
            fabrique,
            hote.foyer_id,
            hote.id,
            invited_email=adresse(),
            created_at=datetime.now(UTC) - timedelta(days=20),
            expires_at=datetime.now(UTC) - timedelta(days=9),
        )
        assert trop_ancien.lit()[:4:3] == ("expiree", None)

    def test_un_foyer_de_deux_est_complet_et_delivered_by_host_se_lit(
        self, fabrique: Fabrique, hote: Personne
    ) -> None:
        secours = Lien(fabrique, hote.foyer_id, hote.id, delivered_by_host=True)
        assert (secours.lit()[5], secours.lit()[6]) == (True, False)
        fabrique.personne(hote.foyer_id)
        assert secours.lit()[6] is True


class TestDemandeDuCode:
    def test_ecrit_un_code_lie_au_lien_sans_personne_et_rend_l_adresse_du_lien(
        self, fabrique: Fabrique, lien: Lien
    ) -> None:
        etat, demande, nouveau, destinataire = lien.demande()
        assert (etat, nouveau, destinataire) == ("valide", True, lien.adresse)
        assert fabrique.admin.execute(CODE, (demande,)).fetchone() == (
            0,
            None,
            None,
            None,
            lien.id,
            "invitation",
        )

    def test_un_code_de_moins_de_60_secondes_n_est_pas_remplace(self, fabrique: Fabrique, lien: Lien) -> None:
        debut = datetime.now(UTC)
        premier = lien.demande(debut)
        second = lien.demande(debut + timedelta(seconds=59))
        assert (second[1], second[2]) == (premier[1], False)
        assert fabrique.admin.execute(
            "select count(*) from public.login_code where invitation_id = %s", (lien.id,)
        ).fetchone() == (1,)

    def test_apres_60_secondes_le_code_precedent_est_revoque_et_un_seul_reste_actif(
        self, fabrique: Fabrique, lien: Lien
    ) -> None:
        debut = datetime.now(UTC)
        premier = lien.demande(debut)
        second = lien.demande(debut + timedelta(seconds=61))
        assert (second[1] != premier[1], second[2]) == (True, True)
        ancien = fabrique.admin.execute(CODE, (premier[1],)).fetchone()
        assert ancien is not None
        assert ancien[2] is not None
        assert fabrique.admin.execute(
            "select count(*) from public.login_code where invitation_id = %s and revoked_at is null and used_at is null",
            (lien.id,),
        ).fetchone() == (1,)

    def test_un_code_mort_aux_cinq_essais_se_remplace_sans_attendre(
        self, fabrique: Fabrique, lien: Lien
    ) -> None:
        debut = datetime.now(UTC)
        premier = lien.demande(debut, code_hash=octets())
        for _ in range(5):
            assert lien.verifie(premier[1], octets(), debut) is False
        second = lien.demande(debut + timedelta(seconds=5))
        assert (second[1] != premier[1], second[2]) == (True, True)

    def test_le_code_vaut_dix_minutes(self, fabrique: Fabrique, lien: Lien) -> None:
        debut = datetime.now(UTC)
        _, demande, *_ = lien.demande(debut)
        ligne = fabrique.admin.execute(
            "select expires_at - created_at from public.login_code where id = %s", (demande,)
        ).fetchone()
        assert ligne == (timedelta(minutes=10),)

    @pytest.mark.parametrize("colonne", ["accepted_at", "revoked_at"])
    def test_un_lien_fini_ne_recoit_aucun_code(self, fabrique: Fabrique, lien: Lien, colonne: str) -> None:
        fabrique.admin.execute(f"update public.invite_link set {colonne} = now() where id = %s", (lien.id,))  # noqa: S608
        etat, demande, nouveau, destinataire = lien.demande()
        assert (etat, demande, nouveau, destinataire) == (
            "utilisee" if colonne == "accepted_at" else "revoquee",
            None,
            False,
            None,
        )
        assert fabrique.admin.execute(
            "select count(*) from public.login_code where invitation_id = %s", (lien.id,)
        ).fetchone() == (0,)

    def test_un_lien_echu_ou_inconnu_ne_recoit_aucun_code(self, fabrique: Fabrique, lien: Lien) -> None:
        etat = lien.demande(datetime.now(UTC) + timedelta(days=8))[0]
        assert etat == "expiree"
        inconnu = fabrique.admin.execute(DEMANDE, (octets(), uuid4(), octets(), octets(), datetime.now(UTC)))
        assert inconnu.fetchone() == ("inconnue", None, False, None)

    def test_la_demande_refuse_des_octets_de_mauvaise_taille(self, fabrique: Fabrique, lien: Lien) -> None:
        with pytest.raises(errors.InvalidParameterValue):
            fabrique.admin.execute(DEMANDE, (lien.empreinte, uuid4(), b"court", octets(), datetime.now(UTC)))

    def test_un_code_d_invitation_ne_connecte_jamais(self, fabrique: Fabrique, lien: Lien) -> None:
        _, demande, *_ = lien.demande()
        ouverture = fabrique.admin.execute(
            "select ouverte from private.ouvre_une_session_par_code(%s, %s, %s, %s, 'a', 'b', null, now(), null)",
            (demande, lien.cle, octets(), octets()),
        ).fetchone()
        assert ouverture == (False,)

    def test_un_code_d_invitation_avec_une_personne_et_le_bon_hash_ne_connecte_pas_non_plus(
        self, fabrique: Fabrique, hote: Personne, lien: Lien
    ) -> None:
        bon = octets()
        identifiant = uuid4()
        fabrique.admin.execute(
            "insert into public.login_code (id, account_key, person_id, code_hash, purpose, invitation_id)"
            " values (%s, %s, %s, %s, 'invitation', %s)",
            (identifiant, lien.cle, hote.id, bon, lien.id),
        )
        ouverture = fabrique.admin.execute(
            "select ouverte from private.ouvre_une_session_par_code(%s, %s, %s, %s, 'autre', 'autre', null, now(), null)",
            (identifiant, lien.cle, bon, octets()),
        ).fetchone()
        assert ouverture == (False,)

    async def test_deux_demandes_simultanees_ne_font_qu_un_code_et_aucune_erreur(
        self, fabrique: Fabrique, lien: Lien
    ) -> None:
        def demande() -> tuple[Any, ...]:
            with connecte(DSN_ADMIN) as cx:
                ligne = lien.demande_sur(cx)
                cx.commit()
                return ligne

        resultats = await asyncio.gather(*(asyncio.to_thread(demande) for _ in range(4)))
        assert {r[0] for r in resultats} == {"valide"}
        assert len({r[1] for r in resultats}) == 1  # le code déjà parti n'est pas remplacé
        assert sum(1 for r in resultats if r[2]) == 1
        assert fabrique.admin.execute(
            "select count(*) from public.login_code where invitation_id = %s and revoked_at is null",
            (lien.id,),
        ).fetchone() == (1,)

    def test_le_code_part_avec_le_lien(self, fabrique: Fabrique, hote: Personne, lien: Lien) -> None:
        _, demande, *_ = lien.demande()
        fabrique.admin.execute("delete from public.invite_link where id = %s", (lien.id,))
        assert fabrique.admin.execute(CODE, (demande,)).fetchone() is None


class TestVerificationDuCode:
    def test_le_bon_code_est_reconnu_sans_etre_consomme(self, fabrique: Fabrique, lien: Lien) -> None:
        empreinte = octets()
        _, demande, *_ = lien.demande(code_hash=empreinte)
        assert lien.verifie(demande, empreinte) is True
        assert lien.verifie(demande, empreinte) is True
        assert fabrique.admin.execute(CODE, (demande,)).fetchone() == (
            0,
            None,
            None,
            None,
            lien.id,
            "invitation",
        )

    def test_un_faux_code_compte_un_essai_et_le_cinquieme_tue_la_ligne(
        self, fabrique: Fabrique, lien: Lien
    ) -> None:
        bon = octets()
        _, demande, *_ = lien.demande(code_hash=bon)
        for essais in range(1, 6):
            assert lien.verifie(demande, octets()) is False
            ligne = fabrique.admin.execute(CODE, (demande,)).fetchone()
            assert ligne is not None
            assert ligne[0] == essais
        assert lien.verifie(demande, bon) is False

    def test_le_bon_code_au_cinquieme_essai_passe(self, lien: Lien) -> None:
        bon = octets()
        _, demande, *_ = lien.demande(code_hash=bon)
        for _ in range(4):
            assert lien.verifie(demande, octets()) is False
        assert lien.verifie(demande, bon) is True

    def test_un_code_echu_ou_remplace_est_refuse(self, lien: Lien) -> None:
        premier = octets()
        debut = datetime.now(UTC)
        _, demande, *_ = lien.demande(debut, code_hash=premier)
        assert lien.verifie(demande, premier, debut + timedelta(minutes=10, seconds=1)) is False
        _, suivante, *_ = lien.demande(debut + timedelta(seconds=61))
        assert lien.verifie(demande, premier, debut + timedelta(seconds=62)) is False
        assert suivante != demande

    def test_le_code_d_un_autre_lien_ou_d_une_autre_cle_ne_compte_rien(
        self, fabrique: Fabrique, hote: Personne, lien: Lien
    ) -> None:
        bon = octets()
        _, demande, *_ = lien.demande(code_hash=bon)
        autre = Lien(fabrique, hote.foyer_id, hote.id)
        assert autre.verifie(demande, bon) is False
        assert fabrique.admin.execute(
            VERIFIE, (lien.empreinte, demande, octets(), bon, datetime.now(UTC))
        ).fetchone() == (False,)
        ligne = fabrique.admin.execute(CODE, (demande,)).fetchone()
        assert ligne is not None
        assert ligne[0] == 0

    def test_une_demande_inconnue_ou_un_jeton_inconnu_est_refuse(
        self, lien: Lien, fabrique: Fabrique
    ) -> None:
        assert lien.verifie(uuid4(), octets()) is False
        assert fabrique.admin.execute(
            VERIFIE, (octets(), uuid4(), octets(), octets(), datetime.now(UTC))
        ).fetchone() == (False,)

    def test_un_code_de_connexion_ne_prouve_pas_un_lien(self, fabrique: Fabrique, lien: Lien) -> None:
        bon = octets()
        identifiant = uuid4()
        fabrique.admin.execute(
            "insert into public.login_code (id, account_key, code_hash) values (%s, %s, %s)",
            (identifiant, lien.cle, bon),
        )
        assert lien.verifie(identifiant, bon) is False


class TestContraintes:
    def test_un_code_d_invitation_exige_un_lien_et_un_autre_but_n_en_a_pas(
        self, fabrique: Fabrique, lien: Lien
    ) -> None:
        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(
                "insert into public.login_code (account_key, code_hash, purpose) values (%s, %s, 'invitation')",
                (octets(), octets()),
            )
        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(
                "insert into public.login_code (account_key, code_hash, invitation_id) values (%s, %s, %s)",
                (octets(), octets(), lien.id),
            )


class TestCompteDeLAdresse:
    @pytest.fixture
    def comptes(self, fabrique: Fabrique) -> Iterator[list[UUID]]:
        crees: list[UUID] = []
        yield crees
        fabrique.admin.execute("delete from auth.users where id = any(%s)", (crees,))

    def compte(self, fabrique: Fabrique, comptes: list[UUID], **colonnes: Any) -> tuple[UUID, str]:
        identifiant, courriel = uuid4(), adresse()
        valeurs = {"email": courriel} | colonnes
        fabrique.admin.execute(
            f"insert into auth.users (instance_id, id, aud, role, email_confirmed_at, created_at, updated_at, {', '.join(valeurs)})"  # noqa: S608
            f" values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated', now(), now(),"
            f" now(), {', '.join(['%s'] * len(valeurs))})",
            (identifiant, *valeurs.values()),
        )
        comptes.append(identifiant)
        return identifiant, courriel

    def lit(self, fabrique: Fabrique, courriel: str) -> list[tuple[Any, ...]]:
        return fabrique.admin.execute(
            "select * from public.compte_pour_acceptation(%s)", (courriel,)
        ).fetchall()

    def test_une_adresse_sans_compte_ne_rend_rien(self, fabrique: Fabrique) -> None:
        assert self.lit(fabrique, adresse()) == []

    def test_un_orphelin_sans_profil_est_une_reprise(self, fabrique: Fabrique, comptes: list[UUID]) -> None:
        identifiant, courriel = self.compte(fabrique, comptes)
        assert self.lit(fabrique, courriel) == [(identifiant, False, False, False)]

    def test_un_membre_de_foyer_a_un_profil(self, fabrique: Fabrique, hote: Personne) -> None:
        courriel = fabrique.admin.execute("select email from auth.users where id = %s", (hote.id,)).fetchone()
        assert courriel is not None
        assert self.lit(fabrique, courriel[0]) == [(hote.id, True, False, False)]

    @pytest.mark.parametrize(
        "colonnes",
        [
            {"is_sso_user": True},
            {"is_anonymous": True},
            {"deleted_at": datetime(2026, 1, 1, tzinfo=UTC)},
            {"banned_until": datetime(2999, 1, 1, tzinfo=UTC)},
        ],
    )
    def test_un_compte_qu_on_ne_reprend_pas_est_externe(
        self, fabrique: Fabrique, comptes: list[UUID], colonnes: dict[str, Any]
    ) -> None:
        identifiant, courriel = self.compte(fabrique, comptes, **colonnes)
        assert self.lit(fabrique, courriel) == [(identifiant, False, True, False)]

    def test_un_autre_fournisseur_que_l_email_est_externe(
        self, fabrique: Fabrique, comptes: list[UUID]
    ) -> None:
        identifiant, courriel = self.compte(fabrique, comptes)
        fabrique.admin.execute(
            "insert into auth.identities (provider_id, user_id, identity_data, provider)"
            " values (%s, %s, '{}'::jsonb, 'google')",
            (uuid4().hex, identifiant),
        )
        assert self.lit(fabrique, courriel) == [(identifiant, False, True, False)]

    def test_un_ancien_bannissement_echu_ne_rend_pas_externe(
        self, fabrique: Fabrique, comptes: list[UUID]
    ) -> None:
        identifiant, courriel = self.compte(fabrique, comptes, banned_until=datetime(2020, 1, 1, tzinfo=UTC))
        assert self.lit(fabrique, courriel) == [(identifiant, False, False, False)]

    def test_la_casse_de_l_adresse_en_base_ne_change_rien(
        self, fabrique: Fabrique, comptes: list[UUID]
    ) -> None:
        identifiant, _ = self.compte(fabrique, comptes, email=f"Majuscule-{uuid4().hex[:8]}@invites.test")
        courriel = fabrique.admin.execute("select lower(email) from auth.users where id = %s", (identifiant,))
        ligne = courriel.fetchone()
        assert ligne is not None
        assert self.lit(fabrique, ligne[0]) == [(identifiant, False, False, False)]

    def test_la_fonction_de_l_appli_en_ligne_garde_sa_signature(
        self, fabrique: Fabrique, comptes: list[UUID]
    ) -> None:
        identifiant, courriel = self.compte(fabrique, comptes)
        ligne = fabrique.admin.execute(
            "select * from public.compte_pour_invitation(%s)", (courriel,)
        ).fetchone()
        assert ligne == (identifiant, False)
