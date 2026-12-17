"""`/api/v1/assistant` et `/api/v1/threads` : le réglage de modèle du foyer et les services où ses données
peuvent partir (plan socle 0.5 IA, § 11 et § 13), les écrans que l'assistant ouvre et les fils de la personne
(I9a), un tour de l'assistant (I9b), la validation ou la correction d'un bloc (I13b), les faits que
l'assistant retient (I11d), « Ce n'est pas ça » (I14c), la dictée et la voix (socle 0.6, J1 et J2), la lecture
d'une étiquette (J7). Tout ce qui est dit d'un fournisseur vient de `llm-config.yaml`."""

from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, Final, Literal, Self, get_args
from uuid import UUID

from pydantic import Field, TypeAdapter, model_validator

from popote_api.domain.moment import Repas, RepasSaisi
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.formats import Montant
from popote_api.ia.blocs import (
    MAX_KCAL,
    MAX_LINES,
    MAX_PROTEIN_G,
    MAX_QUANTITY,
    DeclaredCharges,
    MealRecap,
    Unit,
)
from popote_api.ia.charge import DataCategory
from popote_api.ia.faits import Category, FactContent, Scope, Value
from popote_api.ia.gabarits_argent import MoneyContent, MoneyKind
from popote_api.ia.gabarits_reglage import SettingContent
from popote_api.ia.llm_config import PresetName
from popote_api.ia.outils.ecrans_ids import ScreenId
from popote_api.ia.suivi import Cause
from popote_api.ia.trace import LimitCause
from popote_api.schemas.aliments import Base
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_avances import Avance
from popote_api.schemas.repas import MealEntryNoted

LINK_DESCRIPTION = "Le maillon, `palier/modèle` (`gemini_payant/gemini-4-hydrogen`)."


class ModelOption(Sortie):
    id: str = Field(description=LINK_DESCRIPTION)
    label: str = Field(description="Le fournisseur et le modèle, à montrer tels quels.")
    where: str = Field(description="Où il tourne (« États-Unis », « n’importe quel pays »).")
    kept: str = Field(description="Ce que le fournisseur garde des données, et combien de temps.")
    may_train: bool = Field(description="Vrai quand il peut s'en servir pour entraîner ses modèles.")
    human_review: bool = Field(description="Vrai quand une personne peut les relire.")
    cost_hint_month: Montant | None = Field(
        description="Un mois d'usage fort de la tâche servi par ce modèle, au centime supérieur ; absent "
        "quand la tâche n'a pas d'estimation."
    )
    free_per_day: int | None = Field(
        description="Gratuit jusqu'à ce nombre d'appels par jour ; absent sinon."
    )
    level: Literal["normal", "reduced"] = Field(
        description="`reduced` : le mode réduit (des réponses plus courtes, sans les outils)."
    )


class TaskSetting(Sortie):
    task: str
    preset: PresetName = Field(description="Le préréglage du foyer.")
    first: str | None = Field(
        description="Le modèle passé en tête : le choix du foyer, sinon celui du préréglage ; absent quand "
        "la tâche suit l'ordre de sa chaîne. La chaîne de repli ne change pas."
    )
    options: list[ModelOption] = Field(
        description="Les modèles que la tâche peut mettre en tête : admis par son évaluation, appelés sans "
        "attendre, d'un fournisseur ouvert ; une tâche d'exactitude n'a pas le mode réduit."
    )


class PresetOffer(Sortie):
    id: PresetName
    cost_hint_month: Montant = Field(description="Un mois d'usage fort du foyer sous ce préréglage.")
    available: bool = Field(
        description="Faux quand son coût dépasse le plafond d'un foyer que fixe l'instance : il ne se "
        "choisit pas."
    )


class ModelSettings(Sortie):
    """Le réglage de modèle du foyer : son préréglage, ceux qu'il peut choisir, et tâche par tâche le modèle
    en tête. Seules les tâches qui ont au moins un modèle à proposer sont listées."""

    preset: PresetName
    presets: list[PresetOffer]
    tasks: list[TaskSetting]


class ChosenFirst(Entree):
    first: str | None = Field(
        max_length=160,
        description=f"{LINK_DESCRIPTION} `null` : la tâche reprend le modèle de son préréglage.",
    )


class ChosenPreset(Entree):
    preset: PresetName


class DataService(Sortie):
    name: str
    location: str = Field(description="Où il tourne.")
    kept: str = Field(description="Ce qu'il garde des données, et combien de temps.")
    may_train: bool = Field(description="Vrai quand il peut s'en servir pour entraîner ses modèles.")
    human_review: bool = Field(description="Vrai quand une personne peut les relire.")
    used_for: list[str] = Field(description="Les tâches de l'assistant qui peuvent lui envoyer des données.")


class DataServices(Sortie):
    services: list[DataService]


class SentToProvider(Sortie):
    data: list[DataCategory] = Field(description="Les données de l'appli qui peuvent partir au fournisseur.")
    free_text: Literal[True] = Field(
        description="Toute phrase écrite ou dite à Popote part au fournisseur, les prénoms du foyer masqués."
    )
    never: list[DataCategory] = Field(
        description=(
            "Ce qui ne part jamais : le pare-feu de charge refuse tout appel qui porte un prénom ou une "
            "adresse ; le reste, aucune donnée envoyée ne le porte."
        )
    )


class PopoteKnows(Sortie):
    read_in_app: list[DataCategory] = Field(description="Ce que Popote lit dans l'appli pour répondre.")
    sent_to_provider: SentToProvider
    services: list[DataService] = Field(description="Les mêmes que `GET /assistant/services`.")


class ScreenOffer(Sortie):
    id: ScreenId = Field(description="Le chemin de l'écran dans le front ; `$nom` : rempli par `params`.")
    title: str
    params: dict[str, str | int] = Field(
        description="Les paramètres déjà connus : l'autre membre pour un segment `$id`."
    )


class Screens(Sortie):
    screens: list[ScreenOffer] = Field(description="Dans l'ordre du catalogue.")


Percent = Annotated[int, Field(ge=0, le=100)]


class AssistantLimit(Sortie):
    """La limite de l'assistant du foyer (P9) : la même pour ses deux membres, lue de `public.ia_limite()`."""

    available: bool = Field(description="Popote peut répondre : `mode` n'est pas `rest`.")
    mode: Literal["normal", "reduced", "rest"] = Field(
        description="`reduced` : seuls des maillons sous le niveau de la tâche peuvent répondre."
    )
    cause: LimitCause | None = Field(
        description="Ce qui écarte le premier maillon fermé ; `null` en mode `normal`."
    )
    back_at: datetime | None = Field(
        description="Le plus proche retour : au niveau de la tâche en `reduced`, à une réponse en `rest`. "
        "`null` si aucune heure n'est connue (coupé, retiré)."
    )
    remaining_day_pct: Percent | None = Field(description="Le reste du plafond payant du jour, arrondi bas.")
    remaining_month_pct: Percent | None = Field(
        description="Le reste du plafond du foyer du mois, arrondi bas."
    )
    day_back_at: datetime | None = Field(description="La fin du jour payant : le prochain 6 h de Paris.")
    month_back_at: datetime | None = Field(
        description="La fin du mois payant : le 1er du mois suivant à 6 h."
    )
    warn_below_pct: Percent | None = Field(description="Sous ce reste, l'écran prévient ; `null` : jamais.")


class UsageToday(Sortie):
    remaining: Percent = Field(description="Ce qui reste du jour payant du foyer, arrondi bas.")
    unit: Literal["percent"]
    resets_at: datetime = Field(description="Le prochain 6 h de Paris.")


class UsageMonth(Sortie):
    remaining: Percent = Field(description="Ce qui reste du mois payant du foyer, arrondi bas.")
    unit: Literal["percent"]
    resets_on: date = Field(description="Le 1er du mois suivant, en jour de Paris.")


class PopoteUsage(Sortie):
    """Le compteur de « Popote et moi » (R7) : la limite du foyer (P9) telle que l'écran la montre."""

    today: UsageToday | None = Field(description="`null` : la base n'a pas pu compter.")
    month: UsageMonth | None = Field(description="`null` : la base n'a pas pu compter.")
    blocking: Literal["today", "month"] | None = Field(
        description="La limite atteinte qui fait taire Popote ; `null` tant qu'un maillon répond encore, "
        "ou quand elle se tait pour une autre raison (coupée, panne). Le plafond de toute l'instance repart "
        "avec le mois : il se lit `month`."
    )
    warn_threshold: Percent | None = Field(
        description="Sous ce reste, la jauge passe au jaune ; `null` : jamais."
    )


class CreatedThread(Sortie):
    id: UUID


class ThreadSummary(Sortie):
    id: UUID
    last_activity_at: datetime
    expires_at: datetime = Field(description="Un fil s'efface 30 jours après son dernier tour.")
    has_pending_block: bool = Field(description="Un bloc attend une validation de la personne.")


class Segment(Sortie):
    t: Literal["txt", "gras"]
    v: str = Field(description="Du texte inerte : jamais du HTML, un lien ou une image.")


class BlockRef(Sortie):
    id: UUID
    version: int


class GoAction(Sortie):
    type: Literal["go"]
    screen: str = Field(description="Le chemin de l'écran dans le front, ses `$nom` remplis par `params`.")
    title: str
    params: dict[str, str | int]


class AskAction(Sortie):
    type: Literal["ask"]
    question: str
    choices: list[GoAction] = Field(description="Deux écrans au plus, le plus probable d'abord.")


Action = Annotated[GoAction | AskAction, Field(discriminator="type")]


class ThreadMessage(Sortie):
    role: Literal["person", "assistant"]
    at: datetime
    segments: list[Segment]
    block_ref: BlockRef | None = Field(description="Le bloc que le message a posé, à sa version d'alors.")
    turn_id: UUID | None = Field(
        description="Le tour dont le message est la réponse : celui que « Ce n'est pas ça » envoie "
        "(`POST /assistant/retours`). Nul pour un message de la personne, pour la conclusion d'un bloc, qui "
        "n'est pas un tour, et pour une réponse gardée avant ce champ."
    )
    action: Action | None = Field(description="Le bouton de la réponse, comme au tour.")

    @classmethod
    def kept(cls, message: Mapping[str, Any]) -> Self:
        """Un message gardé dans l'état du fil, sans ce que le contrat ne nomme pas. Un message gardé avant
        que l'état ne garde son tour ou son bouton n'a pas la clé : il se relit sans."""
        return cls.model_validate({"turn_id": None, "action": None} | dict(message))


BlockState = Literal["pending", "validated", "abandoned", "expired"]
_BLOCK_STATES: Final[Mapping[str, BlockState]] = {
    "attente": "pending",
    "valide": "validated",
    "abandonne": "abandoned",
    "expire": "expired",
}
RecomposeReason = Literal[
    "moment_change",
    "repas_change",
    "part_plus_disponible",
    "aucun_plat_prevu",
    "part_non_eligible",
    "repas_deja_note",
    "reglage_change",
    "couleur_prise",
]


class _Block(Sortie):
    id: UUID
    version: int = Field(description="À rendre avec la validation : une version dépassée est refusée.")
    day: date = Field(description="Le jour du bloc (Paris) : il échoit à minuit.")
    expires_at: datetime
    state: BlockState = Field(description="`expired` : minuit de son jour est passé, il est à refaire.")
    can_validate: bool = Field(description="Faux s'il manque une donnée au bloc ou s'il est à recomposer.")
    recompose_reason: RecomposeReason | None = Field(
        description="Le repas ou le réglage a changé depuis le bloc, ou sa couleur vient d'être prise : le "
        "serveur le recompose, sans modèle, et le bloc ne se valide pas d'ici là. `null` sinon."
    )


class RecapBlock(_Block):
    kind: Literal["recapitulatif"]
    content: MealRecap


class FactBlock(_Block):
    kind: Literal["fait"]
    content: FactContent


class ChargesBlock(_Block):
    kind: Literal["charges"]
    content: DeclaredCharges


class SettingBlock(_Block):
    kind: Literal["reglage"]
    content: SettingContent


class ExpenseBlock(_Block):
    """Une dépense d'un poste, en liquide ou non : « Valider » la retire du virement, « rembourser » la fait
    rendre par le joint."""

    kind: Literal["depense"]
    content: MoneyContent


class AdvanceBlock(_Block):
    """Des charges à deux payées d'un compte personnel ; les mêmes deux gestes que la dépense."""

    kind: Literal["avance"]
    content: MoneyContent


# Les genres qu'un tour compose : `navigation` passe par la réponse du tour (`action`), et le plan voisin
# ajoutera `dosage` avec ce qui le produit.
AnyBlock = RecapBlock | FactBlock | ChargesBlock | SettingBlock | ExpenseBlock | AdvanceBlock
Block = Annotated[AnyBlock, Field(discriminator="kind")]
_BLOCK: Final = TypeAdapter[AnyBlock](Block)


def block_from_row(row: Mapping[str, Any]) -> AnyBlock:
    """Une ligne de `ia_bloc`, lue ou rendue par la base (`to_jsonb`) ; une charge qui ne suit pas son genre
    est une erreur du serveur. La demande d'une dépense ou d'une avance, que la validation rejoue, reste au
    serveur."""
    content = row["charge"]
    if row["genre"] in get_args(MoneyKind):
        content = {key: value for key, value in content.items() if key != "demande"}
    return _BLOCK.validate_python(
        {
            "id": row["id"],
            "version": row["version"],
            "kind": row["genre"],
            "day": row["jour_bloc"],
            "expires_at": row["expire_a"],
            "state": _BLOCK_STATES[row["etat"]],
            "can_validate": row["valide_possible"],
            "recompose_reason": row["a_recomposer"],
            "content": content,
        }
    )


TurnState = Literal["running", "finished", "interrupted"]


class LastTurn(Sortie):
    state: TurnState
    issue: str | None = Field(description="Comment le tour a fini ; `null` tant qu'il tourne.")


class Thread(Sortie):
    id: UUID
    messages: list[ThreadMessage] = Field(
        description="Ceux du dernier tour complet : un tour en cours ou coupé n'y paraît pas."
    )
    pending_block: Block | None
    last_block: Block | None = Field(
        description="Le dernier bloc du fil, quel que soit son état : validé, il reste lisible même si la "
        "réponse qui le conclut n'est pas venue."
    )
    last_turn: LastTurn | None = Field(description="`null` tant qu'aucun tour n'a commencé.")


class BlockValidation(Entree):
    version: int = Field(ge=1, le=2**31 - 1, description="La version que la personne a vue.")
    action: Literal["valider", "rembourser", "abandonner"] = Field(
        description="`rembourser` (« Me rembourser plutôt ») : pour une dépense ou une avance seulement, "
        "notée sans rien retirer du virement ; le joint la rend."
    )


class BlockValidated(Sortie):
    block: Block
    meal_entry: MealEntryNoted | None = Field(
        description="Ce qu'un récapitulatif validé a noté, tel que `POST /me/meal-entries` le rend ; `null` "
        "pour un bloc abandonné ou d'un autre genre. Rejoué à l'identique pour la même validation."
    )
    advance: Avance | None = Field(
        description="La dépense ou l'avance notée, telle que `GET /budget/advances` la montre aujourd'hui ; "
        "`null` pour un bloc abandonné ou d'un autre genre."
    )


class LineQuantity(Entree):
    value: float = Field(gt=0, le=MAX_QUANTITY, allow_inf_nan=False)
    unit: Unit


class LineCorrection(Entree):
    id: UUID = Field(description="La ligne du récapitulatif, telle que le bloc la donne.")
    remove: bool = Field(default=False, description="Retire la ligne ; les autres champs sont alors ignorés.")
    quantity: LineQuantity | None = None
    kcal: int | None = Field(default=None, ge=0, le=MAX_KCAL)
    protein_g: float | None = Field(default=None, ge=0, le=MAX_PROTEIN_G, allow_inf_nan=False)

    @model_validator(mode="after")
    def _changes_something(self) -> "LineCorrection":
        if not self.remove and self.quantity is None and self.kcal is None and self.protein_g is None:
            raise ValueError("une correction retire la ligne ou change sa quantité ou ses valeurs")
        return self


class BlockModification(Entree):
    version: int = Field(ge=1, le=2**31 - 1, description="La version que la personne a vue.")
    meal: Repas | None = Field(
        default=None, description="Le repas du récapitulatif, quand il le demande ou qu'il faut le changer."
    )
    lines: list[LineCorrection] = Field(
        max_length=MAX_LINES,
        description="Une correction par ligne au plus ; vide seulement quand `meal` est donné.",
    )

    @model_validator(mode="after")
    def _one_correction_per_line(self) -> "BlockModification":
        if len({line.id for line in self.lines}) != len(self.lines):
            raise ValueError("une ligne ne se corrige qu'une fois par modification")
        return self

    @model_validator(mode="after")
    def _corrects_something(self) -> "BlockModification":
        # Sans rien à corriger, la version suivante ne ferait que périmer celle que l'écran tient.
        if self.meal is None and not self.lines:
            raise ValueError("une modification donne le repas ou corrige une ligne")
        return self


class ProblemeDuBloc(ProblemDetails, Sortie):
    """Un conflit sur un bloc rend le bloc tel qu'il est : l'écran le réaffiche sans relire le fil."""

    block: Block | None = Field(None, description="Absent pour `bloc_introuvable`.")


# `budget_deja_pose` : un budget posé change ses charges dans le Budget ; `plan_non_modifiable` : en pause.
ChargeRefusal = Literal["charge_existe", "budget_deja_pose", "plan_non_modifiable", "sans_place", "sans_plan"]
# Ce qui a changé entre le récapitulatif et « Valider » : la charge est passée ou avancée entre-temps, le mois
# a tourné (`date_invalide`), la charge a été retirée (`charge_invalide`), l'autre a quitté le foyer.
AdvanceRefusal = Literal[
    "deja_passee",
    "deja_avancee",
    "budget_non_pose",
    "date_invalide",
    "place_sans_personne",
    "charge_invalide",
]


class ProblemeDesCharges(ProblemeDuBloc):
    """`charges_refusees` : le Budget refuse une ligne d'un bloc `charges` ; aucune n'est posée.
    `avance_refusee` : le Budget refuse une dépense ou une avance ; rien n'est noté."""

    reason: ChargeRefusal | AdvanceRefusal | None = Field(
        None, description="Présent pour `charges_refusees` et `avance_refusee`."
    )
    line: int | None = Field(
        None,
        ge=1,
        description="La ligne refusée, à partir de 1 ; pour `charges_refusees`, et pour `avance_refusee` "
        "quand le refus vient d'une ligne (`deja_passee`, `deja_avancee`).",
    )


MAX_MESSAGE_LENGTH: Final = 2000


class TurnTarget(Entree):
    """Le moment que l'écran d'accueil affiche quand la personne parle."""

    day: date
    meal: RepasSaisi = Field(
        description="`rest` : le reste de la journée (le bloc « + Ajouter » du jour), qui n'a jamais de plat "
        "prévu."
    )
    portion_id: UUID | None = Field(description="`null` quand aucun plat n'est prévu.")
    person_id: UUID | None = Field(
        None,
        description="Le membre du foyer dont l'écran montre le repas (« Rattraper pour Léa ») : le "
        "récapitulatif note son repas, avec sa part prévue. Absent ou `null` : le repas de la personne. Hors "
        "du foyer : `404 introuvable`, et aucun tour ne s'ouvre.",
    )


class TurnRequest(Entree):
    turn_id: UUID = Field(
        description="Créé par l'écran pour ce tour. Le renvoyer avec le même corps reprend le même tour : "
        "fini, sa réponse gardée revient en JSON ; coupé, il reprend sans doubler le message."
    )
    text: str = Field(
        min_length=1, description=f"{MAX_MESSAGE_LENGTH} caractères au plus : `422 message_trop_long`."
    )
    screen: ScreenId = Field(description="L'écran d'où la personne parle.")
    target: TurnTarget | None = Field(default=None, description="Absente hors de l'écran d'accueil.")


class TurnReply(Sortie):
    """La réponse d'un tour : l'événement `fin` du flux, et le corps d'un rejeu du même `turn_id`."""

    turn_id: UUID
    segments: list[Segment]
    action: Action | None = Field(
        description="Un bouton vers un écran, ou une question à deux boutons ; le serveur n'exécute rien."
    )
    mode: Literal["normal", "reduced", "rest"] = Field(
        description="`reduced` : servi par un modèle sous le niveau de la tâche, ce que `segments` dit "
        "d'abord ; un modèle équivalent ne s'annonce pas. `rest` : l'assistant se repose jusqu'à `back_at`. "
        "Jamais une erreur."
    )
    back_at: datetime | None = Field(
        description="En `rest`, quand l'assistant revient ; en `reduced`, quand le mode normal revient. "
        "`null` sans heure connue, et en `normal`."
    )
    served_by: str | None = Field(
        description="En `reduced`, le fournisseur et le modèle qui ont répondu, à montrer tels quels ; "
        "`null` sinon."
    )
    reduced_reason: LimitCause | None = Field(
        description="En `reduced`, ce qui écarte les modèles du niveau de la tâche (la `cause` de "
        "`GET /assistant/limite`) ; `null` sinon, ou quand rien ne les écarte."
    )
    remaining_today: int | None = Field(
        ge=0,
        description="En `reduced`, les réponses que le modèle servi peut encore donner avant la fin de son "
        "jour chez le fournisseur ; `null` sinon, ou quand aucun compteur d'un jour ne le borne.",
    )


class Fact(Sortie):
    id: UUID
    version: int = Field(description='À rendre dans `If-Match: "v<version>"` pour corriger le fait.')
    scope: Scope = Field(description="`moi` : la personne seule ; `foyer` : tout le foyer.")
    category: Category
    food_id: UUID | None = Field(description="L'aliment de référence d'un goût ; `null` sinon.")
    value: Value | None = Field(
        description="La valeur d'une habitude, du matériel ou du rythme ; `null` pour un goût."
    )
    label: str = Field(description="Le fait dit par le serveur (« N'aime pas : champignon de Paris »).")
    review_at: datetime = Field(
        description="L'écran demande alors « Toujours vrai ? » ; sans réponse 30 jours plus tard, le fait "
        "s'efface. Le confirmer, c'est le corriger sans rien changer."
    )


class Facts(Sortie):
    facts: list[Fact] = Field(
        description="Les faits `moi` de la personne, puis ceux du foyer, 60 au plus de chaque ; les plus "
        "récents d'abord."
    )


class FactChange(Entree):
    """Le corps d'un `PATCH` (RFC 7396) : la portée et l'objet se changent, ni la catégorie ni un retrait."""

    scope: Scope | None = None
    food_id: UUID | None = Field(None, description="Un aliment de référence, pour un goût.")
    value: Value | None = Field(None, description="Une valeur de la catégorie du fait, pour les autres.")

    @model_validator(mode="after")
    def _nothing_is_removed(self) -> Self:
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValeurRefusee("Un fait ne perd ni sa portée ni son objet : supprime-le plutôt.")
        return self


class ProblemeDuFait(ProblemDetails, Sortie):
    """Le `412` d'un fait : il est dans `current`, à sa version courante."""

    current: Fact | None = Field(None, description="Le fait à jour.")


CAUSE_DESCRIPTION = (
    "« Mauvais chiffre », « Mauvais écran », « Pas ce que j'ai dit » ou « Autre » : `mauvais_chiffre`, "
    "`mauvais_ecran`, `pas_ce_que_j_ai_dit`, `autre`."
)
KEEP_PHRASE_DESCRIPTION = "La réponse à « Je garde cette phrase pour apprendre ? » ; non par défaut."


class FeedbackRequest(Entree):
    thread_id: UUID
    turn_id: UUID = Field(description="Un tour répondu du fil : celui de la réponse.")
    cause: Cause = Field(description=CAUSE_DESCRIPTION)
    keep_phrase: bool = Field(False, description=KEEP_PHRASE_DESCRIPTION)


class Feedback(Sortie):
    cause: Cause = Field(description=CAUSE_DESCRIPTION)
    keep_phrase: bool = Field(description=KEEP_PHRASE_DESCRIPTION)
    phrase_kept: bool = Field(
        description="Une phrase est gardée. Avec l'accord, `false` quand le message du tour, gardé deux "
        "jours, n'est plus là."
    )


class TranscriptionUsage(Sortie):
    audio_seconds: float = Field(description="La durée du son, calculée des octets reçus.")


class Transcription(Sortie):
    """Le texte dit ; rien du son n'est gardé, ni sur disque ni dans le journal."""

    text: str = Field(description="Ce que la personne a dit, à relire avant de l'envoyer.")
    usage: TranscriptionUsage


class VoiceRequest(Entree):
    thread_id: UUID = Field(description="Le fil du tour.")
    turn_id: UUID = Field(description="Le tour fini dont la réponse est dite.")


class DictationResting(ProblemDetails, Sortie):
    """`popote_au_repos` dit quand Popote revient."""

    back_at: datetime | None = Field(
        None, description="Pour `popote_au_repos` seulement : quand Popote revient."
    )


class LabelReading(Sortie):
    """Ce que l'étiquette dit, à la forme de `POST /foods` (sans `id` ni `source`, que le client pose) : rien
    n'est appris avant que la personne relise et envoie. Une valeur que l'étiquette ne donne pas, ou pas
    lisiblement, est nulle : la personne la dit."""

    name: str | None = Field(description="Le produit tel qu'imprimé, gardé comme une donnée.")
    basis: Base = Field(
        description="La colonne lue : pour 100 g, ou pour une portion de `portion_g` grammes."
    )
    portion_g: float | None = Field(description="Le poids d'une portion, en grammes, s'il est imprimé.")
    unit: str | None = Field(description="Ce qui pèse `portion_g` (`pot`, `barre`) ; jamais sans lui.")
    kcal: float | None = Field(description="Dans la colonne `basis`, au dixième.")
    protein_g: float | None = Field(description="Dans la colonne `basis`, au dixième.")
