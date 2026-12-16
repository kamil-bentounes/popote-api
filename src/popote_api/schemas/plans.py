from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Entree, Sortie

MAX_COOKS: Final = 4

CrewSource = Literal["session", "last_session", "default"]
PlanExit = Literal["add_cook", "gap_5"]
PLACES = "Ce qu'il prend à la fois : des plats pour le four, des feux pour les plaques ; 1 à 8."


class MemberCook(Entree):
    """Un membre du foyer qui cuisine."""

    person_id: UUID


class GuestCook(Entree):
    """« + Quelqu'un d'autre » : un cuisinier sans compte, par son prénom."""

    name: str = Field(
        min_length=1, max_length=40, description="Sans les blancs qui l'entourent, 1 à 40 caractères."
    )


class ApplianceChoice(Entree):
    code: str = Field(
        min_length=1, max_length=40, description="Un code du catalogue des appareils, une fois au plus."
    )
    places: int = Field(ge=1, le=8, description=PLACES)
    available: bool = Field(description="Un appareil éteint n'est pas utilisé ; il garde ses places.")


class CrewChange(Entree):
    cooks: list[MemberCook | GuestCook] = Field(
        min_length=1,
        max_length=MAX_COOKS,
        description="Dans l'ordre de l'écran ; un membre une fois au plus.",
    )
    appliances: list[ApplianceChoice] = Field(description="Un appareil absent de la liste est éteint.")


class CrewCook(Sortie):
    person_id: UUID | None = Field(description="Le membre du foyer ; nul pour un cuisinier sans compte.")
    name: str | None = Field(description="Le prénom d'un cuisinier sans compte ; nul pour un membre.")


class CrewAppliance(Sortie):
    code: str
    places: int = Field(description=PLACES)
    available: bool


class Crew(Sortie):
    """Qui cuisine et avec quoi : le catalogue entier des appareils, allumés ou non."""

    version: int = Field(description='La version de la session, à rendre dans `If-Match: "v<version>"`.')
    source: CrewSource = Field(
        description=(
            "`session` : l'équipage posé sur cette session ; `last_session` : celui de la dernière session "
            "du foyer, sans les membres partis ; `default` : toi seul, avec le four et les plaques."
        )
    )
    cooks: list[CrewCook]
    appliances: list[CrewAppliance]


JobState = Literal["queued", "running", "done", "failed", "superseded"]
StepLabelCode = Literal["light_oven", "preheat", "exit_take_out", "exit_turn_off"]
JobErrorCode = Literal["trop_gros", "calcul_abandonne", "calcul_trop_long", "entree_invalide"]


class PlanRequest(Entree):
    job_id: UUID = Field(
        description=(
            "L'identifiant du travail, choisi par le client : renvoyer la demande avec le même identifiant "
            "désigne le même travail."
        )
    )


class PlanJob(Sortie):
    """Un calcul de plan : en file, en cours, fini, échoué, ou remplacé par celui d'entrées plus récentes."""

    id: UUID
    state: JobState = Field(
        description=(
            "`superseded` : le menu ou l'équipage a changé pendant le calcul, ou un autre menu proposé a "
            "pris la place de celui dont il calculait le temps ; une nouvelle demande le refait."
        )
    )
    error_code: JobErrorCode | None = Field(description="La raison d'un travail `failed` ; nul sinon.")
    plan_version: str | None = Field(description="La version du plan posé par un travail `done` ; nul sinon.")
    minutes_two: int | None = Field(
        description=(
            "Le temps du menu proposé, en minutes, quand le calcul `minutes_job_id` d'une proposition est "
            "`done` ; nul pour le calcul d'un plan, ou si aucun plan ne tient."
        )
    )


class CurrentPlan(Sortie):
    """Le plan courant répond déjà aux entrées de la session : aucun calcul n'est lancé."""

    plan_version: str


class PlanCook(Sortie):
    ref: int = Field(
        description="Le rang du cuisinier dans la session, que portent `cook_ref` et `cook_refs`."
    )
    person_id: UUID | None = Field(
        description="Le membre du foyer ; nul pour un cuisinier sans compte ou un membre parti du foyer."
    )
    name: str | None = Field(description="Le prénom d'un cuisinier sans compte ; nul pour un membre.")


class PlanStep(Sortie):
    step_id: str = Field(
        description="L'étape, la même d'une lecture à l'autre du plan ; à ne pas décomposer."
    )
    recipe_ids: list[UUID] = Field(description="Ses recettes : plusieurs pour une étape fusionnée.")
    label_code: StepLabelCode | None = Field(
        description="Une étape que le plan ajoute (allumer le four, le préchauffer, sortir une cuisson) ; "
        "nul pour une étape de recette."
    )
    cook_ref: int | None = Field(description="Son cuisinier (`ref`) ; nul pour une étape qui se fait seule.")
    start_min: int = Field(description="Son début, en minutes depuis « C'est parti ! ».")
    duration_min: int
    nature: Literal["hands", "watch", "alone"]
    appliance: str | None
    temperature: int | None = Field(description="En degrés Celsius.")
    text: str | None = Field(
        description="Le geste écrit dans la recette, celui de sa première étape d'origine pour une étape "
        "fusionnée ; nul pour une étape que le plan ajoute, ou dont l'étape de recette n'est plus."
    )


class MergedPhrase(Sortie):
    """Un même geste fait une fois pour plusieurs recettes."""

    code: Literal["merged"]
    recipe_ids: list[UUID]
    gesture: str
    food: str


class OvenChainPhrase(Sortie):
    """Deux plats au four l'un après l'autre, sans le rallumer."""

    code: Literal["oven_chain"]
    recipe_ids: list[UUID]


class DuringCookingPhrase(Sortie):
    """Une recette se prépare pendant qu'une autre cuit."""

    code: Literal["during_cooking"]
    cooking_recipe_id: UUID
    working_recipe_id: UUID


class SharedWorkPhrase(Sortie):
    """Les minutes de gestes de chaque cuisinier, dans l'ordre de `cook_refs`."""

    code: Literal["shared_work"]
    cook_refs: list[int]
    minutes: list[int]


class LongestFirstPhrase(Sortie):
    """La recette la plus longue commence d'abord."""

    code: Literal["longest_first"]
    recipe_id: UUID


Phrase = Annotated[
    MergedPhrase | OvenChainPhrase | DuringCookingPhrase | SharedWorkPhrase | LongestFirstPhrase,
    Field(discriminator="code"),
]


class PlanBottleneck(Sortie):
    """L'appareil qui retient le plan : avec `places_plus_one` places, il finirait `gain_minutes` plus tôt."""

    appliance: str
    places: int
    places_plus_one: int
    gain_minutes: int


class PlanBounds(Sortie):
    gap: int = Field(
        description="Les minutes que le meilleur plan gagnerait au plus : `leave_min` moins la borne basse."
    )


class PlanTimeline(Sortie):
    leave_min: int = Field(description="Les minutes en cuisine, du début au dernier geste.")
    finish_min: int = Field(description="Les minutes jusqu'à la fin de la dernière cuisson.")
    sequential_min: int | None = Field(
        description="Le temps « l'une après l'autre », s'il vaut d'être comparé ; nul sinon."
    )
    finish_at: datetime = Field(
        description="L'heure de fin si la cuisine commence maintenant, à l'heure du serveur."
    )
    cooks: list[PlanCook]
    steps: list[PlanStep] = Field(description="Par début, puis par cuisinier.")
    phrases: list[Phrase] = Field(
        description="Ce que le plan a gagné, trois au plus ; l'écran compose le texte."
    )
    bottleneck: PlanBottleneck | None
    bounds: PlanBounds


class CookingPlan(Sortie):
    """Le plan courant d'une session tel que le calcul l'a posé : corriger une recette n'y change rien."""

    version: str = Field(description="L'empreinte des entrées du plan, aussi rendue en `ETag`.")
    plan: PlanTimeline | None = Field(description="Nul quand aucun plan ne tient le menu.")
    no_plan_reason: Literal["proved_impossible", "not_found"] | None = Field(
        description=(
            "Sans plan : `proved_impossible` (aucun plan n'existe) ou `not_found` (aucun trouvé dans le "
            "budget d'essais) ; l'écran dit la même chose dans les deux cas."
        )
    )
    exits: list[PlanExit] = Field(
        description=(
            "Sans plan, les issues que la session peut prendre : un cuisinier de plus (moins de quatre), "
            "5 minutes d'écart entre deux étapes enchaînées ; vide avec un plan."
        )
    )


class SessionStart(Entree):
    plan_version: str = Field(
        pattern=r"^[0-9a-f]{32}$", description="La version du plan lu, que la cuisine va suivre."
    )


class StartedSession(Sortie):
    """La session en cuisine, ou plus loin quand un autre téléphone l'a lancée d'abord."""

    id: UUID
    version: int = Field(description='La version de la session, à rendre dans `If-Match: "v<version>"`.')
    state: Literal["cooking", "paused", "to_store", "stored", "stopped"]
    started_at: datetime = Field(description="L'heure du serveur à « C'est parti ! ».")
