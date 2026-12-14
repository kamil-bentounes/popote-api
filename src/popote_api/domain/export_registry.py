"""Ce que contient le téléchargement de ses données, table par table (amendement E-A2, arbitrage I4).

Une seule source pour `GET /me/data-contents`, qui en tire ses trois listes, et pour l'export qui les sert.
Chaque table de `public` y est rangée, et celles d'autres schémas qui gardent des données de la personne
(son adresse, ses photos) : à la personne (l'export n'en prend que ses lignes), au foyer (l'export prend tout
le foyer : ce que la personne lit dans l'appli, y compris les repas et les objectifs de l'autre), ou une
exception qui dit pourquoi elle ne sort pas.
`tests/integration/test_export_registry_tables.py` compare ce registre aux tables de la base : une table
neuve n'y échappe pas.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class PersonalContent(StrEnum):
    PROFILE = "profile"
    EMAIL_ADDRESS = "email_address"
    SETTINGS = "settings"
    FOOD_PREFERENCES = "food_preferences"
    NOTED_MEALS = "noted_meals"
    HABITS = "habits"
    GOAL_CHANGES = "goal_changes"
    BUG_REPORTS = "bug_reports"
    SENT_REMINDERS = "sent_reminders"
    EMAILS = "emails"
    SIGN_IN_SESSIONS = "sign_in_sessions"
    PASSKEYS = "passkeys"
    SECURITY_EVENTS = "security_events"
    DEPARTURE = "departure"
    ASSISTANT = "assistant"
    PHOTOS = "photos"


class HouseholdContent(StrEnum):
    HOUSEHOLD = "household"
    MEALS = "meals"
    GOALS = "goals"
    RECIPES = "recipes"
    FRIDGE = "fridge"
    FOODS = "foods"
    KITCHEN = "kitchen"
    COOKING = "cooking"
    SHOPPING = "shopping"
    RECEIPTS = "receipts"
    FRIEND_HOUSEHOLDS = "friend_households"
    HELP_QUESTIONS = "help_questions"
    MODEL_USAGE = "model_usage"
    BUDGET = "budget"


@dataclass(frozen=True, slots=True)
class NotExported:
    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("Une table qui ne sort pas dit sa raison.")


Source = PersonalContent | HouseholdContent | NotExported

_REFERENCE: Final = NotExported("référentiel commun, le même pour tous : rien d'une personne ni d'un foyer")
_ACCESS: Final = NotExported("secret ou trace d'accès : rien de lisible pour la personne")
_SERVICE: Final = NotExported("file ou journal du service : rien que la personne lise dans l'appli")
_UNDO: Final = NotExported(
    "trace d'un geste annulable, rien de lisible : ce qu'il a changé sort avec sa table"
)
# Les tables du plan Cuisiner nées après 0308 (0330 à 0349, 0370) : `export_my_data` les sert encore ;
# leur inscription à l'export du foyer (`private.inscrit_a_export`) revient à une migration du plan Cuisiner.
_COOKING_NOT_YET_REGISTERED: Final = NotExported(
    "session de cuisine du foyer, servie par `export_my_data` jusqu'à son inscription à l'export du foyer"
)
_SHOPPING_NOT_YET_REGISTERED: Final = NotExported(
    "liste de courses du foyer, servie par `export_my_data` jusqu'à son inscription à l'export du foyer"
)
# Celles des migrations 0384 et 0398 à 0412 : aucune section `foyer.<table>` ne les sert encore.
_COOKING_TO_REGISTER: Final = NotExported(
    "table de la cuisine du foyer, pas encore inscrite à l'export du foyer (`private.inscrit_a_export`) : "
    "son inscription revient à une migration du plan Cuisiner"
)
_ASSISTANT_SETTING: Final = NotExported(
    "modèle choisi par tâche pour le foyer, et son journal : un réglage technique, sans contenu"
)
_ASSISTANT_LINK: Final = NotExported(
    "compteur, limite ou état d'un maillon de l'assistant : le même pour toute l'instance"
)
_INVITATION: Final = NotExported(
    "invitation du foyer : porte le jeton et l'adresse de l'invité, un secret et la donnée d'un autre"
)

EXPORT_REGISTRY: Final[Mapping[str, Source]] = {
    "public.user_profile": PersonalContent.PROFILE,
    "auth.users": PersonalContent.EMAIL_ADDRESS,
    "public.person_setting": PersonalContent.SETTINGS,
    "public.push_setting": PersonalContent.SETTINGS,
    "public.rappel_reglage": PersonalContent.SETTINGS,
    "public.meal_fill_setting": PersonalContent.SETTINGS,
    "public.person_food_preference": PersonalContent.FOOD_PREFERENCES,
    "public.person_allergy": PersonalContent.FOOD_PREFERENCES,
    "public.meal_entry": PersonalContent.NOTED_MEALS,
    "public.meal_entry_line": PersonalContent.NOTED_MEALS,
    "public.day_not_noted": PersonalContent.NOTED_MEALS,
    "public.portion_taken_notice": PersonalContent.NOTED_MEALS,
    "public.habit": PersonalContent.HABITS,
    "public.habit_item": PersonalContent.HABITS,
    "public.goal_change": PersonalContent.GOAL_CHANGES,
    "public.bug_report": PersonalContent.BUG_REPORTS,
    "public.bug_report_message": PersonalContent.BUG_REPORTS,
    "public.bug_report_image": NotExported(
        "capture jointe à un signalement ouvert, effacée à sa clôture : le texte sort avec `bug_report`"
    ),
    "public.rappel_envoye": PersonalContent.SENT_REMINDERS,
    "public.mail_outbox": PersonalContent.EMAILS,
    "public.login_session": PersonalContent.SIGN_IN_SESSIONS,
    "public.webauthn_credential": PersonalContent.PASSKEYS,
    "public.security_event": PersonalContent.SECURITY_EVENTS,
    # Les objets du stockage qu'elle a envoyés (`owner_id`), tous seaux confondus.
    "storage.objects": PersonalContent.PHOTOS,
    "public.account_departure": PersonalContent.DEPARTURE,
    # La copie faite au départ : l'export la sert à la place des tables quand la personne n'a plus de foyer.
    "public.account_departure_archive": PersonalContent.DEPARTURE,
    "public.household": HouseholdContent.HOUSEHOLD,
    "public.meal_slot": HouseholdContent.MEALS,
    "public.meal_extra": HouseholdContent.MEALS,
    "public.nutrition_target": HouseholdContent.GOALS,
    # Les recettes du foyer seulement : les recettes publiques et celles des foyers amis restent les leurs.
    "public.recipe": HouseholdContent.RECIPES,
    "public.recipe_ingredient": HouseholdContent.RECIPES,
    "public.recipe_step": HouseholdContent.RECIPES,
    "public.recipe_step_dependency": HouseholdContent.RECIPES,
    "public.recipe_nutrition": HouseholdContent.RECIPES,
    "public.recipe_preference": HouseholdContent.RECIPES,
    "public.household_recipe_override": HouseholdContent.RECIPES,
    "public.stock_item": HouseholdContent.FRIDGE,
    "public.portion": HouseholdContent.FRIDGE,
    "public.portion_event": HouseholdContent.FRIDGE,
    "public.part_fate_pending": HouseholdContent.FRIDGE,
    "public.placement_state": HouseholdContent.FRIDGE,
    "public.aliment": HouseholdContent.FOODS,
    "public.frequent_food": HouseholdContent.FOODS,
    "public.household_unit_weight": HouseholdContent.FOODS,
    "public.household_ingredient_resolution": HouseholdContent.FOODS,
    "public.household_container_weight": HouseholdContent.FOODS,
    "public.household_declared_weight": HouseholdContent.FOODS,
    "public.household_term_food": HouseholdContent.FOODS,
    "public.household_kitchen": HouseholdContent.KITCHEN,
    "public.household_appliance": HouseholdContent.KITCHEN,
    "public.cycle": HouseholdContent.COOKING,
    "public.cycle_recipe": HouseholdContent.COOKING,
    "public.session_appliance": HouseholdContent.COOKING,
    "public.session_convive": HouseholdContent.COOKING,
    "public.session_task": HouseholdContent.COOKING,
    "public.session_task_dependency": HouseholdContent.COOKING,
    "public.session_task_recipe": HouseholdContent.COOKING,
    "public.weighing": HouseholdContent.COOKING,
    "public.duration_observation": HouseholdContent.COOKING,
    "public.shopping_item": HouseholdContent.SHOPPING,
    "public.shopping_trip": HouseholdContent.SHOPPING,
    "public.shopping_habit": HouseholdContent.SHOPPING,
    "public.store": HouseholdContent.SHOPPING,
    "public.aisle_order": HouseholdContent.SHOPPING,
    "public.household_price": HouseholdContent.SHOPPING,
    "public.receipt": HouseholdContent.RECEIPTS,
    "public.receipt_line": HouseholdContent.RECEIPTS,
    "public.foyer_ami": HouseholdContent.FRIEND_HOUSEHOLDS,
    "public.aide_signalement": HouseholdContent.HELP_QUESTIONS,
    "public.llm_usage": HouseholdContent.MODEL_USAGE,
    "public.budget_advance": HouseholdContent.BUDGET,
    "public.budget_advance_line": HouseholdContent.BUDGET,
    "public.budget_balance": HouseholdContent.BUDGET,
    "public.budget_bank_account": HouseholdContent.BUDGET,
    "public.budget_bank_read": HouseholdContent.BUDGET,
    "public.budget_bank_connection": HouseholdContent.BUDGET,
    "public.budget_charge": HouseholdContent.BUDGET,
    "public.budget_cushion": HouseholdContent.BUDGET,
    "public.budget_label_rule": HouseholdContent.BUDGET,
    "public.budget_month": HouseholdContent.BUDGET,
    "public.budget_month_line": HouseholdContent.BUDGET,
    "public.budget_operation": HouseholdContent.BUDGET,
    "public.budget_plan": HouseholdContent.BUDGET,
    "public.budget_plan_baseline": HouseholdContent.BUDGET,
    "public.budget_proposal": HouseholdContent.BUDGET,
    "public.budget_review": HouseholdContent.BUDGET,
    "public.budget_seat": HouseholdContent.BUDGET,
    "public.budget_transfer": HouseholdContent.BUDGET,
    "public.budget_transfer_deduction": HouseholdContent.BUDGET,
    "public.budget_transfer_claim": HouseholdContent.BUDGET,
    "public.budget_month_total": HouseholdContent.BUDGET,
    "public.budget_setting": HouseholdContent.BUDGET,
    "public.budget_leftover": HouseholdContent.BUDGET,
    "public.budget_leftover_share": HouseholdContent.BUDGET,
    "public.charge": HouseholdContent.BUDGET,
    "public.charge_participant": HouseholdContent.BUDGET,
    "public.cloture": HouseholdContent.BUDGET,
    "public.cloture_choix": HouseholdContent.BUDGET,
    "public.compte": HouseholdContent.BUDGET,
    "public.depense": HouseholdContent.BUDGET,
    "public.depense_part": HouseholdContent.BUDGET,
    "public.enveloppe": HouseholdContent.BUDGET,
    "public.facture": HouseholdContent.BUDGET,
    "public.poche_epargne": HouseholdContent.BUDGET,
    "public.poche_poste": HouseholdContent.BUDGET,
    "public.regle_partage": HouseholdContent.BUDGET,
    "public.releve_annuel": HouseholdContent.BUDGET,
    "public.revenu": HouseholdContent.BUDGET,
    "public.saisie": HouseholdContent.BUDGET,
    "public.versement_epargne": HouseholdContent.BUDGET,
    "public.appliance_catalog": _REFERENCE,
    "public.catalogue_charge": _REFERENCE,
    "public.cycle_transition": _REFERENCE,
    "public.cook_session_transition": _REFERENCE,
    "public.default_duration": _REFERENCE,
    "public.default_temperature": _REFERENCE,
    "public.density": _REFERENCE,
    "public.food": _REFERENCE,
    "public.food_allergen": _REFERENCE,
    "public.food_yield_factor": _REFERENCE,
    "public.non_action_pattern": _REFERENCE,
    "public.suggested_item": _REFERENCE,
    "public.typical_quantity": _REFERENCE,
    "public.unit_conversion": _REFERENCE,
    "public.unit_weight": _REFERENCE,
    "public.verbe_alias": _REFERENCE,
    "public.instance_setting": NotExported("réglage de l'instance, le même pour tous"),
    "public.login_code": _ACCESS,
    "public.login_throttle": _ACCESS,
    "public.reprise_en_cours": _ACCESS,
    "public.webauthn_challenge": _ACCESS,
    "public.webauthn_user": _ACCESS,
    "public.push_subscription": _ACCESS,
    "public.budget_bank_authorization": _ACCESS,
    "public.budget_bank_closure": _ACCESS,
    "public.budget_bank_secret": _ACCESS,
    "public.idempotency_key": NotExported(
        "réponse gardée 24 h pour un rejeu : la copie de ce que la personne a déjà reçu"
    ),
    "public.budget_personal_charge_suggestion": NotExported(
        "suggestion de charge sur une opération de son compte perso : effacée au départ (D44), jamais copiée"
    ),
    "public.cook_quota": NotExported(
        "compteur du mois des lectures de recettes : un plafond du service, rien que le foyer écrive"
    ),
    "public.recipe_draft": NotExported(
        "brouillon d'une lecture, purgé au bout de sept jours ; la recette gardée sort dans `recipe`"
    ),
    "public.receipt_draft": NotExported(
        "ticket lu à relire, purgé au bout de sept jours : `export_my_data` le sert à qui l'a lu ;"
        " le ticket enregistré sort dans `receipt`"
    ),
    "public.portion_gesture": _UNDO,
    "public.portion_gesture_item": _UNDO,
    "public.meal_entry_portion": _UNDO,
    "public.product_finish": NotExported(
        "« Fini » d'un produit, annulable 30 s et purgé à 24 h : `export_my_data` le sert à qui l'a dit,"
        " avec le produit retiré"
    ),
    "public.meal_line_stock": NotExported(
        "stock qu'une ligne de repas a pris, rendu si la saisie est annulée et purgé à 8 jours :"
        " `export_my_data` le sert à qui a mangé"
    ),
    "public.week_operation": NotExported(
        "unité du rejeu de la semaine, un type et une empreinte : la case écrite sort dans `meal_slot`"
    ),
    "public.cook_session": _COOKING_NOT_YET_REGISTERED,
    "public.cook_session_appliance": _COOKING_NOT_YET_REGISTERED,
    "public.cook_session_cook": _COOKING_NOT_YET_REGISTERED,
    "public.cook_session_recipe": _COOKING_NOT_YET_REGISTERED,
    "public.cook_gesture": _COOKING_NOT_YET_REGISTERED,
    "public.cook_pause": _COOKING_NOT_YET_REGISTERED,
    "public.cook_step_state": _COOKING_NOT_YET_REGISTERED,
    "public.cook_timer": _COOKING_NOT_YET_REGISTERED,
    "public.cook_job": _COOKING_NOT_YET_REGISTERED,
    "public.cook_plan": _COOKING_NOT_YET_REGISTERED,
    "public.cook_need_override": _COOKING_NOT_YET_REGISTERED,
    "public.cook_substitution": _COOKING_NOT_YET_REGISTERED,
    "public.cook_duration_sample": _COOKING_TO_REGISTER,
    "public.household_step_duration": _COOKING_TO_REGISTER,
    "public.cook_menu_proposal": _COOKING_TO_REGISTER,
    "public.recipe_step_ingredient": _COOKING_TO_REGISTER,
    "public.cook_extension": _COOKING_TO_REGISTER,
    "public.cook_extension_decision": _COOKING_TO_REGISTER,
    "public.cook_dressing_recipe": _COOKING_TO_REGISTER,
    "public.cook_storage": _COOKING_TO_REGISTER,
    "public.cook_pantry_debit": _COOKING_TO_REGISTER,
    "public.cook_cost_link": _COOKING_TO_REGISTER,
    "public.cook_cost_refusal": _COOKING_TO_REGISTER,
    "public.shopping_line": _SHOPPING_NOT_YET_REGISTERED,
    "public.invitation": _INVITATION,
    "public.invite_link": _INVITATION,
    "public.checkpoints": PersonalContent.ASSISTANT,
    "public.checkpoint_blobs": PersonalContent.ASSISTANT,
    "public.checkpoint_writes": PersonalContent.ASSISTANT,
    "public.checkpoint_migrations": NotExported("versions du schéma des points de contrôle de LangGraph"),
    "public.ia_fil": PersonalContent.ASSISTANT,
    "public.ia_tour": PersonalContent.ASSISTANT,
    "public.ia_bloc": PersonalContent.ASSISTANT,
    "public.ia_fait": PersonalContent.ASSISTANT,
    "public.ia_appel": PersonalContent.ASSISTANT,
    "public.ia_retour": PersonalContent.ASSISTANT,
    "public.ia_retour_phrase": NotExported(
        "phrase et réponse masquées que la personne a laissé garder pour le jeu privé, en attente de sortie :"
        " le tour d'origine sort avec son fil, et sa section `assistant_retours` dit si une phrase est gardée"
    ),
    "public.ia_phrase_sortie": PersonalContent.ASSISTANT,
    "public.ia_reglage_modele": _ASSISTANT_SETTING,
    "public.ia_reglage_journal": _ASSISTANT_SETTING,
    "public.ia_quota": NotExported(
        "agrégat de dépense de l'assistant : le détail par appel sort avec ses appels (`ia_appel`)"
    ),
    "public.ia_reservation": NotExported(
        "réservation du pire coût d'un appel en cours, réglée ou imputée en quelques minutes"
    ),
    "public.ia_voix_du_jour": NotExported(
        "réponses dites par la voix de Popote ce jour, effacées le lendemain : un nombre, sans contenu"
    ),
    "public.ia_trace": NotExported(
        "chemin d'un tour, sans contenu ni personne : des noms de nœud et des durées, sous le seul"
        " identifiant du tour"
    ),
    "public.ia_cache_resultat": NotExported(
        "lecture déjà faite, gardée pour ne pas rappeler le modèle : la recette validée est exportée"
    ),
    "public.ia_taux_change": _REFERENCE,
    "public.ia_chaine_maillon": _ASSISTANT_LINK,
    "public.ia_config_miroir": _ASSISTANT_LINK,
    "public.ia_maillon_conso": _ASSISTANT_LINK,
    "public.ia_maillon_etat": _ASSISTANT_LINK,
    "public.ia_maillon_limite": _ASSISTANT_LINK,
    "public.ia_maillon_reservation": _ASSISTANT_LINK,
    "public.ia_alerte": _SERVICE,
    "public.ia_effacement": _SERVICE,
    "public.compte_a_supprimer": _SERVICE,
    "public.depart_passe": _SERVICE,
    "public.ingestion_job": _SERVICE,
    "public.push_essai": _SERVICE,
    "public.push_outbox": _SERVICE,
    "public.rappel_passe": _SERVICE,
}

_USED: Final = frozenset(EXPORT_REGISTRY.values())

PERSONAL_CONTENTS: Final = tuple(content for content in PersonalContent if content in _USED)
HOUSEHOLD_CONTENTS: Final = tuple(content for content in HouseholdContent if content in _USED)

# Les tables que l'export sert en sections `foyer.<table>`, sans le schéma, dans l'ordre du registre.
HOUSEHOLD_TABLES: Final = tuple(
    table.removeprefix("public.")
    for table, source in EXPORT_REGISTRY.items()
    if isinstance(source, HouseholdContent)
)

# Ce que l'autre membre lit déjà dans l'appli : à la personne dans l'export, mais pas un secret pour l'autre.
# Les goûts et les allergies de chacun se lisent dans « Ce que je mange » (arbitrage Foyer).
# La photo d'un plat est l'image de la recette du foyer.
_SEEN_BY_THE_OTHER_MEMBER: Final = frozenset(
    {PersonalContent.PROFILE, PersonalContent.FOOD_PREFERENCES, PersonalContent.PHOTOS}
)

# Ce qui, de l'autre membre, ne sort jamais du téléchargement de la personne, ni ne se lit dans l'appli.
NEVER_FROM_THE_OTHER_MEMBER: Final = tuple(
    content for content in PERSONAL_CONTENTS if content not in _SEEN_BY_THE_OTHER_MEMBER
)
