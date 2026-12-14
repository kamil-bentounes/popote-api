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
    # Les virements du Budget (migration 0440).
    BUDGET_VIREMENT_A_PREPARER = "budget_transfer_due"
    BUDGET_VIREMENT_EN_RETARD = "budget_transfer_late"
    BUDGET_RAPPEL_DE_L_AUTRE = "budget_transfer_nudge"
    BUDGET_L_AUTRE_A_VIRE = "budget_partner_transferred"
    # Les accords, le rangement, la banque et le point du Budget (migration 0441).
    BUDGET_PART_A_CONFIRMER = "budget_share_to_confirm"
    BUDGET_OPERATIONS_A_RANGER = "budget_to_sort"
    BUDGET_ACCES_BANQUE = "budget_bank_access"
    BUDGET_POINT_DU_MOIS = "budget_month_review"
    BUDGET_PROPOSITION = "budget_proposal"
    # Le rapport de la semaine de l'assistant, pour le propriétaire (`ops/ia_rapport_hebdo.py`).
    IA_RAPPORT = "ai_weekly_report"
    # Une alerte de l'assistant qui demande au propriétaire d'agir, mise en file à son ouverture (0583).
    IA_SOLDE = "ai_balance_low"
    IA_MAILLON = "ai_link_alert"


Urgence = Literal["very-low", "low", "normal", "high"]
# Le sujet sous lequel « Les derniers envois » rangent un type : son monde, la cuisine, l'assistant, l'essai.
SujetDesEnvois = Literal["fridge", "week", "budget", "household", "kitchen", "assistant", "test"]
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
    # Le jour de préparation à 9 h de Paris, jusqu'à 21 h (0440).
    TypeDePush.BUDGET_VIREMENT_A_PREPARER: DefinitionDePush(
        type=TypeDePush.BUDGET_VIREMENT_A_PREPARER,
        texte="Bientôt le 1er : ton virement est prêt.",
        chemin="/budget",
        ttl_s=12 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_virement_a_faire",
    ),
    # Le 6 à 9 h de Paris, une fois par mois (0440).
    TypeDePush.BUDGET_VIREMENT_EN_RETARD: DefinitionDePush(
        type=TypeDePush.BUDGET_VIREMENT_EN_RETARD,
        texte="Ton virement du mois n'est pas encore arrivé. On s'y met ?",
        chemin="/budget",
        ttl_s=12 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_virement_en_retard",
    ),
    # « Lui rappeler » met en file pour l'autre, un rappel par jour (0440) ;
    # `{prenom}` : celui qui l'a demandé.
    TypeDePush.BUDGET_RAPPEL_DE_L_AUTRE: DefinitionDePush(
        type=TypeDePush.BUDGET_RAPPEL_DE_L_AUTRE,
        texte="{prenom} te fait un petit signe : ton virement t'attend.",
        chemin="/budget",
        ttl_s=24 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="differer",
        une_par_jour=True,
        sujet_des_envois="budget",
        condition="budget_virement_non_recu",
    ),
    # De 9 h à 21 h de Paris, une fois par mois (0440) ; `{prenom}` : celui qui a viré.
    TypeDePush.BUDGET_L_AUTRE_A_VIRE: DefinitionDePush(
        type=TypeDePush.BUDGET_L_AUTRE_A_VIRE,
        texte="{prenom} a fait son virement. À toi !",
        chemin="/budget",
        ttl_s=12 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_l_autre_a_vire",
    ),
    # Le budget posé, pour l'autre membre qui n'a pas encore dit « D'accord » (0441) ;
    # `{prenom}` : celui qui l'a posé.
    TypeDePush.BUDGET_PART_A_CONFIRMER: DefinitionDePush(
        type=TypeDePush.BUDGET_PART_A_CONFIRMER,
        texte="{prenom} a posé le budget. À toi de dire si ça te va !",
        chemin="/budget",
        ttl_s=24 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_a_confirmer",
    ),
    # Après la lecture du soir (0441) : passé la nuit, elle ne sert plus à rien.
    TypeDePush.BUDGET_OPERATIONS_A_RANGER: DefinitionDePush(
        type=TypeDePush.BUDGET_OPERATIONS_A_RANGER,
        texte="Quelques opérations t'attendent. Deux minutes, promis.",
        chemin="/budget/operations",
        ttl_s=10 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="abandonner",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_a_ranger",
    ),
    # Sept jours avant la fin de l'accord, et le jour même, à 9 h de Paris (0441). Sans interrupteur :
    # coupée, elle laisserait la lecture s'arrêter en silence.
    TypeDePush.BUDGET_ACCES_BANQUE: DefinitionDePush(
        type=TypeDePush.BUDGET_ACCES_BANQUE,
        texte="Ta banque va te redemander ton accord. Un petit tour chez elle ?",
        chemin="/budget/reglages",
        ttl_s=24 * 3600,
        urgence="normal",
        monde=None,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_acces_a_renouveler",
    ),
    # Le 1er, dès que le point du mois d'avant est dû (0441) ; aucune relance ne la suit.
    TypeDePush.BUDGET_POINT_DU_MOIS: DefinitionDePush(
        type=TypeDePush.BUDGET_POINT_DU_MOIS,
        texte="Le mois est dans la boîte : on fait le point ensemble ?",
        chemin="/budget/point",
        ttl_s=12 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_point_a_faire",
    ),
    # Une proposition ouverte, pour l'autre place (0441) ; `{prenom}` : son auteur.
    TypeDePush.BUDGET_PROPOSITION: DefinitionDePush(
        type=TypeDePush.BUDGET_PROPOSITION,
        texte="{prenom} te propose quelque chose : jette un œil !",
        chemin="/budget",
        ttl_s=24 * 3600,
        urgence="normal",
        monde=Monde.BUDGET,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="budget",
        condition="budget_proposition_ouverte",
    ),
    # Le lundi matin, au propriétaire seul ; sans interrupteur : il a demandé le rapport en le programmant.
    TypeDePush.IA_RAPPORT: DefinitionDePush(
        type=TypeDePush.IA_RAPPORT,
        texte="Le rapport de la semaine de l'assistant est prêt.",
        chemin="/reglages/popote",
        ttl_s=86400,
        urgence="normal",
        monde=None,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="assistant",
    ),
    # Au propriétaire seul, sans interrupteur : il doit agir pour que l'assistant réponde comme prévu.
    TypeDePush.IA_SOLDE: DefinitionDePush(
        type=TypeDePush.IA_SOLDE,
        texte="Le solde de l'assistant est bas ou épuisé : pense à le recharger.",
        chemin="/reglages/popote",
        ttl_s=86400,
        urgence="normal",
        monde=None,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="assistant",
    ),
    TypeDePush.IA_MAILLON: DefinitionDePush(
        type=TypeDePush.IA_MAILLON,
        texte="Un modèle de l'assistant est à vérifier : une alerte est ouverte.",
        chemin="/reglages/popote",
        ttl_s=86400,
        urgence="normal",
        monde=None,
        aux_heures_calmes="differer",
        une_par_jour=False,
        sujet_des_envois="assistant",
    ),
}
