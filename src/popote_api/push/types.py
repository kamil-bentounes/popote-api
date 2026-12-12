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
    FOYER_ARRIVEE = "household_member_joined"
    SIGNALEMENT_REPARE = "report_fixed"
    SIGNALEMENT_REPONDU = "report_answered"


Urgence = Literal["very-low", "low", "normal", "high"]
# Le sujet sous lequel « Les derniers envois » rangent un type : son monde, la cuisine ou l'essai.
SujetDesEnvois = Literal["fridge", "week", "budget", "household", "kitchen", "test"]
# Due entre 22 h et 8 h (Paris) : elle part quand même, attend 8 h, ou est abandonnée (le moment est passé).
Conduite = Literal["passer", "differer", "abandonner"]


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
    # Sans valeur par défaut : chaque type la choisit, une définition qui l'oublie ne se construit pas.
    aux_heures_calmes: Conduite
    # Vrai : au plus une par personne et par jour (clé `private.cle_du_jour()`).
    une_par_jour: bool
    sujet_des_envois: SujetDesEnvois
    # `<nom>` de `private.push_condition_<nom>`, inscrite à `private.push_registre_sql` et relue juste avant
    # l'envoi : fausse, la ligne est écartée. `None` : le type part sans rien relire.
    condition: str | None = None


DEFINITIONS: Final[dict[TypeDePush, DefinitionDePush]] = {
    TypeDePush.ESSAI: DefinitionDePush(
        type=TypeDePush.ESSAI,
        texte="Notification d'essai : Popote peut te prévenir sur cet appareil.",
        chemin="/reglages/notifications",
        ttl_s=300,
        urgence="normal",
        monde=None,
        aux_heures_calmes="passer",
        une_par_jour=False,
        sujet_des_envois="test",
    ),
    # Mise en file par la base à l'arrivée d'un membre (0297), pour les autres membres.
    TypeDePush.FOYER_ARRIVEE: DefinitionDePush(
        type=TypeDePush.FOYER_ARRIVEE,
        texte="Quelqu'un a rejoint ton foyer.",
        chemin="/foyer",
        ttl_s=86400,
        urgence="normal",
        monde=Monde.FOYER,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="household",
    ),
    # Mises en file par le propriétaire (`owner_passe`, 0306) pour l'auteur du signalement.
    TypeDePush.SIGNALEMENT_REPARE: DefinitionDePush(
        type=TypeDePush.SIGNALEMENT_REPARE,
        texte="Un bug que tu as signalé est réparé.",
        chemin="/reglages/aide",
        ttl_s=86400,
        urgence="normal",
        monde=Monde.FOYER,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="household",
    ),
    TypeDePush.SIGNALEMENT_REPONDU: DefinitionDePush(
        type=TypeDePush.SIGNALEMENT_REPONDU,
        texte="Ton signalement a une réponse.",
        chemin="/reglages/aide",
        ttl_s=86400,
        urgence="normal",
        monde=Monde.FOYER,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="household",
    ),
}
