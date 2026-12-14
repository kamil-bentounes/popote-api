"""Ce que Popote garde, combien de temps, et ce qui arrive si la personne supprime son compte (spec § 11, I3).

Une seule source : la route `GET /me/data-retention` le rend tel quel, et chaque ligne cite le test du dépôt
qui borne sa durée, ou le plan qui l'annonce tant que sa purge n'y est pas. `tests/unit/test_retention.py`
vérifie que le test cité existe ; qu'il borne la même valeur que la ligne, c'est la relecture qui le garde :
changer une durée, ici ou dans sa purge, c'est changer les deux.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal

# « Effacé tout de suite » : de l'appli tout de suite, puis des sauvegardes chiffrées de la base en 30 jours.
BACKUP_DAYS: Final = 30


class RetainedThing(StrEnum):
    MEALS_AND_SETTINGS = "meals_and_settings"
    GOALS_AND_HISTORY = "goals_and_history"
    FACTS_AND_HABITS = "facts_and_habits"
    POPOTE_THREAD = "popote_thread"
    WORDS_TO_POPOTE = "words_to_popote"
    USAGE_COUNTER = "usage_counter"
    BUG_REPORT_IMAGES = "bug_report_images"
    CLOSED_BUG_REPORT_TEXTS = "closed_bug_report_texts"
    HOUSEHOLD_DATA = "household_data"
    BANK_OPERATIONS = "bank_operations"
    PHOTOS_READ = "photos_read"
    CAPTURE_PHOTOS = "capture_photos"
    SIGNED_IN_DEVICE = "signed_in_device"
    SENT_NOTIFICATIONS = "sent_notifications"
    ABANDONED_NOTIFICATIONS = "abandoned_notifications"
    MODEL_CALL_LOG = "model_call_log"
    POPOTE_FEEDBACK = "popote_feedback"
    KEPT_PHRASES = "kept_phrases"
    PRIVATE_SET_PHRASES = "private_set_phrases"
    ACCOUNT_AFTER_DEPARTURE = "account_after_departure"
    FORGOTTEN_SNAPSHOT = "forgotten_snapshot"


class RetentionUnit(StrEnum):
    UNTIL_ACCOUNT_DELETION = "until_account_deletion"
    WHILE_HOUSEHOLD_EXISTS = "while_household_exists"
    DAYS = "days"
    MONTHS = "months"
    UNTIL_READ_END = "until_read_end"
    UNTIL_CLOSED_PLUS_DAYS = "until_closed_plus_days"


_COUNTED = {RetentionUnit.DAYS, RetentionUnit.MONTHS, RetentionUnit.UNTIL_CLOSED_PLUS_DAYS}


class OnAccountDeletion(StrEnum):
    ERASED_NOW = "erased_now"
    # La ligne reste, mais plus rien n'y mène à la personne (le journal des appels au modèle, le compteur).
    ANONYMISED = "anonymised"
    # Reste à l'autre membre ; le dernier membre qui supprime son compte emporte le foyer et tout ce qu'il a.
    STAYS_WITH_HOUSEHOLD = "stays_with_household"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class Duration:
    unit: RetentionUnit
    value: int | None = None

    def __post_init__(self) -> None:
        if self.unit in _COUNTED:
            if self.value is None or self.value < 0:
                raise ValueError(f"{self.unit} exige un nombre positif ou nul")
        elif self.value is not None:
            raise ValueError(f"{self.unit} ne prend pas de nombre")


@dataclass(frozen=True, slots=True)
class Proof:
    """Le test qui borne la durée : un chemin depuis la racine du dépôt et le nom d'une fonction ou classe."""

    path: str
    test: str


@dataclass(frozen=True, slots=True)
class Retention:
    thing: RetainedThing
    duration: Duration
    on_account_deletion: OnAccountDeletion
    # `None` : la chose n'est jamais dans les sauvegardes de la base (les fichiers de Storage n'y sont pas).
    in_backups_days: Literal[30] | None
    proof: Proof | None = None
    announced_by: str | None = None

    def __post_init__(self) -> None:
        if (self.proof is None) == (self.announced_by is None):
            raise ValueError(f"{self.thing} : une preuve ou une annonce, et une seule")


_DELETION = Proof(
    "tests/integration/test_retention_au_depart.py",
    "test_supprimer_son_compte_efface_ses_repas_ses_objectifs_et_ses_reglages",
)
_NOTIFICATIONS = Proof(
    "tests/integration/test_push_prise.py", "test_elle_garde_ce_qui_doit_l_etre_et_efface_le_reste"
)
_AI_PLAN = "plan API de l'IA (0.5)"
_FEEDBACK_PURGE = Proof(
    "tests/authz/test_ia_retours.py", "test_la_phrase_part_a_trente_jours_et_le_retour_a_quatre_vingt_dix"
)

RETENTIONS: tuple[Retention, ...] = (
    Retention(
        RetainedThing.MEALS_AND_SETTINGS,
        Duration(RetentionUnit.UNTIL_ACCOUNT_DELETION),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=_DELETION,
    ),
    Retention(
        RetainedThing.GOALS_AND_HISTORY,
        Duration(RetentionUnit.UNTIL_ACCOUNT_DELETION),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=_DELETION,
    ),
    Retention(
        RetainedThing.FACTS_AND_HABITS,
        Duration(RetentionUnit.UNTIL_ACCOUNT_DELETION),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        announced_by=f"{_AI_PLAN}, I11a ; plan Foyer et réglages, G9b",
    ),
    Retention(
        RetainedThing.POPOTE_THREAD,
        Duration(RetentionUnit.DAYS, 30),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        announced_by=_AI_PLAN,
    ),
    Retention(
        RetainedThing.WORDS_TO_POPOTE,
        Duration(RetentionUnit.DAYS, 2),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        announced_by=_AI_PLAN,
    ),
    Retention(
        RetainedThing.USAGE_COUNTER,
        Duration(RetentionUnit.MONTHS, 13),
        OnAccountDeletion.ANONYMISED,
        BACKUP_DAYS,
        announced_by=_AI_PLAN,
    ),
    Retention(
        RetainedThing.BUG_REPORT_IMAGES,
        Duration(RetentionUnit.UNTIL_CLOSED_PLUS_DAYS, 0),
        OnAccountDeletion.ERASED_NOW,
        None,
        announced_by="plan Foyer et réglages, G14b et G16",
    ),
    Retention(
        RetainedThing.CLOSED_BUG_REPORT_TEXTS,
        Duration(RetentionUnit.UNTIL_CLOSED_PLUS_DAYS, 90),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=Proof(
            "tests/integration/test_signalements.py",
            "test_le_texte_et_les_mots_s_effacent_90_jours_apres_repare_ou_ferme",
        ),
    ),
    Retention(
        RetainedThing.HOUSEHOLD_DATA,
        Duration(RetentionUnit.WHILE_HOUSEHOLD_EXISTS),
        OnAccountDeletion.STAYS_WITH_HOUSEHOLD,
        BACKUP_DAYS,
        proof=Proof(
            "tests/integration/test_retention_au_depart.py",
            "test_ce_qu_elle_a_ecrit_pour_le_foyer_reste_au_foyer",
        ),
    ),
    Retention(
        RetainedThing.BANK_OPERATIONS,
        Duration(RetentionUnit.MONTHS, 12),
        OnAccountDeletion.STAYS_WITH_HOUSEHOLD,
        BACKUP_DAYS,
        announced_by="plan Budget, B-C3",
    ),
    Retention(
        RetainedThing.PHOTOS_READ,
        Duration(RetentionUnit.UNTIL_READ_END),
        OnAccountDeletion.NOT_APPLICABLE,
        None,
        announced_by="spec Cuisiner, § 8.6",
    ),
    # Une photo qui illustre une barquette ou une recette n'est plus une photo de saisie : elle suit le foyer.
    Retention(
        RetainedThing.CAPTURE_PHOTOS,
        Duration(RetentionUnit.DAYS, 30),
        OnAccountDeletion.STAYS_WITH_HOUSEHOLD,
        None,
        announced_by="spec Foyer et réglages, § 11",
    ),
    Retention(
        RetainedThing.SIGNED_IN_DEVICE,
        Duration(RetentionUnit.DAYS, 90),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=Proof(
            "tests/integration/test_sessions_base.py",
            "test_session_courante_s_arrete_au_bout_des_quatre_vingt_dix_jours_malgre_l_activite",
        ),
    ),
    Retention(
        RetainedThing.SENT_NOTIFICATIONS,
        Duration(RetentionUnit.DAYS, 3),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=_NOTIFICATIONS,
    ),
    Retention(
        RetainedThing.ABANDONED_NOTIFICATIONS,
        Duration(RetentionUnit.DAYS, 30),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=_NOTIFICATIONS,
    ),
    Retention(
        RetainedThing.MODEL_CALL_LOG,
        Duration(RetentionUnit.DAYS, 90),
        OnAccountDeletion.ANONYMISED,
        BACKUP_DAYS,
        announced_by=_AI_PLAN,
    ),
    # « Ce n'est pas ça » : la cause, sans texte ; la phrase et la réponse, seulement avec l'accord.
    Retention(
        RetainedThing.POPOTE_FEEDBACK,
        Duration(RetentionUnit.DAYS, 90),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=_FEEDBACK_PURGE,
    ),
    Retention(
        RetainedThing.KEPT_PHRASES,
        Duration(RetentionUnit.DAYS, 30),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        proof=_FEEDBACK_PURGE,
    ),
    # Hors de la base, dans le dossier du jeu privé : jusqu'au retrait de l'accord ou au départ, que le ménage
    # quotidien du dossier applique (`ops/ia_efface_les_retours.py`).
    Retention(
        RetainedThing.PRIVATE_SET_PHRASES,
        Duration(RetentionUnit.UNTIL_ACCOUNT_DELETION),
        OnAccountDeletion.ERASED_NOW,
        None,
        proof=Proof("tests/authz/test_ia_retours.py", "test_au_depart_la_phrase_quitte_le_dossier"),
    ),
    Retention(
        RetainedThing.ACCOUNT_AFTER_DEPARTURE,
        Duration(RetentionUnit.DAYS, 30),
        OnAccountDeletion.NOT_APPLICABLE,
        BACKUP_DAYS,
        proof=Proof(
            "tests/integration/test_quitter_le_foyer_sql.py",
            "test_un_membre_part_et_son_compte_est_garde_trente_jours",
        ),
    ),
    # 15 secondes d'ordinaire ; un jour au pire, pour qui ne revient pas (la passe quotidienne l'efface).
    Retention(
        RetainedThing.FORGOTTEN_SNAPSHOT,
        Duration(RetentionUnit.DAYS, 1),
        OnAccountDeletion.ERASED_NOW,
        BACKUP_DAYS,
        announced_by="plan Foyer et réglages, G9a",
    ),
)
