"""Les routes internes de la banque (`security/lectures.py`).

`POST /internal/budget/readings` : la passe planifiée, appelée par le réveil `pg_cron` (0204), le workflow
`budget-lectures.yml` ou `ops/lit_le_budget.py`. Le corps signé est ignoré (`pg_net` envoie `{}`).
Idempotente par construction : l'état se relit en base, et rejouer la passe ne lit rien de plus. Après les
lectures, et seulement si `budget_classement_par_modele` l'ouvre et qu'un classeur est posé, le classement
par un modèle (`security/classement_modele.py`) range ce qui vient d'être lu ; il ne change pas la réponse.

`POST /internal/budget/closure-checks` : l'état chez la banque de sessions de la file de fermeture, pour
`ops/efface_la_preuve_banque.py` (K9). Seul le conteneur tient la clé du coffre qui les déchiffre. Elle
n'écrit rien : rejouée, elle relit.

Les réponses ne contiennent que des nombres (et `cron_alive`), jamais un identifiant.
"""

import asyncio
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import Request
from pydantic import Field

from popote_api.api.internes import nouveau_routeur
from popote_api.errors import Probleme
from popote_api.limites import DELAI_SECONDES
from popote_api.schemas.base import Entree
from popote_api.security.classement_modele import PASS_DURATION_S, classify_with_model
from popote_api.security.lectures import Lecteur, passe_les_lectures, verifie_les_fermetures

router = nouveau_routeur()

# Une vérification par fermeture tient en 5 s, et la route en 18 s : au-delà, l'appelant découpe.
FERMETURES_PAR_APPEL = 20
# Le classement par un modèle s'arrête 3 s avant la limite de la route : de quoi ranger ce qui est acquis.
FIN_DU_CLASSEMENT_S = DELAI_SECONDES - 3.0


class FermeturesAVerifier(Entree):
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
    """Les lectures dues (18 s au plus), la file de fermeture, puis le classement par un modèle s'il est
    ouvert ; le bilan des lectures est relevé en base avant le classement."""
    boucle = asyncio.get_running_loop()
    debut = boucle.time()
    etat = request.app.state
    bilan = await passe_les_lectures(etat.base, _lecteur(request))
    if etat.settings.budget_classement_par_modele and etat.classeur_des_libelles is not None:
        echeance = min(debut + FIN_DU_CLASSEMENT_S, boucle.time() + PASS_DURATION_S)
        await classify_with_model(etat.base, etat.classeur_des_libelles, etat.horloge(), echeance)
    return asdict(bilan)


@router.post("/budget/closure-checks")
async def verifie_des_fermetures(request: Request, corps: FermeturesAVerifier) -> dict[str, int]:
    """Fermée, ouverte, non vérifiée ou non lue faute de temps : un compte par issue."""
    return asdict(await verifie_les_fermetures(request.app.state.base, _lecteur(request), corps.closures))
