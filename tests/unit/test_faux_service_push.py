"""Le faux service de push : ce qu'il compte doit être ce que le client a vraiment en vol."""

import httpx
from faux_service_push import FauxService


def test_une_requete_dont_la_reponse_est_recue_n_est_plus_en_cours() -> None:
    # Le client ne peut envoyer la suivante qu'après avoir reçu la réponse : si le service la comptait encore,
    # deux requêtes successives passeraient pour simultanées (`simultanees_max` faussé sous charge).
    with FauxService() as service, httpx.Client() as client:
        for _ in range(200):
            client.post(service.adresse(), content=b"x")
            assert service.en_cours == 0

    assert service.simultanees_max == 1
