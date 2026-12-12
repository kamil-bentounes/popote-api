"""La passe quotidienne des départs (0.4ter F8b) : rappeler à J-7, effacer à l'échéance, vider Auth, la file.

`POST /internal/departures/processing` la lance (`pg_cron`, le workflow `departs.yml` ou
`ops/traite_les_departs.py`). Chaque compte se traite dans sa propre transaction, sous le verrou de la
personne, et l'état se relit en base (0186) : rejouer la passe ne fait rien de plus. Auth n'est appelé
qu'après la transaction qui a inscrit la personne dans `compte_a_supprimer` ; une coupure entre les deux
laisse la ligne, que la passe suivante reprend.

Le travail s'arrête à `DELAI_DU_TRAVAIL_S`, sous les 25 s de `limites.Delai` : ce qui reste attend la passe
suivante, et la réponse le compte (`restants`). Une étape coupée n'a rien d'incohérent : une transaction
annulée ne valide rien, et un mail coupé en plein envoi reste réservé, puis repart (au moins une fois, 0181).
"""

import asyncio
import logging
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Final, LiteralString
from uuid import UUID

from popote_api.infra.auth_admin import AuthAdmin
from popote_api.infra.db import Base
from popote_api.infra.file_d_envoi import vide_la_file
from popote_api.infra.mails import EnvoiMail
from popote_api.security.suppressions import termine_les_suppressions

journal = logging.getLogger(__name__)

COMPTES_PAR_PASSE: Final = 20
# Sous les 25 s de `limites.Delai` : il reste de quoi relire l'état et répondre.
DELAI_DU_TRAVAIL_S: Final = 20.0
BUDGET_DE_LA_FILE_S: Final = 15.0
# Une prise coupée par le budget garde ses mails réservés plusieurs minutes : une petite prise en garde peu.
MAILS_PAR_PRISE: Final = 5
RAPPELLE: Final[LiteralString] = "select public.met_en_file_le_rappel_de_depart(%s) as resultat"
EFFACE: Final[LiteralString] = "select public.efface_un_compte_expire(%s) as resultat"


@dataclass(frozen=True, slots=True)
class BilanDesDeparts:
    rappels: int
    effacements: int
    restants: int
    """Comptes encore à traiter : à rappeler, à vider dans Auth, et échus si le drapeau est armé."""
    abandonnes: int
    ecartes: int
    arme: bool
    echus: int
    """Comptes dont l'échéance est passée et qui existent encore, drapeau armé ou non."""


@dataclass(slots=True)
class _Avancement:
    """Ce qui est fait, compté au fil de l'eau : une étape coupée par le délai garde son compte."""

    rappels: int = 0
    effacements: int = 0


async def traite_les_departs(base: Base, auth_admin: AuthAdmin, envoi: EnvoiMail) -> BilanDesDeparts:
    boucle = asyncio.get_running_loop()
    fin = boucle.time() + DELAI_DU_TRAVAIL_S
    avancement = _Avancement()
    await _jusqu_a(fin, "comptes", _traite_les_comptes(base, avancement))
    await _jusqu_a(fin, "Auth", termine_les_suppressions(base, auth_admin))
    await _jusqu_a(min(fin, boucle.time() + BUDGET_DE_LA_FILE_S), "file d'envoi", _vide_la_file(base, envoi))
    bilan = await _bilan(base, avancement)
    journal.info(
        "Passe des départs : %s rappel(s), %s effacement(s), %s restant(s), %s échu(s), %s abandon(s).",
        bilan.rappels,
        bilan.effacements,
        bilan.restants,
        bilan.echus,
        bilan.abandonnes,
    )
    return bilan


async def _jusqu_a(fin: float, etape: str, travail: Awaitable[object]) -> None:
    try:
        async with asyncio.timeout_at(fin) as echeance:
            await travail
    except TimeoutError:
        if not echeance.expired():
            raise  # un délai levé par l'étape elle-même n'est pas le nôtre
        journal.warning(
            "Passe des départs : délai atteint pendant l'étape « %s », la suivante reprendra.", etape
        )


async def _traite_les_comptes(base: Base, avancement: _Avancement) -> None:
    """Les rappels d'abord, puis les effacements : l'ordre de `departs_a_traiter`."""
    async with base.service() as curseur:
        await curseur.execute(
            "select person_id, action from public.departs_a_traiter(%s)", (COMPTES_PAR_PASSE,)
        )
        a_traiter = await curseur.fetchall()
    for ligne in a_traiter:
        personne: UUID = ligne["person_id"]
        match ligne["action"]:
            case "rappel":
                if await _resultat(base, RAPPELLE, personne):
                    avancement.rappels += 1
            case "effacement":
                # `desarme`, `aucun_depart`, `pas_echu` : l'état a changé depuis la lecture, rien n'est fait.
                if await _resultat(base, EFFACE, personne) == "efface":
                    avancement.effacements += 1


async def _resultat(base: Base, requete: LiteralString, personne: UUID) -> object:
    async with base.service() as curseur:
        await curseur.execute(requete, (personne,))
        ligne = await curseur.fetchone()
    assert ligne is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return ligne["resultat"]


async def _vide_la_file(base: Base, envoi: EnvoiMail) -> None:
    """Prise après prise, jusqu'à une prise incomplète. Un mail en échec attend l'heure de sa reprise : il ne
    revient pas dans la prise suivante, la boucle finit."""
    while True:
        bilan = await vide_la_file(base, envoi, limite=MAILS_PAR_PRISE)
        if bilan.envoyes + bilan.echecs + bilan.invalides < MAILS_PAR_PRISE:
            return


async def _bilan(base: Base, avancement: _Avancement) -> BilanDesDeparts:
    async with base.service() as curseur:
        await curseur.execute("select * from public.etat_des_departs(), public.etat_de_la_file()")
        etat = await curseur.fetchone()
    assert etat is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    echus_a_effacer = etat["echus"] if etat["efface_arme"] else 0
    return BilanDesDeparts(
        rappels=avancement.rappels,
        effacements=avancement.effacements,
        restants=etat["a_rappeler"] + etat["a_vider"] + echus_a_effacer,
        abandonnes=etat["abandonnes"],
        ecartes=etat["ecartes"],
        arme=etat["efface_arme"],
        echus=etat["echus"],
    )
