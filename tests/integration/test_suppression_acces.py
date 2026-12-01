"""0.4bis S14 : ce que `efface_mes_donnees()` emporte de l'accès d'une personne (0171) : codes, défis, clés,
liens, revenus du Budget, et ce que la personne inscrite dans `compte_a_supprimer` ne peut plus faire. En base
locale, données inventées. Les courses passent par `_course.py`.
"""

import json
from datetime import datetime, timedelta
from secrets import token_bytes
from uuid import UUID, uuid4

import psycopg
import psycopg.errors
import pytest
from _budget_foyers import Foyers
from _course import course
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]
REFUS = (False, None, None)
OUVRE = (
    "select ouverte, session, personne from public.ouvre_une_session_par_code(%s, %s, %s, %s, %s, %s, %s, %s)"
)
T0 = datetime.fromisoformat("2031-03-01T12:00:00+00:00")


def efface(admin: psycopg.Connection[Ligne], personne: UUID) -> None:
    with admin.transaction():
        en_tant_que(admin, personne)
        admin.execute("select public.efface_mes_donnees()")


def inscrits(admin: psycopg.Connection[Ligne], personne: UUID) -> int:
    return nombre(admin, "select count(*) from public.compte_a_supprimer where person_id = %s", personne)


def pose_un_lien(
    admin: psycopg.Connection[Ligne],
    foyer: UUID,
    hote: UUID | None,
    *,
    adresse: str | None,
    prenom: str | None = "Camille",
    acceptation: UUID | None = None,
) -> UUID:
    ligne = admin.execute(
        "insert into public.invite_link (household_id, created_by, token_hash, invited_email,"
        " invited_first_name, accepted_at, accepted_by)"
        " values (%s, %s, %s, %s, %s, case when %s::uuid is null then null else now() end, %s) returning id",
        (foyer, hote, token_bytes(32), adresse, prenom, acceptation, acceptation),
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def foyer_a_deux(fabrique: Fabrique) -> tuple[Personne, Personne]:
    foyer = fabrique.foyer()
    return fabrique.personne(foyer), fabrique.personne(foyer)


class TestCeQuiPart:
    def test_codes_defis_cles_sessions_et_idempotence_partent_et_la_personne_est_inscrite(
        self, fabrique: Fabrique
    ) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        session = fabrique.session(hote.id, ouverte_par="cle", ouverte_avec_la_cle=fabrique.cle(hote.id))
        admin.execute(
            "insert into public.login_code (id, account_key, person_id, code_hash) values (%s, %s, %s, %s)",
            (uuid4(), token_bytes(32), hote.id, token_bytes(32)),
        )
        admin.execute(
            "insert into public.webauthn_challenge (challenge, purpose, person_id, session_id)"
            " values (%s, 'registration', %s, %s)",
            (token_bytes(32), hote.id, session.id),
        )
        admin.execute(
            "insert into public.idempotency_key (person_id, key, method, path, fingerprint, status, body)"
            " values (%s, 'cle-un', 'POST', '/api/v1/x', %s, 201, '\\x00')",
            (hote.id, "0" * 64),
        )
        efface(admin, hote.id)
        restantes = admin.execute(
            "select (select count(*) from public.login_code where person_id = %(p)s),"
            " (select count(*) from public.webauthn_challenge where person_id = %(p)s),"
            " (select count(*) from public.webauthn_credential where person_id = %(p)s),"
            " (select count(*) from public.webauthn_user where person_id = %(p)s),"
            " (select count(*) from public.login_session where person_id = %(p)s),"
            " (select count(*) from public.idempotency_key where person_id = %(p)s)",
            {"p": hote.id},
        ).fetchone()
        assert restantes == (0, 0, 0, 0, 0, 0)
        assert inscrits(admin, hote.id) == 1

    def test_rejouer_l_effacement_ne_change_rien_et_n_ecrit_qu_un_evenement(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        avant = nombre(admin, "select count(*) from public.security_event where kind = 'compte_supprime'")
        efface(admin, hote.id)
        efface(admin, hote.id)
        apres = nombre(admin, "select count(*) from public.security_event where kind = 'compte_supprime'")
        assert inscrits(admin, hote.id) == 1
        assert apres - avant == 1
        admin.execute(
            "delete from public.security_event where kind = 'compte_supprime' and person_id is null"
        )

    def test_l_inscription_part_avec_le_compte_auth(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        efface(admin, hote.id)
        admin.execute("delete from auth.users where id = %s", (hote.id,))
        assert inscrits(admin, hote.id) == 0
        admin.execute(
            "delete from public.security_event where kind = 'compte_supprime' and person_id is null"
        )

    def test_l_appli_en_ligne_ne_laisse_aucune_inscription(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        with admin.transaction():
            en_tant_que(admin, hote.id)
            admin.execute("select public.delete_my_account()")
        assert inscrits(admin, hote.id) == 0
        assert nombre(admin, "select count(*) from auth.users where id = %s", hote.id) == 0
        admin.execute(
            "delete from public.security_event where kind = 'compte_supprime' and person_id is null"
        )

    def test_les_liens_de_l_hote_sont_revoques_sans_prenom_ni_adresse_et_leurs_codes_partent(
        self, fabrique: Fabrique
    ) -> None:
        admin = fabrique.admin
        hote, autre = foyer_a_deux(fabrique)
        en_attente = pose_un_lien(admin, hote.foyer_id, hote.id, adresse="invite@test.local")
        accepte = pose_un_lien(admin, hote.foyer_id, hote.id, adresse=None, acceptation=autre.id)
        de_l_autre = pose_un_lien(admin, hote.foyer_id, autre.id, adresse="autre@test.local")
        admin.execute(
            "insert into public.login_code (id, account_key, code_hash, purpose, invitation_id)"
            " values (%s, %s, %s, 'invitation', %s)",
            (uuid4(), token_bytes(32), token_bytes(32), en_attente),
        )
        efface(admin, hote.id)
        lien = admin.execute(
            "select revoked_at is not null, invited_email, invited_first_name, created_by"
            " from public.invite_link where id = %s",
            (en_attente,),
        ).fetchone()
        assert lien == (True, None, None, None)
        assert (
            nombre(admin, "select count(*) from public.login_code where invitation_id = %s", en_attente) == 0
        )
        terminee = admin.execute(
            "select revoked_at is null, accepted_by from public.invite_link where id = %s", (accepte,)
        ).fetchone()
        assert terminee == (True, autre.id)  # le lien accepté reste tel quel
        voisin = admin.execute(
            "select revoked_at is null, invited_email from public.invite_link where id = %s", (de_l_autre,)
        ).fetchone()
        assert voisin == (True, "autre@test.local")  # les liens de l'autre membre ne bougent pas

    def test_le_prenom_saisi_pour_l_invite_part_avec_son_compte(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        hote, invitee = foyer_a_deux(fabrique)
        lien = pose_un_lien(admin, hote.foyer_id, hote.id, adresse=None, acceptation=invitee.id)
        efface(admin, invitee.id)
        ligne = admin.execute(
            "select invited_first_name, revoked_at is null from public.invite_link where id = %s", (lien,)
        ).fetchone()
        assert ligne == (None, True)

    def test_le_revenu_et_le_nom_de_la_place_partent_et_les_propositions_perdent_le_revenu(
        self, foyers: Foyers
    ) -> None:
        admin = foyers.admin
        admin.execute(
            "insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)"
            " values (%s, 'review', %s, 1, %s::jsonb)",
            (
                foyers.a,
                foyers.place_lea,
                json.dumps(
                    [
                        {
                            "type": "income",
                            "seat_id": str(foyers.place_sam),
                            "before_cents": 260000,
                            "after_cents": 300000,
                        }
                    ]
                ),
            ),
        )
        efface(admin, foyers.sam)
        sam = admin.execute(
            "select person_id, income_cents, income_confirmed_at, share_accepted_at, display_name"
            " from public.budget_seat where id = %s",
            (foyers.place_sam,),
        ).fetchone()
        assert sam == (None, None, None, None, None)
        lea = admin.execute(
            "select person_id, income_cents from public.budget_seat where id = %s", (foyers.place_lea,)
        ).fetchone()
        assert lea == (foyers.lea, 260000)
        (changes,) = admin.execute(
            "select changes from public.budget_proposal where household_id = %s", (foyers.a,)
        ).fetchone() or ([],)
        assert changes == [{"type": "income", "seat_id": str(foyers.place_sam)}]
        assert "260000" not in json.dumps(changes) and "300000" not in json.dumps(changes)


class TestUneFoisInscrite:
    def test_la_personne_n_entre_plus_et_aucun_profil_ne_renait_pour_elle(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        efface(admin, hote.id)
        assert admin.execute("select private.personne_peut_entrer(%s)", (hote.id,)).fetchone() == (False,)
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState), admin.transaction():
            admin.execute(
                "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Revenu')",
                (hote.id, hote.foyer_id),
            )
        assert nombre(admin, "select count(*) from public.user_profile where id = %s", hote.id) == 0

    def test_une_personne_non_inscrite_entre_toujours(self, fabrique: Fabrique) -> None:
        hote, _ = foyer_a_deux(fabrique)
        assert fabrique.admin.execute("select private.personne_peut_entrer(%s)", (hote.id,)).fetchone() == (
            True,
        )

    def test_l_acceptation_voit_la_suppression_en_cours(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        adresse = admin.execute("select email from auth.users where id = %s", (hote.id,)).fetchone()
        assert adresse is not None
        avant = admin.execute("select en_suppression from public.compte_pour_acceptation(%s)", (adresse[0],))
        assert avant.fetchone() == (False,)
        efface(admin, hote.id)
        apres = admin.execute(
            "select id, a_un_profil, en_suppression from public.compte_pour_acceptation(%s)", (adresse[0],)
        )
        assert apres.fetchone() == (hote.id, False, True)

    def test_le_service_liste_les_personnes_a_finir_les_plus_anciennes_d_abord(
        self, fabrique: Fabrique
    ) -> None:
        admin = fabrique.admin
        premiere, _ = foyer_a_deux(fabrique)
        seconde, _ = foyer_a_deux(fabrique)
        efface(admin, premiere.id)
        efface(admin, seconde.id)
        admin.execute(
            "update public.compte_a_supprimer set created_at = now() - interval '1 day' where person_id = %s",
            (seconde.id,),
        )
        liste = [r[0] for r in admin.execute("select * from public.comptes_a_supprimer(500)").fetchall()]
        assert liste.index(seconde.id) < liste.index(premiere.id)
        assert len(admin.execute("select * from public.comptes_a_supprimer(1)").fetchall()) == 1


class TestCourses:
    async def test_une_connexion_par_code_en_vol_est_refusee_et_n_ouvre_aucune_session(
        self, base: Base, fabrique: Fabrique
    ) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        cle_de_compte, empreinte, code = token_bytes(32), token_bytes(32), uuid4()
        admin.execute(
            "insert into public.login_code (id, account_key, person_id, code_hash) values (%s, %s, %s, %s)",
            (code, cle_de_compte, hote.id, empreinte),
        )

        def suppression(a: psycopg.Connection[Ligne]) -> None:
            en_tant_que(a, hote.id)
            a.execute("select public.efface_mes_donnees()")

        async def connexion() -> tuple[object, ...]:
            async with base.connexion() as curseur:
                await curseur.execute(
                    OUVRE, (code, cle_de_compte, empreinte, token_bytes(32), "chrome", "linux", None, None)
                )
                ligne = await curseur.fetchone()
            assert ligne is not None
            return ligne["ouverte"], ligne["session"], ligne["personne"]

        assert await course(admin, suppression, connexion, "ouvre_une_session_par_code") == REFUS
        assert nombre(admin, "select count(*) from public.login_session where person_id = %s", hote.id) == 0

    async def test_un_lien_cree_pendant_la_suppression_de_l_hote_n_existe_pas(
        self, base: Base, fabrique: Fabrique
    ) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)

        def suppression(a: psycopg.Connection[Ligne]) -> None:
            en_tant_que(a, hote.id)
            a.execute("select public.efface_mes_donnees()")

        async def creation() -> str:
            try:
                async with base.personne(hote.id) as curseur:
                    await curseur.execute(
                        "select etat from public.cree_invitation_par_mail(%s, 'Camille', %s)",
                        (token_bytes(32), "invite@test.local"),
                    )
                    ligne = await curseur.fetchone()
            except psycopg.errors.ForeignKeyViolation:
                return "refusee"  # le profil a disparu entre la lecture du foyer et l'insertion du lien
            assert ligne is not None
            return str(ligne["etat"])

        assert await course(admin, suppression, creation, "cree_invitation_par_mail") in {
            "aucun_foyer",
            "refusee",
        }
        assert (
            nombre(
                admin, "select count(*) from public.invite_link where invited_email = %s", "invite@test.local"
            )
            == 0
        )


class TestLePlafondDeCodesParLien:
    def demande(self, admin: psycopg.Connection[Ligne], lien: bytes, quand: datetime) -> str:
        ligne = admin.execute(
            "select etat from private.demande_un_code_d_invitation(%s, %s, %s, %s, %s)",
            (lien, uuid4(), token_bytes(32), token_bytes(32), quand),
        ).fetchone()
        assert ligne is not None
        return str(ligne[0])

    def test_cinq_codes_par_lien_et_par_24_heures(self, fabrique: Fabrique) -> None:
        admin = fabrique.admin
        hote, _ = foyer_a_deux(fabrique)
        jeton = token_bytes(32)
        admin.execute(
            "insert into public.invite_link (household_id, created_by, token_hash, invited_email,"
            " invited_first_name, created_at, expires_at)"
            " values (%s, %s, %s, 'invite@test.local', 'Camille', %s, %s)",
            (hote.foyer_id, hote.id, jeton, T0 - timedelta(hours=1), T0 + timedelta(days=6)),
        )
        # Chaque code remplace le précédent après 60 secondes : cinq codes neufs, le sixième est refusé.
        for rang in range(5):
            assert self.demande(admin, jeton, T0 + timedelta(minutes=2 * rang)) == "valide", rang
        assert self.demande(admin, jeton, T0 + timedelta(minutes=12)) == "plafond"
        # Le mur tient pour qui détient le jeton, et se lève quand les plus anciens ont plus de 24 heures.
        assert self.demande(admin, jeton, T0 + timedelta(hours=23)) == "plafond"
        assert self.demande(admin, jeton, T0 + timedelta(hours=24, minutes=1)) == "valide"
