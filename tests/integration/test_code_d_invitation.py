"""0.4bis S13c : `POST /api/v1/invitations/codes`, le code d'un lien, contre la base locale.

Données inventées. La boîte de test garde les mails : aucun ne part. La base (0167) a ses propres tests
(`test_acceptation_base.py`).
"""

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from _cadre_acceptation import Cadre
from test_connexion import ECRITURE

pytestmark = pytest.mark.integration

CHAMPS = {"code_request_id", "expires_in_s"}


def vieillit(cadre: Cadre, lien: UUID, de: str = "61 seconds") -> None:
    cadre.fabrique.admin.execute(
        "update public.login_code set created_at = created_at - %s::interval,"
        " expires_at = expires_at - %s::interval where invitation_id = %s",
        (de, de, lien),
    )


async def test_le_code_part_a_l_adresse_du_lien_et_se_prouve_par_son_empreinte(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.demande_le_code(lien.jeton)
    assert reponse.status_code == 202, reponse.text
    corps = reponse.json()
    assert set(corps) == CHAMPS and corps["expires_in_s"] == 600
    (message,) = cadre.boite.codes
    assert (message.destinataire, message.but, message.validite_min) == (lien.adresse, "invitation", 10)
    (ligne,) = cadre.codes_du_lien(lien.id)
    cle = cadre.banc.empreintes.cle_de_code_d_invitation_requise(lien.id)
    assert str(ligne[0]) == corps["code_request_id"]
    assert ligne[1] == cadre.banc.empreintes.empreinte_du_code(ligne[0], cle, message.code)
    assert "set-cookie" not in reponse.headers


async def test_un_champ_adresse_dans_le_corps_est_refuse_et_rien_ne_part(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.post(
        "/api/v1/invitations/codes", {"token": lien.jeton, "email": "autre@test.local"}
    )
    assert reponse.status_code == 422
    assert cadre.boite.codes == [] and cadre.codes_du_lien(lien.id) == []


async def test_un_code_de_moins_de_60_secondes_n_est_pas_remplace_et_aucun_mail_ne_repart(
    cadre: Cadre,
) -> None:
    lien = cadre.lien()
    premiere = await cadre.demande_le_code(lien.jeton)
    seconde = await cadre.demande_le_code(lien.jeton)
    assert premiere.json()["code_request_id"] == seconde.json()["code_request_id"]
    assert len(cadre.boite.codes) == 1 and len(cadre.codes_du_lien(lien.id)) == 1


async def test_apres_60_secondes_le_code_est_remplace_et_l_ancien_revoque(cadre: Cadre) -> None:
    lien = cadre.lien()
    premiere = await cadre.demande_le_code(lien.jeton)
    vieillit(cadre, lien.id)
    seconde = await cadre.demande_le_code(lien.jeton)
    assert premiere.json()["code_request_id"] != seconde.json()["code_request_id"]
    assert len(cadre.boite.codes) == 2
    ancien, actuel = cadre.codes_du_lien(lien.id)
    assert (ancien[4] is not None, actuel[4]) == (True, None)


async def test_un_code_n_est_lie_qu_a_son_lien_et_survit_a_un_nouveau_jeton(cadre: Cadre) -> None:
    lien = cadre.lien()
    premiere = await cadre.demande_le_code(lien.jeton)
    cadre.fabrique.admin.execute(
        "update public.invite_link set token_hash = %s where id = %s", (b"\x01" * 32, lien.id)
    )
    assert (await cadre.demande_le_code(lien.jeton)).status_code == 404  # l'ancien jeton est mort
    assert len(cadre.codes_du_lien(lien.id)) == 1
    assert premiere.status_code == 202


async def test_un_jeton_inconnu_ou_mal_forme_rend_le_meme_404_sans_mail(cadre: Cadre) -> None:
    inconnu = await cadre.demande_le_code("a" * 43)
    mal_forme = await cadre.demande_le_code("pas un jeton")
    assert inconnu.status_code == mal_forme.status_code == 404
    assert inconnu.json()["code"] == mal_forme.json()["code"] == "invitation_inconnue"
    assert cadre.boite.codes == []


@pytest.mark.parametrize(
    ("colonnes", "code"),
    [
        ({"expires_at": "now() - interval '1 second'"}, "invitation_expiree"),
        ({"accepted_at": "now()"}, "invitation_utilisee"),
        ({"revoked_at": "now()"}, "invitation_revoquee"),
    ],
)
async def test_un_lien_fini_ne_recoit_aucun_code(cadre: Cadre, colonnes: dict[str, Any], code: str) -> None:
    lien = cadre.lien(**colonnes)
    reponse = await cadre.demande_le_code(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (410, code)
    assert cadre.boite.codes == [] and cadre.codes_du_lien(lien.id) == []


async def test_un_lien_sans_adresse_est_inconnu(cadre: Cadre) -> None:
    lien = cadre.lien(invited_email=None)
    assert (await cadre.demande_le_code(lien.jeton)).status_code == 404
    assert cadre.boite.codes == []


async def test_un_lien_echu_en_grace_dit_le_prenom_de_l_hote_et_n_envoie_rien(cadre: Cadre) -> None:
    cadre.fabrique.admin.execute(
        "update public.user_profile set display_name = 'Camille' where id = %s", (cadre.hote.id,)
    )
    lien = cadre.lien(expires_at="now() - interval '3 days'", created_at="now() - interval '10 days'")
    reponse = await cadre.demande_le_code(lien.jeton)
    assert (reponse.status_code, reponse.json()["host_first_name"]) == (410, "Camille")
    assert cadre.boite.codes == []


async def test_les_limites_par_ip_et_par_lien_rendent_429_sans_rien_ecrire(
    cadre_de: Callable[..., Cadre],
) -> None:
    par_ip = cadre_de(invitation_essais_par_ip=2)
    lien = par_ip.lien()
    assert (await par_ip.demande_le_code("pas un jeton")).status_code == 404
    assert (await par_ip.demande_le_code("pas un jeton")).status_code == 404
    reponse = await par_ip.demande_le_code(lien.jeton)
    assert reponse.status_code == 429 and int(reponse.headers["retry-after"]) > 0
    assert par_ip.codes_du_lien(lien.id) == []

    par_lien = cadre_de(invitation_essais_par_lien=2)
    autre = par_lien.lien()
    statuts = [(await par_lien.demande_le_code(autre.jeton)).status_code for _ in range(3)]
    assert statuts == [202, 202, 429]


async def test_un_mail_qui_ne_part_pas_ne_change_ni_la_reponse_ni_le_code(cadre: Cadre) -> None:
    cadre.boite.en_panne = True
    lien = cadre.lien()
    reponse = await cadre.demande_le_code(lien.jeton)
    assert reponse.status_code == 202
    assert len(cadre.codes_du_lien(lien.id)) == 1 and cadre.boite.codes == []


@pytest.mark.serie("ouvre le coupe-circuit commun des mails")
async def test_le_coupe_circuit_global_jette_le_mail_mais_pas_le_code(cadre: Cadre) -> None:
    cadre.fabrique.admin.execute(
        "insert into public.login_throttle (scope, key, window_start, attempts)"
        " values ('mail_global', %s, now(), 60)",
        (bytes(32),),
    )
    lien = cadre.lien()
    assert (await cadre.demande_le_code(lien.jeton)).status_code == 202
    assert cadre.boite.codes == [] and len(cadre.codes_du_lien(lien.id)) == 1


async def test_ni_jeton_ni_adresse_ni_code_dans_les_journaux(
    cadre: Cadre, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    lien = cadre.lien()
    assert (await cadre.demande_le_code(lien.jeton)).status_code == 202
    (message,) = cadre.boite.codes
    for secret in (lien.jeton, lien.adresse, lien.adresse.split("@")[0], message.code):
        assert secret not in caplog.text


async def test_une_origine_etrangere_est_refusee(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.post(
        "/api/v1/invitations/codes", {"token": lien.jeton}, Origin="https://autre.example"
    )
    assert reponse.status_code == 403
    assert cadre.codes_du_lien(lien.id) == []


async def test_le_code_d_invitation_ne_connecte_pas(cadre: Cadre) -> None:
    lien = cadre.lien()
    await cadre.demande_le_code(lien.jeton)
    (message,) = cadre.boite.codes
    (ligne,) = cadre.codes_du_lien(lien.id)
    reponse = await cadre.banc.client().post(
        "/api/v1/sessions",
        json={
            "method": "email_code",
            "email": lien.adresse,
            "code_request_id": str(ligne[0]),
            "code": message.code,
        },
        headers=ECRITURE,
    )
    assert reponse.status_code == 401
