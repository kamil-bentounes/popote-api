"""Le registre des notifications : tout ce qui est propre à un type. Un type de plus, une entrée de plus."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal, get_args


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
    RELANCE_DES_JOURNEES = "day_reminder"
    A_SORTIR = "fridge_take_out"
    DERNIER_JOUR = "fridge_last_day"
    SEMAINE_VIDE = "week_empty"
    SIGNALEMENT_REPARE = "report_fixed"
    SIGNALEMENT_REPONDU = "report_answered"
    # La file SQL de la cuisine écrit ces valeurs et ces durées de vie (migration 0395).
    MINUTEUR_SONNE = "cook_timer_rang"
    MINUTEUR_OUBLIE = "cook_timer_forgotten"
    SESSION_COMMENCE = "cook_started"
    SESSION_A_RANGER = "cook_to_store"


Urgence = Literal["very-low", "low", "normal", "high"]
# Le sujet sous lequel « Les derniers envois » rangent un type : son monde, la cuisine ou l'essai.
SujetDesEnvois = Literal["fridge", "week", "budget", "household", "kitchen", "test"]
# Due entre 22 h et 8 h (Paris) : elle part quand même, attend 8 h, ou est abandonnée (le moment est passé).
Conduite = Literal["passer", "differer", "abandonner"]
# Les formes d'un texte que la base choisit (paramètre `forme`), les seules que sa borne laisse passer (0298).
Forme = Literal["hier", "un_autre_jour", "plusieurs"]


@dataclass(frozen=True, slots=True)
class DefinitionDePush:
    type: TypeDePush
    # Un gabarit (paramètres de `garde_texte.PARAMETRES_AUTORISES`), ou un par forme quand la base la
    # choisit : rien d'intime sur l'écran verrouillé.
    texte: str | Mapping[Forme, str]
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

    def __post_init__(self) -> None:
        # Une forme sans gabarit laisserait la passe abandonner chacune de ses lignes : refusée au démarrage.
        if not isinstance(self.texte, str):
            manquantes = sorted(set(get_args(Forme)) - set(self.texte))
            if manquantes:
                raise ValueError(f"forme du texte sans gabarit : {', '.join(manquantes)}")


# Spec Foyer et réglages § 12 ; elle ne donne pas de texte à `un_autre_jour`, qui suit donc `plusieurs`.
_TEXTES_DE_LA_RELANCE: Final[dict[Forme, str]] = {
    "hier": (
        "Hier est tout vide dans ton carnet, {prenom} ! Dis-moi ce que tu as mangé, même si c'était un chili."
    ),
    "un_autre_jour": "Une journée est vide dans ton carnet, {prenom} : on la remplit ensemble ?",
    "plusieurs": "{jours_mot} journées sont vides dans ton carnet, {prenom} : on les remplit ensemble ?",
}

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
    # Mise en file par la base à 10 h de Paris (0298), jusqu'à 22 h ; une par jour et par appareil.
    TypeDePush.RELANCE_DES_JOURNEES: DefinitionDePush(
        type=TypeDePush.RELANCE_DES_JOURNEES,
        texte=_TEXTES_DE_LA_RELANCE,
        chemin="/semaine",
        ttl_s=12 * 3600,
        urgence="normal",
        monde=Monde.SEMAINE,
        aux_heures_calmes="abandonner",
        une_par_jour=True,
        sujet_des_envois="week",
        condition="relance_des_journees",
    ),
    # Mises en file par la base à l'heure pile de Paris (0461), une par jour et par appareil ; jamais
    # reportées au lendemain : le moment est passé.
    TypeDePush.A_SORTIR: DefinitionDePush(
        type=TypeDePush.A_SORTIR,
        texte="{prenom}, le {plat} dort au congélateur. Réveille-le ce soir pour demain !",
        chemin="/frigo?arrivee=sortir",
        ttl_s=3 * 3600,
        urgence="normal",
        monde=Monde.FRIGO,
        aux_heures_calmes="abandonner",
        une_par_jour=True,
        sujet_des_envois="fridge",
        condition="rappel_a_sortir",
    ),
    TypeDePush.DERNIER_JOUR: DefinitionDePush(
        type=TypeDePush.DERNIER_JOUR,
        texte="{plat} fête son dernier jour au frigo. Un dernier repas, {prenom} ?",
        chemin="/frigo",
        ttl_s=12 * 3600,
        urgence="normal",
        monde=Monde.FRIGO,
        aux_heures_calmes="abandonner",
        une_par_jour=True,
        sujet_des_envois="fridge",
        condition="rappel_du_dernier_jour",
    ),
    TypeDePush.SEMAINE_VIDE: DefinitionDePush(
        type=TypeDePush.SEMAINE_VIDE,
        texte="{prenom}, ta semaine est encore blanche. Il reste des parts à placer !",
        chemin="/semaine",
        ttl_s=4 * 3600,
        urgence="normal",
        monde=Monde.SEMAINE,
        aux_heures_calmes="abandonner",
        une_par_jour=True,
        sujet_des_envois="week",
        condition="rappel_de_la_semaine_vide",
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
    TypeDePush.MINUTEUR_SONNE: DefinitionDePush(
        type=TypeDePush.MINUTEUR_SONNE,
        texte="Un minuteur a sonné.",
        chemin="/cuisiner",
        ttl_s=3600,
        urgence="high",
        monde=None,
        aux_heures_calmes="passer",
        une_par_jour=False,
        sujet_des_envois="kitchen",
    ),
    TypeDePush.MINUTEUR_OUBLIE: DefinitionDePush(
        type=TypeDePush.MINUTEUR_OUBLIE,
        texte="Un minuteur attend toujours.",
        chemin="/cuisiner",
        ttl_s=3600,
        urgence="high",
        monde=None,
        aux_heures_calmes="passer",
        une_par_jour=False,
        sujet_des_envois="kitchen",
    ),
    TypeDePush.SESSION_COMMENCE: DefinitionDePush(
        type=TypeDePush.SESSION_COMMENCE,
        texte="La session commence.",
        chemin="/cuisiner",
        ttl_s=900,
        urgence="normal",
        monde=None,
        aux_heures_calmes="passer",
        une_par_jour=False,
        sujet_des_envois="kitchen",
    ),
    # Mis en file une heure après la fin de la cuisson : un plat cuit se range dans les deux heures.
    TypeDePush.SESSION_A_RANGER: DefinitionDePush(
        type=TypeDePush.SESSION_A_RANGER,
        texte="La session attend d'être rangée.",
        chemin="/cuisiner",
        ttl_s=3600,
        urgence="normal",
        monde=None,
        aux_heures_calmes="passer",
        une_par_jour=False,
        sujet_des_envois="kitchen",
    ),
}
