"""La phrase gardée d'un « Ce n'est pas ça » (plan des évaluations de l'IA, § 5.2, I14c) : elle passe le même
pare-feu que ce qui part vers un modèle. Données inventées."""

import pytest

from popote_api.ia.charge import REDACTED_CONTACT, forbidden_kinds
from popote_api.ia.suivi import kept_phrase

NAMES = ("Léa", "Jean-Marc")


def answer(*texts: str) -> dict[str, object]:
    kinds = ("txt", "gras")
    return {"segments": [{"t": kinds[index % 2], "v": text} for index, text in enumerate(texts)]}


def test_les_prenoms_partent_sous_le_meme_marqueur_dans_la_phrase_et_la_reponse() -> None:
    reply = answer("Noté pour ", "Léa", ", et pour Jean-Marc.")

    kept = kept_phrase("Léa et jean marc ont mangé", reply, NAMES)

    assert kept.phrase == "⟦n1⟧ et ⟦n2⟧ ont mangé"
    assert kept.answer == "Noté pour ⟦n1⟧, et pour ⟦n3⟧."


def test_une_adresse_qui_contient_un_prenom_part_entiere() -> None:
    kept = kept_phrase("écris à lea@exemple.fr", answer("C'est fait."), NAMES)

    assert kept.phrase == f"écris à {REDACTED_CONTACT}"


@pytest.mark.parametrize(
    "said",
    [
        "L\u200béa a pris le chili",
        "LÉA a pris le chili",
        "lea a pris le chili",
        "jean_marc a pris le chili",
        "le 3f2a9c1e-5b7d-4e8f-9a0b-1c2d3e4f5a6b a pris le chili",
        "⟦n1⟧ a pris le chili, dit Léa",
    ],
)
def test_rien_de_ce_que_le_pare_feu_refuse_ne_reste(said: str) -> None:
    kept = kept_phrase(said, answer(said, " ", said), NAMES)

    assert forbidden_kinds([kept.phrase, kept.answer], NAMES) == frozenset()
    assert "chili" in kept.phrase and "chili" in kept.answer


def test_sans_prenom_le_texte_reste_tel_quel() -> None:
    kept = kept_phrase("deux œufs au plat", answer("Noté : ", "deux œufs"), ())

    assert (kept.phrase, kept.answer) == ("deux œufs au plat", "Noté : deux œufs")
