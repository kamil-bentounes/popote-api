"""Ce que contient le téléchargement de ses données, table par table (amendement E-A2, arbitrage I4).

Une seule source pour `GET /me/data-contents`, qui en tire ses trois listes, et pour l'export qui les sert.
Chaque table de `public` y est rangée : à la personne (l'export n'en prend que ses lignes), au foyer
(l'export prend tout le foyer : ce que la personne lit dans l'appli, y compris les repas et les objectifs
de l'autre), ou une exception qui dit pourquoi elle ne sort pas.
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
    SENT_REMINDERS = "sent_reminders"
    EMAILS = "emails"
    SIGN_IN_SESSIONS = "sign_in_sessions"
    PASSKEYS = "passkeys"
    SECURITY_EVENTS = "security_events"
    DEPARTURE = "departure"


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
_INVITATION: Final = NotExported(
    "invitation du foyer : porte le jeton et l'adresse de l'invité, un secret et la donnée d'un autre"
)

EXPORT_REGISTRY: Final[Mapping[str, Source]] = {
    "public.user_profile": PersonalContent.PROFILE,
    "auth.users": PersonalContent.EMAIL_ADDRESS,
    "public.person_setting": PersonalContent.SETTINGS,
    "public.push_setting": PersonalContent.SETTINGS,
    "public.rappel_reglage": PersonalContent.SETTINGS,
    "public.rappel_envoye": PersonalContent.SENT_REMINDERS,
    "public.mail_outbox": PersonalContent.EMAILS,
    "public.login_session": PersonalContent.SIGN_IN_SESSIONS,
    "public.webauthn_credential": PersonalContent.PASSKEYS,
    "public.security_event": PersonalContent.SECURITY_EVENTS,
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
    "public.stock_item": HouseholdContent.FRIDGE,
    "public.portion": HouseholdContent.FRIDGE,
    "public.portion_event": HouseholdContent.FRIDGE,
    "public.aliment": HouseholdContent.FOODS,
    "public.frequent_food": HouseholdContent.FOODS,
    "public.household_unit_weight": HouseholdContent.FOODS,
    "public.household_ingredient_resolution": HouseholdContent.FOODS,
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
    "public.budget_seat": HouseholdContent.BUDGET,
    "public.budget_transfer": HouseholdContent.BUDGET,
    "public.budget_transfer_deduction": HouseholdContent.BUDGET,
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
    "public.default_duration": _REFERENCE,
    "public.default_temperature": _REFERENCE,
    "public.density": _REFERENCE,
    "public.food": _REFERENCE,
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
    "public.password_reset": _ACCESS,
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
    "public.invitation": _INVITATION,
    "public.invite_link": _INVITATION,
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
_SEEN_BY_THE_OTHER_MEMBER: Final = frozenset({PersonalContent.PROFILE})

# Ce qui, de l'autre membre, ne sort jamais du téléchargement de la personne, ni ne se lit dans l'appli.
NEVER_FROM_THE_OTHER_MEMBER: Final = tuple(
    content for content in PERSONAL_CONTENTS if content not in _SEEN_BY_THE_OTHER_MEMBER
)
