"""La télémétrie de LangChain et de LangSmith, coupée : aucune trace d'un graphe ne part chez un tiers.

LangSmith lit `<espace>_TRACING_V2`, puis `<espace>_TRACING`, dans les espaces `LANGSMITH` puis `LANGCHAIN` :
une seule de ces variables à `true` suffirait à tout envoyer. Il les garde en cache dès la première lecture :
la coupure se pose au démarrage, avant le premier graphe, et vide ce cache s'il existe déjà.
"""

import os
import sys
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
    # Pas d'import : un module que personne n'a chargé n'a rien lu.
    langsmith_utils = sys.modules.get("langsmith.utils")
    if langsmith_utils is not None:
        langsmith_utils.get_env_var.cache_clear()
