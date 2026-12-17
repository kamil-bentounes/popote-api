"""Les modèles de `GET /me/today` : l'écran « Aujourd'hui » (spec #57, plan API « Aujourd'hui », P1).

Aucun texte rédigé : des codes, des nombres, des jours, et seulement quatre sortes de chaînes libres (le nom
d'un plat, le libellé d'un repas prévu hors plat comme « Resto », le prénom de la personne et, s'il a mangé le
même plat, celui de l'autre membre). Le front compose les phrases. Un monde dont les champs changent selon son
état est une union discriminée par `state` ; les autres gardent un seul modèle et une énumération d'états.
"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.domain.moment import Repas, Salutation
from popote_api.schemas.base import Sortie
from popote_api.schemas.budget_etat import Tuile

Freezable = Literal["yes", "check", "no"]
FREEZABLE = "`check` : la recette ne dit pas si elle se congèle, à vérifier."


class Person(Sortie):
    first_name: str
    color_slot: int = Field(ge=1, le=6, description="La couleur choisie, unique entre les membres du foyer.")


class Streak(Sortie):
    days: int = Field(ge=0)
    counts_today: bool


class Dish(Sortie):
    name: str
    short_name: str
    image_id: UUID | None = Field(description="La recette dont on montre la photo ; nul sans photo.")
    portion_id: UUID | None = Field(
        description="La part prévue ou mangée ; nul pour autre chose qu'un plat du stock."
    )


class LastEntry(Sortie):
    """La dernière saisie vivante de ce repas : celle que « Annuler » désigne, avec sa version."""

    id: UUID
    version: int = Field(ge=1)
    kind: Literal["meal", "addition", "nothing"]
    estimated: bool
    portions: int = Field(
        ge=0,
        description="Les parts du frigo que la saisie a notées par ses lignes (« + Manger autre chose "
        "en plus ») : une `addition` qui en a n'est pas un dessert.",
    )


class OtherMember(Sortie):
    first_name: str


class MealRow(Sortie):
    state: Literal["planned", "eaten", "other_noted", "nothing_planned", "away", "other_planned"] = Field(
        description="Lu sur la case de la personne et la saisie qui l'a remplie. `eaten` : le plat prévu ; "
        "`other_noted` : autre chose, "
        "dont un plat du stock noté à la place du plat prévu ou sans rien de prévu (`dish` porte sa part). "
        "`away` : « pas là » ; `other_planned` : autre chose de prévu, comme « Resto »."
    )
    dish: Dish | None = Field(description="Nul pour `nothing_planned`, `away` et `other_planned`.")
    label: str | None = Field(description="Le libellé de `other_planned` (« Resto ») ; nul sinon.")
    last_entry: LastEntry | None = Field(description="Nul si rien n'a été noté par l'API pour ce repas.")
    other_ate_planned: OtherMember | None = Field(
        description="L'autre membre, s'il a mangé à ce repas le plat que la personne a prévu, ou "
        "s'il a pris la part prévue de la personne, dont le repas n'a plus de plat ; nul sinon."
    )


class Gauge(Sortie):
    value: int = Field(ge=0)
    goal: int | None = Field(description="Nul tant que les objectifs ne sont pas réglés.")


class Journey(Sortie):
    goals_set: bool
    energy: Gauge = Field(description="En kcal.")
    protein: Gauge = Field(description="En grammes.")


class MealMoment(Sortie):
    day: date
    meal: Repas


class ChoreBase(Sortie):
    dish_id: UUID
    dish_short_name: str
    portion_ids: list[UUID] = Field(min_length=1, max_length=50)


class AskEaten(ChoreBase):
    kind: Literal["ask_eaten"]
    meal: MealMoment = Field(description="Le repas passé, pas noté, auquel la part à jeter est encore liée.")
    person_id: UUID
    slot_version: int = Field(ge=1)


class DiscardChore(ChoreBase):
    kind: Literal["discard"]
    origin: Literal["fridge", "freezer", "taken_out"]
    due_on: date = Field(description="Le jour où la plus ancienne a cessé d'être bonne.")
    taken_out_on: date | None = Field(description="Pour des parts sorties : le jour de leur sortie.")


class TakeOutChore(ChoreBase):
    kind: Literal["take_out"]
    for_: MealMoment = Field(alias="for", description="Le repas pour lequel sortir ces parts.")


class AskFate(ChoreBase):
    kind: Literal["ask_fate"]
    portion_version: int = Field(ge=1)
    meal: MealMoment = Field(description="Le repas qui ne l'a pas mangée.")
    person_id: UUID
    noted: Literal["eaten_other", "nothing_eaten"] | None = Field(
        description="Ce qui a été noté à ce repas ; nul si rien n'y est noté."
    )
    freeze: Freezable = Field(description=FREEZABLE)
    freeze_refusal: (
        Literal["to_discard", "already_frozen", "taken_out", "not_freezable", "freeze_too_late"] | None
    ) = Field(description="Pourquoi « Au congélateur » est éteint ; nul s'il ne l'est pas.")


class ToStoreChore(Sortie):
    """Une session de Cuisiner à ranger depuis plus d'une heure ; passe après les choses du frigo."""

    kind: Literal["to_store"]
    session_id: UUID
    portions: int = Field(ge=0, description="Les barquettes à ranger.")
    since: datetime = Field(description="La fin de la cuisine.")


class PausedChore(Sortie):
    """Une session de Cuisiner en pause depuis plus de 24 heures ; passe après les choses du frigo."""

    kind: Literal["paused"]
    session_id: UUID
    since: datetime = Field(description="Le début de la pause.")


Chore = Annotated[
    AskEaten | DiscardChore | TakeOutChore | AskFate | ToStoreChore | PausedChore,
    Field(discriminator="kind"),
]


class NextMeal(Sortie):
    day: date
    meal: Repas
    kind: Literal["portion", "other", "away"] = Field(
        description="Une part, autre chose de prévu (« Resto ») ou « pas là »."
    )
    short_name: str | None = Field(description="Le nom court du plat ou le libellé ; nul pour `away`.")


class WeekUpcoming(Sortie):
    state: Literal["upcoming"]
    next: list[NextMeal] = Field(min_length=1, max_length=2)


class WeekNothingPlanned(Sortie):
    state: Literal["nothing_planned"]


Week = Annotated[WeekUpcoming | WeekNothingPlanned, Field(discriminator="state")]


class SingleDish(Sortie):
    short_name: str
    portions: int = Field(ge=1)


class Fridge(Sortie):
    state: Literal["empty", "ok", "to_take_out", "to_discard"] = Field(
        description="« À jeter » passe avant « à sortir »."
    )
    portions: int = Field(
        ge=0, description="Les parts encore à manger, frigo et congélateur ; sans les parts à jeter."
    )
    dishes: int = Field(ge=0)
    to_take_out: int = Field(ge=0)
    to_discard: int = Field(ge=0)
    single_dish: SingleDish | None = Field(
        description="Le plat, quand il n'y en a qu'un et qu'aucune part à jeter n'est d'un autre plat."
    )


class KitchenRinging(Sortie):
    state: Literal["ringing"]


class KitchenCooking(Sortie):
    state: Literal["cooking"]
    done: int = Field(ge=0, description="Les étapes faites ou passées.")
    total: int = Field(ge=0, description="Les étapes non retirées.")


class KitchenToStore(Sortie):
    state: Literal["to_store"]
    portions: int = Field(ge=0, description="Les barquettes à ranger.")
    since_minutes: int | None = Field(
        ge=0, description="Les minutes passées depuis la fin de la cuisine ; nul si elle n'a pas été notée."
    )


class KitchenPaused(Sortie):
    state: Literal["paused"]
    since: datetime | None = Field(description="Le début de la pause ; nul s'il n'a pas été noté.")


class KitchenReady(Sortie):
    state: Literal["ready"]


class KitchenShopping(Sortie):
    state: Literal["shopping"]
    to_buy: int = Field(ge=0, description="Les articles à prendre.")


class KitchenMenu(Sortie):
    state: Literal["menu"]
    servings: int = Field(ge=0, description="Les parts retenues.")
    target: int = Field(ge=1, description="Les parts voulues.")


class KitchenNewSession(Sortie):
    state: Literal["new_session"]
    highlight: bool = Field(
        description="Vrai quand rien n'est prévu pour la personne, à ce repas ni dans la semaine : "
        "la seule tuile mise en avant."
    )
    suggested_day: date = Field(
        description="Le prochain jour, aujourd'hui compris, du jour de cuisine habituel."
    )


Kitchen = Annotated[
    KitchenRinging
    | KitchenCooking
    | KitchenToStore
    | KitchenPaused
    | KitchenReady
    | KitchenShopping
    | KitchenMenu
    | KitchenNewSession,
    Field(
        discriminator="state",
        description="La bulle du monde Cuisiner, dans son ordre : un minuteur qui sonne d'abord, "
        "`new_session` quand aucune session n'est ouverte.",
    ),
]


class Worlds(Sortie):
    week: Week
    fridge: Fridge
    budget: Tuile
    kitchen: Kitchen


class Popote(Sortie):
    available: bool
    back_at: datetime | None = Field(description="Quand Popote revient ; nul si on ne le sait pas.")


class Today(Sortie):
    day: date = Field(description="Le jour de Paris.")
    meal: Repas = Field(description="`lunch` jusqu'à 15 h (Paris), `dinner` ensuite.")
    greeting: Salutation = Field(description="`daytime` de 5 h à 18 h, `evening` sinon.")
    valid_until: datetime = Field(
        description="Le prochain changement de jour, de repas ou de salutation : relire alors."
    )
    person: Person
    streak: Streak
    meal_row: MealRow
    journey: Journey
    chore: Chore | None = Field(description="La chose la plus pressée du foyer ; nulle s'il n'y en a pas.")
    worlds: Worlds
    popote: Popote
