"""Les comptes qu'un retour de la banque offre au choix, gardés le temps du choix (D5, D16, D32).

Pur : ni réseau ni base. Un compte est offert s'il est lisible (un `uid`), décrit par quatre caractères et
un type connu, n'apparaît qu'une fois et n'est pas déjà branché dans le foyer (`budget_choisit_les_comptes`
le refuserait).
"""

import hashlib
import hmac
import re
from collections.abc import Iterable
from dataclasses import dataclass

from popote_api.infra.banque import CompteLu

COMPTES_OFFERTS_AU_PLUS = 50
TYPES_OFFERTS = frozenset({"CACC", "CASH", "CARD", "LOAN", "SVGS", "OTHR"})
FORME_DES_QUATRE_DERNIERS = re.compile(r"[0-9A-Za-z]{4}")


@dataclass(frozen=True, slots=True)
class CompteOffert:
    """Ni `uid` ni empreinte du prestataire : le choix les retrouve dans la session, par `identity_hmac`."""

    ordinal: int
    last4: str
    kind: str
    identity_hmac: str

    def pour_la_base(self) -> dict[str, int | str]:
        return {
            "ordinal": self.ordinal,
            "last4": self.last4,
            "kind": self.kind,
            "identity_hmac": self.identity_hmac,
        }


def identite(cle: bytes, identification_hash: str) -> str:
    """L'identité locale d'un compte, stable d'une session à l'autre (E12), en hexadécimal.

    Le préfixe sépare ce HMAC des clés de dédoublonnage, calculées avec la même clé.
    """
    return hmac.new(cle, f"identite|{identification_hash}".encode(), hashlib.sha256).hexdigest()


def comptes_offerts(
    comptes: Iterable[CompteLu], cle: bytes, deja_branches: frozenset[str]
) -> tuple[CompteOffert, ...]:
    offerts: list[CompteOffert] = []
    vues = set(deja_branches)
    for compte in comptes:
        if compte.uid is None or compte.kind not in TYPES_OFFERTS:
            continue
        if not FORME_DES_QUATRE_DERNIERS.fullmatch(compte.last4):
            continue
        empreinte = identite(cle, compte.identification_hash)
        if empreinte in vues:
            continue
        vues.add(empreinte)
        offerts.append(CompteOffert(len(offerts), compte.last4, compte.kind, empreinte))
        if len(offerts) == COMPTES_OFFERTS_AU_PLUS:
            break
    return tuple(offerts)
