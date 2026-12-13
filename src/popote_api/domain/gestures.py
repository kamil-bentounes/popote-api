"""L'heure d'un geste fait hors ligne : le jeton de synchro et ses bornes.

Le client ne fournit jamais d'instant. Chaque lecture de la cuisine lui rend un jeton qui signe l'instant du
serveur ; un geste hors ligne renvoie ce jeton avec le temps écoulé depuis, mesuré par l'horloge monotone de
l'appareil. L'heure de l'appareil n'entre dans aucun calcul.

Un geste accepté suit son jeton de 12 h au plus et n'a pas plus de 12 h : aucun jeton de plus de 24 h ne
sert. Après une rotation, l'ancienne clé reste donc dans la liste 24 h, puis on la retire.
"""

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

MAX_OFFLINE = timedelta(hours=12)
FUTURE_TOLERANCE = timedelta(seconds=2)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)
# Un contenu fait moins de 150 caractères ; une signature HMAC-SHA256, 43.
_TOKEN_SHAPE = re.compile(r"([A-Za-z0-9_-]{1,200})\.([A-Za-z0-9_-]{43})")
_PAYLOAD_KEYS = {"s", "p", "t"}


class InvalidSyncToken(Exception):
    """Jeton que nous n'avons pas signé, ou signé pour une autre session ou une autre personne."""


class GestureOutOfBounds(Exception):
    """L'heure recalculée du geste sort des bornes."""


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _signature(key: bytes, segment: str) -> str:
    return _encode(hmac.digest(key, segment.encode("ascii"), hashlib.sha256))


def sign_sync_token(key: bytes, *, session_id: UUID, person_id: UUID, issued_at: datetime) -> str:
    """Le jeton de cette personne dans cette session, à l'instant du serveur arrondi à la milliseconde."""
    milliseconds = (issued_at - _EPOCH) // _MILLISECOND
    payload = {"s": str(session_id), "p": str(person_id), "t": milliseconds}
    segment = _encode(json.dumps(payload, separators=(",", ":")).encode("ascii"))
    return segment + "." + _signature(key, segment)


def read_sync_token(token: str, keys: Sequence[bytes], *, session_id: UUID, person_id: UUID) -> datetime:
    """L'instant du serveur que signe le jeton ; lève `InvalidSyncToken` s'il n'est pas le nôtre pour eux.

    La signature porte sur le contenu tel qu'écrit : il n'a qu'une écriture valide, et rien n'est décodé
    avant qu'elle soit vérifiée.
    """
    shape = _TOKEN_SHAPE.fullmatch(token)
    if shape is None:
        raise InvalidSyncToken
    segment, signature = shape.groups()
    if not any(hmac.compare_digest(_signature(key, segment), signature) for key in keys):
        raise InvalidSyncToken
    try:
        payload = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except ValueError as error:  # base64, UTF-8 ou JSON invalides
        raise InvalidSyncToken from error
    if (
        not isinstance(payload, dict)
        or payload.keys() != _PAYLOAD_KEYS
        or payload["s"] != str(session_id)
        or payload["p"] != str(person_id)
        or type(payload["t"]) is not int
        or payload["t"] < 0
    ):
        raise InvalidSyncToken
    return _EPOCH + payload["t"] * _MILLISECOND


def bound_gesture_time(
    issued_at: datetime, elapsed_ms: int, *, now: datetime, previous_step_end: datetime | None
) -> datetime:
    """L'heure du geste, `issued_at + elapsed_ms` ; lève `GestureOutOfBounds` si elle n'est pas plausible.

    Ni dans le futur, ni plus de 12 h après le jeton, ni plus vieille que 12 h, ni avant la fin de l'étape
    précédente du cuisinier : la fonction SQL hors ligne revérifie les mêmes bornes.
    """
    elapsed = elapsed_ms * _MILLISECOND
    at = issued_at + elapsed
    if (
        not timedelta(0) <= elapsed <= MAX_OFFLINE
        or at > now + FUTURE_TOLERANCE
        or at < now - MAX_OFFLINE
        or (previous_step_end is not None and at < previous_step_end)
    ):
        raise GestureOutOfBounds
    return at
