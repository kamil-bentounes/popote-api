import asyncio
import json
import logging
from collections.abc import Awaitable
from typing import Any

import httpx
import pytest
from _commun import RELAIS, appeler, reglages
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from popote_api import limites
from popote_api.infra.photos import PHOTO_MAX_BYTES
from popote_api.limites import (
    IMAGE_BODY_MAX_BYTES,
    PHOTO_BODY_MAX_BYTES,
    TAILLE_MAX_OCTETS,
    Delai,
    SansCache,
    TailleMax,
    TypeJson,
)
from popote_api.main import create_app

JSON = {"Content-Type": "application/json"}
# Ce que le front envoie dans une écriture (garde d'origine) ; sans effet tant qu'elle n'est pas fusionnée.
WEB = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
BORNE_SECONDES = 5  # un test lent qui régresse échoue au lieu de bloquer toute la suite


async def borne[T](attente: Awaitable[T]) -> T:
    return await asyncio.wait_for(attente, BORNE_SECONDES)


async def lit_tout(scope: Scope, receive: Receive, send: Send) -> None:
    """Une application témoin : elle lit tout le corps et rend sa taille, ce que l'application a vu."""
    corps = b""
    while True:
        message = await receive()
        corps += message.get("body", b"")
        if not message.get("more_body", False):
            break
    reponse = json.dumps({"octets": len(corps)}).encode()
    await send(
        {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]}
    )
    await send({"type": "http.response.body", "body": reponse})


def client(app: ASGIApp) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def flux(*morceaux: bytes):
    for morceau in morceaux:
        yield morceau


# --- Les valeurs écrites dans les normes ----------------------------------------------------------


def test_les_limites_sont_celles_des_normes() -> None:
    assert TAILLE_MAX_OCTETS == 1_048_576  # 1 Mio
    assert limites.DELAI_SECONDES == 25  # le relais coupe à 30 s
    assert (
        PHOTO_BODY_MAX_BYTES == 8 * 1_048_576
    )  # 3 photos de 2 Mo réduites par le navigateur, et de la marge
    assert limites.LONG_READING_SECONDS == 75  # le relais attend ces lectures 90 s


# --- Taille ---------------------------------------------------------------------------------------


async def test_un_corps_d_un_mio_passe_et_l_application_le_voit_en_entier() -> None:
    r = await client(TailleMax(lit_tout)).post("/", content=b"x" * TAILLE_MAX_OCTETS)
    assert (r.status_code, r.json()) == (200, {"octets": TAILLE_MAX_OCTETS})


async def test_un_corps_d_un_mio_et_un_octet_rend_413_avec_content_length() -> None:
    r = await client(TailleMax(lit_tout)).post("/", content=b"x" * (TAILLE_MAX_OCTETS + 1))
    assert r.status_code == 413
    assert r.json()["code"] == "corps_trop_gros"
    assert r.headers["content-type"].startswith("application/problem+json")


async def test_un_flux_sans_content_length_passe_a_un_mio_exactement() -> None:
    moitie = b"x" * (TAILLE_MAX_OCTETS // 2)
    r = await client(TailleMax(lit_tout)).post("/", content=flux(moitie, moitie))
    assert (r.status_code, r.json()) == (200, {"octets": TAILLE_MAX_OCTETS})


async def test_un_flux_sans_content_length_rend_413_a_un_mio_et_un_octet() -> None:
    moitie = b"x" * (TAILLE_MAX_OCTETS // 2)
    envoye = client(TailleMax(lit_tout))
    r = await envoye.post("/", content=flux(moitie, moitie, b"x"))
    assert r.status_code == 413


async def test_un_content_length_menteur_ne_trompe_pas_le_compte_des_octets() -> None:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"content-length", b"10")],
        "state": {},
    }
    messages: list[Message] = []
    morceaux = iter([b"x" * TAILLE_MAX_OCTETS, b"x"])

    async def receive() -> Message:
        morceau = next(morceaux)
        return {
            "type": "http.request",
            "body": morceau,
            "more_body": morceau[-1:] == b"x" and len(morceau) > 1,
        }

    async def send(message: Message) -> None:
        messages.append(message)

    await TailleMax(lit_tout)(scope, receive, send)
    assert messages[0]["status"] == 413


@pytest.mark.parametrize(
    "declaree",
    [b"abc", b"-1", b"1.5", b"", b"\xb2", "١٢".encode(), b"\xc2\xb2", b"1 2", b"0x10", b"+5"],
    ids=repr,
)
async def test_un_content_length_invalide_rend_400_et_jamais_500(declaree: bytes) -> None:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"content-length", declaree)],
    }
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)

    async def receive() -> Message:
        raise AssertionError("le corps ne doit pas être lu")

    await TailleMax(lit_tout)(scope, receive, send)
    assert messages[0]["status"] == 400


async def test_un_content_length_au_dela_de_la_limite_rend_413_sans_lire_le_corps() -> None:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"content-length", str(TAILLE_MAX_OCTETS + 1).encode())],
    }
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)

    async def receive() -> Message:
        raise AssertionError("le corps ne doit pas être lu")

    await TailleMax(lit_tout)(scope, receive, send)
    assert messages[0]["status"] == 413


async def test_un_content_length_gigantesque_rend_413_sans_calcul_demesure() -> None:
    scope = {"type": "http", "method": "POST", "path": "/", "headers": [(b"content-length", b"9" * 5000)]}
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)

    async def receive() -> Message:
        raise AssertionError("le corps ne doit pas être lu")

    await TailleMax(lit_tout)(scope, receive, send)
    assert messages[0]["status"] == 413


async def test_la_413_ferme_la_connexion() -> None:
    r = await client(TailleMax(lit_tout)).post("/", content=b"x" * (TAILLE_MAX_OCTETS + 1))
    assert r.headers["connection"] == "close"


async def test_une_requete_sans_corps_passe_la_taille() -> None:
    r = await client(TailleMax(lit_tout)).get("/")
    assert r.json() == {"octets": 0}


# --- Type -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("methode", ["POST", "PUT", "PATCH"])
async def test_un_corps_en_texte_brut_rend_415(methode: str) -> None:
    r = await client(TypeJson(lit_tout)).request(
        methode, "/", content=b"abc", headers={"Content-Type": "text/plain"}
    )
    assert r.status_code == 415
    assert r.json()["code"] == "type_non_supporte"


@pytest.mark.parametrize(
    "type_media",
    [
        "application/json",
        "application/json; charset=utf-8",
        'Application/JSON ; charset="UTF-8"',
    ],
)
async def test_json_passe_avec_ou_sans_charset_utf8(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).post("/", content=b"{}", headers={"Content-Type": type_media})
    assert r.status_code == 200


@pytest.mark.parametrize(
    "type_media",
    [
        "application/json; charset=latin-1",
        "application/json; boundary=x",
        "application/jsonx",
        "application/x-www-form-urlencoded",
        "multipart/form-data; boundary=x",
        "application/merge-patch+json",  # admis pour PATCH seulement
    ],
)
async def test_un_type_voisin_de_json_est_refuse_en_post(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).post("/", content=b"{}", headers={"Content-Type": type_media})
    assert r.status_code == 415


async def test_patch_accepte_merge_patch() -> None:
    r = await client(TypeJson(lit_tout)).patch(
        "/", content=b"{}", headers={"Content-Type": "application/merge-patch+json"}
    )
    assert r.status_code == 200


async def test_un_corps_sans_content_type_rend_415() -> None:
    r = await client(TypeJson(lit_tout)).post("/", content=b"{}")
    assert r.status_code == 415


async def test_deux_content_type_rendent_415() -> None:
    r = await client(TypeJson(lit_tout)).post(
        "/", content=b"{}", headers=[("Content-Type", "application/json"), ("Content-Type", "text/plain")]
    )
    assert r.status_code == 415


async def test_un_flux_sans_content_length_est_controle_lui_aussi() -> None:
    r = await client(TypeJson(lit_tout)).post("/", content=flux(b"a"), headers={"Content-Type": "text/plain"})
    assert r.status_code == 415


@pytest.mark.parametrize("methode", ["GET", "HEAD", "DELETE", "OPTIONS"])
async def test_les_autres_methodes_ne_sont_pas_controlees(methode: str) -> None:
    r = await client(TypeJson(lit_tout)).request(methode, "/", headers={"Content-Type": "text/plain"})
    assert r.status_code == 200


@pytest.mark.parametrize("methode", ["POST", "PUT", "PATCH"])
async def test_une_ecriture_sans_corps_ni_type_passe(methode: str) -> None:
    r = await client(TypeJson(lit_tout)).request(methode, "/")
    assert r.status_code == 200


PHOTO_PATHS = ["/api/v1/recipe-readings", "/api/v1/receipt-readings", "/api/v1/stock-photo-recaps"]
NEAR_MISSES = [
    "/api/v1/recipe-readings/",
    "/api/v1/recipe-readings/abc",
    "/api/v1/recipe-readingsx",
    "/api/v2/recipe-readings",
    "/recipe-readings",
    "/api/v1/recipe-drafts",
    "/api/v1/stock-photo-recaps/abc",
    "/api/v1/stock-recaps",
]
FORM = {"Content-Type": "multipart/form-data; boundary=x"}


async def test_the_recipe_reading_path_accepts_a_multipart_form_or_json() -> None:
    app = TypeJson(lit_tout)
    multipart = await client(app).post(PHOTO_PATHS[0], content=b"x", headers=FORM)
    json_body = await client(app).post(PHOTO_PATHS[0], content=b"{}", headers=JSON)
    assert (multipart.status_code, json_body.status_code) == (200, 200)


@pytest.mark.parametrize(
    "type_media",
    ["text/plain", "image/jpeg", "multipart/mixed; boundary=x", "application/x-www-form-urlencoded"],
)
async def test_a_photo_path_still_refuses_any_other_type(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).post(
        PHOTO_PATHS[0], content=b"x", headers={"Content-Type": type_media}
    )
    assert r.status_code == 415


@pytest.mark.parametrize("path", NEAR_MISSES)
async def test_a_multipart_form_is_refused_outside_the_photo_paths(path: str) -> None:
    r = await client(TypeJson(lit_tout)).post(path, content=b"x", headers=FORM)
    assert r.status_code == 415


@pytest.mark.parametrize("path", PHOTO_PATHS)
async def test_a_photo_path_takes_eight_mebibytes(path: str) -> None:
    app = TailleMax(lit_tout)
    exact = await client(app).post(path, content=b"x" * PHOTO_BODY_MAX_BYTES)
    over = await client(app).post(path, content=b"x" * (PHOTO_BODY_MAX_BYTES + 1))
    assert (exact.status_code, exact.json()) == (200, {"octets": PHOTO_BODY_MAX_BYTES})
    assert (over.status_code, over.json()["detail"]) == (413, "Le corps dépasse 8 Mio.")


async def test_a_photo_path_counts_a_stream_without_content_length() -> None:
    half = b"x" * (PHOTO_BODY_MAX_BYTES // 2)
    r = await client(TailleMax(lit_tout)).post(PHOTO_PATHS[0], content=flux(half, half, b"x"))
    assert r.status_code == 413


@pytest.mark.parametrize("path", NEAR_MISSES)
async def test_any_other_path_keeps_one_mebibyte(path: str) -> None:
    r = await client(TailleMax(lit_tout)).post(path, content=b"x" * (TAILLE_MAX_OCTETS + 1))
    assert (r.status_code, r.json()["detail"]) == (413, "Le corps dépasse 1 Mio.")


DICTATION = "/api/v1/assistant/transcriptions"
WAV = {"Content-Type": "audio/wav"}


@pytest.mark.parametrize("type_media", ["audio/wav", "Audio/WAV"])
async def test_the_dictation_path_takes_a_wav(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).post(
        DICTATION, content=b"RIFF", headers={"Content-Type": type_media}
    )
    assert r.status_code == 200


@pytest.mark.parametrize(
    "type_media",
    ["application/json", "audio/wav; codecs=1", "audio/x-wav", "audio/webm", "multipart/form-data"],
)
async def test_the_dictation_path_refuses_anything_but_a_wav(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).post(DICTATION, content=b"{}", headers={"Content-Type": type_media})
    assert (r.status_code, r.json()["detail"]) == (415, "Le corps doit être un son WAV (audio/wav).")


@pytest.mark.parametrize("path", [f"{DICTATION}/", f"{DICTATION}x", "/api/v1/assistant", PHOTO_PATHS[0]])
async def test_a_wav_is_refused_outside_the_dictation_path(path: str) -> None:
    r = await client(TypeJson(lit_tout)).post(path, content=b"RIFF", headers=WAV)
    assert (r.status_code, r.json()["detail"]) == (415, "Le corps doit être du JSON (application/json).")


async def test_the_dictation_path_keeps_one_mebibyte() -> None:
    r = await client(TailleMax(lit_tout)).post(DICTATION, content=b"x" * (TAILLE_MAX_OCTETS + 1), headers=WAV)
    assert (r.status_code, r.json()["code"]) == (413, "corps_trop_gros")


LABELS = "/api/v1/assistant/etiquettes"
PHOTO_ONLY = pytest.mark.parametrize("path", [LABELS, "/api/v1/receipt-readings"])


@PHOTO_ONLY
@pytest.mark.parametrize("type_media", ["multipart/form-data; boundary=x", "Multipart/Form-Data; boundary=x"])
async def test_the_photo_only_paths_take_a_photo_form(path: str, type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).post(path, content=b"x", headers={"Content-Type": type_media})
    assert r.status_code == 200


@PHOTO_ONLY
@pytest.mark.parametrize("type_media", ["application/json", "image/jpeg", "multipart/mixed; boundary=x"])
async def test_the_photo_only_paths_refuse_anything_but_a_photo_form(path: str, type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).post(path, content=b"{}", headers={"Content-Type": type_media})
    assert (r.status_code, r.json()["detail"]) == (
        415,
        "Le corps doit être un formulaire de photos (multipart/form-data).",
    )


@pytest.mark.parametrize("path", [f"{LABELS}/", f"{LABELS}x", "/api/v1/assistant"])
async def test_a_photo_form_is_refused_beside_the_label_path(path: str) -> None:
    r = await client(TypeJson(lit_tout)).post(path, content=b"x", headers=FORM)
    assert r.status_code == 415


async def test_the_label_path_takes_eight_mebibytes() -> None:
    app = TailleMax(lit_tout)
    exact = await client(app).post(LABELS, content=b"x" * PHOTO_BODY_MAX_BYTES, headers=FORM)
    over = await client(app).post(LABELS, content=b"x" * (PHOTO_BODY_MAX_BYTES + 1), headers=FORM)
    assert (exact.status_code, over.status_code) == (200, 413)


IMAGE_PATH = "/api/v1/me/bug-reports/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/image"
IMAGE_NEAR_MISSES = [
    "/api/v1/me/bug-reports/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/words",
    "/api/v1/me/bug-reports/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/image/",
    "/api/v1/me/bug-reports/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/imagex",
    "/api/v1/me/bug-reports/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/x/image",
    "/api/v1/me/bug-reports/../image",
    "/api/v1/me/bug-reports/image",
]


@pytest.mark.parametrize("type_media", ["image/jpeg", "image/png", "IMAGE/PNG"])
async def test_the_image_of_a_bug_report_is_put_as_a_jpeg_or_png(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).put(IMAGE_PATH, content=b"x", headers={"Content-Type": type_media})
    assert r.status_code == 200


@pytest.mark.parametrize(
    "type_media",
    [
        "text/plain",
        "image/gif",
        "image/webp",
        "image/svg+xml",
        "image/png; charset=utf-8",
        "application/json",
    ],
)
async def test_the_image_of_a_bug_report_refuses_any_other_type(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).put(IMAGE_PATH, content=b"x", headers={"Content-Type": type_media})
    assert (r.status_code, r.json()["detail"]) == (
        415,
        "Le corps doit être une image JPEG ou PNG (image/jpeg, image/png).",
    )


@pytest.mark.parametrize("methode", ["POST", "PATCH"])
async def test_an_image_type_is_for_the_put_of_the_image_only(methode: str) -> None:
    r = await client(TypeJson(lit_tout)).request(
        methode, IMAGE_PATH, content=b"x", headers={"Content-Type": "image/png"}
    )
    assert (r.status_code, r.json()["detail"]) == (415, "Le corps doit être du JSON (application/json).")


@pytest.mark.parametrize("path", IMAGE_NEAR_MISSES)
async def test_an_image_type_is_refused_beside_the_image_path(path: str) -> None:
    r = await client(TypeJson(lit_tout)).post(path, content=b"x", headers={"Content-Type": "image/png"})
    put = await client(TypeJson(lit_tout)).put(path, content=b"x", headers={"Content-Type": "image/png"})
    assert (r.status_code, put.status_code) == (415, 415)


async def test_the_put_of_an_image_takes_two_mebibytes_and_a_margin() -> None:
    app = TailleMax(lit_tout)
    exact = await client(app).put(IMAGE_PATH, content=b"x" * IMAGE_BODY_MAX_BYTES)
    over = await client(app).put(IMAGE_PATH, content=b"x" * (2 * 1_048_576 + 65 * 1024))
    stream = await client(app).put(IMAGE_PATH, content=flux(b"x" * IMAGE_BODY_MAX_BYTES, b"x"))
    assert (exact.status_code, exact.json()) == (200, {"octets": IMAGE_BODY_MAX_BYTES})
    assert (over.status_code, over.json()["detail"]) == (413, "Le corps dépasse 2 Mio.")
    assert stream.status_code == 413


@pytest.mark.parametrize("methode", ["POST", "PATCH"])
async def test_the_image_path_keeps_one_mebibyte_for_any_other_method(methode: str) -> None:
    r = await client(TailleMax(lit_tout)).request(methode, IMAGE_PATH, content=b"x" * (TAILLE_MAX_OCTETS + 1))
    assert r.status_code == 413


@pytest.mark.parametrize("path", IMAGE_NEAR_MISSES)
async def test_beside_the_image_path_a_put_keeps_one_mebibyte(path: str) -> None:
    r = await client(TailleMax(lit_tout)).put(path, content=b"x" * (TAILLE_MAX_OCTETS + 1))
    assert r.status_code == 413


RECIPE_PHOTO_PATH = "/api/v1/recipes/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/photo"
RECIPE_PHOTO_NEAR_MISSES = [
    "/api/v1/recipes/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/photo/",
    "/api/v1/recipes/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/photos",
    "/api/v1/recipes/0b8f4a52-7c1e-4d3a-9f6b-2a5c8e1d4b7f/x/photo",
    "/api/v1/recipes/../photo",
    "/api/v1/recipes/photo",
]


@pytest.mark.parametrize("type_media", ["image/jpeg", "image/png", "image/webp", "IMAGE/WEBP"])
async def test_the_photo_of_a_dish_is_put_as_a_jpeg_png_or_webp(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).put(
        RECIPE_PHOTO_PATH, content=b"x", headers={"Content-Type": type_media}
    )
    assert r.status_code == 200


@pytest.mark.parametrize(
    "type_media",
    ["image/gif", "image/svg+xml", "image/jpeg; charset=utf-8", "multipart/form-data", "application/json"],
)
async def test_the_photo_of_a_dish_refuses_any_other_type(type_media: str) -> None:
    r = await client(TypeJson(lit_tout)).put(
        RECIPE_PHOTO_PATH, content=b"x", headers={"Content-Type": type_media}
    )
    assert (r.status_code, r.json()["detail"]) == (
        415,
        "Le corps doit être une image JPEG, PNG ou WEBP (image/jpeg, image/png, image/webp).",
    )


@pytest.mark.parametrize("path", RECIPE_PHOTO_NEAR_MISSES)
async def test_a_photo_type_is_refused_beside_the_photo_of_a_dish(path: str) -> None:
    r = await client(TypeJson(lit_tout)).put(path, content=b"x", headers={"Content-Type": "image/webp"})
    post = await client(TypeJson(lit_tout)).post(
        RECIPE_PHOTO_PATH, content=b"x", headers={"Content-Type": "image/webp"}
    )
    assert (r.status_code, post.status_code) == (415, 415)


async def test_the_photo_of_a_dish_takes_the_size_of_one_photo() -> None:
    app = TailleMax(lit_tout)
    exact = await client(app).put(RECIPE_PHOTO_PATH, content=b"x" * PHOTO_MAX_BYTES)
    over = await client(app).put(RECIPE_PHOTO_PATH, content=flux(b"x" * PHOTO_MAX_BYTES, b"x"))
    beside = await client(app).put(RECIPE_PHOTO_NEAR_MISSES[1], content=b"x" * (TAILLE_MAX_OCTETS + 1))
    assert (exact.status_code, exact.json()) == (200, {"octets": PHOTO_MAX_BYTES})
    assert (over.status_code, beside.status_code) == (413, 413)


# --- Délai ----------------------------------------------------------------------------------------


async def bloque_toujours(scope: Scope, receive: Receive, send: Send) -> None:
    await asyncio.Event().wait()


async def test_un_gestionnaire_lent_rend_503_delai_depasse_avec_retry_after() -> None:
    r = await borne(client(Delai(bloque_toujours, secondes=0.05)).get("/"))
    assert r.status_code == 503
    assert r.json()["code"] == "delai_depasse"
    assert r.headers["retry-after"] == str(limites.ATTENTE_APRES_DELAI)


async def test_un_gestionnaire_rapide_n_est_pas_touche_par_le_delai() -> None:
    r = await client(Delai(lit_tout, secondes=5)).get("/")
    assert r.status_code == 200


async def test_un_corps_qui_n_arrive_jamais_est_borne_par_le_delai() -> None:
    async def goutte_a_goutte() -> Any:
        yield b"x"
        await asyncio.Event().wait()

    app = Delai(TailleMax(lit_tout), secondes=0.05)
    r = await borne(client(app).post("/", content=goutte_a_goutte()))
    assert r.status_code == 503


async def test_un_timeout_du_gestionnaire_lui_meme_n_est_pas_pris_pour_le_delai() -> None:
    async def leve(scope: Scope, receive: Receive, send: Send) -> None:
        raise TimeoutError("celui du gestionnaire")

    with pytest.raises(TimeoutError, match="gestionnaire"):
        await Delai(leve, secondes=5)({"type": "http", "path": "/"}, None, None)  # type: ignore[arg-type]


async def test_un_delai_apres_le_debut_de_la_reponse_est_journalise_sans_nouvelle_reponse(
    caplog: pytest.LogCaptureFixture,
) -> None:
    messages: list[Message] = []

    async def debut_puis_bloque(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await asyncio.Event().wait()

    async def send(message: Message) -> None:
        messages.append(message)

    with caplog.at_level(logging.WARNING, logger="popote_api.limites"):
        await borne(Delai(debut_puis_bloque, secondes=0.05)({"type": "http", "path": "/"}, None, send))  # type: ignore[arg-type]
    assert [m["type"] for m in messages] == ["http.response.start"]
    assert "après le début de la réponse" in caplog.text


LONG_READING_PATHS = [
    "/api/v1/recipe-readings",
    "/api/v1/receipt-readings",
    "/api/v1/recipe-inventions",
    "/api/v1/recipe-drafts/5d0c1f9e-3b8a-4f43-9a51-2f1f3c7d8e01/adjustments",
    "/api/v1/threads/5d0c1f9e-3b8a-4f43-9a51-2f1f3c7d8e01/messages",
]


async def dort_un_peu(scope: Scope, receive: Receive, send: Send) -> None:
    await asyncio.sleep(0.2)
    await lit_tout(scope, receive, send)


@pytest.mark.parametrize("path", LONG_READING_PATHS)
async def test_a_long_reading_gets_the_long_delay(path: str) -> None:
    app = Delai(dort_un_peu, secondes=0.05, long_reading_seconds=5)
    r = await borne(client(app).post(path))
    assert r.status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        *NEAR_MISSES,
        "/api/v1/recipe-drafts/a/b/adjustments",
        "/api/v1/recipe-drafts//adjustments",
        "/api/v1/threads/a",
        "/api/v1/threads/a/blocks/b/validations",
        "/api/v1/threads/a/b/messages",
        "/api/v1/threads//messages",
    ],
)
async def test_any_other_path_keeps_the_short_delay(path: str) -> None:
    app = Delai(dort_un_peu, secondes=0.05, long_reading_seconds=5)
    r = await borne(client(app).post(path))
    assert r.status_code == 503


async def test_a_long_reading_is_cut_at_its_own_delay() -> None:
    app = Delai(bloque_toujours, secondes=5, long_reading_seconds=0.05)
    r = await borne(client(app).post(LONG_READING_PATHS[0]))
    assert r.status_code == 503


# --- no-store par défaut --------------------------------------------------------------------------


async def test_une_reponse_sans_cache_control_recoit_no_store() -> None:
    r = await client(SansCache(lit_tout)).get("/")
    assert r.headers["cache-control"] == "no-store"


async def test_un_cache_control_deja_pose_est_conserve() -> None:
    async def avec_cache(scope: Scope, receive: Receive, send: Send) -> None:
        en_tetes = [(b"cache-control", b"private, max-age=60")]
        await send({"type": "http.response.start", "status": 200, "headers": en_tetes})
        await send({"type": "http.response.body", "body": b""})

    r = await client(SansCache(avec_cache)).get("/")
    assert r.headers.get_list("cache-control") == ["private, max-age=60"]


# --- Dans l'application complète ------------------------------------------------------------------


async def test_chaque_refus_de_limite_garde_son_identifiant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limites, "DELAI_SECONDES", 0.05)
    app = create_app(reglages("essai"))

    @app.get("/api/_test/lent")
    async def lent() -> None:
        await asyncio.Event().wait()

    @app.post("/api/_test/ecrit")
    async def ecrit() -> None:
        return None

    cas = {
        413: ("POST", "/api/_test/ecrit", JSON, b"x" * (TAILLE_MAX_OCTETS + 1)),
        415: ("POST", "/api/_test/ecrit", {"Content-Type": "text/plain"}, b"abc"),
        503: ("GET", "/api/_test/lent", {}, b""),
    }
    async with client(app) as c:
        for attendu, (methode, chemin, en_tetes, corps) in cas.items():
            r = await borne(c.request(methode, chemin, headers=RELAIS | WEB | en_tetes, content=corps))
            assert r.status_code == attendu
            assert r.headers["x-request-id"] == r.json()["instance"]
            assert r.headers["cache-control"] == "no-store"


async def test_le_refus_de_la_garde_precede_les_limites() -> None:
    """Sans le secret du relais : 404, et le corps (trop gros, mal typé) n'est même pas lu."""
    app = create_app(reglages("essai"))
    r = await client(app).post("/api/_test/ecrit", content=b"x" * (TAILLE_MAX_OCTETS + 1))
    assert r.status_code == 404
    assert r.headers["x-request-id"] == r.json()["instance"]


async def test_toute_reponse_de_l_application_porte_no_store_y_compris_une_erreur_de_route() -> None:
    app = create_app(reglages("local"))
    ok = await appeler(app, "GET", "/api/healthz")
    inconnue = await appeler(app, "GET", "/api/n-existe-pas")
    assert (ok.en_tetes["cache-control"], inconnue.en_tetes["cache-control"]) == ("no-store", "no-store")


async def test_un_corps_json_valide_traverse_toute_la_pile() -> None:
    app = create_app(reglages("local"))

    @app.post("/api/_test/echo")
    async def echo(donnees: dict[str, int]) -> dict[str, int]:
        return donnees

    r = await client(app).post("/api/_test/echo", json={"a": 1}, headers=WEB)
    assert (r.status_code, r.json()) == (200, {"a": 1})
