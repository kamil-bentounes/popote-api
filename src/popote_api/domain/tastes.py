"""Les goûts d'un foyer, que chacun règle pour soi dans « Ce que je mange » (0350) : pur."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Tastes:
    """L'union des membres présents du foyer. `vegetarian` refuse la viande, le poisson et ce qui en est
    fait ; `more_protein` n'est qu'une préférence, qui ne refuse rien."""

    vegetarian: bool = False
    more_protein: bool = False
