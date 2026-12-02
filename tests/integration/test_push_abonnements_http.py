"""Les abonnements push et leur configuration de bout en bout : jamais un secret en retour ni en journal."""

import base64
import logging
import os
import secrets
from uuid import uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from _vapid import paire_vapid
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
ABONNEMENTS = "/api/v1/me/push-subscriptions"
PRIVEE, PUBLIQUE = paire_vapid()
VAPID = {
    "vapid_private_key": PRIVEE,
    "vapid_public_key": PUBLIQUE,
    "vapid_subject": "mailto:essai@notre-popote.test",
}


def b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).decode().rstrip("=")


def cles() -> dict[str, str]:
    point = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    return {"p256dh": b64(point), "auth": b64(os.urandom(16))}


def abonnement(**remplace: object) -> dict[str, object]:
    corps: dict[str, object] = {
        "endpoint": f"https://fcm.googleapis.com/fcm/send/{secrets.token_urlsafe(60)}",
        "keys": cles(),
    }
    return corps | remplace


def secrets_de(corps: dict[str, object]) -> list[str]:
    """Chaque secret entier, puis des fragments de 16 caractères (Pydantic en recopie les bords)."""
    keys = corps["keys"]
    assert isinstance(keys, dict)
    entiers = [str(corps["endpoint"]), keys["p256dh"], keys["auth"]]
    return (
        entiers
        + [e[-16:] for e in entiers]
        + [e[-16:] for e in entiers[:2]]
        + [e[20:36] for e in entiers[:2]]
    )


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch, **VAPID))


@pytest.fixture
def sans_cles(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def moi(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def autre(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


async def abonne(
    client: httpx.AsyncClient,
    fabrique: Fabrique,
    personne: Personne,
    corps: object = None,
    cle: str | None = None,
) -> httpx.Response:
    return await client.post(
        ABONNEMENTS,
        json=abonnement() if corps is None else corps,
        headers=cookie(fabrique.session(personne.id)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'},
    )


def lignes(fabrique: Fabrique, personne: Personne) -> list[tuple[object, ...]]:
    return fabrique.admin.execute(
        "select id, session_id from public.push_subscription where person_id = %s", (personne.id,)
    ).fetchall()


class TestConfiguration:
    async def test_avec_les_cles_elle_rend_la_cle_publique(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await client.get("/api/v1/push-config", headers=cookie(fabrique.session(moi.id)))
        assert reponse.status_code == 200
        assert reponse.json() == {"enabled": True, "public_key": PUBLIQUE}
        assert PRIVEE not in reponse.text

    async def test_sans_les_cles_le_push_est_desactive(
        self, sans_cles: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await sans_cles.get("/api/v1/push-config", headers=cookie(fabrique.session(moi.id)))
        assert reponse.json() == {"enabled": False, "public_key": None}

    async def test_l_interrupteur_d_urgence_coupe_sans_cacher_la_cle(
        self, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, moi: Personne
    ) -> None:
        coupe = client_de(application_de_test(base, monkeypatch, **VAPID, push_actif=False))
        reponse = await coupe.get("/api/v1/push-config", headers=cookie(fabrique.session(moi.id)))
        assert reponse.json() == {"enabled": False, "public_key": PUBLIQUE}

    async def test_sans_session_c_est_un_401(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/v1/push-config")).status_code == 401


class TestAbonne:
    async def test_un_abonnement_valide_est_cree_sans_rien_rendre_de_secret(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps = abonnement()
        reponse = await abonne(client, fabrique, moi, corps)
        assert reponse.status_code == 201
        assert set(reponse.json()) == {"id"}
        assert reponse.headers["location"] == f"{ABONNEMENTS}/{reponse.json()['id']}"
        assert not any(secret in reponse.text + str(reponse.headers) for secret in secrets_de(corps))
        assert [str(ligne[0]) for ligne in lignes(fabrique, moi)] == [reponse.json()["id"]]

    async def test_un_rejeu_rend_la_meme_reponse_et_ne_garde_qu_une_ligne(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps, session = abonnement(), fabrique.session(moi.id)
        envoi = {"headers": cookie(session) | ECRITURE | {"Idempotency-Key": '"rejeu"'}, "json": corps}
        premiere = await client.post(ABONNEMENTS, **envoi)  # type: ignore[arg-type]
        seconde = await client.post(ABONNEMENTS, **envoi)  # type: ignore[arg-type]
        assert (premiere.status_code, seconde.status_code) == (201, 201)
        assert premiere.json() == seconde.json()
        assert len(lignes(fabrique, moi)) == 1

    async def test_sans_cle_d_idempotence_c_est_un_400(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await client.post(
            ABONNEMENTS, json=abonnement(), headers=cookie(fabrique.session(moi.id)) | ECRITURE
        )
        assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")

    @pytest.mark.parametrize(
        "endpoint",
        [
            "http://fcm.googleapis.com/fcm/send/abcdefghij",
            "https://evil.test/fcm/send/abcdefghijkl",
            "https://fcm.googleapis.com.evil.test/x/abcdefghij",
            "https://127.0.0.1/fcm/send/abcdefghijklm",
            "pas une adresse",
        ],
    )
    async def test_une_adresse_hors_liste_blanche_est_un_422_au_champ(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, endpoint: str
    ) -> None:
        reponse = await abonne(client, fabrique, moi, abonnement(endpoint=endpoint))
        assert reponse.status_code == 422
        assert [e["pointer"] for e in reponse.json()["errors"]] == ["/endpoint"]
        assert endpoint not in reponse.text
        assert lignes(fabrique, moi) == []

    @pytest.mark.parametrize(
        ("champ", "valeur"),
        [("p256dh", "A" * 87), ("p256dh", ""), ("p256dh", "pas-une-cle"), ("auth", "A" * 21), ("auth", "")],
    )
    async def test_une_cle_fausse_est_un_422_au_champ_sans_la_valeur(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, champ: str, valeur: str
    ) -> None:
        corps = abonnement()
        corps["keys"] = {**cles(), champ: valeur}  # type: ignore[dict-item]
        reponse = await abonne(client, fabrique, moi, corps)
        assert reponse.status_code == 422
        assert [e["pointer"] for e in reponse.json()["errors"]] == [f"/keys/{champ}"]
        assert not valeur or valeur not in reponse.text
        assert lignes(fabrique, moi) == []

    async def test_des_valeurs_demesurees_sont_refusees_sans_etre_recopiees(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        long = "https://fcm.googleapis.com/" + "x" * 3000
        trop = abonnement(endpoint=long)
        trop["keys"] = {"p256dh": "Q" * 300, "auth": "R" * 100}
        reponse = await abonne(client, fabrique, moi, trop)
        assert reponse.status_code == 422
        assert {e["pointer"] for e in reponse.json()["errors"]} == {"/endpoint", "/keys/p256dh", "/keys/auth"}
        assert not any(morceau in reponse.text for morceau in ("x" * 20, "Q" * 20, "R" * 20))

    @pytest.mark.parametrize(
        "corps",
        [{}, {"endpoint": "https://fcm.googleapis.com/fcm/send/abcdefghij"}, {"keys": {}}, "texte", [], None],
    )
    async def test_un_corps_incomplet_est_un_422(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, corps: object
    ) -> None:
        reponse = await client.post(
            ABONNEMENTS,
            json=corps,
            headers=cookie(fabrique.session(moi.id)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
        )
        assert reponse.status_code == 422

    async def test_un_champ_inconnu_est_refuse(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await abonne(client, fabrique, moi, abonnement() | {"person_id": str(uuid4())})
        assert reponse.status_code == 422
        assert [e["pointer"] for e in reponse.json()["errors"]] == ["/person_id"]

    async def test_sans_cles_vapid_c_est_un_503(
        self, sans_cles: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await abonne(sans_cles, fabrique, moi)
        assert (reponse.status_code, reponse.json()["code"]) == (503, "push_indisponible")
        assert lignes(fabrique, moi) == []

    async def test_la_sixieme_est_refusee(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        for _ in range(5):
            assert (await abonne(client, fabrique, moi)).status_code == 201
        reponse = await abonne(client, fabrique, moi)
        assert (reponse.status_code, reponse.json()["code"]) == (409, "trop_d_abonnements_push")
        assert len(lignes(fabrique, moi)) == 5

    async def test_l_adresse_d_un_autre_avec_d_autres_cles_est_un_conflit(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, autre: Personne
    ) -> None:
        corps = abonnement()
        assert (await abonne(client, fabrique, autre, corps)).status_code == 201
        reponse = await abonne(client, fabrique, moi, corps | {"keys": cles()})
        assert (reponse.status_code, reponse.json()["code"]) == (409, "abonnement_push_conflit")
        assert len(lignes(fabrique, autre)) == 1
        assert lignes(fabrique, moi) == []

    async def test_le_meme_appareil_qui_change_de_main_est_repris_avec_ses_cles(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, autre: Personne
    ) -> None:
        corps = abonnement()
        assert (await abonne(client, fabrique, autre, corps)).status_code == 201
        assert (await abonne(client, fabrique, moi, corps)).status_code == 201
        assert len(lignes(fabrique, moi)) == 1
        assert lignes(fabrique, autre) == []

    async def test_un_hote_de_test_declare_passe_la_liste_blanche_mais_pas_la_table(
        self, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, moi: Personne
    ) -> None:
        # La table n'admet que `https` (défense en profondeur) : un faux service local se range par la base.
        faux = abonnement(endpoint=f"http://127.0.0.1:9911/push/{secrets.token_urlsafe(30)}")
        sans = client_de(application_de_test(base, monkeypatch, **VAPID))
        avec = client_de(application_de_test(base, monkeypatch, **VAPID, push_hotes_de_test="127.0.0.1:9911"))
        refuse = await abonne(sans, fabrique, moi, faux)
        assert [e["pointer"] for e in refuse.json()["errors"]] == ["/endpoint"]
        passe = await abonne(avec, fabrique, moi, faux)
        assert (passe.status_code, passe.json()["code"]) == (422, "donnees_invalides")
        assert "errors" not in passe.json()
        assert lignes(fabrique, moi) == []

    async def test_la_table_d_idempotence_ne_garde_aucun_secret(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        corps = abonnement()
        assert (await abonne(client, fabrique, moi, corps, cle="garde")).status_code == 201
        gardee = fabrique.admin.execute(
            "select path, headers::text, body::text, fingerprint"
            " from public.idempotency_key where person_id = %s",
            (moi.id,),
        ).fetchall()
        assert len(gardee) == 1
        texte = " ".join(str(c) for c in gardee[0])
        assert not any(secret in texte for secret in secrets_de(corps))

    async def test_un_membre_du_meme_foyer_ne_voit_ni_ne_retire_l_abonnement_de_l_autre(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        conjoint = fabrique.personne(moi.foyer_id)
        cree = await abonne(client, fabrique, moi)
        session = fabrique.session(conjoint.id)
        assert (await client.get(ABONNEMENTS, headers=cookie(session))).json()["items"] == []
        retrait = await client.delete(
            f"{ABONNEMENTS}/{cree.json()['id']}", headers=cookie(session) | ECRITURE
        )
        assert retrait.status_code == 404
        assert len(lignes(fabrique, moi)) == 1
        # Son propre abonnement n'est pas gêné par celui de l'autre.
        assert (await abonne(client, fabrique, conjoint)).status_code == 201


class TestListeEtRetrait:
    async def test_la_liste_ne_rend_ni_adresse_ni_cle_et_marque_l_appareil_courant(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        a, b = fabrique.session(moi.id), fabrique.session(moi.id)
        corps_a, corps_b = abonnement(), abonnement()
        for session, corps in ((a, corps_a), (b, corps_b)):
            envoi = await client.post(
                ABONNEMENTS,
                json=corps,
                headers=cookie(session) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
            )
            assert envoi.status_code == 201
        reponse = await client.get(ABONNEMENTS, headers=cookie(a))
        assert reponse.status_code == 200
        assert [i["current"] for i in reponse.json()["items"]] == [False, True]
        assert {tuple(sorted(i)) for i in reponse.json()["items"]} == {
            ("browser", "created_at", "current", "id", "os")
        }
        assert not any(secret in reponse.text for secret in secrets_de(corps_a) + secrets_de(corps_b))

    async def test_la_liste_se_pagine_et_ne_montre_que_les_miens(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, autre: Personne
    ) -> None:
        for _ in range(3):
            assert (await abonne(client, fabrique, moi)).status_code == 201
        assert (await abonne(client, fabrique, autre)).status_code == 201
        session = fabrique.session(moi.id)
        premiere = (await client.get(ABONNEMENTS, params={"limit": 2}, headers=cookie(session))).json()
        assert len(premiere["items"]) == 2 and premiere["next_cursor"]
        seconde = (
            await client.get(
                ABONNEMENTS, params={"limit": 2, "cursor": premiere["next_cursor"]}, headers=cookie(session)
            )
        ).json()
        assert len(seconde["items"]) == 1 and seconde["next_cursor"] is None
        ids = {i["id"] for i in premiere["items"] + seconde["items"]}
        assert ids == {str(ligne[0]) for ligne in lignes(fabrique, moi)}

    async def test_retirer_le_sien_est_un_204_puis_un_404(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        session = fabrique.session(moi.id)
        cree = await client.post(
            ABONNEMENTS,
            json=abonnement(),
            headers=cookie(session) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'},
        )
        chemin = f"{ABONNEMENTS}/{cree.json()['id']}"
        assert (await client.delete(chemin, headers=cookie(session) | ECRITURE)).status_code == 204
        reponse = await client.delete(chemin, headers=cookie(session) | ECRITURE)
        assert (reponse.status_code, reponse.json()["code"]) == (404, "abonnement_push_introuvable")
        assert lignes(fabrique, moi) == []

    async def test_retirer_celui_d_un_autre_est_un_404_et_ne_touche_a_rien(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne, autre: Personne
    ) -> None:
        cree = await abonne(client, fabrique, autre)
        reponse = await client.delete(
            f"{ABONNEMENTS}/{cree.json()['id']}", headers=cookie(fabrique.session(moi.id)) | ECRITURE
        )
        assert reponse.status_code == 404
        assert len(lignes(fabrique, autre)) == 1

    async def test_un_identifiant_mal_forme_est_un_422(
        self, client: httpx.AsyncClient, fabrique: Fabrique, moi: Personne
    ) -> None:
        reponse = await client.delete(
            f"{ABONNEMENTS}/pas-un-uuid", headers=cookie(fabrique.session(moi.id)) | ECRITURE
        )
        assert reponse.status_code == 422


class TestJournaux:
    async def test_aucune_requete_n_ecrit_l_adresse_ni_les_cles(
        self,
        client: httpx.AsyncClient,
        fabrique: Fabrique,
        moi: Personne,
        autre: Personne,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        valide, refusee = abonnement(), abonnement(endpoint="https://evil.test/fcm/send/abcdefghijkl")
        fausse = abonnement()
        fausse["keys"] = {**cles(), "p256dh": "A" * 87}  # type: ignore[dict-item]
        conflit = valide | {"keys": cles()}
        for personne, corps in (
            (moi, valide),
            (moi, refusee),
            (moi, fausse),
            (autre, conflit),
            (moi, valide),
        ):
            await abonne(client, fabrique, personne, corps)
        await client.get(ABONNEMENTS, headers=cookie(fabrique.session(moi.id)))
        journal = "\n".join(
            [
                record.getMessage() + str(getattr(record, "__dict__", "")) + (record.exc_text or "")
                for record in caplog.records
            ]
        )
        candidats = [s for corps in (valide, refusee, fausse, conflit) for s in secrets_de(corps)]
        assert caplog.records
        assert not [s for s in candidats if s in journal]
