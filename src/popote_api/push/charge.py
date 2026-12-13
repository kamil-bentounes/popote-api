"""La charge utile : le message déclaratif de WebKit (iOS 18.4), lu aussi par les service workers."""

import json
from typing import Final

MAGIE_DECLARATIVE: Final = 8030
# Le service accepte 4096 octets au moins (RFC 8030 § 7.2) : on reste très en dessous.
TAILLE_MAX: Final = 1024


def charge_utile(texte: str, chemin: str, origine: str) -> bytes:
    """`origine` : `Settings.public_base_url` (`https://…`, sans chemin) ; `navigate` en est une adresse."""
    corps = {
        "web_push": MAGIE_DECLARATIVE,
        "notification": {
            "title": "Popote",
            "body": texte,
            "navigate": f"{origine}{chemin}",
            "lang": "fr",
            "dir": "ltr",
            "silent": False,
        },
    }
    octets = json.dumps(corps, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(octets) > TAILLE_MAX:
        msg = "Charge trop grosse : le texte formé est borné (`TEXTE_MAX`), c'est une faute de programmation."
        raise ValueError(msg)
    return octets
