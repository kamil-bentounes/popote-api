"""0.4bis S12a (base) : la migration 0161 de l'invitation par mail, éprouvée sans la route.

Contraintes, création, compte rendu de l'envoi, ouverture du lien et purge, contre la base locale. Données
inventées.
"""

import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique, Personne
from psycopg import errors

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

CREE_A = "select * from private.cree_invitation_par_mail(%s, %s, %s, %s, %s)"
OUVRE = "select * from public.ouvre_une_invitation(%s)"
LIGNE = (
    "select invited_first_name, invited_email, mail_state, mail_sent_at, last_sent_at, resend_count,"
    " opened_at, delivered_by_host, expires_at, revoked_at from public.invite_link where id = %s"
)


@pytest.fixture
def moi(fabrique: Fabrique) -> Iterator[Personne]:
    personne = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute(
        "update public.user_profile set display_name = 'Camille' where id = %s", (personne.id,)
    )
    yield personne
    fabrique.admin.execute("delete from public.security_event where person_id = %s", (personne.id,))


def adresse() -> str:
    return f"invite-{uuid4().hex[:10]}@invites.test"


def empreinte() -> bytes:
    return hashlib.sha256(uuid4().bytes).digest()


def ligne(fabrique: Fabrique, id_: object) -> tuple[Any, ...]:
    trouvee = fabrique.admin.execute(LIGNE, (id_,)).fetchone()
    assert trouvee is not None
    return trouvee


def cree(
    fabrique: Fabrique, personne: Personne, *, a: datetime | None = None, email: str | None = None
) -> tuple[Any, ...]:
    creee = fabrique.admin.execute(
        CREE_A, (personne.id, empreinte(), "Léa", email or adresse(), a or datetime.now(UTC))
    ).fetchone()
    assert creee is not None
    return creee


class TestContraintes:
    @pytest.mark.parametrize(
        "prenom",
        [
            "",
            "Léa2",
            "Lé@",
            "Léa<",
            "Léa>",
            "Léa/",
            "Léa:",
            "Léa\\",
            "Léa\t",
            "a" * 31,
            " ",
            "Le\u0301a",
            "Léa\u202e",
            "Léa\u200b",
            "\u200b",
            "Léa(x)",
            "Léa\u00a0Zoé",
            "Léa\u3164",
        ],
    )
    def test_le_check_refuse_un_prenom_indigne(self, fabrique: Fabrique, moi: Personne, prenom: str) -> None:
        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(
                "insert into public.invite_link (household_id, token_hash, invited_first_name)"
                " values (%s, %s, %s)",
                (moi.foyer_id, empreinte(), prenom),
            )

    @pytest.mark.parametrize(
        "texte",
        [
            "A@b.fr",
            "a b@c.fr",
            "ab",
            "a@b@c.fr",
            " a@b.fr",
            "a@" + "b" * 260,
            "a@b.com>",
            "é@dé.fr",
            "a@b.com,c.fr",
        ],
    )
    def test_le_check_refuse_une_adresse_non_normalisee(
        self, fabrique: Fabrique, moi: Personne, texte: str
    ) -> None:
        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(
                "insert into public.invite_link (household_id, token_hash, invited_email)"
                " values (%s, %s, %s)",
                (moi.foyer_id, empreinte(), texte),
            )

    def test_le_check_d_echeance_va_jusqu_a_56_jours(self, fabrique: Fabrique, moi: Personne) -> None:
        fabrique.admin.execute(
            "insert into public.invite_link (household_id, token_hash, expires_at)"
            " values (%s, %s, now() + interval '55 days')",
            (moi.foyer_id, empreinte()),
        )
        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(
                "insert into public.invite_link (household_id, token_hash, expires_at)"
                " values (%s, %s, now() + interval '57 days')",
                (moi.foyer_id, empreinte()),
            )

    def test_le_nombre_de_renvois_est_borne_a_trois(self, fabrique: Fabrique, moi: Personne) -> None:
        with pytest.raises(errors.CheckViolation):
            fabrique.admin.execute(
                "insert into public.invite_link (household_id, token_hash, resend_count) values (%s, %s, 4)",
                (moi.foyer_id, empreinte()),
            )


class TestCreation:
    def test_cree_la_ligne_en_queued_et_rend_le_prenom_de_l_hote(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        creee = cree(fabrique, moi)
        assert (creee[0], creee[5]) == ("creee", "Camille")
        stocke = ligne(fabrique, creee[1])
        assert (stocke[0], stocke[2], stocke[3], stocke[5], stocke[7]) == ("Léa", "queued", None, 0, False)
        assert stocke[4] is not None

    def test_un_foyer_complet_ou_sans_foyer_refuse(self, fabrique: Fabrique, moi: Personne) -> None:
        fabrique.personne(moi.foyer_id)
        assert cree(fabrique, moi)[0] == "foyer_complet"
        sans_foyer = Personne(uuid4(), uuid4())
        assert cree(fabrique, sans_foyer)[0] == "aucun_foyer"

    def test_un_second_lien_pour_la_meme_adresse_est_refuse_un_lien_echu_est_remplace(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        texte = adresse()
        premier = cree(fabrique, moi, email=texte)
        assert cree(fabrique, moi, email=texte)[0] == "deja_en_attente"
        fabrique.admin.execute(
            "update public.invite_link set created_at = now() - interval '8 days',"
            " expires_at = now() - interval '1 day' where id = %s",
            (premier[1],),
        )
        remplace = cree(fabrique, moi, email=texte)
        assert remplace[0] == "creee"
        ancien = ligne(fabrique, premier[1])
        assert (ancien[1], ancien[9] is not None) == (None, True)

    def test_une_adresse_qui_a_deja_un_compte_est_invitee_comme_une_autre(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        existante = fabrique.admin.execute("select email from auth.users where id = %s", (moi.id,)).fetchone()
        assert existante is not None
        assert cree(fabrique, moi, email=existante[0])[0] == "creee"

    def test_le_quota_se_libere_a_24_heures_et_compte_les_anciens_liens(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        debut = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
        for i in range(10):
            assert (
                cree(fabrique, moi, a=debut + timedelta(minutes=i), email=f"a{i}@invites.test")[0] == "creee"
            )
        refus = cree(fabrique, moi, a=debut + timedelta(hours=23), email="z@invites.test")
        assert (refus[0], refus[4]) == ("quota", 3600)
        assert cree(fabrique, moi, a=debut + timedelta(hours=24), email="z@invites.test")[0] == "creee"

    def test_les_anciennes_fonctions_creent_toujours_un_lien_sans_adresse(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        ancienne = fabrique.admin.execute(
            "select etat, id from private.cree_invitation(%s, %s, now())", (moi.id, empreinte())
        ).fetchone()
        assert ancienne is not None
        assert ancienne[0] == "creee"
        assert ligne(fabrique, ancienne[1])[:3] == (None, None, None)


class TestOuverture:
    def lien(self, fabrique: Fabrique, personne: Personne, **colonnes: str) -> tuple[bytes, UUID]:
        creee = cree(fabrique, personne)
        if colonnes:
            affectations = ", ".join(f"{nom} = {valeur}" for nom, valeur in colonnes.items())
            fabrique.admin.execute(f"update public.invite_link set {affectations} where id = %s", (creee[1],))  # noqa: S608
        jeton = fabrique.admin.execute(
            "select token_hash from public.invite_link where id = %s", (creee[1],)
        ).fetchone()
        assert jeton is not None
        return bytes(jeton[0]), UUID(str(creee[1]))

    def ouvre(self, fabrique: Fabrique, empreinte_du_lien: bytes) -> tuple[Any, ...]:
        rendu = fabrique.admin.execute(OUVRE, (empreinte_du_lien,)).fetchone()
        assert rendu is not None
        return rendu

    def test_un_lien_valide_rend_les_prenoms_et_note_la_premiere_ouverture_seulement(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton, id_ = self.lien(fabrique, moi)
        rendu = self.ouvre(fabrique, jeton)
        assert (rendu[0], rendu[1], rendu[2], rendu[4]) == ("valide", "Camille", "Léa", False)
        premiere = ligne(fabrique, id_)[6]
        assert premiere is not None
        self.ouvre(fabrique, jeton)
        assert ligne(fabrique, id_)[6] == premiere

    @pytest.mark.parametrize(
        ("colonnes", "etat", "hote"),
        [
            ({"revoked_at": "now()"}, "revoquee", None),
            ({"accepted_at": "now()"}, "utilisee", None),
            (
                {"created_at": "now() - interval '10 days'", "expires_at": "now() - interval '3 days'"},
                "expiree",
                "Camille",
            ),
            (
                {"created_at": "now() - interval '20 days'", "expires_at": "now() - interval '8 days'"},
                "expiree",
                None,
            ),
        ],
    )
    def test_un_lien_fini_dit_son_etat_n_est_pas_ouvert_et_ne_montre_l_hote_qu_en_grace(
        self, fabrique: Fabrique, moi: Personne, colonnes: dict[str, str], etat: str, hote: str | None
    ) -> None:
        jeton, id_ = self.lien(fabrique, moi, **colonnes)
        rendu = self.ouvre(fabrique, jeton)
        assert (rendu[0], rendu[1]) == (etat, hote)
        assert ligne(fabrique, id_)[6] is None

    def test_le_lien_de_secours_se_dit_et_un_jeton_inconnu_ne_rend_rien_d_autre(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        jeton, _ = self.lien(fabrique, moi, delivered_by_host="true")
        assert self.ouvre(fabrique, jeton)[4] is True
        assert self.ouvre(fabrique, empreinte()) == ("inconnue", None, None, None, False)


class TestNoteLEnvoi:
    NOTE = "select public.note_l_envoi(%s, %s)"

    def cree(self, fabrique: Fabrique, personne: Personne) -> UUID:
        creee = fabrique.admin.execute(
            CREE_A, (personne.id, empreinte(), "Léa", adresse(), datetime.now(UTC))
        ).fetchone()
        assert creee is not None
        return UUID(str(creee[1]))

    async def note(self, base: Base, personne: UUID, id_: UUID, etat: str) -> bool:
        async with base.personne(personne) as curseur:
            await curseur.execute(self.NOTE, (id_, etat))
            resultat = await curseur.fetchone()
        assert resultat is not None
        return bool(resultat["note_l_envoi"])

    async def test_note_une_fois_depuis_queued_seulement(
        self, base: Base, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = self.cree(fabrique, moi)
        assert await self.note(base, moi.id, id_, "accepted_by_provider") is True
        assert await self.note(base, moi.id, id_, "failed") is False
        assert ligne(fabrique, id_)[2] == "accepted_by_provider"

    async def test_un_autre_foyer_ne_note_pas_et_un_etat_inconnu_est_refuse(
        self, base: Base, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = self.cree(fabrique, moi)
        etrangere = fabrique.personne(fabrique.foyer())
        assert await self.note(base, etrangere.id, id_, "failed") is False
        assert ligne(fabrique, id_)[2] == "queued"
        with pytest.raises(errors.InvalidParameterValue):
            await self.note(base, moi.id, id_, "queued")

    async def test_un_lien_revoque_ne_se_note_plus(
        self, base: Base, fabrique: Fabrique, moi: Personne
    ) -> None:
        id_ = self.cree(fabrique, moi)
        fabrique.admin.execute(
            "update public.invite_link set revoked_at = now(), invited_email = null where id = %s", (id_,)
        )
        assert await self.note(base, moi.id, id_, "accepted_by_provider") is False


@pytest.mark.serie("lance une purge globale")
class TestPurge:
    def test_la_purge_efface_l_adresse_des_liens_finis_et_garde_celle_d_un_lien_en_grace(
        self, fabrique: Fabrique, moi: Personne
    ) -> None:
        maintenant = datetime(2026, 12, 25, tzinfo=UTC)

        def lien(creation: timedelta) -> UUID:
            creee = fabrique.admin.execute(
                CREE_A, (moi.id, empreinte(), "Léa", adresse(), maintenant - creation)
            ).fetchone()
            assert creee is not None
            return UUID(str(creee[1]))

        en_attente = lien(timedelta(days=1))
        en_grace = lien(timedelta(days=10))  # échu depuis 3 jours
        echu = lien(timedelta(days=16))  # échu depuis 9 jours
        accepte = lien(timedelta(days=2))
        revoque = lien(timedelta(days=2))
        fabrique.admin.execute(
            "update public.invite_link set accepted_at = %s where id = %s", (maintenant, accepte)
        )
        fabrique.admin.execute(
            "update public.invite_link set revoked_at = %s where id = %s", (maintenant, revoque)
        )
        fabrique.admin.execute("select private.purge_invite_link(%s)", (maintenant,))
        gardees = {id_ for id_ in (en_attente, en_grace) if ligne(fabrique, id_)[1] is not None}
        assert gardees == {en_attente, en_grace}
        assert all(ligne(fabrique, id_)[1] is None for id_ in (echu, accepte, revoque))
        assert ligne(fabrique, echu)[0] == "Léa"
