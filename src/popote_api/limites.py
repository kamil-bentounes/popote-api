"""Les limites que subit toute requête HTTP : type, taille, délai, et `no-store` par défaut.

Ce sont des middlewares ASGI purs : ils rendent `reponse(...)` au lieu de lever (une exception de
middleware finit en 500, voir `errors`). De l'extérieur vers l'intérieur : `SansCache`, `Delai`,
`TypeJson`, `TailleMax`. Le délai enveloppe les deux autres, si bien qu'un corps qui n'en finit pas
d'arriver est borné lui aussi.
"""

import asyncio
import logging
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from popote_api.errors import reponse
from popote_api.ia.transcription import WAV_MIME_TYPE
from popote_api.infra.photos import PHOTO_MAX_BYTES

journal = logging.getLogger(__name__)

MEBIBYTE = 1024 * 1024
TAILLE_MAX_OCTETS = MEBIBYTE
# Les lectures de photos (spec § 6.1) : jusqu'à 3 photos, chacune bornée à son tour par `infra.photos`.
PHOTO_PATHS = re.compile(r"/api/v1/((recipe|receipt)-readings|stock-photo-recaps|assistant/etiquettes)")
PHOTO_BODY_MAX_BYTES = 8 * MEBIBYTE
# L'image d'un signalement est son corps entier : 2 Mio, refusés par la route (`image_trop_lourde`), plus une
# marge pour que ce refus-là, plus clair, passe avant celui du middleware.
IMAGE_PATH = re.compile(r"/api/v1/me/bug-reports/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/image")
IMAGE_BODY_MAX_BYTES = 2 * MEBIBYTE + 64 * 1024
IMAGE_TYPES = frozenset({"image/jpeg", "image/png"})  # sur `IMAGE_PATH`, en `PUT` seulement
# La photo d'un plat gardée sur sa recette : une photo d'appareil, ré-encodée ensuite par `infra.photos`.
RECIPE_PHOTO_PATH = re.compile(r"/api/v1/recipes/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/photo")
RECIPE_PHOTO_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})  # en `PUT` seulement
# Le relais coupe l'amont à 30 s (`DELAI_AMONT_MS`) : l'API répond avant, avec sa propre 503, au lieu de
# laisser le relais rendre la sienne pendant que le travail continue ici.
DELAI_SECONDES = 25.0
# Une lecture ou une invention de recette attend le modèle en une seule requête, un tour de l'assistant le
# diffuse ; le relais les attend 90 s.
LONG_READING_PATHS = re.compile(
    r"/api/v1/(recipe-readings|receipt-readings|recipe-inventions|recipe-drafts/[^/]+/adjustments"
    r"|threads/[^/]+/messages)"
)
LONG_READING_SECONDS = 75.0
ATTENTE_APRES_DELAI = 10  # secondes proposées dans `Retry-After`
METHODES_AVEC_CORPS = frozenset({"POST", "PUT", "PATCH"})
TYPE_JSON = "application/json"
TYPE_MERGE_PATCH = "application/merge-patch+json"  # RFC 7396, `PATCH` seulement
FORM_TYPE = "multipart/form-data"  # sur `PHOTO_PATHS` seulement ; la frontière est lue par `infra.photos`
# La dictée envoie son son brut, lu en mémoire par `ia.transcription` : ce type seul, sur ce chemin seul.
DICTATION_PATH = "/api/v1/assistant/transcriptions"
# Une étiquette et un ticket ne se lisent que sur photo : le formulaire seul, jamais du JSON.
PHOTO_ONLY_PATHS = frozenset({"/api/v1/assistant/etiquettes", "/api/v1/receipt-readings"})
PHOTO_FORM_EXPECTED = "Le corps doit être un formulaire de photos (multipart/form-data)."
EXPECTED_BODY = {DICTATION_PATH: "Le corps doit être un son WAV (audio/wav)."} | dict.fromkeys(
    PHOTO_ONLY_PATHS, PHOTO_FORM_EXPECTED
)
IMAGE_EXPECTED = "Le corps doit être une image JPEG ou PNG (image/jpeg, image/png)."
RECIPE_PHOTO_EXPECTED = "Le corps doit être une image JPEG, PNG ou WEBP (image/jpeg, image/png, image/webp)."
JSON_EXPECTED = "Le corps doit être du JSON (application/json)."
LONGUEUR_MAX_DU_CHIFFRE = 18  # au-delà, la taille déclarée dépasse de toute façon toute limite


async def _refuse(
    scope: Scope, receive: Receive, send: Send, status: int, code: str, detail: str, headers: dict[str, str]
) -> None:
    await reponse(Request(scope), status, code, detail, headers=headers)(scope, receive, send)


class SansCache:
    """Pose `Cache-Control: no-store` sur toute réponse qui n'en porte pas (spec § 3.9).

    Une réponse de l'API est privée : un intermédiaire ne doit jamais la garder.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def envoie_sans_cache(message: Message) -> None:
            if message["type"] == "http.response.start":
                en_tetes = MutableHeaders(scope=message)
                if "cache-control" not in en_tetes:
                    en_tetes["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, envoie_sans_cache)


class Delai:
    """Au-delà de son délai, la requête est annulée et rend `503 delai_depasse` avec `Retry-After`.

    Le délai est `secondes`, ou `long_reading_seconds` sur `LONG_READING_PATHS`.
    """

    def __init__(
        self,
        app: ASGIApp,
        secondes: float = DELAI_SECONDES,
        long_reading_seconds: float = LONG_READING_SECONDS,
    ) -> None:
        self.app = app
        self.secondes = secondes
        self.long_reading_seconds = long_reading_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        reponse_commencee = False
        secondes = self.long_reading_seconds if LONG_READING_PATHS.fullmatch(scope["path"]) else self.secondes

        async def envoie_et_note(message: Message) -> None:
            nonlocal reponse_commencee
            if message["type"] == "http.response.start":
                reponse_commencee = True
            await send(message)

        try:
            async with asyncio.timeout(secondes) as echeance:
                await self.app(scope, receive, envoie_et_note)
        except TimeoutError:
            if not echeance.expired():
                raise  # un délai levé par le gestionnaire lui-même n'est pas le nôtre
            if reponse_commencee:
                # Les en-têtes sont partis : on ne peut plus changer le statut. La connexion est coupée.
                journal.warning("Délai de %s s dépassé après le début de la réponse.", secondes)
                return
            journal.warning("Délai de %s s dépassé.", secondes)
            await _refuse(
                scope,
                receive,
                send,
                503,
                "delai_depasse",
                "Le traitement a pris trop de temps. Réessaie dans un instant.",
                {"Retry-After": str(ATTENTE_APRES_DELAI)},
            )


def _type_json_accepte(valeurs: list[str], methode: str, path: str) -> bool:
    """Un seul `Content-Type`, `application/json` (ou merge-patch pour `PATCH`), `charset` utf-8 toléré.

    Un formulaire multipart est accepté aussi sur `PHOTO_PATHS` (et lui seul sur `PHOTO_ONLY_PATHS`), une
    image nue sur `IMAGE_PATH` et `RECIPE_PHOTO_PATH` en `PUT`, et seulement un WAV sur `DICTATION_PATH`.
    """
    if len(valeurs) != 1:
        return False
    type_media, *parametres = (morceau.strip() for morceau in valeurs[0].split(";"))
    if path == DICTATION_PATH:
        return type_media.lower() == WAV_MIME_TYPE and not parametres
    if path in PHOTO_ONLY_PATHS:
        return type_media.lower() == FORM_TYPE
    if type_media.lower() == FORM_TYPE and PHOTO_PATHS.fullmatch(path):
        return True
    if methode == "PUT" and IMAGE_PATH.fullmatch(path):
        return type_media.lower() in IMAGE_TYPES and not parametres
    if methode == "PUT" and RECIPE_PHOTO_PATH.fullmatch(path):
        return type_media.lower() in RECIPE_PHOTO_TYPES and not parametres
    acceptes = {TYPE_JSON} | ({TYPE_MERGE_PATCH} if methode == "PATCH" else set())
    if type_media.lower() not in acceptes:
        return False
    for parametre in parametres:
        nom, _, valeur = parametre.partition("=")
        if nom.strip().lower() != "charset" or valeur.strip().strip('"').lower() != "utf-8":
            return False
    return True


class TypeJson:
    """`415` si une écriture qui porte un corps n'est ni en JSON, ni un formulaire de photos, ni une image, ni
    le WAV d'une dictée."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self._refuse(scope):
            expected = _expected_body(scope["method"], scope["path"])
            await _refuse(scope, receive, send, 415, "type_non_supporte", expected, {})
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _refuse(scope: Scope) -> bool:
        if scope["method"] not in METHODES_AVEC_CORPS:
            return False
        en_tetes = Headers(scope=scope)
        longueur = en_tetes.get("content-length")
        a_un_corps = "transfer-encoding" in en_tetes or (longueur is not None and longueur.strip() != "0")
        return a_un_corps and not _type_json_accepte(
            en_tetes.getlist("content-type"), scope["method"], scope["path"]
        )


def _expected_body(method: str, path: str) -> str:
    if method == "PUT" and IMAGE_PATH.fullmatch(path):
        return IMAGE_EXPECTED
    if method == "PUT" and RECIPE_PHOTO_PATH.fullmatch(path):
        return RECIPE_PHOTO_EXPECTED
    return EXPECTED_BODY.get(path, JSON_EXPECTED)


def _depasse_la_taille_declaree(longueur: str, limite: int) -> bool:
    chiffres = longueur.strip()
    if len(chiffres) > LONGUEUR_MAX_DU_CHIFFRE:
        return True
    return int(chiffres) > limite


class TailleMax:
    """`413` au-delà de 1 Mio (8 Mio sur `PHOTO_PATHS`, 2 Mio et 64 Kio pour `PUT` sur `IMAGE_PATH`, 4 Mio
    pour `PUT` sur `RECIPE_PHOTO_PATH`), que `Content-Length` l'annonce ou non.

    Le corps est lu ici, octet compté par octet, avant que l'application ne le voie : une application
    qui lirait le flux elle-même ne pourrait pas rendre une 413 propre (son gestionnaire d'exceptions la
    transformerait en 500). La limite elle-même est en mémoire au plus par requête.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limite = self._limite(scope["method"], scope["path"])
        declaree = Headers(scope=scope).get("content-length")
        if declaree is not None:
            if not (declaree.strip().isascii() and declaree.strip().isdigit()):
                await _refuse(scope, receive, send, 400, "requete_mal_formee", "Content-Length invalide.", {})
                return
            if _depasse_la_taille_declaree(declaree, limite):
                await self._trop_gros(scope, receive, send, limite)
                return
        recus = await self._lit_le_corps(receive, limite)
        if recus is None:
            await self._trop_gros(scope, receive, send, limite)
            return
        a_rejouer = iter(recus)

        async def receive_rejoue() -> Message:
            return next(a_rejouer, None) or await receive()

        await self.app(scope, receive_rejoue, send)

    @staticmethod
    def _limite(methode: str, path: str) -> int:
        if PHOTO_PATHS.fullmatch(path):
            return PHOTO_BODY_MAX_BYTES
        if methode == "PUT" and IMAGE_PATH.fullmatch(path):
            return IMAGE_BODY_MAX_BYTES
        if methode == "PUT" and RECIPE_PHOTO_PATH.fullmatch(path):
            return PHOTO_MAX_BYTES
        return TAILLE_MAX_OCTETS

    @staticmethod
    async def _lit_le_corps(receive: Receive, limite: int) -> list[Message] | None:
        """Les messages reçus, ou `None` si le corps dépasse la limite."""
        messages: list[Message] = []
        total = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                return messages  # déconnexion : on rejoue ce qu'on a, l'application verra la coupure
            total += len(message.get("body", b""))
            if total > limite:
                return None
            if not message.get("more_body", False):
                return messages

    @staticmethod
    async def _trop_gros(scope: Scope, receive: Receive, send: Send, limite: int) -> None:
        await _refuse(
            scope,
            receive,
            send,
            413,
            "corps_trop_gros",
            f"Le corps dépasse {limite // MEBIBYTE} Mio.",
            {"Connection": "close"},  # le reste du corps n'est pas lu : la connexion ne sert plus
        )
