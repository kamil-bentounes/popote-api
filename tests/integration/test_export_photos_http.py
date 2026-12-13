"""0.4ter F10b : ses photos dans l'export, la section `photos` et `GET /api/v1/me/export/photos/{id}`.

La section liste les objets du stockage dont la personne est l'autrice (`owner_id`) ; ses champs, la
pagination et l'absence des photos de l'autre se vérifient avec les autres sections (`test_export_http.py`).
Ici : ce que dit un élément, et la route qui rend, en flux, une photo à soi, et `404` sans rien demander au
stockage pour celle d'une autre personne. Le stockage est un faux transport qui note chaque requête. Données
inventées.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import seme_foyer
from pydantic import SecretStr
from test_quitter_le_foyer_sql import quitte

from popote_api.infra.db import Base
from popote_api.infra.stockage import TAILLE_D_UN_MORCEAU, Stockage

pytestmark = pytest.mark.integration

ROUTE = "/api/v1/me/export/photos"
CONTENU = b"\xff\xd8\xff" + bytes(range(256)) * 400  # plus d'un morceau de 64 Kio


@dataclass
class FauxStockage:
    """Ce que le stockage garde pour chaque chemin `<seau>/<nom>`, et les chemins qu'on lui a demandés."""

    objets: dict[str, bytes] = field(default_factory=dict)
    demandes: list[str] = field(default_factory=list)
    statut: int = 200

    def repond(self, requete: httpx.Request) -> httpx.Response:
        chemin = requete.url.raw_path.decode().removeprefix("/storage/v1/object/authenticated/")
        self.demandes.append(chemin)
        if self.statut != 200:
            return httpx.Response(self.statut)
        contenu = self.objets.get(chemin)
        if contenu is None:
            return httpx.Response(404, json={"error": "not_found"})
        # Le type que rend le stockage ne compte pas : la route prend celui de l'objet.
        return httpx.Response(200, content=contenu, headers={"Content-Type": "text/html"})


@dataclass
class Banc:
    client: httpx.AsyncClient
    fabrique: Fabrique
    stockage: FauxStockage
    a: Personne
    b: Personne

    def photo(self, autrice: Personne, type_declare: str | None = "image/jpeg") -> UUID:
        """Une photo d'`autrice` : sa ligne en base et son fichier dans le faux stockage."""
        identifiant = self.fabrique.photo(
            autrice.id, autrice.foyer_id, taille=len(CONTENU), type_declare=type_declare
        )
        chemin = self.fabrique.admin.execute(
            "select bucket_id || '/' || name from storage.objects where id = %s", (identifiant,)
        ).fetchone()
        assert chemin is not None
        self.stockage.objets[str(chemin[0])] = CONTENU
        return identifiant

    async def lit(self, identifiant: object, session: SessionDeTest | None = None) -> httpx.Response:
        return await self.client.get(
            f"{ROUTE}/{identifiant}", headers=cookie(session or self.fabrique.session(self.a.id))
        )


@pytest.fixture
def banc(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> Iterator[Banc]:
    stockage = FauxStockage()
    app = application_de_test(base, monkeypatch)
    app.state.stockage = Stockage(
        "https://projet.supabase.co",
        SecretStr("sb_secret_" + "k" * 30),
        transport=httpx.MockTransport(stockage.repond),
    )
    seme = seme_foyer(fabrique, a_deux=True, cloture=False)
    assert seme.b is not None
    yield Banc(client_de(app), fabrique, stockage, seme.a, seme.b)


# ── La section ─────────────────────────────────────────────────────────────────────────────────────────


async def test_un_element_dit_le_seau_le_nom_la_taille_et_le_type_sans_lire_le_fichier(banc: Banc) -> None:
    la_mienne = banc.photo(banc.a)
    nom = banc.fabrique.admin.execute(
        "select name from storage.objects where id = %s", (la_mienne,)
    ).fetchone()
    assert nom is not None

    reponse = await banc.client.get(ROUTE, headers=cookie(banc.fabrique.session(banc.a.id)))

    assert reponse.status_code == 200
    (element,) = reponse.json()["items"]
    assert element == {
        "id": str(la_mienne),
        "bucket": "photos-des-plats",
        "name": nom[0],
        "size": len(CONTENU),
        "content_type": "image/jpeg",
        "created_at": element["created_at"],
    }
    assert banc.stockage.demandes == []


# ── Une photo ──────────────────────────────────────────────────────────────────────────────────────────


async def test_ma_photo_sort_entiere_en_piece_jointe_jamais_gardee(banc: Banc) -> None:
    la_mienne = banc.photo(banc.a)

    reponse = await banc.lit(la_mienne)

    assert reponse.status_code == 200
    assert len(CONTENU) > TAILLE_D_UN_MORCEAU
    assert reponse.content == CONTENU
    assert reponse.headers["content-type"] == "image/jpeg"
    assert reponse.headers["content-length"] == str(len(CONTENU))
    assert reponse.headers["content-disposition"] == f'attachment; filename="{la_mienne}.jpg"'
    assert reponse.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert reponse.headers["x-content-type-options"] == "nosniff"
    assert reponse.headers["cache-control"] == "no-store"
    assert len(banc.stockage.demandes) == 1


@pytest.mark.parametrize(
    ("type_declare", "type_rendu", "extension"),
    [
        ("image/png", "image/png", "png"),
        ("image/webp", "image/webp", "webp"),
        ("text/html", "application/octet-stream", "bin"),
        ("image/svg+xml", "application/octet-stream", "bin"),
        (None, "application/octet-stream", "bin"),
    ],
)
async def test_un_type_hors_des_images_attendues_sort_en_octets(
    banc: Banc, type_declare: str | None, type_rendu: str, extension: str
) -> None:
    """Le type d'un objet est celui que l'envoi a déclaré : un `text/html` servi tel quel depuis l'adresse
    de l'API y exécuterait son script."""
    la_mienne = banc.photo(banc.a, type_declare)
    reponse = await banc.lit(la_mienne)
    assert reponse.status_code == 200
    assert reponse.headers["content-type"] == type_rendu
    assert reponse.headers["content-disposition"] == f'attachment; filename="{la_mienne}.{extension}"'


async def test_la_photo_de_l_autre_est_introuvable_sans_rien_lire_du_stockage(banc: Banc) -> None:
    la_sienne = banc.photo(banc.b)
    for identifiant in (la_sienne, uuid4()):
        reponse = await banc.lit(identifiant)
        assert reponse.status_code == 404
        assert reponse.json()["code"] == "photo_introuvable"
    assert banc.stockage.demandes == []


async def test_une_personne_partie_du_foyer_lit_encore_ses_photos(banc: Banc) -> None:
    la_mienne = banc.photo(banc.a)
    quitte(banc.fabrique.admin, banc.a.id)
    reponse = await banc.lit(la_mienne)
    assert reponse.status_code == 200
    assert reponse.content == CONTENU


async def test_un_objet_disparu_du_stockage_est_introuvable(banc: Banc) -> None:
    la_mienne = banc.photo(banc.a)
    banc.stockage.objets.clear()
    reponse = await banc.lit(la_mienne)
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "photo_introuvable"


async def test_un_stockage_en_panne_rend_503_et_la_photo_se_redemande(banc: Banc) -> None:
    la_mienne = banc.photo(banc.a)
    session = banc.fabrique.session(banc.a.id)
    banc.stockage.statut = 500
    reponse = await banc.lit(la_mienne, session)
    assert reponse.status_code == 503
    assert reponse.json()["code"] == "stockage_indisponible"
    banc.stockage.statut = 200
    assert (await banc.lit(la_mienne, session)).content == CONTENU


async def test_sans_preuve_recente_aucune_photo_ne_sort(banc: Banc) -> None:
    la_mienne = banc.photo(banc.a)
    perimee = banc.fabrique.session(banc.a.id, preuve_il_y_a=timedelta(seconds=301))
    reponse = await banc.lit(la_mienne, perimee)
    assert reponse.status_code == 403
    assert reponse.json()["code"] == "reauthentification_requise"
    assert banc.stockage.demandes == []


async def test_sans_session_rien_ne_sort(banc: Banc) -> None:
    reponse = await banc.client.get(f"{ROUTE}/{banc.photo(banc.a)}")
    assert reponse.status_code == 401
    assert banc.stockage.demandes == []


async def test_un_identifiant_qui_n_est_pas_un_uuid_est_refuse(banc: Banc) -> None:
    assert (await banc.lit("pas-un-uuid")).status_code == 422
