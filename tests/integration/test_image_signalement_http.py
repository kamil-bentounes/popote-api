"""L'image d'un signalement, de bout en bout (G16, GM6b ; spec § 10.1).

Une capture par signalement, à son auteur seul : bornée avant décodage, réencodée à partir des seuls pixels,
rendue avec le type relu de la base et une politique qui interdit tout contenu actif. Elle part au passage à
« Réparé » ou « Fermé », dans la même transaction, et avec le compte.
"""

import asyncio
import hashlib
import logging
import struct
import zlib
from io import BytesIO
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que
from PIL import ExifTags, Image
from PIL.PngImagePlugin import PngInfo
from psycopg import errors
from test_signalements import comme, puis_annule
from test_signalements_http import ECRITURE, SIGNALEMENTS, compte, range_un_signalement, sans_l_instance

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

MEBIBYTE = 1024 * 1024
# Une trace propre à ces images : elle ne doit ressortir ni de la réponse ni des journaux.
TRACE = "Capture-chez-Sam-rue-des-Lilas"
JOINT = "select o_status from public.joint_une_image(%s, %s, %s, %s)"


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique, sam: Personne) -> Personne:
    """Léa, du même foyer que Sam."""
    return fabrique.personne(sam.foyer_id)


def encode(image: Image.Image, image_format: str, **options: object) -> bytes:
    output = BytesIO()
    image.save(output, format=image_format, **options)
    return output.getvalue()


def jpeg(colour: str = "red") -> bytes:
    exif = Image.Exif()
    exif[ExifTags.Base.Model] = TRACE
    return encode(Image.new("RGB", (40, 30), colour), "JPEG", exif=exif, comment=TRACE)


def png(colour: str = "green") -> bytes:
    text = PngInfo()
    text.add_text("Comment", TRACE)
    return encode(Image.new("RGBA", (40, 30), colour), "PNG", pnginfo=text)


def png_header_only(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(64)))


def chemin(signalement: object) -> str:
    return f"{SIGNALEMENTS}/{signalement}/image"


async def joint(
    client: httpx.AsyncClient,
    session: SessionDeTest,
    signalement: object,
    contenu: bytes,
    type_media: str = "image/jpeg",
) -> httpx.Response:
    """Sans `Idempotency-Key` : l'idempotence de cette route est le hachage des octets reçus."""
    return await client.put(
        chemin(signalement),
        content=contenu,
        headers=cookie(session) | ECRITURE | {"Content-Type": type_media},
    )


async def lit(client: httpx.AsyncClient, session: SessionDeTest, signalement: object) -> httpx.Response:
    return await client.get(chemin(signalement), headers=cookie(session))


def images_de(fabrique: Fabrique, signalement: UUID) -> int:
    return compte(fabrique, "select count(*) from public.bug_report_image where report_id = %s", signalement)


class TestJoindre:
    async def test_un_jpeg_est_joint_reencode_et_relu_sans_ses_metadonnees(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        signalement = range_un_signalement(fabrique, sam)
        source = jpeg()

        envoi = await joint(client, session, signalement, source)

        assert envoi.status_code == 201
        assert envoi.json() == {"outcome": "done"}
        assert envoi.headers["location"] == chemin(signalement)
        lecture = await lit(client, session, signalement)
        assert lecture.status_code == 200
        assert lecture.headers["content-type"] == "image/jpeg"
        assert lecture.headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert lecture.headers["x-content-type-options"] == "nosniff"
        assert lecture.headers["cache-control"] == "no-store"
        assert lecture.content != source
        assert TRACE.encode() not in lecture.content
        relue = Image.open(BytesIO(lecture.content))
        assert (relue.format, relue.size) == ("JPEG", (40, 30))
        assert dict(relue.getexif()) == {}

    async def test_le_type_vient_du_contenu_jamais_de_l_en_tete(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        un_png_annonce_jpeg = range_un_signalement(fabrique, sam)
        un_jpeg_annonce_png = range_un_signalement(fabrique, sam)

        assert (await joint(client, session, un_png_annonce_jpeg, png(), "image/jpeg")).status_code == 201
        assert (await joint(client, session, un_jpeg_annonce_png, jpeg(), "image/png")).status_code == 201

        lu_png = await lit(client, session, un_png_annonce_jpeg)
        lu_jpeg = await lit(client, session, un_jpeg_annonce_png)
        assert (lu_png.headers["content-type"], Image.open(BytesIO(lu_png.content)).format) == (
            "image/png",
            "PNG",
        )
        assert (lu_jpeg.headers["content-type"], Image.open(BytesIO(lu_jpeg.content)).format) == (
            "image/jpeg",
            "JPEG",
        )
        assert TRACE.encode() not in lu_png.content

    async def test_les_memes_octets_rejoues_rendent_200_et_d_autres_409(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        signalement = range_un_signalement(fabrique, sam)
        assert (await joint(client, session, signalement, jpeg())).status_code == 201
        premiere = (await lit(client, session, signalement)).content

        rejeu = await joint(client, session, signalement, jpeg())
        autre = await joint(client, session, signalement, jpeg("blue"))

        assert (rejeu.status_code, rejeu.json()) == (200, {"outcome": "already_done"})
        assert rejeu.headers["location"] == chemin(signalement)
        assert autre.status_code == 409
        assert autre.json()["code"] == "image_deja_jointe"
        assert (await lit(client, session, signalement)).content == premiere

    async def test_deux_images_envoyees_ensemble_n_en_joignent_qu_une(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        signalement = range_un_signalement(fabrique, sam)

        reponses = await asyncio.gather(
            joint(client, session, signalement, jpeg("red")), joint(client, session, signalement, png("blue"))
        )

        assert sorted(reponse.status_code for reponse in reponses) == [201, 409]
        assert images_de(fabrique, signalement) == 1

    @pytest.mark.parametrize("etat", ["fixed", "closed"])
    async def test_un_signalement_repare_ou_ferme_refuse_l_image_avant_de_la_decoder(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, etat: str
    ) -> None:
        signalement = range_un_signalement(fabrique, sam, etat=etat)

        reponse = await joint(client, fabrique.session(sam.id), signalement, b"pas une image")

        assert reponse.status_code == 409
        assert reponse.json()["code"] == "signalement_clos"
        assert images_de(fabrique, signalement) == 0

    async def test_un_signalement_vu_accepte_encore_l_image(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        signalement = range_un_signalement(fabrique, sam, etat="seen")

        assert (await joint(client, fabrique.session(sam.id), signalement, png())).status_code == 201


class TestRefus:
    @pytest.mark.parametrize(
        "contenu",
        [
            pytest.param(b"Un texte, pas une image.", id="texte"),
            pytest.param(encode(Image.new("RGB", (8, 8)), "GIF"), id="gif"),
            pytest.param(encode(Image.new("RGB", (8, 8)), "WEBP"), id="webp"),
            pytest.param(
                b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', id="svg"
            ),
            pytest.param(png_header_only(20_000, 20_000), id="png-de-20000-pixels-de-cote"),
        ],
    )
    async def test_ce_qui_n_est_pas_un_jpeg_ou_un_png_lisible_rend_422_et_rien_n_est_ecrit(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, contenu: bytes
    ) -> None:
        signalement = range_un_signalement(fabrique, sam)

        reponse = await joint(client, fabrique.session(sam.id), signalement, contenu, "image/png")

        assert reponse.status_code == 422
        assert reponse.json()["code"] == "image_invalide"
        assert images_de(fabrique, signalement) == 0

    async def test_plus_de_2_mio_rend_413_image_trop_lourde(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        signalement = range_un_signalement(fabrique, sam)
        session = fabrique.session(sam.id)

        dans_la_marge = await joint(client, session, signalement, jpeg() + bytes(2 * MEBIBYTE))
        au_dela = await joint(client, session, signalement, bytes(2 * MEBIBYTE + 65 * 1024))

        assert (dans_la_marge.status_code, dans_la_marge.json()["code"]) == (413, "image_trop_lourde")
        assert (au_dela.status_code, au_dela.json()["code"]) == (413, "corps_trop_gros")
        assert images_de(fabrique, signalement) == 0

    async def test_le_signalement_d_un_autre_meme_du_foyer_se_dit_comme_un_inconnu(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        signalement = range_un_signalement(fabrique, sam)
        session_de_lea = fabrique.session(lea.id)

        chez_sam = await joint(client, session_de_lea, signalement, jpeg())
        inconnu = await joint(client, session_de_lea, uuid4(), jpeg())

        assert chez_sam.status_code == 404
        assert sans_l_instance(chez_sam.json()) == sans_l_instance(inconnu.json())
        assert chez_sam.json()["code"] == "signalement_introuvable"
        assert images_de(fabrique, signalement) == 0

    async def test_sans_session_rend_401(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        signalement = range_un_signalement(fabrique, sam)

        reponse = await client.put(
            chemin(signalement), content=jpeg(), headers=ECRITURE | {"Content-Type": "image/jpeg"}
        )

        assert reponse.status_code == 401

    async def test_aucune_image_ne_passe_dans_les_journaux(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        session = fabrique.session(sam.id)
        signalement = range_un_signalement(fabrique, sam)
        source = png()

        await joint(client, session, signalement, source)
        await joint(client, session, signalement, png("blue"))
        await joint(client, session, range_un_signalement(fabrique, sam), b"\x89PNG" + TRACE.encode())
        await lit(client, session, signalement)

        for trace in (TRACE, source[:24].hex(), repr(source[:24])[2:-1]):
            assert trace not in caplog.text


class TestLire:
    async def test_l_image_n_est_rendue_qu_a_son_auteur(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        avec_image = range_un_signalement(fabrique, sam)
        sans_image = range_un_signalement(fabrique, sam)
        assert (await joint(client, fabrique.session(sam.id), avec_image, jpeg())).status_code == 201
        session_de_lea = fabrique.session(lea.id)

        pour_lea = await lit(client, session_de_lea, avec_image)
        pas_d_image = await lit(client, fabrique.session(sam.id), sans_image)
        inconnu = await lit(client, fabrique.session(sam.id), uuid4())

        assert pour_lea.status_code == 404
        assert pour_lea.json()["code"] == "image_introuvable"
        assert sans_l_instance(pour_lea.json()) == sans_l_instance(pas_d_image.json())
        assert sans_l_instance(pour_lea.json()) == sans_l_instance(inconnu.json())

    async def test_le_detail_dit_si_une_image_est_jointe_tant_qu_elle_est_la(
        self, client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
    ) -> None:
        session = fabrique.session(sam.id)
        avec_image = range_un_signalement(fabrique, sam)
        sans_image = range_un_signalement(fabrique, sam)
        assert (await joint(client, session, avec_image, png())).status_code == 201

        async def image_jointe(signalement: UUID) -> object:
            detail = await client.get(f"{SIGNALEMENTS}/{signalement}", headers=cookie(session))
            assert detail.status_code == 200
            return detail.json()["has_image"]

        assert await image_jointe(avec_image) is True
        assert await image_jointe(sans_image) is False
        # Réparé : l'image part avec le passage (0305), le détail ne la promet plus.
        fabrique.admin.execute("update public.bug_report set state = 'fixed' where id = %s", (avec_image,))
        assert await image_jointe(avec_image) is False


class TestEffacement:
    @pytest.mark.parametrize("etat", ["fixed", "closed"])
    def test_l_image_part_dans_la_transaction_qui_passe_a_repare_ou_ferme(
        self, fabrique: Fabrique, sam: Personne, etat: str
    ) -> None:
        signalement = range_un_signalement(fabrique, sam)
        comme(sam.id, JOINT, signalement, "image/png", hashlib.sha256(b"x").digest(), png())
        admin = fabrique.admin

        with puis_annule(admin):
            admin.execute("update public.bug_report set state = %s where id = %s", (etat, signalement))
            assert images_de(fabrique, signalement) == 0
        assert images_de(fabrique, signalement) == 1

    def test_l_image_reste_quand_le_signalement_est_vu(self, fabrique: Fabrique, sam: Personne) -> None:
        signalement = range_un_signalement(fabrique, sam)
        comme(sam.id, JOINT, signalement, "image/png", hashlib.sha256(b"x").digest(), png())

        fabrique.admin.execute("update public.bug_report set state = 'seen' where id = %s", (signalement,))

        assert images_de(fabrique, signalement) == 1

    def test_l_effacement_du_compte_emporte_l_image(
        self, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        de_sam = range_un_signalement(fabrique, sam)
        de_lea = range_un_signalement(fabrique, lea)
        for personne, signalement in ((sam, de_sam), (lea, de_lea)):
            comme(personne.id, JOINT, signalement, "image/png", hashlib.sha256(b"x").digest(), png())
        admin = fabrique.admin

        with puis_annule(admin):
            en_tant_que(admin, sam.id)
            admin.execute("select public.efface_mes_donnees()")
            admin.execute("reset role")
            assert images_de(fabrique, de_sam) == 0
            assert images_de(fabrique, de_lea) == 1


class TestEnBase:
    def test_la_table_n_est_lisible_par_aucun_role_de_l_appli(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        with pytest.raises(errors.InsufficientPrivilege):
            comme(sam.id, "select count(*) from public.bug_report_image")

    @pytest.mark.parametrize(
        ("type_de_contenu", "donnees", "empreinte"),
        [
            pytest.param("image/gif", b"x", bytes(32), id="type-hors-liste"),
            pytest.param("image/png", b"", bytes(32), id="donnees-vides"),
            pytest.param("image/png", bytes(2 * MEBIBYTE + 1), bytes(32), id="plus-de-2-mio"),
            pytest.param("image/png", b"x", bytes(31), id="empreinte-courte"),
        ],
    )
    def test_la_base_refuse_ce_que_la_route_ne_doit_jamais_envoyer(
        self, fabrique: Fabrique, sam: Personne, type_de_contenu: str, donnees: bytes, empreinte: bytes
    ) -> None:
        signalement = range_un_signalement(fabrique, sam)

        with pytest.raises(errors.CheckViolation):
            comme(sam.id, JOINT, signalement, type_de_contenu, empreinte, donnees)

    def test_la_lecture_ne_rend_rien_pour_un_autre(
        self, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        signalement = range_un_signalement(fabrique, sam)
        comme(sam.id, JOINT, signalement, "image/png", hashlib.sha256(b"x").digest(), b"x")

        lecture = "select o_content_type, o_data from public.l_image_d_un_signalement(%s)"
        assert comme(lea.id, lecture, signalement) == []
        assert comme(sam.id, lecture, signalement) == [("image/png", b"x")]
