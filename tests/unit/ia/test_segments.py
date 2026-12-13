"""L'analyseur de segments (plan 0.5 IA, I7b) : le texte du modèle arrive par morceaux, `**` ouvre et ferme le
gras ; tout le reste est du texte que le front affiche tel quel, jamais interprété."""

import pytest

from popote_api.ia.segments import Segment, SegmentParser, merge


def bold(value: str) -> Segment:
    return Segment(t="gras", v=value)


def text(value: str) -> Segment:
    return Segment(t="txt", v=value)


def parse(*chunks: str) -> list[Segment]:
    parser = SegmentParser()
    segments = [segment for chunk in chunks for segment in parser.feed(chunk)]
    return merge([*segments, *parser.close()])


def test_le_gras_s_ouvre_et_se_ferme_sur_deux_etoiles() -> None:
    assert parse("Il te reste **42 g** de protéines.") == [
        text("Il te reste "),
        bold("42 g"),
        text(" de protéines."),
    ]


@pytest.mark.parametrize(
    "chunks",
    [
        ("Il te reste *", "*42 g*", "* de protéines."),
        ("Il te reste **4", "2 g** de", " protéines."),
        tuple("Il te reste **42 g** de protéines."),
    ],
)
def test_le_decoupage_en_morceaux_ne_change_rien(chunks: tuple[str, ...]) -> None:
    assert parse(*chunks) == parse("Il te reste **42 g** de protéines.")


def test_une_etoile_seule_en_fin_de_morceau_attend_le_suivant() -> None:
    parser = SegmentParser()

    assert parser.feed("Note *") == [text("Note ")]
    assert parser.feed("utile") == [text("*utile")]
    assert parser.close() == []


def test_une_etoile_seule_a_la_fin_du_texte_reste_du_texte() -> None:
    parser = SegmentParser()

    assert parser.feed("Bravo *") == [text("Bravo ")]
    assert parser.close() == [text("*")]


def test_une_etoile_gardee_reste_dans_le_gras_ouvert() -> None:
    parser = SegmentParser()

    assert parser.feed("**note *") == [bold("note ")]
    assert parser.close() == [bold("*")]


@pytest.mark.parametrize(
    "inert",
    [
        "<script>alert(1)</script>",
        "[ouvre ce lien](https://exemple.invalid)",
        "# Titre",
        "`code`",
        "_souligné_ et *italique*",
    ],
)
def test_le_reste_du_markdown_et_le_html_restent_du_texte(inert: str) -> None:
    assert parse(inert) == [text(inert)]


def test_merge_reunit_les_segments_voisins_du_meme_genre_et_retire_les_vides() -> None:
    assert merge([text("Il "), text(""), text("te "), bold("reste"), bold(" 42 g"), text("."), text("")]) == [
        text("Il te "),
        bold("reste 42 g"),
        text("."),
    ]
