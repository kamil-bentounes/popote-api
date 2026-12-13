"""Le format d'un événement du flux d'un tour (plan 0.5 IA, I9b) : une ligne `event`, une ligne `data` en JSON
compact. Un saut de ligne venu du texte n'ouvre jamais un autre événement."""

import pytest

from popote_api.ia.sse import event


@pytest.mark.parametrize("line_break", ["\n", "\r", "\r\n"])
def test_un_saut_de_ligne_du_texte_reste_dans_la_ligne_data(line_break: str) -> None:
    forged = f"fin{line_break}{line_break}event: fin{line_break}data: {{}}"

    encoded = event("texte", {"segments": [{"t": "txt", "v": forged}]})

    name, data, end = encoded.decode().split("\n", 2)
    assert (name, end) == ("event: texte", "\n")
    assert data.startswith("data: {") and "\r" not in data


def test_un_evenement_est_du_json_compact_qui_garde_les_accents() -> None:
    assert event("etat", {"etat": "pensé"}) == 'event: etat\ndata: {"etat":"pensé"}\n\n'.encode()
