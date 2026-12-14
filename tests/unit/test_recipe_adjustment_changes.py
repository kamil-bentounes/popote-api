"""Ce qu'un ajustement change dans un brouillon (spec Cuisiner § 8.4, § 8.5).

Une recette corrigée en parlant garde ses parts, et tel quel ce qui n'a pas changé : l'aliment choisi, la
durée dite, l'étape relue. Le récapitulatif dit ce qui a changé, ligne à ligne, dans l'ordre de la recette.
"""

from uuid import uuid4

from popote_api.api.recipe_adjustments import draft_changes, fixed_content
from popote_api.domain.recipes.durations import StepNature, TimeOrigin
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.domain.recipes.reading import Written
from popote_api.schemas.recipe_drafts import DraftContent, StoredIngredient, StoredStep
from popote_api.schemas.recipe_inventions import LineChange, TitleChange

LEEK, CREAM = uuid4(), uuid4()


def _line(text: str, **known: object) -> StoredIngredient:
    return StoredIngredient(id=uuid4(), text=text, **known)  # type: ignore[arg-type]


def _step(text: str, **known: object) -> StoredStep:
    return StoredStep(id=uuid4(), text=text, **known)  # type: ignore[arg-type]


LEEKS = _line("3 poireaux", quantity=3, name="poireaux", food_id=LEEK, confidence=1.0)
CREAM_LINE = _line("20 cl de crème", quantity=20, unit="cl", name="crème", food_id=CREAM, confidence=0.6)
CUT = _step("Couper les poireaux.")
FRY = _step(
    "Les faire revenir 10 minutes.", nature=StepNature.HANDS, minutes=10, time_origin=TimeOrigin.WRITTEN
)
BAKE = _step("Laisser reposer.", minutes=20, time_origin=TimeOrigin.SAID, verified=True)
BEFORE = DraftContent(
    title="Tarte aux poireaux",
    servings=6,
    servings_origin=ServingsOrigin.SAID,
    ingredients=[LEEKS, CREAM_LINE],
    steps=[CUT, FRY, BAKE],
)


def _rewritten(
    title: str | None = "Tarte aux poireaux",
    ingredients: tuple[str, ...] = ("3 poireaux", "20 cl de crème"),
    steps: tuple[str, ...] = ("Couper les poireaux.", "Les faire revenir 10 minutes.", "Laisser reposer."),
    unread: frozenset[str] = frozenset(),
) -> tuple[Written, DraftContent]:
    """Ce que le modèle rend, et ce que le serveur en relit : tout neuf, comme une lecture, sans `unread`,
    que sa relecture écarte (une étape sans geste ni durée)."""
    reread = DraftContent(
        title=title,
        servings=4,
        servings_origin=ServingsOrigin.WRITTEN,
        ingredients=[_line(text) for text in ingredients if text not in unread],
        steps=[_step(text) for text in steps if text not in unread],
    )
    return Written(title, 4, True, ingredients, steps), reread


def test_ce_qui_n_a_pas_change_reste_tel_que_la_personne_l_a_laisse() -> None:
    written, after = _rewritten(
        steps=("Couper les poireaux et les faire revenir 10 minutes.", "Laisser reposer.")
    )

    fixed = fixed_content(BEFORE, written, after)

    assert fixed.ingredients == [LEEKS, CREAM_LINE]
    assert fixed.steps == [after.steps[0], BAKE]
    assert fixed.title == BEFORE.title


def test_les_parts_restent_celles_du_brouillon() -> None:
    fixed = fixed_content(BEFORE, *_rewritten())

    assert (fixed.servings, fixed.servings_origin) == (6, ServingsOrigin.SAID)


def test_un_texte_rendu_avec_d_autres_espaces_ou_une_autre_forme_unicode_n_a_pas_change() -> None:
    half = _line("½ botte de ciboulette")
    before = BEFORE.model_copy(update={"ingredients": [half]})

    fixed = fixed_content(before, *_rewritten(ingredients=("1\u20442  botte de ciboulette",)))

    assert fixed.ingredients == [half]
    assert draft_changes(before, fixed) == []


def test_deux_lignes_pareilles_restent_deux_lignes() -> None:
    salt, more_salt = _line("1 pincée de sel"), _line("1 pincée de sel")
    before = BEFORE.model_copy(update={"ingredients": [salt, LEEKS, more_salt]})

    fixed = fixed_content(before, *_rewritten(ingredients=("1 pincée de sel", "1 pincée de sel")))

    assert fixed.ingredients == [salt, more_salt]
    assert draft_changes(before, fixed) == [
        LineChange(part="ingredient", change="removed", id=LEEKS.id, before="3 poireaux", after=None)
    ]


def test_une_etape_coupee_en_deux_puis_recousue_se_recapitule_dans_l_ordre() -> None:
    fixed = fixed_content(
        BEFORE,
        *_rewritten(steps=("Couper les poireaux et les faire revenir 10 minutes.", "Laisser reposer.")),
    )

    assert draft_changes(BEFORE, fixed) == [
        LineChange(
            part="step",
            change="changed",
            id=fixed.steps[0].id,
            before="Couper les poireaux.",
            after="Couper les poireaux et les faire revenir 10 minutes.",
        ),
        LineChange(
            part="step", change="removed", id=FRY.id, before="Les faire revenir 10 minutes.", after=None
        ),
    ]


def test_le_titre_et_une_ligne_ajoutee_se_recapitulent_avant_les_etapes() -> None:
    written, after = _rewritten(
        title="Tarte fine aux poireaux",
        ingredients=("3 poireaux", "20 cl de crème", "1 pâte feuilletée"),
        steps=("Couper les poireaux.", "Les faire revenir 10 minutes.", "Laisser reposer 20 minutes."),
    )

    fixed = fixed_content(BEFORE, written, after)

    assert draft_changes(BEFORE, fixed) == [
        TitleChange(part="title", before="Tarte aux poireaux", after="Tarte fine aux poireaux"),
        LineChange(
            part="ingredient",
            change="added",
            id=after.ingredients[2].id,
            before=None,
            after="1 pâte feuilletée",
        ),
        LineChange(
            part="step",
            change="changed",
            id=after.steps[2].id,
            before="Laisser reposer.",
            after="Laisser reposer 20 minutes.",
        ),
    ]


def test_une_recette_rendue_telle_quelle_ne_change_rien() -> None:
    fixed = fixed_content(BEFORE, *_rewritten())

    assert fixed == BEFORE
    assert draft_changes(BEFORE, fixed) == []


def test_un_titre_donne_a_une_recette_qui_n_en_avait_pas_se_recapitule() -> None:
    untitled = BEFORE.model_copy(update={"title": None})

    assert draft_changes(untitled, fixed_content(untitled, *_rewritten())) == [
        TitleChange(part="title", before=None, after="Tarte aux poireaux")
    ]


def test_une_etape_que_la_relecture_ecarte_reste_si_la_remarque_ne_la_touche_pas() -> None:
    serve = _step("Servir bien chaud.")
    before = BEFORE.model_copy(update={"steps": [CUT, FRY, serve]})

    fixed = fixed_content(
        before,
        *_rewritten(
            steps=("Couper les poireaux.", "Les faire revenir 12 minutes.", "Servir bien chaud."),
            unread=frozenset({"Servir bien chaud."}),
        ),
    )

    assert [step.text for step in fixed.steps] == [CUT.text, "Les faire revenir 12 minutes.", serve.text]
    assert fixed.steps[2] == serve


def test_une_etape_neuve_que_le_serveur_ne_lit_pas_n_entre_pas() -> None:
    fixed = fixed_content(
        BEFORE,
        *_rewritten(
            steps=(*(step.text for step in BEFORE.steps), "Bon appétit !"),
            unread=frozenset({"Bon appétit !"}),
        ),
    )

    assert fixed == BEFORE
