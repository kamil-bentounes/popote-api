"""`POST /internal/budget/readings` : la passe planifiée de la banque (`security/lectures.py`).

Appelée par le réveil `pg_cron` (0204), le workflow `budget-lectures.yml` ou `ops/lit_le_budget.py`. Le
corps signé est ignoré (`pg_net` envoie `{}`). Idempotente par construction : l'état se relit en base, et
rejouer la passe ne lit rien de plus. La réponse ne contient que des nombres et `cron_alive`.
"""

from dataclasses import asdict

from fastapi import Request

from popote_api.api.internes import nouveau_routeur
from popote_api.errors import Probleme
from popote_api.security.lectures import Lecteur, passe_les_lectures

router = nouveau_routeur()


@router.post("/budget/readings")
async def passe_les_lectures_de_la_banque(request: Request) -> dict[str, int | bool]:
    """Les lectures dues (18 s au plus), puis la file de fermeture ; le bilan est relevé en base après."""
    dispositif = request.app.state.banque_configuree
    if not dispositif.configure or dispositif.coffre is None or dispositif.cle_de_dedoublonnage is None:
        raise Probleme(503, "banque_indisponible", "La banque n'est pas disponible pour le moment.")
    lecteur = Lecteur(
        dispositif.banque, dispositif.coffre, dispositif.cle_de_dedoublonnage, request.app.state.horloge
    )
    return asdict(await passe_les_lectures(request.app.state.base, lecteur))
