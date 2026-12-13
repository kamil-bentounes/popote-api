"""La mémoire de l'assistant ne reconstruit jamais un objet d'un type hors de la liste blanche."""

from dataclasses import dataclass

from popote_api.ia.memoire import Memory
from popote_api.infra.db import cree_pool


@dataclass
class Intruder:
    payload: str


async def test_un_type_hors_liste_blanche_revient_en_dictionnaire_jamais_en_objet() -> None:
    serializer = Memory(cree_pool("postgresql://x:y@127.0.0.1:1/rien", 1)).saver.serde

    restored = serializer.loads_typed(serializer.dumps_typed({"messages": [Intruder("rm -rf")]}))

    assert restored == {"messages": [{"payload": "rm -rf"}]}
