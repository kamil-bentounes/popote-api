"""Les routes internes de la banque (`security/lectures.py`).

`POST /internal/budget/readings` : la passe planifiée, appelée par le réveil `pg_cron` (0204), le workflow
`budget-lectures.yml` ou `ops/lit_le_budget.py`. Le corps signé est ignoré (`pg_net` envoie `{}`).
Idempotente par construction : l'état se relit en base, et rejouer la passe ne lit rien de plus.

`POST /internal/budget/closure-checks` : l'état chez la banque de sessions de la file de fermeture, pour
`ops/efface_la_preuve_banque.py` (K9). Seul le conteneur tient la clé du coffre qui les déchiffre. Elle
n'écrit rien : rejouée, elle relit.

Les réponses ne contiennent que des nombres (et `cron_alive`), jamais un identifiant.
"""

from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from popote_api.api.internes import nouveau_routeur
from popote_api.errors import Probleme
from popote_api.security.lectures import Lecteur, passe_les_lectures, verifie_les_fermetures

router = nouveau_routeur()

# Une vérification par fermeture tient en 5 s, et la route en 18 s : au-delà, l'appelant découpe.
FERMETURES_PAR_APPEL = 20


class FermeturesAVerifier(BaseModel):
    model_config = ConfigDict(extra="forbid")

    closures: Annotated[list[UUID], Field(min_length=1, max_length=FERMETURES_PAR_APPEL)]


def _lecteur(request: Request) -> Lecteur:
    dispositif = request.app.state.banque_configuree
    if not dispositif.configure or dispositif.coffre is None or dispositif.cle_de_dedoublonnage is None:
        raise Probleme(503, "banque_indisponible", "La banque n'est pas disponible pour le moment.")
    return Lecteur(
        dispositif.banque, dispositif.coffre, dispositif.cle_de_dedoublonnage, request.app.state.horloge
    )


@router.post("/budget/readings")
async def passe_les_lectures_de_la_banque(request: Request) -> dict[str, int | bool]:
    """Les lectures dues (18 s au plus), puis la file de fermeture ; le bilan est relevé en base après."""
    return asdict(await passe_les_lectures(request.app.state.base, _lecteur(request)))


@router.post("/budget/closure-checks")
async def verifie_des_fermetures(request: Request, corps: FermeturesAVerifier) -> dict[str, int]:
    """Fermée, ouverte, non vérifiée ou non lue faute de temps : un compte par issue."""
    return asdict(await verifie_les_fermetures(request.app.state.base, _lecteur(request), corps.closures))
