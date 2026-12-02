"""Un lien d'invitation écrit en direct, de quoi demander puis prouver son code."""

import hashlib
import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from _fabrique import Fabrique

LIT = "select * from private.lit_une_invitation(%s, %s)"
DEMANDE = "select * from private.demande_un_code_d_invitation(%s, %s, %s, %s, %s)"
VERIFIE = "select private.verifie_un_code_d_invitation(%s, %s, %s, %s, %s)"


def octets() -> bytes:
    return secrets.token_bytes(32)


def adresse() -> str:
    return f"invite-{uuid4().hex[:10]}@invites.test"


class Lien:
    """Un lien d'invitation écrit en direct, et ce qu'il faut pour demander puis prouver son code."""

    def __init__(self, fabrique: Fabrique, foyer: UUID, hote: UUID | None, **colonnes: Any) -> None:
        self.fabrique = fabrique
        self.empreinte = hashlib.sha256(uuid4().bytes).digest()
        self.adresse = colonnes.pop("invited_email", adresse())
        valeurs = {
            "household_id": foyer,
            "created_by": hote,
            "token_hash": self.empreinte,
            "invited_email": self.adresse,
            "invited_first_name": "Léa",
        } | colonnes
        ligne = fabrique.admin.execute(
            f"insert into public.invite_link ({', '.join(valeurs)}) values ({', '.join(['%s'] * len(valeurs))})"  # noqa: S608, E501
            " returning id",
            tuple(valeurs.values()),
        ).fetchone()
        assert ligne is not None
        self.id: UUID = ligne[0]
        self.cle = octets()

    def lit(self, maintenant: datetime | None = None) -> tuple[Any, ...]:
        ligne = self.fabrique.admin.execute(LIT, (self.empreinte, maintenant or datetime.now(UTC))).fetchone()
        assert ligne is not None
        return ligne

    def demande_sur(self, connexion: Any) -> tuple[Any, ...]:
        ligne = connexion.execute(
            DEMANDE, (self.empreinte, uuid4(), self.cle, octets(), datetime.now(UTC))
        ).fetchone()
        assert ligne is not None
        return ligne  # type: ignore[no-any-return]

    def demande(
        self, maintenant: datetime | None = None, *, code_hash: bytes | None = None
    ) -> tuple[Any, ...]:
        ligne = self.fabrique.admin.execute(
            DEMANDE,
            (self.empreinte, uuid4(), self.cle, code_hash or octets(), maintenant or datetime.now(UTC)),
        ).fetchone()
        assert ligne is not None
        return ligne

    def verifie(self, demande: UUID, code_hash: bytes, maintenant: datetime | None = None) -> bool:
        ligne = self.fabrique.admin.execute(
            VERIFIE, (self.empreinte, demande, self.cle, code_hash, maintenant or datetime.now(UTC))
        ).fetchone()
        assert ligne is not None
        return bool(ligne[0])
