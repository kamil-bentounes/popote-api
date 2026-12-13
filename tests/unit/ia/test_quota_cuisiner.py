"""Le mois des quotas de Cuisiner est celui de Paris, et son refus dit quand il revient (plan R7)."""

from datetime import UTC, date, datetime

import pytest

from popote_api.config import Env, Settings
from popote_api.errors import Probleme
from popote_api.ia.quota_cuisiner import CookKind, exhausted, month_of, monthly_limit


@pytest.mark.parametrize(
    ("instant", "month"),
    [
        # Le 1er janvier à 00 h 05 à Paris : déjà janvier, alors qu'il est encore le 31 décembre en UTC.
        (datetime(2026, 12, 31, 23, 5, tzinfo=UTC), date(2027, 1, 1)),
        (datetime(2026, 12, 31, 22, 55, tzinfo=UTC), date(2026, 12, 1)),
        # Le 1er avril à 00 h 30, heure d'été (UTC+2).
        (datetime(2026, 3, 31, 22, 30, tzinfo=UTC), date(2026, 4, 1)),
        (datetime(2026, 3, 31, 21, 59, tzinfo=UTC), date(2026, 3, 1)),
    ],
)
def test_le_mois_est_celui_de_paris(instant: datetime, month: date) -> None:
    assert month_of(instant) == month


def test_le_refus_dit_le_quota_et_le_jour_ou_il_revient() -> None:
    refusal = exhausted(CookKind.INVENT, datetime(2026, 12, 31, 22, 55, tzinfo=UTC))

    assert isinstance(refusal, Probleme)
    assert (refusal.status, refusal.code) == (429, "quota_cuisiner_epuise")
    assert refusal.extensions == {"kind": "invent", "resets_on": "2027-01-01"}
    # Minuit à Paris, le 1er janvier, tombe à 23 h UTC : cinq minutes plus tard.
    assert refusal.headers == {"Retry-After": "300"}


def test_chaque_usage_a_son_plafond_de_la_configuration() -> None:
    settings = Settings(
        env=Env.local,
        cuisiner_lectures_par_mois=7,
        cuisiner_inventions_par_mois=8,
        cuisiner_tickets_par_mois=0,
    )

    assert [monthly_limit(settings, kind) for kind in CookKind] == [7, 8, 0]
