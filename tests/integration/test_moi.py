"""`/api/v1/me` de bout en bout : session, RLS, e-mail par fonction `security definer`, ETag, 304 ; le
prénom changé par `PATCH`.

Données inventées seulement (la fabrique). Base locale par défaut ; `POPOTE_TEST_DSN_API` et
`POPOTE_TEST_DSN_ADMIN` les rejouent sur un autre serveur.
"""

import asyncio
import json
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, DSN_API, connecte
from _course import attend_un_verrou
from _fabrique import Fabrique, SessionDeTest
from psycopg import sql

from popote_api.conditionnel import etag_de_contenu
from popote_api.infra.db import Base
from popote_api.security.session import DEFI_D_AUTHENTIFICATION

pytestmark = pytest.mark.integration

URL = "/api/v1/me"


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def adresse_de(fabrique: Fabrique, personne_id: object) -> str:
    ligne = fabrique.admin.execute("select email from auth.users where id = %s", (personne_id,)).fetchone()
    assert ligne is not None
    return str(ligne[0])


def prenom_et_foyer(fabrique: Fabrique, personne_id: object) -> tuple[str, str]:
    ligne = fabrique.admin.execute(
        "select p.display_name, h.name from public.user_profile p join public.household h"
        " on h.id = p.household_id where p.id = %s",
        (personne_id,),
    ).fetchone()
    assert ligne is not None
    return str(ligne[0]), str(ligne[1])


async def test_me_rend_sa_personne_son_adresse_et_son_foyer(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    prenom, foyer = prenom_et_foyer(fabrique, personne.id)
    reponse = await application.get(URL, headers=cookie(fabrique.session(personne.id)))
    assert reponse.status_code == 200
    assert reponse.json() == {
        "id": str(personne.id),
        "email": adresse_de(fabrique, personne.id),
        "display_name": prenom,
        "household": {"id": str(personne.foyer_id), "name": foyer},
        "role": "owner",
        "scheduled_deletion_at": None,
        "left_household_at": None,
        "left_reason": None,
        "other_member_first_name": None,
    }


async def test_me_ne_rend_que_les_champs_listes(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    personne = fabrique.personne(fabrique.foyer())
    corps = (await application.get(URL, headers=cookie(fabrique.session(personne.id)))).json()
    assert set(corps) == {
        "id",
        "email",
        "display_name",
        "household",
        "role",
        "scheduled_deletion_at",
        "left_household_at",
        "left_reason",
        "other_member_first_name",
    }
    assert set(corps["household"]) == {"id", "name"}


async def test_deux_personnes_de_deux_foyers_ne_voient_que_le_leur(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    moi = fabrique.personne(fabrique.foyer())
    autre = fabrique.personne(fabrique.foyer())
    chez_moi = (await application.get(URL, headers=cookie(fabrique.session(moi.id)))).json()
    chez_l_autre = (await application.get(URL, headers=cookie(fabrique.session(autre.id)))).json()
    assert (chez_moi["id"], chez_moi["household"]["id"]) == (str(moi.id), str(moi.foyer_id))
    assert (chez_l_autre["id"], chez_l_autre["household"]["id"]) == (str(autre.id), str(autre.foyer_id))
    assert chez_moi["email"] != chez_l_autre["email"]


async def test_deux_personnes_du_meme_foyer_ont_chacune_leur_adresse(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    foyer = fabrique.foyer()
    premiere, seconde = fabrique.personne(foyer), fabrique.personne(foyer)
    corps = [
        (await application.get(URL, headers=cookie(fabrique.session(p.id)))).json()
        for p in (premiere, seconde)
    ]
    assert [c["email"] for c in corps] == [
        adresse_de(fabrique, premiere.id),
        adresse_de(fabrique, seconde.id),
    ]
    assert corps[0]["household"] == corps[1]["household"]


async def test_la_seconde_personne_du_foyer_est_membre(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    foyer = fabrique.foyer()
    fabrique.personne(foyer)
    seconde = fabrique.personne(foyer)
    corps = (await application.get(URL, headers=cookie(fabrique.session(seconde.id)))).json()
    assert corps["role"] == "member"


async def test_une_personne_sans_profil_n_a_ni_foyer_ni_prenom(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute("delete from public.user_profile where id = %s", (personne.id,))
    reponse = await application.get(URL, headers=cookie(fabrique.session(personne.id)))
    assert reponse.status_code == 200
    assert reponse.json() == {
        "id": str(personne.id),
        "email": adresse_de(fabrique, personne.id),
        "display_name": None,
        "household": None,
        "role": None,
        "scheduled_deletion_at": None,
        "left_household_at": None,
        "left_reason": None,
        "other_member_first_name": None,
    }


async def test_me_n_est_jamais_mis_en_cache_et_porte_un_etag_fort(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    reponse = await application.get(
        URL, headers=cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))
    )
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.headers["etag"] == etag_de_contenu(reponse.content)  # fort : pas de `W/`


async def test_l_etag_suit_le_contenu(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    personne = fabrique.personne(fabrique.foyer())
    session = fabrique.session(personne.id)
    avant = (await application.get(URL, headers=cookie(session))).headers["etag"]
    fabrique.admin.execute(
        "update public.user_profile set display_name = 'Autre prénom' where id = %s", (personne.id,)
    )
    apres = (await application.get(URL, headers=cookie(session))).headers["etag"]
    assert avant != apres


async def test_if_none_match_egal_rend_304_sans_corps(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    premiere = await application.get(URL, headers=cookie(session))
    reponse = await application.get(
        URL, headers={**cookie(session), "If-None-Match": premiere.headers["etag"]}
    )
    assert reponse.status_code == 304
    assert reponse.content == b""
    assert reponse.headers["etag"] == premiere.headers["etag"]
    assert reponse.headers["cache-control"] == "no-store"


async def test_if_none_match_d_une_autre_version_rend_200(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    reponse = await application.get(URL, headers={**cookie(session), "If-None-Match": '"autre"'})
    assert reponse.status_code == 200


async def test_l_etag_d_une_personne_ne_donne_pas_de_304_a_une_autre(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    moi = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    autre = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    mon_etag = (await application.get(URL, headers=cookie(moi))).headers["etag"]
    reponse = await application.get(URL, headers={**cookie(autre), "If-None-Match": mon_etag})
    assert reponse.status_code == 200


async def test_if_none_match_mal_forme_rend_400(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    reponse = await application.get(URL, headers={**cookie(session), "If-None-Match": "pas-une-etiquette"})
    assert reponse.status_code == 400


async def test_un_304_exige_encore_une_session(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id)
    etag = (await application.get(URL, headers=cookie(session))).headers["etag"]
    reponse = await application.get(URL, headers={"If-None-Match": etag})
    assert reponse.status_code == 401


@pytest.mark.parametrize(
    "refus",
    [
        {"echeance_dans": -timedelta(minutes=1)},
        {"revoquee": True},
        {"echeance_dans": -timedelta(days=1), "absolue_dans": -timedelta(seconds=1)},
    ],
    ids=["echue", "revoquee", "au_bout_des_90_jours"],
)
async def test_me_sans_session_valide_rend_401(
    application: httpx.AsyncClient, fabrique: Fabrique, refus: dict[str, object]
) -> None:
    session = fabrique.session(fabrique.personne(fabrique.foyer()).id, **refus)  # type: ignore[arg-type]
    reponse = await application.get(URL, headers=cookie(session))
    assert reponse.status_code == 401
    assert reponse.headers["content-type"] == "application/problem+json"
    assert reponse.headers["www-authenticate"] == DEFI_D_AUTHENTIFICATION


async def test_me_sans_cookie_rend_401(application: httpx.AsyncClient) -> None:
    reponse = await application.get(URL)
    assert reponse.status_code == 401
    assert reponse.json()["code"] == "pas_de_session"


async def test_me_ne_journalise_ni_l_adresse_ni_le_prenom(
    application: httpx.AsyncClient, fabrique: Fabrique, caplog: pytest.LogCaptureFixture
) -> None:
    personne = fabrique.personne(fabrique.foyer())
    prenom, _ = prenom_et_foyer(fabrique, personne.id)
    with caplog.at_level(0):
        await application.get(URL, headers=cookie(fabrique.session(personne.id)))
    assert adresse_de(fabrique, personne.id) not in caplog.text
    assert prenom not in caplog.text


# --- la fonction de l'adresse, éprouvée sous les rôles de la base ---


def adresse_sous(role: str, personne_id: object) -> object:
    with connecte(DSN_API) as cx, cx.transaction(force_rollback=True):
        cx.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
        if personne_id is not None:
            cx.execute(
                "select set_config('request.jwt.claims', %s, true)",
                (json.dumps({"role": "authenticated", "sub": str(personne_id)}),),
            )
        ligne = cx.execute("select public.mon_email()").fetchone()
    assert ligne is not None
    return ligne[0]


def test_mon_email_rend_celui_de_la_personne_du_contexte(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    moi, voisine = fabrique.personne(foyer), fabrique.personne(foyer)
    assert adresse_sous("authenticated", moi.id) == adresse_de(fabrique, moi.id)
    assert adresse_sous("authenticated", voisine.id) == adresse_de(fabrique, voisine.id)


def test_mon_email_ne_rend_rien_sans_identite() -> None:
    assert adresse_sous("authenticated", None) is None


def test_mon_email_ne_rend_rien_pour_une_personne_inconnue() -> None:
    assert adresse_sous("authenticated", uuid4()) is None


def test_mon_email_ne_rend_rien_pour_une_personne_supprimee(fabrique: Fabrique) -> None:
    personne = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute("update auth.users set deleted_at = now() where id = %s", (personne.id,))
    assert adresse_sous("authenticated", personne.id) is None


@pytest.mark.parametrize("role", ["anon", "service_role"])
def test_mon_email_n_est_pas_executable_par(role: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        adresse_sous(role, None)


def test_les_droits_sur_mon_email_se_lisent_dans_le_catalogue(fabrique: Fabrique) -> None:
    ouverts = {
        role: fabrique.admin.execute(
            "select has_function_privilege(%s, 'public.mon_email()', 'execute')", (role,)
        ).fetchone()
        for role in ("authenticated", "anon", "service_role", "popote_api", "popote_internal")
    }
    assert ouverts == {
        "authenticated": (True,),
        "anon": (False,),
        "service_role": (False,),
        "popote_api": (False,),
        "popote_internal": (False,),
    }
    public = fabrique.admin.execute(
        "select exists (select 1 from pg_proc p, aclexplode(p.proacl) a"
        " where p.oid = 'public.mon_email()'::regprocedure and a.grantee = 0)"
    ).fetchone()
    assert public == (False,)
    definer = fabrique.admin.execute(
        "select prosecdef, proconfig from pg_proc where oid = 'public.mon_email()'::regprocedure"
    ).fetchone()
    assert definer == (True, ['search_path=""'])


async def test_deux_membres_d_un_foyer_ne_recoivent_chacun_que_leur_prenom(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    # La RLS laisse un membre lire les profils de son foyer : seul le filtre sur `auth.uid()` donne le sien.
    foyer = fabrique.foyer()
    premiere, seconde = fabrique.personne(foyer), fabrique.personne(foyer)
    for personne in (premiere, seconde):
        corps = (await application.get(URL, headers=cookie(fabrique.session(personne.id)))).json()
        assert corps["display_name"] == prenom_et_foyer(fabrique, personne.id)[0]
    assert prenom_et_foyer(fabrique, premiere.id)[0] != prenom_et_foyer(fabrique, seconde.id)[0]


async def test_head_n_est_pas_servi_sur_me_meme_avec_une_session(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    """Choix de `docs/normes-api.md` § 3.4 : les lectures ne servent que `GET`. Sous `/api/v1`, une méthode
    non servie rend `401` (fermé par défaut), avec ou sans session, jamais `405` ni `Allow`."""
    entetes = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))
    reponse = await application.head(URL, headers=entetes)
    assert reponse.status_code == 401
    assert "allow" not in reponse.headers


# --- changer son prénom : `PATCH /me` ---

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
MERGE_PATCH = {"Content-Type": "application/merge-patch+json"}


async def change_mon_prenom(
    application: httpx.AsyncClient, session: SessionDeTest, corps: Any, cle: str | None = None
) -> httpx.Response:
    return await application.patch(
        URL,
        json=corps,
        headers=cookie(session) | ECRITURE | MERGE_PATCH | {"Idempotency-Key": f'"{cle or uuid4()}"'},
    )


def prenom_de(fabrique: Fabrique, personne_id: object) -> str:
    return prenom_et_foyer(fabrique, personne_id)[0]


class TestChangerMonPrenom:
    async def test_le_prenom_change_et_la_reponse_est_ma_fiche(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        session = fabrique.session(personne.id)
        reponse = await change_mon_prenom(application, session, {"display_name": "  Léa-Marie  "})
        assert reponse.status_code == 200, reponse.text
        assert prenom_de(fabrique, personne.id) == "Léa-Marie"
        assert reponse.json() == (await application.get(URL, headers=cookie(session))).json()
        assert reponse.json()["display_name"] == "Léa-Marie"
        assert reponse.headers["cache-control"] == "no-store"

    async def test_l_autre_membre_voit_le_nouveau_prenom_et_garde_le_sien(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        foyer = fabrique.foyer()
        moi, autre = fabrique.personne(foyer), fabrique.personne(foyer)
        prenom_de_l_autre = prenom_de(fabrique, autre.id)
        reponse = await change_mon_prenom(application, fabrique.session(moi.id), {"display_name": "Sam"})
        assert reponse.status_code == 200
        assert prenom_de(fabrique, autre.id) == prenom_de_l_autre
        membres = (
            await application.get("/api/v1/household", headers=cookie(fabrique.session(autre.id)))
        ).json()["members"]
        assert {m["id"]: m["first_name"] for m in membres}[str(moi.id)] == "Sam"

    async def test_un_corps_vide_ne_change_rien(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        prenom = prenom_de(fabrique, personne.id)
        reponse = await change_mon_prenom(application, fabrique.session(personne.id), {})
        assert reponse.status_code == 200
        assert reponse.json()["display_name"] == prenom == prenom_de(fabrique, personne.id)

    async def test_le_prenom_est_rendu_en_nfc_et_compte_apres(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        session = fabrique.session(personne.id)
        reponse = await change_mon_prenom(application, session, {"display_name": "e\u0301" * 30})
        assert reponse.status_code == 200, reponse.text
        assert prenom_de(fabrique, personne.id) == "é" * 30
        assert (await change_mon_prenom(application, session, {"display_name": "é" * 31})).status_code == 422

    @pytest.mark.parametrize(
        "corps",
        [
            {"display_name": ""},
            {"display_name": "   "},
            {"display_name": None},
            {"display_name": 12},
            {"display_name": "Sam2"},
            {"display_name": "<b>Sam</b>"},
            {"display_name": "Sam\nSupport"},
            {"display_name": "Marc\u3164Support"},
            {"display_name": "P\u03bfp\u03bfte"},  # omicrons grecs dans un mot latin
            {"display_name": "Sam", "role": "owner"},
            {"display_name": "Sam", "household_id": str(uuid4())},
            {"email": "autre@exemple.test"},
        ],
    )
    async def test_un_corps_refuse_ne_change_rien(
        self, application: httpx.AsyncClient, fabrique: Fabrique, corps: dict[str, Any]
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        avant = fabrique.admin.execute(
            "select display_name, role, household_id from public.user_profile where id = %s", (personne.id,)
        ).fetchone()
        reponse = await change_mon_prenom(application, fabrique.session(personne.id), corps)
        assert reponse.status_code == 422, reponse.text
        apres = fabrique.admin.execute(
            "select display_name, role, household_id from public.user_profile where id = %s", (personne.id,)
        ).fetchone()
        assert apres == avant

    async def test_sans_cle_d_idempotence_le_prenom_reste(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        prenom = prenom_de(fabrique, personne.id)
        reponse = await application.patch(
            URL,
            json={"display_name": "Sam"},
            headers=cookie(fabrique.session(personne.id)) | ECRITURE | MERGE_PATCH,
        )
        assert reponse.status_code == 400
        assert prenom_de(fabrique, personne.id) == prenom

    async def test_le_rejeu_rend_la_meme_reponse_sans_reecrire(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        session, cle = fabrique.session(personne.id), str(uuid4())
        premier = await change_mon_prenom(application, session, {"display_name": "Sam"}, cle)
        fabrique.admin.execute(
            "update public.user_profile set display_name = 'Ailleurs' where id = %s", (personne.id,)
        )
        rejeu = await change_mon_prenom(application, session, {"display_name": "Sam"}, cle)
        assert (premier.status_code, rejeu.status_code) == (200, 200)
        assert rejeu.json() == premier.json()
        assert prenom_de(fabrique, personne.id) == "Ailleurs"

    async def test_sans_profil_rend_403_aucun_foyer(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        fabrique.admin.execute("delete from public.user_profile where id = %s", (personne.id,))
        reponse = await change_mon_prenom(application, fabrique.session(personne.id), {"display_name": "Sam"})
        assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")

    async def test_un_depart_concurrent_rend_403_et_aucune_fiche_vide(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """La personne sort du foyer (profil supprimé) entre la lecture de son profil et l'écriture : la
        mise à jour attend la suppression, ne trouve plus de ligne, et la route le dit au lieu de rendre
        une fiche sans prénom."""
        personne = fabrique.personne(fabrique.foyer())
        session = fabrique.session(personne.id)
        with connecte(DSN_ADMIN) as depart:
            depart.execute("delete from public.user_profile where id = %s", (personne.id,))
            tache = asyncio.create_task(change_mon_prenom(application, session, {"display_name": "Sam"}))
            try:
                await attend_un_verrou(fabrique.admin, "update public.user_profile", depart.info.backend_pid)
            except BaseException:
                tache.cancel()
                depart.rollback()
                await asyncio.gather(tache, return_exceptions=True)
                raise
            depart.commit()
            reponse = await tache
        assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")

    async def test_sans_session_rend_401(self, application: httpx.AsyncClient) -> None:
        reponse = await application.patch(
            URL, json={"display_name": "Sam"}, headers=ECRITURE | MERGE_PATCH | {"Idempotency-Key": '"x"'}
        )
        assert reponse.status_code == 401

    async def test_ni_le_nouveau_ni_l_ancien_prenom_ne_sont_journalises(
        self, application: httpx.AsyncClient, fabrique: Fabrique, caplog: pytest.LogCaptureFixture
    ) -> None:
        personne = fabrique.personne(fabrique.foyer())
        ancien = prenom_de(fabrique, personne.id)
        with caplog.at_level(0):
            await change_mon_prenom(
                application, fabrique.session(personne.id), {"display_name": "Prénomrare"}
            )
            await change_mon_prenom(application, fabrique.session(personne.id), {"display_name": "Rare9"})
        assert ancien not in caplog.text
        assert "Prénomrare" not in caplog.text
        assert "Rare9" not in caplog.text
