"""Le registre des notifications : tout ce qui est propre à un type. Un type de plus, une entrée de plus."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal


class Monde(StrEnum):
    """Un interrupteur par monde et par personne ; la valeur est la clé de `push_setting.world`.

    L'ordre est celui de l'écran Notifications (spec Foyer et réglages § 6).
    """

    FRIGO = "fridge"
    SEMAINE = "week"
    BUDGET = "budget"
    FOYER = "household"


# Sans choix de la personne, un monde est allumé.
MONDE_ACTIF_PAR_DEFAUT: Final[dict[Monde, bool]] = {monde: True for monde in Monde}


class TypeDePush(StrEnum):
    ESSAI = "test"


Urgence = Literal["very-low", "low", "normal", "high"]
# Le sujet sous lequel « Les derniers envois » rangent un type : son monde, la cuisine ou l'essai.
SujetDesEnvois = Literal["fridge", "week", "budget", "household", "kitchen", "test"]


@dataclass(frozen=True, slots=True)
class DefinitionDePush:
    type: TypeDePush
    # Constant et sans paramètre : rien d'intime sur l'écran verrouillé.
    texte: str
    # L'écran visé, relatif à l'origine de l'appli.
    chemin: str
    # Durée de vie : au-delà, la notification est abandonnée (60 à 86 400 s).
    ttl_s: int
    urgence: Urgence
    # L'interrupteur qui la gouverne ; `None` : aucun (l'essai part toujours, on le demande).
    monde: Monde | None
    # Vrai : due entre 22 h et 8 h (Paris), elle part à 8 h.
    heures_calmes: bool
    # Vrai : au plus une par personne et par jour (clé `private.cle_du_jour()`).
    une_par_jour: bool
    sujet_des_envois: SujetDesEnvois


DEFINITIONS: Final[dict[TypeDePush, DefinitionDePush]] = {
    TypeDePush.ESSAI: DefinitionDePush(
        type=TypeDePush.ESSAI,
        texte="Notification d'essai : Popote peut te prévenir sur cet appareil.",
        chemin="/reglages/notifications",
        ttl_s=300,
        urgence="normal",
        monde=None,
        heures_calmes=False,
        une_par_jour=False,
        sujet_des_envois="test",
    ),
}
