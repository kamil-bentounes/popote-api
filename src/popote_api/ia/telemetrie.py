"""La télémétrie de LangChain et de LangSmith, coupée : aucune trace d'un graphe ne part chez un tiers.

LangSmith lit `<espace>_TRACING_V2`, puis `<espace>_TRACING`, dans les espaces `LANGSMITH` puis `LANGCHAIN` :
une seule de ces variables à `true` suffirait à tout envoyer. Il les garde en cache dès la première lecture :
la coupure se pose au démarrage, avant le premier graphe.
"""

import os
from typing import Final

TRACING_VARIABLES: Final = (
    "LANGSMITH_TRACING_V2",
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_TRACING",
)


def cut_telemetry() -> None:
    for name in TRACING_VARIABLES:
        os.environ[name] = "false"
