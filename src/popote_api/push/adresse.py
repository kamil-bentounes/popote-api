"""Liste blanche des services de push.

L'adresse d'un abonnement vient du navigateur et le serveur y envoie un message : sans liste blanche,
c'est une requête vers n'importe quelle machine (SSRF, OWASP API7).
"""

import ipaddress
from collections.abc import Collection
from typing import Final
from urllib.parse import SplitResult, urlsplit

LONGUEUR_MAX: Final = 2048
LONGUEUR_MIN: Final = 20
HOTES_EXACTS: Final = frozenset({"fcm.googleapis.com", "updates.push.services.mozilla.com"})
# Le joker exige au moins une étiquette avant le suffixe : `push.apple.com` seul n'est pas un service.
SUFFIXES: Final = (".push.apple.com", ".notify.windows.com")
CARACTERES_D_HOTE: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-.")


def _hote_de_service(hote: str) -> bool:
    if not hote or not set(hote) <= CARACTERES_D_HOTE:
        return False
    if hote.endswith(".") or ".." in hote:
        return False
    try:
        ipaddress.ip_address(hote)
    except ValueError:
        pass
    else:
        return False  # une adresse IP n'est jamais un service
    return hote in HOTES_EXACTS or any(hote.endswith(s) and len(hote) > len(s) for s in SUFFIXES)


def _analyse(adresse: object) -> SplitResult | None:
    if not isinstance(adresse, str) or not LONGUEUR_MIN <= len(adresse) <= LONGUEUR_MAX:
        return None
    # ASCII imprimable seulement, sans espace ni barre oblique inverse : l'analyse ne doit rien deviner.
    if not (adresse.isascii() and adresse.isprintable()) or any(c in adresse for c in " \\"):
        return None
    try:
        return urlsplit(adresse)
    except ValueError:
        return None


def adresse_push_valide(adresse: object, *, hotes_de_test: Collection[str] = ()) -> bool:
    """Vrai seulement pour une adresse `https` d'un service de push connu.

    `hotes_de_test` ne se pose qu'en local : `127.0.0.1:port` admet un faux service en http, un nom d'hôte
    admet ce service-là en https.
    """
    morceaux = _analyse(adresse)
    if morceaux is None:
        return False
    if morceaux.username is not None or morceaux.password is not None:
        return False
    if morceaux.fragment or not morceaux.path.startswith("/"):
        return False
    try:
        port = morceaux.port
    except ValueError:
        return False
    hote = morceaux.hostname or ""
    if morceaux.scheme == "http":
        return port is not None and morceaux.netloc == f"{hote}:{port}" and f"{hote}:{port}" in hotes_de_test
    # Une seule écriture : schéma et hôte en minuscules, aucun port ; l'adresse rangée est celle reçue,
    # donc deux écritures d'un même service seraient deux abonnements.
    return (
        isinstance(adresse, str)
        and adresse.startswith("https://")
        and morceaux.netloc == hote
        and (_hote_de_service(hote) or hote in hotes_de_test)
    )
