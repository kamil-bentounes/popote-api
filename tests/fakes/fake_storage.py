"""Le stockage de Supabase en mémoire, pour les tests des routes d'image.

Il répond comme la pile locale (vu le 13/12) : `400` et `NoSuchKey` pour un objet absent, `400` et
`KeyAlreadyExists` pour un objet déjà là, `200` sinon ; il lit aussi un objet par son adresse authentifiée
(une photo de l'export). Il se branche sous le vrai client (`infra.storage`) par un transport simulé : tout
ce que la route envoie passe par le même code qu'en production.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from pydantic import SecretStr

from popote_api.infra.storage import Storage

OBJECT_PREFIX = "/storage/v1/object/"
AUTHENTICATED = "authenticated/"
KEY = "sb_secret_cle-de-demonstration"
NO_SUCH_KEY = {"statusCode": "404", "error": "not_found", "message": "Object not found", "code": "NoSuchKey"}
DUPLICATE = {"statusCode": "409", "error": "Duplicate", "message": "exists", "code": "KeyAlreadyExists"}


@dataclass
class FakeStorage:
    # `<seau>/<chemin>` : les octets et leur type.
    objects: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    # Chaque appel reçu : la méthode et `<seau>/<chemin>`.
    calls: list[tuple[str, str]] = field(default_factory=list)
    down: bool = False
    deletes_fail: bool = False
    # Appelé après qu'un objet est posé : ce qu'une autre requête ferait pendant ce temps.
    after_put: Callable[[], None] | None = None

    def client(self, url: str) -> Storage:
        return Storage(url, SecretStr(KEY), transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["apikey"] == KEY
        key = request.url.path.removeprefix(OBJECT_PREFIX)
        if request.method == "GET":
            key = key.removeprefix(AUTHENTICATED)
        self.calls.append((request.method, key))
        if self.down or (self.deletes_fail and request.method == "DELETE"):
            return httpx.Response(503, text="indisponible")
        if request.method == "POST":
            if key in self.objects:
                return httpx.Response(400, json=DUPLICATE)
            self.objects[key] = (request.content, request.headers["content-type"])
            if self.after_put is not None:
                self.after_put()
            return httpx.Response(200, json={"Key": key})
        if key not in self.objects:
            return httpx.Response(400, json=NO_SUCH_KEY)
        if request.method == "DELETE":
            del self.objects[key]
            return httpx.Response(200, json={"message": "Successfully deleted"})
        content, media_type = self.objects[key]
        return httpx.Response(200, content=content, headers={"Content-Type": media_type})
