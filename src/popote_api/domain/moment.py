"""Le moment du jour d'« Aujourd'hui » (spec #57 § 3), décidé depuis un instant donné, jamais par l'horloge.

Le jour est celui de Paris ; le repas affiché est le midi jusqu'à 15 h, le soir ensuite ; la salutation est
« de jour » de 5 h à 18 h. Entre minuit et 5 h, le repas est donc le midi et la salutation celle du soir.
Ces heures sont provisoires (point C2 de la spec) : elles ne vivent qu'ici.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from types import MappingProxyType
from typing import Final, Literal

from popote_api.formats import PARIS

HEURE_FIN_DEJEUNER = 15
SALUTATION_JOUR = (5, 18)

Repas = Literal["lunch", "dinner"]
# Ce qu'une saisie note : un repas, ou le reste de la journée (A-8), qui n'existe que pour noter.
RepasSaisi = Literal[Repas, "rest"]
Salutation = Literal["daytime", "evening"]

# Le code du repas dans la base (`meal_slot.meal`) ; le miroir de `private.repas_de_la_base` (0232).
REPAS_BASE: Final[Mapping[Repas, str]] = MappingProxyType({"lunch": "dejeuner", "dinner": "diner"})
# Celui d'une saisie : le reste de la journée s'y range en `collation` (0709), que les écrans du moment
# (midi et soir) ne connaissent pas.
REPAS_SAISI_BASE: Final[Mapping[RepasSaisi, str]] = MappingProxyType(
    {"lunch": "dejeuner", "dinner": "diner", "rest": "collation"}
)


@dataclass(frozen=True)
class Moment:
    day: date
    meal: Repas
    greeting: Salutation
    # Le prochain changement de jour, de repas ou de salutation, en UTC : le front relit à cet instant.
    valid_until: datetime


def moment_de(instant: datetime) -> Moment:
    if instant.utcoffset() is None:
        raise ValueError("Un instant sans fuseau ne dit pas quel jour il est à Paris.")
    local = instant.astimezone(PARIS)
    debut_du_jour, fin_du_jour = SALUTATION_JOUR
    return Moment(
        day=local.date(),
        meal="lunch" if local.hour < HEURE_FIN_DEJEUNER else "dinner",
        greeting="daytime" if debut_du_jour <= local.hour < fin_du_jour else "evening",
        valid_until=_prochain_changement(local.date(), instant),
    )


def _prochain_changement(jour: date, instant: datetime) -> datetime:
    # Chaque heure est construite en heure locale puis comparée en instant : juste les jours de 23 et de 25 h.
    changements = [
        datetime.combine(jour, time(heure), PARIS) for heure in (*SALUTATION_JOUR, HEURE_FIN_DEJEUNER)
    ]
    changements.append(datetime.combine(jour + timedelta(days=1), time(0), PARIS))
    return min(changement for changement in changements if changement > instant).astimezone(UTC)
