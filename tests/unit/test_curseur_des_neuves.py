"""Le curseur des parts neuves : ce qu'une lecture rend se relit, rien d'autre."""

from base64 import urlsafe_b64encode
from datetime import UTC, datetime

import pytest

from popote_api.curseur_des_neuves import opaque_fresh_cursor, read_fresh_cursor


def test_le_curseur_rendu_par_une_lecture_se_relit() -> None:
    opaque = opaque_fresh_cursor("2026-11-15T17:30:00.123456+01:00")
    assert opaque is not None
    assert read_fresh_cursor(opaque) == datetime(2026, 11, 15, 16, 30, 0, 123456, tzinfo=UTC)


def _encode(texte: str) -> str:
    return urlsafe_b64encode(texte.encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "opaque",
    [
        None,
        42,
        "",
        "2026-11-15T17:30:00+01:00",  # un instant en clair n'est pas un curseur
        "a" * 65,
        "Zm9v!",
        "A",  # du base64 tronqué
        _encode("demain"),
        _encode("2026-11-15T17:30:00"),  # sans décalage : l'instant n'est pas situé
        urlsafe_b64encode(b"\xff\xfe").decode().rstrip("="),
    ],
)
def test_tout_autre_texte_est_refuse(opaque: object) -> None:
    with pytest.raises(ValueError, match="pas été rendu par une lecture"):
        read_fresh_cursor(opaque)
