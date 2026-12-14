"""« Ce que je sais de toi » (R7, spec foyer-réglages § 9.3, I-A7) : `GET /api/v1/me/popote-knows`.

Ce que la page dit qui part, ou jamais, est la liste même de `ia/charge.py`, dont le pare-feu refuse les
catégories qu'il sait voir (`tests/unit/ia/test_charge.py`) ; les services sont ceux de `GET
/assistant/services`. Ouverte à toute session : une personne partie de son foyer la lit aussi. Données
inventées.
"""

import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.ia.charge import NEVER_SENT, READ_IN_APP, SENT
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("dans_un_foyer", [True, False], ids=["membre", "partie"])
async def test_la_page_dit_la_liste_du_pare_feu_et_les_services_de_la_configuration(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, dans_un_foyer: bool
) -> None:
    client = client_de(application_de_test(base, monkeypatch))
    personne = fabrique.personne(fabrique.foyer()).id if dans_un_foyer else fabrique.compte()
    session = cookie(fabrique.session(personne))

    reponse = await client.get("/api/v1/me/popote-knows", headers=session)
    services = await client.get("/api/v1/assistant/services", headers=session)

    assert reponse.status_code == 200
    assert reponse.json() == {
        "read_in_app": list(READ_IN_APP),
        "sent_to_provider": {"data": list(SENT), "free_text": True, "never": list(NEVER_SENT)},
        "services": services.json()["services"],
    }
