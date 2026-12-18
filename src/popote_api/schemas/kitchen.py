"""La cuisine d'un cuisinier (spec § 11.1, § 11.2, K11) : sa carte, la suite, les autres, les minuteurs.

Tout est calculé par le serveur ; l'écran n'en dérive rien. Des codes et le texte des recettes tel quel.
"""

from datetime import datetime, timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.gestures import MAX_OFFLINE
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.plans import StepLabelCode
from popote_api.schemas.rangement import PantryAnswer, PantryCard
from popote_api.schemas.recipes import WRITTEN_NAME, LineFood
from popote_api.schemas.shopping_list import Quantity


class CardIngredient(Sortie):
    recipe_id: UUID
    text: str = Field(description="La ligne de la recette copiée à « C'est parti ! », brute : à afficher.")
    name: str = Field(description=WRITTEN_NAME)
    quantity: float | None = Field(
        description="Aux parts de la session, arrondie au centième ; nulle si la ligne n'en dit pas."
    )
    unit: str | None
    food: LineFood | None = Field(description="L'aliment reconnu sûrement ; nul sinon.")


class Card(Sortie):
    step_id: str
    nature: Literal["hands", "watch", "alone"]
    label_code: StepLabelCode | None = Field(
        description="Une étape que le plan ajoute ; nul pour une étape de recette."
    )
    text: str | None = Field(
        description="Le texte de la recette copié à « C'est parti ! », brut : à afficher, jamais interprété."
    )
    duration_min: int
    appliance: str | None
    temperature: int | None = Field(description="En degrés Celsius.")
    recipe_ids: list[UUID] = Field(description="Ses recettes : plusieurs pour une étape fusionnée.")
    ingredients: list[CardIngredient] = Field(
        description="Le dos de la carte : les lignes que l'étape demande, recette par recette, dans l'ordre "
        "de la recette ; vide pour une étape que le plan ajoute ou que la recette ne lie à aucune ligne."
    )
    passable: bool = Field(description="« Passer » est permis : aucune étape à faire ne l'attend.")


class CurrentCard(Card):
    given_at: datetime = Field(
        description="L'heure où elle a été donnée : la fin de la dernière étape du cuisinier ou de ce "
        "qu'elle attend."
    )


class CardAhead(Card):
    not_before: datetime | None = Field(
        description="Au plus tôt, la fin de ce qu'elle attend sans le cuisinier : un minuteur en cours, ou "
        "une étape qui se fera seule derrière un minuteur, comptée sur toute sa durée ; nul sans minuteur."
    )
    after_done_min: int | None = Field(
        description="Les minutes au moins entre le « Fait » de la carte en cours et elle, quand ce qu'elle "
        "attend se fait seul après ce « Fait » ; nul sinon. Hors ligne, l'écran en tire l'heure de son "
        "« Fait »."
    )


class Awaited(Sortie):
    step_id: str
    ready_in_min: int | None = Field(
        description="Les minutes avant la fin de son minuteur, 0 s'il sonne ; nul sans minuteur en cours."
    )


class Progress(Sortie):
    done: int = Field(description="Les étapes faites ; une étape passée reste à finir.")
    total: int = Field(description="Les étapes du plan, sans celles d'une recette retirée.")


class OtherCookCard(Sortie):
    step_id: str
    label_code: StepLabelCode | None
    text: str | None


class OtherCook(Sortie):
    cook_id: UUID
    person_id: UUID | None = Field(description="Le membre ; nul pour un cuisinier sans compte.")
    display_name: str | None = Field(
        description="Le prénom d'un cuisinier sans compte, rendu seulement à qui l'a ajouté ; nul sinon."
    )
    name: str | None = Field(
        description="Le prénom d'un cuisinier sans compte, pour tout le foyer ; nul pour un membre."
    )
    current: OtherCookCard | None = Field(description="Sa carte en cours ; nulle s'il attend.")


class HandsFreeListener(Sortie):
    person_id: UUID = Field(
        description="Le membre qui écoute, à nommer : « … écoute déjà sur son téléphone ».",
    )
    mine: bool = Field(description="Vrai si c'est cet appareil, la session de connexion de la requête.")


class WaitingRecipe(Sortie):
    recipe_id: UUID
    removable: bool = Field(
        description=(
            "Vrai si aucune de ses étapes n'est commencée : « Je l'enlève » la retire "
            "(`DELETE …/recipes/{recipe_id}`) ; sinon, seul le retour de l'appareil la débloque."
        )
    )


class ApplianceOut(Sortie):
    appliance: str
    out_since: datetime = Field(description="L'heure de « Le four est pris ».")
    waiting_recipes: list[WaitingRecipe] = Field(
        description=(
            "Les recettes dont une étape à faire l'attend, dans l'ordre du menu : « Sans le four, le poulet "
            "attend. » Un plat déjà dans l'appareil n'y est pas."
        )
    )


class HandsFreeTaken(Sortie):
    outcome: Literal["taken", "renewed"] = Field(
        description="`taken` : l'écoute était libre ; `renewed` : cet appareil la tenait déjà."
    )
    expires_at: datetime = Field(description="La fin du bail : à reprendre avant, toutes les 20 s.")


class HandsFreeReleased(Sortie):
    outcome: Literal["released", "already_done"] = Field(
        description="`already_done` : cet appareil n'écoutait pas, ou plus."
    )


class OtherTodo(OtherCookCard):
    cook_id: UUID = Field(description="Le cuisinier qui l'a dans sa file.")


class KitchenTimer(Sortie):
    id: UUID
    step_id: str | None = Field(description="Son étape ; nul pour un minuteur à la demande.")
    ends_at: datetime
    label_code: str | None
    appliance: str | None
    recipe_ids: list[UUID]
    state: Literal["running", "ringing"] = Field(
        description="`ringing` dès `ends_at` passé, jusqu'à « Sorti »."
    )


class DurationProposal(Sortie):
    recipe_id: UUID
    step_rank: int = Field(description="Le rang de l'étape dans la recette écrite.")
    new_minutes: int = Field(description="La durée proposée pour la prochaine fois, aux parts écrites.")


class CookingEnd(Sortie):
    real_min: int = Field(
        description=(
            "La durée réelle, sans les pauses, du départ à la dernière étape finie ou à « Terminer quand "
            "même »."
        )
    )
    planned_min: int = Field(description="La durée que le plan courant prévoyait.")
    delta_min: int = Field(description="L'écart au plan : positif si la cuisine a duré plus longtemps.")
    proposals: list[DurationProposal] = Field(
        description=(
            "Les cuissons que le foyer a rallongées (« + 5 min ») à ses trois dernières sessions qui les ont "
            "faites, dans l'ordre du menu : « Les lasagnes : 25 min au four la prochaine fois ? ». Rien ne "
            "change sans réponse (`POST …/duration-proposals`)."
        )
    )


class StepLeft(OtherCookCard):
    recipe_ids: list[UUID]


class ForcedFinishOffer(Sortie):
    steps: list[StepLeft] = Field(
        description="Les étapes non finies, passées comprises, dans l'ordre du plan."
    )
    recipe_ids: list[UUID] = Field(
        description="Les recettes encore au menu qu'elles touchent, dans l'ordre du menu : « il est cuit ? »."
    )


class CookingKitchen(Sortie):
    session_state: Literal[
        "menu", "shopping", "ready", "cooking", "paused", "to_store", "stored", "stopped", "cancelled"
    ]
    my_cook_id: UUID | None = Field(
        description=(
            "Le cuisinier lu, celui de la personne ou `cook_id`, à nommer dans « Je m'en vais » "
            "(`POST …/cooks/{cook_id}/departures`) ; nul hors de l'équipage ou une fois parti."
        )
    )
    my_absent_cook_id: UUID | None = Field(
        description=(
            "Le même cuisinier quand il n'est pas en cuisine, parti ou décoché au départ ; nul sinon, aussi "
            "hors de l'équipage. Au plus un de `my_cook_id` et `my_absent_cook_id` n'est pas nul. Sans "
            "`my_cook_id`, « Je suis là ! » se dit par `POST …/arrivals`, qui fait aussi entrer un membre du "
            "foyer laissé hors de l'équipage."
        )
    )
    hands_free: HandsFreeListener | None = Field(
        description="L'appareil qui écoute en mains libres (`POST …/hands-free`) ; nul si aucun n'écoute."
    )
    appliances_out: list[ApplianceOut] = Field(
        description=(
            "Les appareils pris en cuisine (« Le four est pris »), le premier pris d'abord, à rendre par "
            "`POST …/appliance-returns` ; vide hors de la cuisson et de la pause."
        )
    )
    current: CurrentCard | None = Field(
        description="La carte en cours ; nulle quand rien n'est prêt pour lui, ou qu'il n'est pas en cuisine."
    )
    waiting_for: list[Awaited] = Field(
        description="Sans carte en cours : ce que sa prochaine étape attend encore, dans l'ordre du plan."
    )
    ahead: list[CardAhead] = Field(
        description=(
            "Ses six cartes suivantes au plus, dans l'ordre où elles viendront s'il enchaîne ses « Fait » : "
            "une étape qui attend celle d'un autre cuisinier, pas encore faite, n'y est pas, ni ce qui la "
            "suit. Vide s'il n'est pas en cuisine."
        )
    )
    progress: Progress
    finish_at: datetime | None = Field(
        description="La fin prévue, décalée des pauses ; nulle avant « C'est parti ! »."
    )
    replanning: bool = Field(
        description="Vrai tant qu'un recalcul du plan attend ou tourne : `finish_at` et les étapes sont alors"
        " celles du plan d'avant, la nouvelle fin arrive à une lecture suivante."
    )
    others: list[OtherCook] = Field(description="Les autres cuisiniers présents, dans l'ordre de l'équipage.")
    others_todo: list[OtherTodo] = Field(
        description="Les étapes des autres déjà faisables, sauf leur carte en cours, dans l'ordre du plan."
    )
    timers: list[KitchenTimer] = Field(description="Les minuteurs en cours, le premier à finir d'abord.")
    without_food_ids: list[UUID] = Field(
        description=(
            "Les aliments dont la session fait sans (« On fait sans » d'un aliment pas trouvé aux courses). "
            "Le dos d'une carte sans ligne liée montre la fiche de la recette, qui les compte encore : "
            "l'écran les en retire."
        )
    )
    finished: CookingEnd | None = Field(
        description="« C'est cuit ! » : le bilan, une fois la dernière étape finie ; nul avant."
    )
    forced_finish: ForcedFinishOffer | None = Field(
        description=(
            "« Terminer quand même » : offert quand il reste des étapes non finies et que plus aucune n'est "
            "en cours, ni carte d'un cuisinier ni plat au four ; nul sinon."
        )
    )
    undoable_dones: list[UUID] = Field(
        description=(
            "Les clés des « Fait » de la personne qu'« Annuler » réussirait encore "
            "(`POST …/gesture-cancellations`) : ni une étape qui en dépend finie, ni donnée à un cuisinier. "
            "Vide hors de la cuisson."
        )
    )
    server_now: datetime = Field(description="L'heure du serveur, pour décompter les minuteurs.")
    sync_token: str | None = Field(
        description=(
            "Le jeton de synchro : il signe `server_now` pour cette personne et cette session. Un geste fait "
            "sans réseau le renvoie avec le temps écoulé depuis (`elapsed_ms`). Nul si le serveur n'a pas de "
            "clé de synchro : les gestes hors ligne sont alors refusés."
        )
    )


class _Gesture(Entree):
    key: UUID = Field(
        description="L'identifiant du geste, créé par l'écran ; renvoyé tel quel pour le rejouer."
    )
    sync_token: str | None = Field(
        default=None,
        max_length=300,
        description=(
            "Hors ligne : le `sync_token` de la dernière cuisine lue. Avec `elapsed_ms`, ou aucun des deux."
        ),
    )
    elapsed_ms: int | None = Field(
        default=None,
        ge=0,
        le=MAX_OFFLINE // timedelta(milliseconds=1),
        description=(
            "Hors ligne : les millisecondes écoulées entre la lecture du jeton et l'appui, mesurées par "
            "l'horloge monotone de l'appareil, jamais par son heure. Avec `sync_token`, ou aucun des deux."
        ),
    )

    @model_validator(mode="after")
    def _offline_goes_whole(self) -> Self:
        if (self.sync_token is None) != (self.elapsed_ms is None):
            raise ValueError("sync_token et elapsed_ms vont ensemble.")
        return self


class StepGesture(_Gesture):
    kind: Literal["done", "skip"] = Field(
        description="« Fait » sur la carte en cours ; « Passer » remet à plus tard une étape du cuisinier."
    )
    target_id: str = Field(min_length=1, max_length=200, description="L'étape.")
    cook_id: UUID | None = Field(
        default=None, description="Un cuisinier sans compte ajouté par la personne ; nul pour elle-même."
    )


class TimerGesture(_Gesture):
    kind: Literal["out", "plus5"] = Field(
        description="« Sorti » arrête le minuteur et finit son étape ; « + 5 min » le rallonge."
    )
    target_id: UUID = Field(description="Le minuteur, de `timers`.")


class PauseGesture(_Gesture):
    kind: Literal["pause"] = Field(description="« Pause » : la session s'arrête pour tout le monde.")


Gesture = Annotated[StepGesture | TimerGesture | PauseGesture, Field(discriminator="kind")]


class StepDone(Sortie):
    kind: Literal["done"]
    step_id: str
    done_at: datetime = Field(
        description="L'heure du serveur au geste ; hors ligne, l'heure de l'appui recalculée du jeton."
    )
    finished: CookingEnd | None = Field(
        default=None, description="Le bilan, si ce « Fait » a fini la dernière étape (« C'est cuit ! »)."
    )


class TimerOut(Sortie):
    kind: Literal["out"]
    timer_id: UUID
    outcome: Literal["applied", "already_done"] = Field(
        description="`already_done` : le minuteur était déjà arrêté, le geste est sans effet."
    )
    step_id: str | None = Field(description="L'étape finie avec lui ; nulle pour un minuteur à la demande.")
    done_at: datetime | None = Field(
        description="La fin de l'étape : l'heure du serveur au geste (hors ligne, celle de l'appui), ou la "
        "fin du minuteur d'une étape qui se fait seule et qu'il a déjà finie."
    )
    finished: CookingEnd | None = Field(
        description="Le bilan, si ce « Sorti » a fini la dernière étape (« C'est cuit ! »)."
    )


class TimerExtended(Sortie):
    kind: Literal["plus5"]
    timer_id: UUID
    outcome: Literal["applied", "already_done"] = Field(
        description=(
            "`already_done` : le minuteur était déjà arrêté ou son étape finie, ou une autre personne "
            "vient de le rallonger (moins de 10 s avant ou après) ; rien n'est rallongé."
        )
    )
    ends_at: datetime | None = Field(
        description="La fin du minuteur : la nouvelle, ou celle de l'autre rallongement ; nulle sinon."
    )


class StepSkipped(Sortie):
    kind: Literal["skip"]
    step_id: str


class SessionPaused(Sortie):
    kind: Literal["pause"]
    outcome: Literal["applied", "already_done"] = Field(
        description="`already_done` : la session était déjà en pause, le geste est sans effet."
    )
    paused_at: datetime = Field(description="Le début de la pause en cours.")


GestureAcknowledgement = Annotated[
    StepDone | StepSkipped | TimerOut | TimerExtended | SessionPaused, Field(discriminator="kind")
]


class CustomTimer(Entree):
    id: UUID = Field(
        description="L'identifiant du minuteur, créé par l'écran ; renvoyé tel quel pour le rejouer."
    )
    minutes: int = Field(ge=1, le=600)
    label_code: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z_]{0,39}$",
        description="Un code de libellé choisi par l'écran (« eggs ») ; nul sans libellé.",
    )


class CustomTimerStarted(Sortie):
    id: UUID
    minutes: int
    label_code: str | None
    started_at: datetime = Field(description="L'heure du serveur au lancement.")
    ends_at: datetime


class GestureCancellation(Entree):
    key: UUID = Field(description="La clé du « Fait » à annuler.")


class GestureCancelled(Sortie):
    step_id: str = Field(description="L'étape redevenue à faire.")
    cancelled_at: datetime = Field(description="L'heure du serveur à l'annulation.")


class StepClaim(Entree):
    cook_id: UUID | None = Field(
        default=None, description="Un cuisinier sans compte ajouté par la personne ; nul pour elle-même."
    )
    helped_cook_id: UUID = Field(description="Le cuisinier qui a l'étape dans sa file.")


class StepClaimed(Sortie):
    step_id: str = Field(description="L'étape, désormais au cuisinier.")


class ForcedFinish(Entree):
    cooked: dict[UUID, bool] = Field(
        max_length=8,
        description=(
            "Pour chaque recette de `forced_finish.recipe_ids`, ni plus ni moins : est-elle cuite ? Le menu "
            "en a 8 au plus."
        ),
    )


class SessionEnded(Sortie):
    state: Literal["to_store", "stopped"] = Field(
        description="`to_store` si une recette est cuite, `stopped` si aucune ne l'est."
    )
    finished: CookingEnd | None = Field(
        description="Le bilan d'une session cuite ; nul pour une session arrêtée."
    )


class StopQuestion(Sortie):
    recipe_id: UUID
    started: bool = Field(
        description="Commencée : une de ses étapes est finie, en cours, ou au four. Pas cuite, elle montre "
        "la carte du placard ; pas commencée, elle laisse ses ingrédients au placard."
    )


class StopPreview(Sortie):
    recipes: list[StopQuestion] = Field(
        description="Les recettes pas finies, dans l'ordre du menu : « il est cuit ? »."
    )
    pantry: PantryCard = Field(
        description="Ce que les recettes commencées parmi `not_cooked` ont pris au placard, retiré à l'arrêt."
    )


class SessionStop(PantryAnswer):
    cooked: dict[UUID, bool] = Field(
        max_length=8,
        description=(
            "Pour chaque recette de `recipes`, ni plus ni moins : est-elle cuite ? Le menu en a 8 au plus."
        ),
    )


class SessionResumed(Sortie):
    state: Literal["cooking", "to_store"] = Field(
        description="`to_store` si la dernière étape a fini pendant la pause : la cuisine est finie."
    )
    finished: CookingEnd | None = Field(description="Le bilan, si la cuisine est finie (« C'est cuit ! »).")


class CookPresence(Sortie):
    cook_id: UUID
    present: bool = Field(description="Le cuisinier est en cuisine : le plan compte avec lui.")
    outcome: Literal["applied", "already_done"] = Field(
        description="`already_done` : le cuisinier était déjà parti, ou déjà là ; rien n'a changé."
    )
    state: Literal["cooking", "paused"] = Field(
        description="`paused` si personne ne reste en cuisine : le dernier départ met la session en pause."
    )


class ApplianceOutage(Entree):
    appliance: str = Field(min_length=1, max_length=40, description="Le code d'un appareil de la session.")


class ApplianceDown(Sortie):
    appliance: str
    outcome: Literal["applied", "already_done"] = Field(
        description="`already_done` : l'appareil était déjà indisponible ; rien n'a changé."
    )


class ApplianceBack(Sortie):
    appliance: str
    outcome: Literal["applied", "already_done"] = Field(
        description="`already_done` : l'appareil était déjà là ; rien n'a changé."
    )


class FailedStep(Entree):
    key: UUID = Field(
        description="L'identifiant du geste, créé par l'écran ; renvoyé tel quel pour le rejouer."
    )
    kind: Literal["failed"] = Field(description="« Raté » : l'étape est à refaire, ou son plat à laisser.")
    step_id: str = Field(min_length=1, max_length=200, description="L'étape ratée, commencée.")
    choice: Literal["redo", "drop"] = Field(
        description="`redo` : la refaire ; `drop` : laisser tomber ses recettes, qui ne seront pas dressées."
    )


class StepFailed(Sortie):
    step_id: str
    choice: Literal["redo", "drop"]
    redo: list[StepLeft] = Field(
        description=(
            "`redo` : l'étape ratée, puis celles qui en dépendent et étaient finies, en main ou au minuteur, "
            "toutes à refaire, dans l'ordre du plan. Vide pour `drop`."
        )
    )
    dropped_recipe_ids: list[UUID] = Field(
        description="`drop` : les recettes retirées du menu, dans l'ordre du menu. Vide pour `redo`."
    )
    state: Literal["cooking", "to_store", "stopped"] = Field(
        description=(
            "`to_store` si plus rien ne reste à faire pour les recettes gardées ; `stopped` si aucune "
            "ne reste."
        )
    )
    finished: CookingEnd | None = Field(description="Le bilan, si la cuisine est finie (« C'est cuit ! »).")


class MissingIngredient(Entree):
    key: UUID = Field(
        description="L'identifiant du geste, créé par l'écran ; renvoyé tel quel pour le rejouer."
    )
    kind: Literal["missing_ingredient"] = Field(description="« Il me manque un ingrédient ».")
    step_id: str = Field(min_length=1, max_length=200, description="L'étape qui demande l'ingrédient.")
    food_id: UUID = Field(description="L'aliment qui manque : celui de la recette, ou son remplaçant noté.")
    choice: Literal["replace", "without", "drop_recipe"] | None = Field(
        default=None,
        description=(
            "Absent : ce qu'on peut faire. `replace` : prendre le remplaçant proposé ; `without` : continuer "
            "sans ; `drop_recipe` : retirer les recettes qui le demandent."
        ),
    )
    replacement_food_id: UUID | None = Field(
        default=None, description="Pour `replace` seulement : le remplaçant que la question a proposé."
    )

    @model_validator(mode="after")
    def _replace_names_its_food(self) -> Self:
        if (self.choice == "replace") != (self.replacement_food_id is not None):
            raise ValueError("replacement_food_id va avec choice replace, et seulement avec lui")
        return self


class IngredientReplacement(Sortie):
    food_id: UUID = Field(description="À rendre en `replacement_food_id` avec `choice: replace`.")
    name: str = Field(description="Son nom courant, comme aux courses : « Oignon surgelé ».")
    quantities: list[Quantity] = Field(
        description="Ce que les recettes en demanderont, en g, cl puis pièces : autant que l'aliment "
        "manquant, une pièce ou un contenant entamé compté entier."
    )


class IngredientMissing(Sortie):
    outcome: Literal["options", "noted", "replaced", "without", "recipe_dropped"] = Field(
        description=(
            "`options` : la réponse à la question, rien n'a changé ; `noted` : rien n'est possible, le "
            "manque est noté et la cuisine continue ; `replaced`, `without`, `recipe_dropped` : le choix "
            "est fait."
        )
    )
    step_id: str
    food_id: UUID
    replacement: IngredientReplacement | None = Field(
        description="Le voisin sûr de l'aliment, qui respecte les allergies dites du foyer et son régime "
        "végétarien, avec sa quantité (sec pour cuit, au rendement de cuisson) ; nul s'il n'y en a pas."
    )
    allergies_known: bool = Field(
        description="Faux : le foyer n'a pas dit ses allergies, le remplaçant ne les a pas vérifiées."
    )
    can_continue_without: bool = Field(
        description="L'aliment est mineur (moins de 5 % du poids) dans chaque recette qui le compte."
    )
    can_drop_recipe: bool = Field(
        description="Aucune étape de ses recettes n'est finie, au minuteur, ou en main ailleurs que sur "
        "cette étape."
    )
    recipe_ids: list[UUID] = Field(
        description="Les recettes gardées qui demandent l'aliment, dans l'ordre du menu ; retirées pour "
        "`recipe_dropped`."
    )
    state: Literal["cooking", "to_store", "stopped"] = Field(
        description=(
            "Après `recipe_dropped` : `to_store` si plus rien ne reste à faire pour les recettes gardées, "
            "`stopped` si aucune ne reste."
        )
    )
    finished: CookingEnd | None = Field(description="Le bilan, si la cuisine est finie (« C'est cuit ! »).")


CookingProblem = Annotated[FailedStep | MissingIngredient, Field(discriminator="kind")]


class DurationDecisionRequest(Entree):
    recipe_id: UUID
    step_rank: int = Field(
        ge=0, le=2_147_483_647, description="Le rang de l'étape proposée dans la recette écrite."
    )
    accept: bool = Field(description="« Oui » : la nouvelle durée ; « Non » : rien ne change.")


class DurationDecision(Sortie):
    recipe_id: UUID
    step_rank: int
    accepted: bool = Field(description="La réponse gardée : la première, si une autre l'a devancée.")
    minutes: int = Field(description="La durée que le prochain plan lira pour l'étape, aux parts écrites.")
    outcome: Literal["applied", "already_done"] = Field(
        description="`already_done` : le foyer avait déjà répondu depuis la fin de cette session."
    )


class ThumbRequest(Entree):
    recipe_id: UUID
    kind: Literal["up", "down"]
    reason: Literal["never", "not_now"] | None = Field(
        default=None,
        description="Pour un pouce baissé seulement : « Plus jamais » ou « juste pas tout de suite ».",
    )

    @model_validator(mode="after")
    def _down_says_why(self) -> Self:
        if (self.kind == "down") != (self.reason is not None):
            raise ValueError("Un pouce baissé dit pourquoi ; un pouce levé, non.")
        return self


class ThumbGiven(Sortie):
    recipe_id: UUID
    preference: Literal["like", "never"] | None = Field(
        description="La préférence du foyer pour la recette après le pouce : nulle s'il n'en a pas."
    )
