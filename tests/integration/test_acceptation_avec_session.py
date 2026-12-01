"""0.4bis S13e : l'acceptation avec une session ouverte (amendement A5, 3).

La personne doit être le compte de l'adresse invitée et sans foyer, sinon `409` et le lien n'est pas consommé.
Données inventées.
"""

from typing import Any
from uuid import UUID

import pytest
from _cadre_acceptation import Cadre

pytestmark = pytest.mark.integration


def profil(cadre: Cadre, personne: UUID) -> tuple[Any, ...] | None:
    lignes = cadre.banc.lignes(
        "select household_id, display_name from public.user_profile where id = %s", personne
    )
    return lignes[0] if lignes else None


async def test_la_personne_sans_foyer_de_l_adresse_invitee_rejoint_sans_auth_et_sa_session_est_remplacee(
    cadre: Cadre,
) -> None:
    lien = cadre.lien()
    personne, _ = cadre.compte(adresse=lien.adresse)
    ancienne = cadre.fabrique.session(personne)
    reponse = await cadre.accepte_avec_la_session(lien.jeton, ancienne, first_name="Zoé")
    assert reponse.status_code == 201, reponse.text
    assert "__Host-popote_session=" in reponse.headers["set-cookie"]
    assert profil(cadre, personne) == (cadre.foyer, "Zoé")
    assert cadre.auth.appels == 0
    assert cadre.banc.lignes(
        "select revoked_at is not null from public.login_session where id = %s", ancienne.id
    ) == [(True,)]
    assert cadre.banc.lignes(
        "select count(*) from public.login_session where person_id = %s and revoked_at is null", personne
    ) == [(1,)]
    assert cadre.etat_du_lien(lien.id)[:2] == (True, personne)


async def test_la_personne_de_l_adresse_qui_a_deja_un_foyer_rend_409_deja_dans_un_foyer(cadre: Cadre) -> None:
    lien = cadre.lien()
    personne, _ = cadre.compte(adresse=lien.adresse, profil=True, foyer=cadre.fabrique.foyer())
    reponse = await cadre.accepte_avec_la_session(lien.jeton, cadre.fabrique.session(personne))
    assert (reponse.status_code, reponse.json()["code"]) == (409, "deja_dans_un_foyer")
    assert cadre.etat_du_lien(lien.id)[0] is False and cadre.membres() == 1 and cadre.auth.appels == 0


async def test_la_session_d_une_autre_personne_rend_409_session_differente(cadre: Cadre) -> None:
    lien = cadre.lien()
    autre = cadre.fabrique.personne(cadre.fabrique.foyer())
    reponse = await cadre.accepte_avec_la_session(lien.jeton, cadre.fabrique.session(autre.id))
    assert (reponse.status_code, reponse.json()["code"]) == (409, "session_differente")
    assert cadre.etat_du_lien(lien.id)[0] is False and cadre.auth.appels == 0


async def test_la_session_d_une_autre_personne_rend_409_meme_si_l_adresse_a_un_compte(cadre: Cadre) -> None:
    lien = cadre.lien()
    cadre.compte(adresse=lien.adresse)
    autre = cadre.fabrique.personne(cadre.fabrique.foyer())
    reponse = await cadre.accepte_avec_la_session(lien.jeton, cadre.fabrique.session(autre.id))
    assert (reponse.status_code, reponse.json()["code"]) == (409, "session_differente")
    assert cadre.etat_du_lien(lien.id)[0] is False and cadre.auth.appels == 0


async def test_une_session_sans_compte_pour_l_adresse_rend_409_session_differente(cadre: Cadre) -> None:
    lien = cadre.lien()
    orpheline, _ = cadre.compte()
    reponse = await cadre.accepte_avec_la_session(lien.jeton, cadre.fabrique.session(orpheline))
    assert (reponse.status_code, reponse.json()["code"]) == (409, "session_differente")


async def test_une_session_fermee_ou_un_cookie_invalide_vaut_pas_de_cookie(cadre: Cadre) -> None:
    lien = cadre.lien()
    personne, _ = cadre.compte(adresse=lien.adresse, profil=True, foyer=cadre.fabrique.foyer())
    fermee = cadre.fabrique.session(personne, revoquee=True)
    reponse = await cadre.accepte_avec_la_session(lien.jeton, fermee)
    assert (reponse.status_code, reponse.json()["code"]) == (409, "compte_existant")  # le chemin anonyme
    invalide = await cadre.post(
        "/api/v1/invitations/acceptances", {"token": lien.jeton}, Cookie="__Host-popote_session=pas-un-jeton"
    )
    assert (invalide.status_code, invalide.json()["code"]) == (409, "compte_existant")


async def test_un_cookie_invalide_sans_compte_cree_le_compte_comme_sans_cookie(cadre: Cadre) -> None:
    lien = cadre.lien()
    reponse = await cadre.post(
        "/api/v1/invitations/acceptances", {"token": lien.jeton}, Cookie="__Host-popote_session=pas-un-jeton"
    )
    assert reponse.status_code == 201 and cadre.membres() == 2


async def test_le_code_vient_avant_les_409_de_la_session(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    autre = cadre.fabrique.personne(cadre.fabrique.foyer())
    session = cadre.fabrique.session(autre.id)
    sans_code = await cadre.accepte_avec_la_session(lien.jeton, session)
    assert (sans_code.status_code, sans_code.json()["code"]) == (401, "code_incorrect")
    preuve = await cadre.avec_le_code(lien)
    avec_code = await cadre.accepte_avec_la_session(lien.jeton, session, **preuve)
    assert (avec_code.status_code, avec_code.json()["code"]) == (409, "session_differente")
    assert cadre.banc.lignes("select used_at from public.login_code where invitation_id = %s", lien.id) == [
        (None,)
    ]


async def test_la_personne_sans_foyer_rejoint_avec_le_code_du_lien_de_secours(cadre: Cadre) -> None:
    lien = cadre.lien(delivered_by_host=True)
    personne, _ = cadre.compte(adresse=lien.adresse)
    session = cadre.fabrique.session(personne)
    preuve = await cadre.avec_le_code(lien)
    reponse = await cadre.accepte_avec_la_session(lien.jeton, session, **preuve)
    assert reponse.status_code == 201, reponse.text
    assert cadre.membres() == 2
