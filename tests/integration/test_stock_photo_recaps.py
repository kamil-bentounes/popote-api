"""« Ranger » d'une photo (W18c ; S11) : `POST /api/v1/stock-photo-recaps`.

Sam a un foyer ; Eve, un autre. Le modèle est remplacé par un lecteur qui rend un brouillon écrit d'avance :
ici, ce que le serveur en fait (« connu », « déjà là », rien hors du foyer, rien d'écrit) et ce que le lecteur
reçoit (les photos préparées, le genre, un identifiant tiré par le serveur). Les bornes du brouillon et du
récapitulatif sont éprouvées par `tests/unit/test_recapitulatif_schema.py` ; `popote_au_repos` et
`limite_assistant` par `tests/unit/test_recapitulatif_statuts.py`.
"""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any
from uuid import UUID

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI
from PIL import Image

from popote_api.infra.db import Base
from popote_api.infra.photos import PreparedPhoto
from popote_api.schemas.recapitulatif import PhotoDraft, PhotoKind

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
ROUTE = "/api/v1/stock-photo-recaps"
FRONTIERE = "frontiere-de-sam"


def jpeg(colour: str = "orange") -> bytes:
    output = BytesIO()
    Image.new("RGB", (64, 48), colour).save(output, format="JPEG")
    return output.getvalue()


def formulaire(photos: tuple[bytes, ...], champs: dict[str, str]) -> bytes:
    """Écrit à la main : `httpx` enverrait un formulaire sans fichier en `x-www-form-urlencoded`."""
    parties = [
        f'--{FRONTIERE}\r\nContent-Disposition: form-data; name="{nom}"\r\n\r\n{valeur}\r\n'.encode()
        for nom, valeur in champs.items()
    ] + [
        f'--{FRONTIERE}\r\nContent-Disposition: form-data; name="photo"; filename="photo.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n".encode()
        + photo
        + b"\r\n"
        for photo in photos
    ]
    return b"".join(parties) + f"--{FRONTIERE}--\r\n".encode()


@dataclass
class Lecture:
    photos: tuple[PreparedPhoto, ...]
    kind: PhotoKind
    household_id: UUID
    person_id: UUID
    recap_id: UUID
    member_names: tuple[str, ...]


@dataclass
class LecteurEcrit:
    """Rend le brouillon qu'on lui donne, et garde ce qu'on lui a demandé de lire."""

    items: list[dict[str, Any]] | None = field(default_factory=list)
    lectures: list[Lecture] = field(default_factory=list)

    async def read(
        self,
        photos: tuple[PreparedPhoto, ...],
        kind: PhotoKind,
        *,
        household_id: UUID,
        person_id: UUID,
        recap_id: UUID,
        member_names: tuple[str, ...],
    ) -> PhotoDraft | None:
        self.lectures.append(Lecture(photos, kind, household_id, person_id, recap_id, member_names))
        return None if self.items is None else PhotoDraft.model_validate({"items": self.items})


@dataclass
class Foyer:
    app: FastAPI
    client: httpx.AsyncClient
    fabrique: Fabrique
    lecteur: LecteurEcrit
    foyer: UUID
    autre: UUID
    sam: UUID

    def produit(self, label: str, lieu: str, *, foyer: UUID | None = None) -> None:
        self.fabrique.admin.execute(
            "insert into public.stock_item (household_id, label, quantity, unit, location)"
            " values (%s, %s, 1, 'pot', %s)",
            (foyer or self.foyer, label, lieu),
        )

    def aliment(self, label: str, *, foyer: UUID | None = None) -> None:
        self.fabrique.admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, %s, 60, 4, 'pot', 125)",
            (foyer or self.foyer, label),
        )

    def comptes(self) -> tuple[int, ...]:
        ligne = self.fabrique.admin.execute(
            "select (select count(*) from public.stock_item where household_id = %(f)s),"
            " (select coalesce(sum(version), 0) from public.stock_item where household_id = %(f)s),"
            " (select count(*) from public.aliment where household_id = %(f)s)",
            {"f": self.foyer},
        ).fetchone()
        assert ligne is not None
        return tuple(int(valeur) for valeur in ligne)

    async def envoie(
        self,
        *photos: bytes,
        champs: dict[str, str] | None = None,
        par: UUID | None = None,
    ) -> httpx.Response:
        entetes = cookie(self.fabrique.session(par or self.sam)) | ECRITURE
        entetes["Content-Type"] = f"multipart/form-data; boundary={FRONTIERE}"
        corps = formulaire(photos, {"kind": "fridge"} if champs is None else champs)
        return await self.client.post(ROUTE, content=corps, headers=entetes)

    async def lit(self, *items: dict[str, Any]) -> dict[str, Any]:
        self.lecteur.items = list(items)
        reponse = await self.envoie(jpeg())
        assert reponse.status_code == 200, reponse.text
        corps: dict[str, Any] = reponse.json()
        return corps


@pytest.fixture
async def foyer(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, popote_available: str
) -> AsyncIterator[Foyer]:
    # Comme pour la phrase : sans les réglages de l'assistant ni le miroir, qu'un autre banc peut retirer
    # pendant ce test, Popote se reposerait.
    del popote_available
    app = application_de_test(base, monkeypatch)
    lecteur = LecteurEcrit()
    app.state.stock_photo_reader = lecteur
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    async with client_de(app) as client:
        yield Foyer(app, client, fabrique, lecteur, foyer, autre, sam)


def vu(**faits: Any) -> dict[str, Any]:
    return {"name": "Skyr", "quantity": 4, "unit": "pot", "place": "fridge", "confidence": "sure"} | faits


async def test_sans_lecteur_la_photo_ne_se_lit_pas(foyer: Foyer) -> None:
    foyer.app.state.stock_photo_reader = None

    reponse = await foyer.envoie(jpeg())

    assert (reponse.status_code, reponse.json()["code"]) == (503, "lecture_indisponible")


async def test_un_modele_qui_ne_lit_pas_la_photo_rend_503(foyer: Foyer) -> None:
    foyer.lecteur.items = None

    reponse = await foyer.envoie(jpeg())

    assert (reponse.status_code, reponse.json()["code"]) == (503, "lecture_indisponible")
    assert reponse.json()["detail"] == "Je ne peux pas lire ta photo pour le moment : réessaie plus tard."


async def test_le_lecteur_recoit_les_photos_preparees_le_genre_la_personne_son_foyer_et_ses_prenoms(
    foyer: Foyer,
) -> None:
    lea = foyer.fabrique.personne(foyer.foyer).id
    for personne, prenom in ((foyer.sam, "Sam"), (lea, "Léa")):
        foyer.fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (prenom, personne)
        )

    reponse = await foyer.envoie(jpeg("red"), jpeg("blue"), champs={"kind": "receipt"})

    assert reponse.status_code == 200
    (lecture,) = foyer.lecteur.lectures
    assert (lecture.kind, lecture.household_id, lecture.person_id) == ("receipt", foyer.foyer, foyer.sam)
    assert lecture.member_names == ("Léa", "Sam")
    # Dans l'ordre de l'envoi : la rouge, puis la bleue.
    assert [Image.open(BytesIO(photo.jpeg)).convert("RGB").getpixel((0, 0)) for photo in lecture.photos] == [
        pytest.approx((254, 0, 0), abs=8),
        pytest.approx((0, 0, 254), abs=8),
    ]


async def test_chaque_lecture_a_son_identifiant_tire_par_le_serveur(foyer: Foyer) -> None:
    await foyer.envoie(jpeg())
    await foyer.envoie(jpeg())

    premiere, seconde = foyer.lecteur.lectures
    assert premiere.recap_id != seconde.recap_id


@pytest.mark.parametrize("kind", ["fridge", "receipt", "label"])
async def test_chaque_genre_de_photo_se_lit(foyer: Foyer, kind: str) -> None:
    reponse = await foyer.envoie(jpeg(), champs={"kind": kind})

    assert reponse.status_code == 200
    assert [lecture.kind for lecture in foyer.lecteur.lectures] == [kind]


@pytest.mark.parametrize("champs", [{}, {"kind": "garage"}, {"kind": "FRIDGE"}, {"kind": ""}])
async def test_un_genre_absent_ou_inconnu_est_refuse_avant_le_modele(
    foyer: Foyer, champs: dict[str, str]
) -> None:
    reponse = await foyer.envoie(jpeg(), champs=champs)

    assert reponse.status_code == 422
    assert reponse.json()["code"] == "donnees_invalides"
    assert reponse.json()["errors"][0]["pointer"] == "/kind"
    assert foyer.lecteur.lectures == []


@pytest.mark.parametrize(
    ("photos", "champs", "attendu"),
    [
        ((), {"kind": "fridge"}, (422, "donnees_invalides")),
        ((jpeg(),) * 4, {"kind": "fridge"}, (422, "photos_trop_nombreuses")),
        ((b"pas une photo",), {"kind": "fridge"}, (422, "lecture_illisible")),
        ((jpeg(),), {"kind": "fridge", "place": "fridge"}, (422, "donnees_invalides")),
    ],
)
async def test_un_formulaire_hors_contrat_est_refuse_avant_le_modele(
    foyer: Foyer, photos: tuple[bytes, ...], champs: dict[str, str], attendu: tuple[int, str]
) -> None:
    reponse = await foyer.envoie(*photos, champs=champs)

    assert (reponse.status_code, reponse.json()["code"]) == attendu
    assert foyer.lecteur.lectures == []


async def test_sans_foyer_rien_n_est_lu(foyer: Foyer) -> None:
    sans_foyer = foyer.fabrique.compte()

    reponse = await foyer.envoie(jpeg(), par=sans_foyer)

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
    assert foyer.lecteur.lectures == []


async def test_une_photo_illisible_rend_un_recapitulatif_vide(foyer: Foyer) -> None:
    assert await foyer.lit() == {"understood": False, "items": [], "warnings": []}


async def test_connu_et_deja_la_viennent_du_foyer_et_du_lieu_de_la_ligne(foyer: Foyer) -> None:
    foyer.aliment("Skyr nature")
    foyer.produit("skyr NATURE", "frigo")
    foyer.aliment("Beurre", foyer=foyer.autre)
    foyer.produit("Beurre", "frigo", foyer=foyer.autre)

    au_frigo, au_congelateur, beurre = (
        await foyer.lit(vu(name="Skyr nature"), vu(name="Skyr nature", place="freezer"), vu(name="Beurre"))
    )["items"]

    assert au_frigo == {
        "type": "product",
        "name": "Skyr nature",
        "quantity": 4,
        "unit": "pot",
        "place": "fridge",
        "values": "known",
        "confidence": "sure",
        "already_there": True,
    }
    assert (au_congelateur["values"], au_congelateur["already_there"]) == ("known", False)
    assert (beurre["values"], beurre["already_there"]) == ("none", False)


async def test_un_long_numero_lu_sur_un_ticket_n_est_jamais_rendu(foyer: Foyer) -> None:
    recapitulatif = await foyer.lit(vu(name="Beurre"), vu(name="Carte fidélité 4970 1012 3456 7890"))

    assert [ligne["name"] for ligne in recapitulatif["items"]] == ["Beurre"]
    assert "4970" not in str(recapitulatif)


async def test_au_dela_de_30_produits_le_recapitulatif_coupe_et_le_dit(foyer: Foyer) -> None:
    recapitulatif = await foyer.lit(*(vu(name=f"Produit {rang}") for rang in range(31)))

    assert len(recapitulatif["items"]) == 30
    assert recapitulatif["warnings"] == ["truncated"]


async def test_lire_une_photo_n_ecrit_rien(foyer: Foyer) -> None:
    foyer.aliment("Skyr")
    foyer.produit("Skyr", "frigo")
    avant = foyer.comptes()

    await foyer.lit(vu(), vu(name="Riz", place="pantry", confidence="guess"))

    assert foyer.comptes() == avant


async def test_aucune_photo_ne_parait_dans_le_journal_ni_dans_une_erreur(
    foyer: Foyer, caplog: pytest.LogCaptureFixture
) -> None:
    photo = jpeg("green")
    caplog.set_level(logging.DEBUG)

    lue = await foyer.lit(vu())
    foyer.lecteur.items = None
    refusee = await foyer.envoie(photo)
    illisible = await foyer.envoie(photo + b"\x00" * 32, photo[:40])

    preparee = foyer.lecteur.lectures[0].photos[0].jpeg
    traces = caplog.text + str(lue) + refusee.text + illisible.text
    for octets in (photo, preparee):
        assert octets[20:52].hex() not in traces
        assert repr(octets[20:52])[2:-1] not in traces
