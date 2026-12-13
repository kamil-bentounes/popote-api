"""0.4bis S13d : lire et accepter une invitation sans mot de passe, de bout en bout, contre la base locale et
l'Auth local (spec § 4 ; risque 9 ; leçon 3). Données inventées. Auth est le vrai client, qui se souvient de ses
appels et que chaque test peut faire échouer.
"""

# ruff: noqa: E501

import asyncio
import logging
import secrets
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest
from _cadre_acceptation import Cadre

from popote_api.security import acceptation_invitation as modele

pytestmark = pytest.mark.integration

CHAMPS_INSPECTION = {"host_first_name", "invited_first_name", "expires_at", "needs_mail_code"}


def evenements(cadre: Cadre, personne: Any, genre: str) -> int:
    return int(
        cadre.banc.lignes(
            "select count(*) from public.security_event where kind = %s and person_id = %s", genre, personne
        )[0][0]
    )


# ── Inspection ──────────────────────────────────────────────────────────────
async def test_inspection_d_un_lien_valide_ne_rend_jamais_l_adresse(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.inspecte(lien.jeton)
    assert reponse.status_code == 200
    corps = reponse.json()
    assert set(corps) == CHAMPS_INSPECTION
    assert (corps["invited_first_name"], corps["needs_mail_code"]) == ("Léa", False)
    assert lien.adresse not in reponse.text and "@" not in reponse.text
    assert cadre.auth.appels == 0


async def test_inspection_inconnu_et_mal_forme_ont_le_meme_corps(cadre: Cadre) -> None:
    inconnu = await cadre.inspecte(secrets.token_urlsafe(32))
    mal_forme = await cadre.inspecte("pas un jeton")
    assert inconnu.status_code == mal_forme.status_code == 404
    assert {k: v for k, v in inconnu.json().items() if k != "instance"} == {
        k: v for k, v in mal_forme.json().items() if k != "instance"
    }


@pytest.mark.parametrize(
    ("colonnes", "code"),
    [
        ({"expires_at": "now() - interval '1 second'"}, "invitation_expiree"),
        ({"accepted_at": "now()"}, "invitation_utilisee"),
        ({"revoked_at": "now()"}, "invitation_revoquee"),
    ],
)
async def test_un_lien_fini_rend_410_a_l_inspection_comme_a_l_acceptation(
    cadre: Cadre, colonnes: dict[str, Any], code: str
) -> None:
    lien = cadre.lien(**colonnes)
    assert (await cadre.inspecte(lien.jeton)).json()["code"] == code
    reponse = await cadre.accepte(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (410, code)
    assert cadre.auth.appels == 0 and cadre.membres() == 1


async def test_la_31e_inspection_d_une_ip_rend_429(cadre_de: Callable[..., Cadre]) -> None:
    cadre = cadre_de(invitation_essais_par_ip=30)
    for _ in range(30):
        assert (await cadre.inspecte("pas un jeton")).status_code == 404
    reponse = await cadre.inspecte("pas un jeton")
    assert reponse.status_code == 429 and int(reponse.headers["retry-after"]) > 0


# ── Acceptation par le lien du mail : un geste ──────────────────────────────
async def test_le_lien_du_mail_suffit_compte_profil_session_et_efface_l_adresse(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.accepte(lien.jeton)
    assert reponse.status_code == 201, reponse.text
    assert "__Host-popote_session=" in reponse.headers["set-cookie"]
    assert set(reponse.json()) == {"id"}
    (personne,) = cadre.comptes_de(lien.adresse)
    (profil,) = cadre.banc.lignes(
        "select household_id, display_name, password_set from public.user_profile where id = %s", personne
    )
    assert profil == (cadre.foyer, "Léa", True)
    assert cadre.etat_du_lien(lien.id) == (True, personne, None, False)  # l'adresse est effacée
    assert cadre.membres() == 2
    assert cadre.banc.lignes(
        "select opened_with from public.login_session where person_id = %s", personne
    ) == [("invitation",)]
    assert (
        evenements(cadre, personne, "invitation_acceptee"),
        evenements(cadre, personne, "compte_repris"),
    ) == (
        1,
        0,
    )
    assert cadre.banc.lignes(
        "select email_confirmed_at is not null from auth.users where id = %s", personne
    ) == [(True,)]
    assert cadre.auth.creations == [lien.adresse] and cadre.auth.neutralisations == []


@pytest.mark.parametrize(("envoye", "attendu"), [("Zoé", "Zoé"), (None, "Léa")])
async def test_le_prenom_du_profil(cadre: Cadre, envoye: str | None, attendu: str) -> None:
    lien = cadre.lien()
    plus = {} if envoye is None else {"first_name": envoye}
    assert (await cadre.accepte(lien.jeton, **plus)).status_code == 201
    (personne,) = cadre.comptes_de(lien.adresse)
    assert cadre.banc.lignes("select display_name from public.user_profile where id = %s", personne) == [
        (attendu,)
    ]


@pytest.mark.parametrize("prenom", ["", "Léa2", "Lé@", "a" * 31, "<b>", "Léa‮"])
async def test_un_prenom_refuse_rend_422_et_ne_consomme_rien(cadre: Cadre, prenom: str) -> None:
    lien = cadre.lien()
    reponse = await cadre.accepte(lien.jeton, first_name=prenom)
    assert reponse.status_code == 422
    assert cadre.auth.appels == 0 and cadre.etat_du_lien(lien.id)[0] is False


async def test_l_adresse_vient_du_lien_jamais_du_corps(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.accepte(lien.jeton, email=cadre.adresse(), password="un mot de passe tout neuf")
    assert reponse.status_code == 422  # champs retirés : refusés
    assert cadre.auth.appels == 0


async def test_ni_jeton_ni_adresse_ni_code_dans_les_journaux(
    cadre: Cadre, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    lien = cadre.lien(delivered_by_host=True)
    preuve = await cadre.avec_le_code(lien)
    assert (await cadre.accepte(lien.jeton, **preuve)).status_code == 201
    for secret in (lien.jeton, lien.adresse, lien.adresse.split("@")[0], preuve["code"]):
        assert secret not in caplog.text


async def test_origine_etrangere_refusee(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.post(
        "/api/v1/invitations/acceptances", {"token": lien.jeton}, Origin="https://autre.example"
    )
    assert reponse.status_code == 403
    assert cadre.etat_du_lien(lien.id)[0] is False


# ── Le lien de secours : l'hôte détient le jeton, le code prouve la boîte ───
async def test_sans_code_le_lien_de_secours_rend_401_et_n_appelle_pas_auth(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    assert (await cadre.inspecte(lien.jeton)).json()["needs_mail_code"] is True
    reponse = await cadre.accepte(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (401, "code_incorrect")
    assert cadre.auth.appels == 0 and cadre.etat_du_lien(lien.id)[0] is False


async def test_avec_le_code_recu_a_l_adresse_de_l_invitation_le_lien_de_secours_accepte(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    preuve = await cadre.avec_le_code(lien)
    assert [m.destinataire for m in cadre.boite.codes] == [lien.adresse]  # jamais à l'hôte
    reponse = await cadre.accepte(lien.jeton, **preuve)
    assert reponse.status_code == 201, reponse.text
    assert cadre.membres() == 2
    assert cadre.banc.lignes(
        "select used_at is not null from public.login_code where invitation_id = %s", lien.id
    ) == [(True,)]


async def test_un_faux_code_rend_401_compte_un_essai_et_les_cinq_tuent_le_bon(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    preuve = await cadre.avec_le_code(lien)
    faux = {**preuve, "code": "000000" if preuve["code"] != "000000" else "111111"}
    reponses = [await cadre.accepte(lien.jeton, **faux) for _ in range(5)]
    assert {r.status_code for r in reponses} == {401}
    assert len({r.json()[k] for r in reponses for k in ("code",)}) == 1
    assert len({r.json()["detail"] for r in reponses}) == 1  # la même réponse à chaque fois
    assert (await cadre.accepte(lien.jeton, **preuve)).status_code == 401
    assert cadre.auth.appels == 0 and cadre.membres() == 1


async def test_l_erreur_de_code_est_uniforme_absent_faux_inconnu_ou_d_un_autre_lien(cadre: Cadre) -> None:
    lien, autre = cadre.lien(delivered_by_host=True), cadre.lien(delivered_by_host=True)
    preuve_autre = await cadre.avec_le_code(autre)
    corps = [
        {},
        {"code_request_id": str(uuid4()), "code": "123456"},
        preuve_autre,
    ]
    reponses = [await cadre.accepte(lien.jeton, **c) for c in corps]
    assert {(r.status_code, r.json()["code"]) for r in reponses} == {(401, "code_incorrect")}
    assert len({r.json()["detail"] for r in reponses}) == 1


async def test_le_409_ne_se_rend_jamais_avant_le_code(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    cadre.compte(profil=True, adresse=lien.adresse, foyer=cadre.fabrique.foyer())
    sans_code = await cadre.accepte(lien.jeton)
    assert (sans_code.status_code, sans_code.json()["code"]) == (401, "code_incorrect")  # pas 409
    preuve = await cadre.avec_le_code(lien)
    apres = await cadre.accepte(lien.jeton, **preuve)
    assert (apres.status_code, apres.json()["code"]) == (409, "compte_existant")
    assert cadre.banc.lignes("select used_at from public.login_code where invitation_id = %s", lien.id) == [
        (None,)
    ]
    assert cadre.auth.appels == 0


async def test_foyer_complet_ne_se_dit_qu_apres_le_code_du_lien_de_secours(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    cadre.fabrique.personne(cadre.foyer)
    reponse = await cadre.accepte(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (401, "code_incorrect")


async def test_foyer_complet_avec_le_lien_de_secours_ne_brule_ni_le_lien_ni_le_code(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    cadre.fabrique.personne(cadre.foyer)
    preuve = await cadre.avec_le_code(lien)
    reponse = await cadre.accepte(lien.jeton, **preuve)
    assert (reponse.status_code, reponse.json()["code"]) == (409, "foyer_complet")
    assert cadre.auth.appels == 0 and cadre.etat_du_lien(lien.id)[0] is False
    assert cadre.banc.lignes("select used_at from public.login_code where invitation_id = %s", lien.id) == [
        (None,)
    ]


async def test_un_code_sans_sa_demande_ou_sa_demande_sans_code_rend_422(cadre: Cadre) -> None:
    lien = cadre.lien()
    assert (await cadre.accepte(lien.jeton, code="123456")).status_code == 422
    assert (await cadre.accepte(lien.jeton, code_request_id=str(uuid4()))).status_code == 422
    assert (await cadre.accepte(lien.jeton, code_request_id=str(uuid4()), code="12345a")).status_code == 422


# ── Les refus qui ne consomment rien ────────────────────────────────────────
async def test_foyer_complet_rend_409_sans_appel_a_auth_et_le_lien_reste_valable(cadre: Cadre) -> None:
    lien = cadre.lien()
    cadre.fabrique.personne(cadre.foyer)
    reponse = await cadre.accepte(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (409, "foyer_complet")
    assert cadre.auth.appels == 0 and cadre.etat_du_lien(lien.id)[0] is False


@pytest.mark.parametrize("variante", ["exacte", "casse"])
async def test_un_compte_avec_profil_rend_409_lien_valide_sans_appel_a_auth(
    cadre: Cadre, variante: str
) -> None:
    lien = cadre.lien()
    cadre.compte(profil=True, adresse=lien.adresse, foyer=cadre.fabrique.foyer())
    if variante == "casse":
        cadre.fabrique.admin.execute(
            "update auth.users set email = upper(email) where lower(email) = %s", (lien.adresse,)
        )
    reponse = await cadre.accepte(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (409, "compte_existant")
    assert cadre.auth.appels == 0 and cadre.etat_du_lien(lien.id)[0] is False


async def test_un_compte_d_un_autre_foyer_rend_409(cadre: Cadre) -> None:
    lien = cadre.lien()
    autre_foyer = cadre.fabrique.foyer()
    identifiant, _ = cadre.compte(adresse=lien.adresse)
    cadre.fabrique.admin.execute(
        "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'x')",
        (identifiant, autre_foyer),
    )
    assert (await cadre.accepte(lien.jeton)).status_code == 409
    assert cadre.auth.appels == 0


async def test_un_compte_sso_ou_d_un_autre_fournisseur_rend_409_sans_appel_a_auth(cadre: Cadre) -> None:
    sso, autre = cadre.lien(), cadre.lien()
    cadre.compte(adresse=sso.adresse, is_sso_user=True)
    identifiant, _ = cadre.compte(adresse=autre.adresse)
    cadre.fabrique.admin.execute(
        "insert into auth.identities (provider_id, user_id, identity_data, provider)"
        " values (%s, %s, '{}'::jsonb, 'google')",
        (uuid4().hex, identifiant),
    )
    for lien in (sso, autre):
        assert (await cadre.accepte(lien.jeton)).status_code == 409
    assert cadre.auth.appels == 0


async def test_un_jeton_inconnu_avec_une_adresse_connue_rend_404_jamais_409(cadre: Cadre) -> None:
    cadre.compte(profil=True, foyer=cadre.fabrique.foyer())
    assert (await cadre.accepte(secrets.token_urlsafe(32))).status_code == 404
    assert cadre.auth.appels == 0


async def test_un_lien_sans_adresse_est_inconnu(cadre: Cadre) -> None:
    lien = cadre.lien(invited_email=None)
    assert (await cadre.accepte(lien.jeton)).status_code == 404
    assert cadre.auth.appels == 0


# ── La reprise d'un compte sans profil ──────────────────────────────────────
@pytest.mark.parametrize("hachage", [False, True])
async def test_un_compte_sans_profil_est_repris_son_mot_de_passe_remplace(
    cadre: Cadre, hachage: bool
) -> None:
    lien = cadre.lien()
    identifiant, _ = cadre.compte(hachage=hachage, adresse=lien.adresse)
    cadre.fabrique.admin.execute(
        "insert into auth.sessions (id, user_id) values (%s, %s)", (uuid4(), identifiant)
    )
    avant = cadre.banc.lignes("select encrypted_password from auth.users where id = %s", identifiant)
    reponse = await cadre.accepte(lien.jeton)
    assert reponse.status_code == 201, reponse.text
    assert cadre.auth.neutralisations == [identifiant] and cadre.auth.creations == []
    assert cadre.banc.lignes("select encrypted_password from auth.users where id = %s", identifiant) != avant
    assert cadre.banc.lignes("select count(*) from auth.sessions where user_id = %s", identifiant) == [(0,)]
    assert evenements(cadre, identifiant, "compte_repris") == 1
    assert cadre.comptes_de(lien.adresse) == [identifiant]
    assert cadre.membres() == 2


async def test_email_exists_apres_une_course_relit_le_compte_et_le_reprend(cadre: Cadre) -> None:
    lien = cadre.lien()
    cadre.auth.course_adresse = lambda adresse: cadre.compte(adresse=adresse)
    reponse = await cadre.accepte(lien.jeton)
    assert reponse.status_code == 201, reponse.text
    assert len(cadre.auth.neutralisations) == 1 and cadre.membres() == 2


async def test_email_exists_apres_une_course_vers_un_compte_avec_profil_rend_409(cadre: Cadre) -> None:
    lien = cadre.lien()
    cadre.auth.course_adresse = lambda adresse: cadre.compte(
        adresse=adresse, profil=True, foyer=cadre.fabrique.foyer()
    )
    reponse = await cadre.accepte(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (409, "compte_existant")
    assert cadre.etat_du_lien(lien.id)[0] is False


async def test_email_exists_sans_compte_visible_rend_503_jamais_500(cadre: Cadre) -> None:
    lien = cadre.lien()
    cadre.auth.course_adresse = lambda adresse: None
    reponse = await cadre.accepte(lien.jeton)
    assert reponse.status_code == 503 and cadre.etat_du_lien(lien.id)[0] is False


async def test_un_compte_en_suppression_n_est_pas_repris(
    cadre: Cadre, monkeypatch: pytest.MonkeyPatch
) -> None:
    lien = cadre.lien()
    identifiant, _ = cadre.compte(adresse=lien.adresse)

    async def en_suppression(curseur: Any, adresse: str) -> modele.Compte:
        return modele.Compte(identifiant, False, False, True)

    monkeypatch.setattr(modele, "lit_le_compte", en_suppression)
    reponse = await cadre.accepte(lien.jeton)
    assert reponse.status_code == 503 and int(reponse.headers["retry-after"]) > 0
    assert cadre.auth.appels == 0 and cadre.etat_du_lien(lien.id)[0] is False


# ── Leçon 3 : l'appel à Auth se fait avant, et une panne ne brûle rien ─────
async def test_auth_en_panne_rend_503_le_lien_reste_valable_puis_reussit(cadre: Cadre) -> None:
    lien = cadre.lien()
    cadre.auth.panne_creation = True
    reponse = await cadre.accepte(lien.jeton)
    assert reponse.status_code == 503
    assert cadre.etat_du_lien(lien.id)[0] is False and cadre.membres() == 1
    cadre.auth.panne_creation = False
    assert (await cadre.accepte(lien.jeton)).status_code == 201


async def test_une_reponse_d_auth_perdue_laisse_un_orphelin_que_la_tentative_suivante_reprend(
    cadre: Cadre,
) -> None:
    lien = cadre.lien()
    cadre.auth.panne_apres_creation = True
    assert (await cadre.accepte(lien.jeton)).status_code == 503
    (orphelin,) = cadre.comptes_de(lien.adresse)
    assert cadre.etat_du_lien(lien.id)[0] is False
    cadre.auth.panne_apres_creation = False
    assert (await cadre.accepte(lien.jeton)).status_code == 201
    assert cadre.comptes_de(lien.adresse) == [orphelin] and cadre.auth.neutralisations == [orphelin]


@pytest.mark.serie("pose un déclencheur sur user_profile")
async def test_une_erreur_de_la_base_dans_la_transaction_ne_brule_ni_le_lien_ni_le_code(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    preuve = await cadre.avec_le_code(lien)
    admin = cadre.fabrique.admin
    # Une erreur de sérialisation à l'insertion du profil de CETTE adresse seulement, retirée à la fin.
    admin.execute(
        "create or replace function public.zz_echec_du_profil() returns trigger language plpgsql as $$"
        " begin raise exception 'echec injecte' using errcode = '40001'; end $$"
    )
    try:
        admin.execute(
            "create trigger zz_echec_du_profil before insert on public.user_profile for each row"
            " when (new.household_id = %s) execute function public.zz_echec_du_profil()".replace(
                "%s", f"'{cadre.foyer}'"
            )
        )
        reponse = await cadre.accepte(lien.jeton, **preuve)
    finally:
        admin.execute("drop trigger if exists zz_echec_du_profil on public.user_profile")
        admin.execute("drop function if exists public.zz_echec_du_profil()")
    assert reponse.status_code == 503, reponse.text
    assert cadre.etat_du_lien(lien.id)[0] is False and cadre.membres() == 1
    assert cadre.banc.lignes("select used_at from public.login_code where invitation_id = %s", lien.id) == [
        (None,)
    ]
    assert (await cadre.accepte(lien.jeton, **preuve)).status_code == 201  # l'orphelin est repris
    assert len(cadre.auth.creations) == 1 and len(cadre.auth.neutralisations) == 1


async def test_un_lien_retire_entre_les_deux_rend_410_et_laisse_un_orphelin_repris_plus_tard(
    cadre: Cadre,
) -> None:
    lien = cadre.lien()
    cadre.auth.course_adresse = None
    original = cadre.auth.cree_compte

    async def cree_puis_revoque(email: str, mot_de_passe: str | None = None) -> Any:
        identifiant = await original(email, mot_de_passe)
        cadre.fabrique.admin.execute(
            "update public.invite_link set revoked_at = now() where id = %s", (lien.id,)
        )
        return identifiant

    cadre.auth.cree_compte = cree_puis_revoque  # type: ignore[method-assign]
    reponse = await cadre.accepte(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (410, "invitation_revoquee")
    assert cadre.membres() == 1


# ── Courses ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("combien", [2, 10])
async def test_acceptations_simultanees_du_meme_lien_un_seul_gagnant(cadre: Cadre, combien: int) -> None:
    lien = cadre.lien()
    reponses = await asyncio.gather(*(cadre.accepte(lien.jeton) for _ in range(combien)))
    statuts = sorted(r.status_code for r in reponses)
    assert statuts.count(201) == 1 and set(statuts) <= {201, 410, 503}
    assert len(cadre.comptes_de(lien.adresse)) == 1 and cadre.membres() == 2


async def test_deux_foyers_invitent_la_meme_adresse_le_second_lien_trouve_un_compte_avec_profil(
    cadre: Cadre,
) -> None:
    premier = cadre.lien()
    autre_foyer = cadre.fabrique.foyer()
    autre_hote = cadre.fabrique.personne(autre_foyer)
    cadre.fabrique.admin.execute(
        "insert into public.invite_link (household_id, created_by, token_hash, invited_email)"
        " values (%s, %s, %s, %s)",
        (autre_foyer, autre_hote.id, b"\x02" * 32, premier.adresse),
    )
    assert (await cadre.accepte(premier.jeton)).status_code == 201
    assert cadre.membres() == 2


# ── Les limites ─────────────────────────────────────────────────────────────
async def test_la_11e_acceptation_du_meme_lien_rend_429_sans_appel_externe(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    for _ in range(10):
        assert (await cadre.accepte(lien.jeton)).status_code == 401
    reponse = await cadre.accepte(lien.jeton)
    assert reponse.status_code == 429 and int(reponse.headers["retry-after"]) > 0
    assert cadre.auth.appels == 0


async def test_ordre_ip_puis_lecture_puis_lien(cadre_de: Callable[..., Cadre]) -> None:
    cadre = cadre_de(invitation_essais_par_ip=3)
    lien = cadre.lien(accepted_at="now()")
    codes = [(await cadre.accepte(lien.jeton)).status_code for _ in range(4)]
    assert codes == [410, 410, 410, 429]


async def test_au_dela_de_cinq_codes_par_24_heures_la_demande_rend_429_sans_envoyer_de_mail(
    cadre: Cadre,
) -> None:
    lien = cadre.lien(delivered_by_host=True)
    for _ in range(5):
        cadre.banc.lignes(
            "insert into public.login_code (id, account_key, code_hash, purpose, invitation_id, created_at,"
            " expires_at, revoked_at) values (gen_random_uuid(), %s, %s, 'invitation', %s,"
            " now() - interval '2 hours', now() - interval '2 hours' + interval '10 minutes', now()) returning 1",
            secrets.token_bytes(32),
            secrets.token_bytes(32),
            lien.id,
        )
    reponse = await cadre.demande_le_code(lien.jeton)
    assert (reponse.status_code, reponse.json()["code"]) == (429, "trop_de_requetes")
    assert reponse.headers["retry-after"] == "3600"
    assert cadre.boite.codes == []
