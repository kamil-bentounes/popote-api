"""`GET /me/data-retention` (R10) : le registre de conservation, en codes que le front traduit."""

from typing import Literal

from pydantic import Field

from popote_api.domain.retention import OnAccountDeletion, RetainedThing, RetentionUnit
from popote_api.schemas.base import Sortie


class RetentionDuration(Sortie):
    unit: RetentionUnit
    value: int | None = Field(
        description="Le nombre de jours ou de mois ; `null` pour une durée sans nombre."
    )


class RetentionItem(Sortie):
    thing: RetainedThing
    duration: RetentionDuration
    on_account_deletion: OnAccountDeletion = Field(
        description="`stays_with_household` : reste à l'autre membre ; le dernier membre emporte le foyer."
    )
    in_backups_days: Literal[30] | None = Field(
        description="Après l'effacement, sortie des sauvegardes chiffrées ; `null` : jamais dedans."
    )


class DataRetention(Sortie):
    items: list[RetentionItem]
