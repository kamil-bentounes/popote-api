"""0.4ter F9 (R1, R8) : `POST /api/v1/invitations/renewal-requests`, redemander un lien, sur la base locale.

Données inventées. La boîte de test garde les mails : aucun ne part. Un lien éligible (connu, ni accepté ni
annulé, hôte là, adresse gardée, échu depuis moins de sept jours) met au plus un mail par 24 heures glissantes
en file pour l'hôte ; tout autre jeton rend la même réponse, sans mail ni événement.
"""

import hashlib
import logging
import secrets
import statistics
import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from _cadre_acceptation import Cadre, LienDeTest
from _client import cookie
from _connexions import DSN_API, connecte
from psycopg.types.json import Jsonb
from test_connexion import ECRITURE
from test_demande_de_code import entetes_stables

from popote_api.infra.db import Base
from popote_api.infra.file_d_envoi import PRISE_PAR_DEFAUT, vide_la_file

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("une passe de la file prend les mails de tous les tests"),
]

ROUTE = "/api/v1/invitations/renewal-requests"
MESSAGE = "Si ce lien existe, la personne qui t'a invité le sait."
DEMANDE = "select attente_s, mail_id from public.demande_un_renouvellement(%s, %s, %s, %s, %s, %s)"
ECHU_EN_GRACE = {"expires_at": "now() - interval '2 days'", "created_at": "now() - interval '9 days'"}


async def demande(cadre: Cadre, jeton: str, **entetes: str) -> httpx.Response:
    cadre.banc.cles.append(cadre.banc.empreintes.cle_de_renouvellement_requise(jeton))
    return await cadre.post(ROUTE, {"token": jeton}, **entetes)


def file_de(cadre: Cadre) -> list[tuple[Any, ...]]:
    return cadre.banc.lignes(
        "select state, params, dedupe_key, deadline_at - created_at, concerned_persons, id"
        " from public.mail_outbox where kind = 'demande_de_lien' and person_id = %s order by created_at",
        cadre.hote.id,
    )


def demande_du_lien(cadre: Cadre, lien: UUID) -> tuple[Any, ...]:
    (ligne,) = cadre.banc.lignes(
        "select renewal_requested_at, renewal_mail_queued_at from public.invite_link where id = %s", lien
    )
    return ligne


def evenements(cadre: Cadre, lien: UUID) -> list[tuple[Any, ...]]:
    return cadre.banc.lignes(
        "select person_id, ip_hash from public.security_event"
        " where kind = 'renouvellement_demande' and invitation_id = %s",
        lien,
    )


def recule_le_dernier_mail(cadre: Cadre, lien: UUID, de: str) -> None:
    cadre.fabrique.admin.execute(
        "update public.invite_link set renewal_mail_queued_at = renewal_mail_queued_at - %s::interval"
        " where id = %s",
        (de, lien),
    )


def adresse_de(cadre: Cadre) -> str:
    return f"{cadre.hote.id.hex[:12]}@test.local"


def nouvelle_empreinte() -> tuple[str, bytes]:
    jeton = secrets.token_urlsafe(32)
    return jeton, hashlib.sha256(jeton.encode("ascii")).digest()


class TestUnLienEligible:
    async def test_un_lien_echu_en_grace_previent_l_hote_une_fois_apres_la_reponse(
        self, cadre: Cadre
    ) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        reponse = await demande(cadre, lien.jeton)
        assert (reponse.status_code, reponse.json()) == (202, {"message": MESSAGE})
        (message,) = cadre.boite.demandes_de_lien
        assert (message.destinataire, message.prenom_demandeur) == (adresse_de(cadre), "Léa")
        ((etat, params, cle, delai, cites, _),) = file_de(cadre)
        assert (etat, params, delai.total_seconds(), cites) == ("sent", {}, 24 * 3600, [])
        assert cle.startswith(f"{lien.id}:")
        demandee, mise_en_file = demande_du_lien(cadre, lien.id)
        assert demandee is not None and mise_en_file == demandee
        assert evenements(cadre, lien.id) == [
            (cadre.hote.id, cadre.banc.empreintes.cle_ip_requise(cadre.banc.ip))
        ]

    async def test_un_lien_encore_valable_previent_aussi_l_hote(self, cadre: Cadre) -> None:
        lien = cadre.lien()
        assert (await demande(cadre, lien.jeton)).status_code == 202
        assert len(cadre.boite.demandes_de_lien) == 1

    async def test_la_meme_demande_deux_fois_ne_met_qu_un_mail_en_file(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        await demande(cadre, lien.jeton)
        premiere, _ = demande_du_lien(cadre, lien.id)
        assert (await demande(cadre, lien.jeton)).status_code == 202
        assert len(file_de(cadre)) == 1 and len(cadre.boite.demandes_de_lien) == 1
        derniere, mise_en_file = demande_du_lien(cadre, lien.id)
        assert derniere > premiere and mise_en_file == premiere
        assert len(evenements(cadre, lien.id)) == 2

    async def test_la_fenetre_de_24_heures_est_glissante(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        await demande(cadre, lien.jeton)
        recule_le_dernier_mail(cadre, lien.id, "23 hours 59 minutes")
        await demande(cadre, lien.jeton)
        assert len(file_de(cadre)) == 1
        recule_le_dernier_mail(cadre, lien.id, "2 minutes")
        await demande(cadre, lien.jeton)
        premier, second = file_de(cadre)
        assert premier[2] != second[2] and len(cadre.boite.demandes_de_lien) == 2

    @pytest.mark.parametrize(
        "geste",
        [
            "select private.renvoie_une_invitation(%s, %s, %s, now())",
            "select private.donne_un_lien(%s, %s, %s, now())",
        ],
        ids=["renvoi", "lien de secours"],
    )
    async def test_un_renvoi_efface_la_demande_sans_rouvrir_la_fenetre_des_mails(
        self, cadre: Cadre, geste: str
    ) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        await demande(cadre, lien.jeton)
        jeton, empreinte = nouvelle_empreinte()
        cadre.fabrique.admin.execute(geste, (cadre.hote.id, lien.id, empreinte))
        demandee, mise_en_file = demande_du_lien(cadre, lien.id)
        assert demandee is None and mise_en_file is not None
        assert (await demande(cadre, jeton)).status_code == 202
        assert demande_du_lien(cadre, lien.id)[0] is not None
        assert len(file_de(cadre)) == 1

    async def test_une_annulation_efface_la_demande(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        await demande(cadre, lien.jeton)
        session = cookie(cadre.fabrique.session(cadre.hote.id))
        retrait = await cadre.banc.client().delete(
            f"/api/v1/me/invitations/{lien.id}", headers=session | ECRITURE
        )
        assert retrait.status_code == 204, retrait.text
        demandee, mise_en_file = demande_du_lien(cadre, lien.id)
        assert demandee is None and mise_en_file is not None

    async def test_la_liste_de_l_hote_montre_la_demande_pendant_la_grace(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        await demande(cadre, lien.jeton)
        reponse = await cadre.banc.client().get(
            "/api/v1/me/invitations", headers=cookie(cadre.fabrique.session(cadre.hote.id))
        )
        (invitation,) = [i for i in reponse.json()["items"] if i["id"] == str(lien.id)]
        assert invitation["status"] == "expired" and invitation["renewal_requested_at"] is not None

    async def test_une_invitation_acceptee_ne_montre_plus_la_demande(self, cadre: Cadre) -> None:
        lien = cadre.lien()
        await demande(cadre, lien.jeton)
        cadre.fabrique.admin.execute(
            "update public.invite_link set accepted_at = now(), invited_email = null where id = %s",
            (lien.id,),
        )
        reponse = await cadre.banc.client().get(
            "/api/v1/me/invitations", headers=cookie(cadre.fabrique.session(cadre.hote.id))
        )
        (invitation,) = [i for i in reponse.json()["items"] if i["id"] == str(lien.id)]
        assert invitation["status"] == "accepted" and invitation["renewal_requested_at"] is None


@pytest.mark.parametrize(
    "fabrique_le_jeton",
    [
        pytest.param(lambda c: c.lien(accepted_at="now()").jeton, id="accepte"),
        pytest.param(lambda c: c.lien(revoked_at="now()").jeton, id="annule"),
        pytest.param(
            lambda c: (
                c.lien(
                    expires_at="now() - interval '7 days 1 minute'", created_at="now() - interval '14 days'"
                ).jeton
            ),
            id="echu depuis plus de sept jours",
        ),
        pytest.param(lambda c: c.lien(invited_email=None).jeton, id="sans adresse"),
        pytest.param(lambda c: c.lien(created_by=None).jeton, id="hote parti"),
        pytest.param(lambda c: secrets.token_urlsafe(32), id="inconnu"),
        pytest.param(lambda c: "pas un jeton", id="mal forme"),
        pytest.param(lambda c: "x" * 256, id="256 caracteres"),
    ],
)
async def test_tout_autre_jeton_rend_la_meme_reponse_sans_mail_ni_evenement(
    cadre: Cadre, fabrique_le_jeton: Callable[[Cadre], str]
) -> None:
    eligible = await demande(cadre, cadre.lien(**ECHU_EN_GRACE).jeton)
    cadre.boite.demandes_de_lien.clear()
    autre = await demande(cadre, fabrique_le_jeton(cadre))
    assert (autre.status_code, autre.json()) == (eligible.status_code, eligible.json())
    assert entetes_stables(autre) == entetes_stables(eligible)
    assert cadre.boite.demandes_de_lien == [] and len(file_de(cadre)) == 1
    assert cadre.banc.lignes(
        "select count(*) from public.security_event where kind = 'renouvellement_demande'"
        " and invitation_id = any(%s)",
        cadre.liens,
    ) == [(1,)]
    assert cadre.banc.lignes(
        "select count(*) from public.invite_link where id = any(%s) and renewal_requested_at is not null",
        cadre.liens,
    ) == [(1,)]


async def test_le_temps_est_du_meme_ordre_de_grandeur(cadre_de: Callable[..., Cadre]) -> None:
    """Garde l'ordre de grandeur (ni parcours de table, ni envoi synchrone) : un lien connu prend un verrou et
    écrit un événement, un lien inconnu fait une écriture de même forme sur la ligne de limite."""
    cadre = cadre_de(renouvellement_demandes_par_lien=10_000)
    connu = cadre.lien(**ECHU_EN_GRACE).jeton
    await demande(cadre, connu)  # le mail de la fenêtre part ici : la mesure suit le même chemin

    async def mediane(jeton: str, debut_ip: int) -> float:
        durees = []
        for i in range(30):  # une IP à chaque appel : jamais de 429
            ip = f"198.51.{debut_ip}.{i + 1}"
            cadre.banc.cles.append(cadre.banc.empreintes.cle_ip_requise(ip))
            client = cadre.banc.client(ip)
            avant = time.perf_counter()
            await client.post(ROUTE, json={"token": jeton}, headers=ECRITURE)
            durees.append(time.perf_counter() - avant)
        return statistics.median(durees)

    inconnu = secrets.token_urlsafe(32)
    cadre.banc.cles.append(cadre.banc.empreintes.cle_de_renouvellement_requise(inconnu))
    assert abs(await mediane(connu, 110) - await mediane(inconnu, 111)) < 0.1


class TestLesLimites:
    async def test_la_onzieme_demande_d_une_ip_rend_429_pour_tout_jeton(self, cadre: Cadre) -> None:
        connu = cadre.lien(**ECHU_EN_GRACE)
        statuts = [(await demande(cadre, secrets.token_urlsafe(32))).status_code for _ in range(10)]
        assert statuts == [202] * 10
        for jeton in (connu.jeton, secrets.token_urlsafe(32)):
            refus = await demande(cadre, jeton)
            assert refus.status_code == 429 and int(refus.headers["retry-after"]) > 0
            assert refus.json()["code"] == "trop_de_requetes"
        assert cadre.boite.demandes_de_lien == [] and demande_du_lien(cadre, connu.id) == (None, None)

    async def test_une_ip_bloquee_n_use_pas_le_creneau_du_lien(self, cadre: Cadre) -> None:
        connu = cadre.lien(**ECHU_EN_GRACE)
        for _ in range(10):
            await demande(cadre, secrets.token_urlsafe(32))
        assert (await demande(cadre, connu.jeton)).status_code == 429
        cle = cadre.banc.empreintes.cle_de_renouvellement_requise(connu.jeton)
        assert cadre.banc.lignes(
            "select count(*) from public.login_throttle where scope = 'renouvellement_lien' and key = %s", cle
        ) == [(0,)]

    async def test_la_quatrieme_demande_d_un_jeton_rend_429_connu_ou_non(self, cadre: Cadre) -> None:
        for jeton in (cadre.lien(**ECHU_EN_GRACE).jeton, secrets.token_urlsafe(32)):
            statuts = [(await demande(cadre, jeton)).status_code for _ in range(4)]
            assert statuts == [202, 202, 202, 429]

    async def test_une_origine_etrangere_est_refusee_sans_creneau(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        reponse = await demande(cadre, lien.jeton, Origin="https://autre.example")
        assert reponse.status_code == 403
        assert cadre.banc.lignes(
            "select count(*) from public.login_throttle where key = any(%s)", cadre.banc.cles
        ) == [(0,)]
        assert demande_du_lien(cadre, lien.id) == (None, None)

    async def test_un_corps_trop_long_ou_en_trop_est_refuse_sans_creneau(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        assert (await demande(cadre, "x" * 257)).status_code == 422
        assert (await cadre.post(ROUTE, {"token": lien.jeton, "email": "a@test.local"})).status_code == 422
        assert cadre.banc.lignes(
            "select count(*) from public.login_throttle where key = any(%s)", cadre.banc.cles
        ) == [(0,)]


async def test_le_jeton_ne_s_ecrit_nulle_part(cadre: Cadre, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    lien = cadre.lien(**ECHU_EN_GRACE)
    await demande(cadre, lien.jeton)
    await demande(cadre, "pas un jeton secret")
    assert lien.jeton not in caplog.text and "pas un jeton secret" not in caplog.text
    lignes = cadre.banc.lignes(
        "select m::text from public.mail_outbox m where m.person_id = %s"
        " union all select e::text from public.security_event e where e.invitation_id = %s"
        " union all select l::text from public.login_throttle l where l.key = any(%s)",
        cadre.hote.id,
        lien.id,
        cadre.banc.cles,
    )
    assert lignes and not any(lien.jeton in ligne[0] for ligne in lignes)


async def test_le_mail_de_la_demande_passe_devant_une_file_chargee(cadre: Cadre) -> None:
    """Plus de mails dus qu'une prise n'en prend : celui que la route vient d'écrire part quand même."""
    for i in range(PRISE_PAR_DEFAUT):
        cadre.fabrique.admin.execute(
            "select private.met_en_file('retrait', %s, null, %s, %s, now() + interval '1 day')",
            (cadre.hote.id, Jsonb({"prenom_reste": "Sam"}), f"charge-{i}"),
        )
    lien = cadre.lien(**ECHU_EN_GRACE)
    assert (await demande(cadre, lien.jeton)).status_code == 202
    assert len(cadre.boite.demandes_de_lien) == 1


class TestLaBase:
    def demande_en_base(self, cadre: Cadre, lien: LienDeTest) -> tuple[Any, ...]:
        cle_ip = secrets.token_bytes(32)
        cle_lien = cadre.banc.empreintes.cle_de_renouvellement_requise(lien.jeton)
        cadre.banc.cles += [cle_ip, cle_lien]
        with connecte(DSN_API) as cx:
            ligne = cx.execute(DEMANDE, (lien.empreinte, cle_ip, cle_lien, 1000, 1000, 900)).fetchone()
        assert ligne is not None
        return ligne

    async def test_un_processus_tue_apres_la_demande_laisse_le_mail_en_file(
        self, cadre: Cadre, base: Base
    ) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        attente, mail = self.demande_en_base(cadre, lien)
        ((etat, *_, identifiant),) = file_de(cadre)
        assert (attente, mail, etat) == (0, identifiant, "queued")
        assert (await vide_la_file(base, cadre.boite)).envoyes >= 1
        assert [m.destinataire for m in cadre.boite.demandes_de_lien] == [adresse_de(cadre)]

    def test_un_jeton_inconnu_rend_la_meme_forme(self, cadre: Cadre) -> None:
        inconnu = LienDeTest("a" * 43, cadre.hote.id, "", hashlib.sha256(b"inconnu").digest())
        assert self.demande_en_base(cadre, inconnu) == (0, None)

    def test_dix_demandes_simultanees_ne_mettent_qu_un_mail_en_file(self, cadre: Cadre) -> None:
        """Chaque fil a ses propres clés de limite : seul le verrou du lien les fait se suivre."""
        lien = cadre.lien(**ECHU_EN_GRACE)
        depart = threading.Barrier(10)
        erreurs: list[BaseException] = []

        def une_demande() -> None:
            cle_ip, cle_lien = secrets.token_bytes(32), secrets.token_bytes(32)
            cadre.banc.cles += [cle_ip, cle_lien]
            try:
                with connecte(DSN_API) as cx:  # ouverte avant la barrière : les appels partent ensemble
                    depart.wait(timeout=10)
                    cx.execute(DEMANDE, (lien.empreinte, cle_ip, cle_lien, 1000, 1000, 900))
            except BaseException as erreur:  # rapportée au fil principal
                erreurs.append(erreur)

        fils = [threading.Thread(target=une_demande) for _ in range(10)]
        for fil in fils:
            fil.start()
        for fil in fils:
            fil.join(timeout=30)
        assert erreurs == []
        assert len(file_de(cadre)) == 1 and len(evenements(cadre, lien.id)) == 10

    def test_le_jeton_d_avant_un_renvoi_n_est_plus_eligible(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        _, empreinte = nouvelle_empreinte()
        cadre.fabrique.admin.execute(
            "select private.renvoie_une_invitation(%s, %s, %s, now())", (cadre.hote.id, lien.id, empreinte)
        )
        assert self.demande_en_base(cadre, lien) == (0, None)
        assert file_de(cadre) == []

    def test_un_appel_sans_cle_est_refuse(self, cadre: Cadre) -> None:
        lien = cadre.lien(**ECHU_EN_GRACE)
        with connecte(DSN_API) as cx, pytest.raises(psycopg.errors.InvalidParameterValue):
            cx.execute(DEMANDE, (lien.empreinte, None, secrets.token_bytes(32), 10, 3, 900))
