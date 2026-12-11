"""Le coffre des secrets de la banque : AES-256-GCM, clé dans le conteneur, deux clés pendant une rotation.

Un chiffré est `0x01 | identifiant de clé (1 octet) | nonce (12 octets) | texte chiffré et balise`.
L'en-tête et le contexte (`budget_bank_secret|session|<id de la ligne>`) sont les données associées : un
chiffré recopié dans une autre ligne, ou dont l'identifiant de clé a changé, ne se déchiffre pas.
"""

import os
from collections.abc import Mapping

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
TAILLE_DE_CLE = 32
TAILLE_DU_NONCE = 12
TAILLE_DE_LA_BALISE = 16
ENTETE = 2


class SecretIllisible(Exception):
    """Chiffré malformé, clé inconnue ou contexte faux. Le texte ne porte rien du clair ni de la clé."""


def _verifie(identifiant: int, cle: bytes) -> None:
    if not 0 <= identifiant <= 255 or len(cle) != TAILLE_DE_CLE:
        raise ValueError("clé du coffre : un identifiant de 0 à 255 et 32 octets")


class Coffre:
    def __init__(
        self, cle_courante: bytes, id_courant: int, anciennes: Mapping[int, bytes] | None = None
    ) -> None:
        _verifie(id_courant, cle_courante)
        self._id_courant = id_courant
        self._cles = {id_courant: AESGCM(cle_courante)}
        for identifiant, cle in (anciennes or {}).items():
            _verifie(identifiant, cle)
            if identifiant in self._cles:
                raise ValueError("clé du coffre : deux clés portent le même identifiant")
            self._cles[identifiant] = AESGCM(cle)

    def __repr__(self) -> str:
        return "Coffre(...)"

    @property
    def id_courant(self) -> int:
        """La clé de tout nouveau chiffré : la base la garde à côté (`key_id`) pour la rotation."""
        return self._id_courant

    def chiffre(self, clair: bytes, contexte: bytes) -> bytes:
        nonce = os.urandom(TAILLE_DU_NONCE)
        entete = bytes([VERSION, self._id_courant])
        return entete + nonce + self._cles[self._id_courant].encrypt(nonce, clair, entete + contexte)

    def dechiffre(self, chiffre: bytes, contexte: bytes) -> bytes:
        if len(chiffre) < ENTETE + TAILLE_DU_NONCE + TAILLE_DE_LA_BALISE or chiffre[0] != VERSION:
            raise SecretIllisible("chiffré malformé")
        cle = self._cles.get(chiffre[1])
        if cle is None:
            raise SecretIllisible("clé inconnue")
        nonce = chiffre[ENTETE : ENTETE + TAILLE_DU_NONCE]
        try:
            return cle.decrypt(nonce, chiffre[ENTETE + TAILLE_DU_NONCE :], chiffre[:ENTETE] + contexte)
        except InvalidTag:
            raise SecretIllisible("chiffré ou contexte invalide") from None
