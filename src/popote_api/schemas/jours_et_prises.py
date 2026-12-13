"""Les modèles de « Je ne note pas ce jour » (D22) et des parts prises lues (D21) ; plan Semaine, W13c."""

from datetime import date
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.errors import ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.semaine import WeekPatch

NOTICES_MAX: Final = 50


class DayMarked(Sortie):
    outcome: Literal["done", "already_done"] = Field(
        description="`already_done` : le jour était déjà marqué (ou ne l'était pas), rien n'a changé."
    )
    day: date
    marked: bool = Field(description="Vrai : « Je ne note pas ce jour » ; faux : « Je le note finalement ».")
    week_patch: WeekPatch = Field(
        description="La semaine relue : la bulle 4 ne compte plus (ou de nouveau) ce jour."
    )


class TakenNoticesRead(Entree):
    ids: list[UUID] = Field(
        min_length=1,
        max_length=NOTICES_MAX,
        json_schema_extra={"uniqueItems": True},
        description="`bubble.ids` de la bulle `part_taken`, sans doublon.",
    )

    @model_validator(mode="after")
    def _without_duplicates(self) -> Self:
        if len(set(self.ids)) != len(self.ids):
            raise ValeurRefusee("Un avis ne se donne qu'une fois.")
        return self


class TakenNoticesDone(Sortie):
    outcome: Literal["done", "already_done"] = Field(description="`already_done` : tous étaient déjà lus.")
    week_patch: WeekPatch = Field(description="La semaine relue : la bulle ne dit plus ces parts prises.")
