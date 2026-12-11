"""Le départ vers la banque : la fin de l'accord (D33) et le temps laissé à la banque."""

import re
from datetime import UTC, datetime, timedelta

from popote_api.api.budget_banque import DELAI_DE_LA_BANQUE_S
from popote_api.domain.banque.accord import fin_de_l_accord
from popote_api.infra.db import DELAIS_API

MAINTENANT = datetime(2026, 11, 20, 8, 30, tzinfo=UTC)
CENT_QUATRE_VINGTS_JOURS = 180 * 86_400


def test_l_accord_dure_ce_que_la_banque_permet_sans_passer_180_jours() -> None:
    assert fin_de_l_accord(MAINTENANT, 90 * 86_400) == MAINTENANT + timedelta(days=90)
    assert fin_de_l_accord(MAINTENANT, CENT_QUATRE_VINGTS_JOURS + 1) == MAINTENANT + timedelta(days=180)


def test_le_delai_de_la_banque_tient_sous_l_inactivite_permise_a_la_transaction() -> None:
    """Le départ attend la banque dans la transaction de la personne, qui écrit ensuite : elle doit vivre."""
    inactivite = re.search(r"idle_in_transaction_session_timeout = '(\d+)s'", DELAIS_API)
    assert inactivite is not None
    assert DELAI_DE_LA_BANQUE_S < int(inactivite[1])
