"""« Ce n'est pas ça » sous une réponse de Popote (plan des évaluations de l'IA, § 5.2, I14c).

La base garde le retour sans texte. La phrase de la personne et la réponse ne se gardent que si elle dit oui,
et passent d'abord le pare-feu de ce qui part vers un modèle (`charge.py`) : le jeu privé qui en naîtra se
rejoue devant les fournisseurs.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from popote_api.ia.charge import Pseudonyms, redact_contacts

Cause = Literal["mauvais_chiffre", "mauvais_ecran", "pas_ce_que_j_ai_dit", "autre"]


@dataclass(frozen=True)
class KeptPhrase:
    phrase: str
    answer: str


def kept_phrase(text: str, response: Mapping[str, Any], member_names: tuple[str, ...]) -> KeptPhrase:
    """La phrase et la réponse du tour, sans adresse ni identifiant, les prénoms sous un marqueur. Les
    adresses d'abord : une adresse qui porte un prénom part entière. Un seul jeu de marqueurs pour les deux
    textes, pour que la réponse nomme encore qui la phrase nommait."""
    pseudonyms = Pseudonyms(member_names)
    answer = "".join(segment["v"] for segment in response["segments"])
    return KeptPhrase(pseudonyms.mask(redact_contacts(text)), pseudonyms.mask(redact_contacts(answer)))
