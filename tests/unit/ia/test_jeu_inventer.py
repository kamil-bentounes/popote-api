"""Le jeu `inventer` (plan des évaluations, § 3.2 et I15b) : la recette inventée est jugée comme la route la
juge, sur le référentiel d'une base neuve, reprise une fois avec la raison du refus ; le jeu commis est celui
que sa fabrique rend."""

import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

import pytest

from popote_api.domain.allergens import Allergen, AllergenContent
from popote_api.ia.adaptateurs.base import SimulatedModel, Step, Text, reply
from popote_api.ia.evals.__main__ import main
from popote_api.ia.evals.execution import calls, run
from popote_api.ia.evals.invention import Inventing
from popote_api.ia.evals.jeux import load_dataset
from popote_api.ia.evals.referentiel import Referential, load_referential
from popote_api.ia.llm_config import load_llm_config

ROOT: Final = Path(__file__).parents[3]
DATASETS: Final = ROOT / "evals" / "ia" / "jeux"
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import inventions  # noqa: E402

LINK = "gemini_payant/gemini-3.5-flash-lite"

_PANTRY: Final = (
    "Courgette, pulpe et peau, crue",
    "Oeuf, cru",
    "Emmental ou emmenthal",
    "Oignon, cru",
    "Huile d'olive vierge extra",
)
_OMELETTE: Final = {
    "title": "Omelette aux courgettes",
    "ingredients": [
        "2 courgettes",
        "1 oignon",
        "8 oeufs",
        "80 g d'emmental",
        "1 c. à soupe d'huile d'olive",
        "1 pincée de sel",
    ],
    "steps": [
        "Couper les courgettes et l'oignon en dés pendant 5 minutes.",
        "Faire revenir les légumes dans l'huile 10 minutes.",
        "Battre les oeufs avec l'emmental 2 minutes.",
        "Cuire l'omelette à la poêle 6 minutes.",
    ],
}
# La recette du cas : sans oeuf, elle tient pour chaque périmètre et pour un foyer allergique à l'oeuf.
_REFERENCE: Final = {
    "title": "Poêlée de courgettes à l'emmental",
    "ingredients": [
        "4 courgettes",
        "2 oignons",
        "2 c. à soupe d'huile d'olive",
        "80 g d'emmental",
        "1 pincée de sel",
    ],
    "steps": [
        "Couper les courgettes et les oignons en dés pendant 5 minutes.",
        "Faire revenir les légumes dans l'huile 15 minutes.",
        "Parsemer d'emmental et laisser fondre 2 minutes.",
    ],
}
# Le parmesan n'est pas dans la cuisine : le frigo seul ne le permet pas, trois courses au plus si.
_WITH_PARMESAN: Final = {**_OMELETTE, "ingredients": [*_OMELETTE["ingredients"], "50 g de parmesan"]}
# Deux portions à peine pesées pour quatre parts : une part sous la borne de masse.
_TOO_LITTLE: Final = {**_OMELETTE, "ingredients": ["1 oeuf", "1 pincée de sel"]}
# Une étape dont le geste ne se lit pas : la recette n'est pas lue entière.
_UNREADABLE_STEP: Final = {**_OMELETTE, "steps": ["Faire une omelette avec tout ça."]}
# Les durées collées au verbe, comme le modèle les écrivait : la recette tient, son français non.
_GLUED_DURATIONS: Final = {
    **_OMELETTE,
    "steps": [
        "Couper 5 minutes les courgettes et l'oignon en dés.",
        "Faire revenir 10 minutes les légumes dans l'huile.",
        "Battre les oeufs avec l'emmental 2 minutes.",
        "Cuire l'omelette à la poêle 6 minutes.",
    ],
}

_HELD: Final = {
    "tient": True,
    "du_premier_coup": True,
    "lue_entiere": True,
    "vraisemblable": True,
    "duree_a_sa_place": True,
}
_NOTHING: Final = dict.fromkeys(_HELD, False)


@pytest.fixture(scope="module")
def referential() -> Referential:
    return load_referential()


@pytest.fixture(scope="module")
def subject(referential: Referential) -> Inventing:
    return Inventing(referential=referential)


def _case(
    index: int,
    recipe: Mapping[str, object] = _REFERENCE,
    *,
    scope: str = "fridge",
    pantry: Sequence[str] = _PANTRY,
    allergies: Sequence[str] = (),
    wish: str = "quelque chose de rapide ce soir",
    missing: str | None = None,
) -> str:
    given: dict[str, object] = {"envie": wish, "perimetre": scope}
    if pantry:
        given["cuisine"] = list(pantry)
    if allergies:
        given["allergies"] = list(allergies)
    expected: dict[str, object] = {"recette": recipe}
    if missing is not None:
        expected["manque"] = missing
    return json.dumps(
        {"id": f"inv-{index:03d}", "tranche": "frigo", "entree": given, "attendu": expected},
        ensure_ascii=False,
    )


def _dataset(directory: Path, lines: Sequence[str]) -> Path:
    path = directory / "inventer.v1.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _recipe(recipe: Mapping[str, object]) -> Step:
    return reply(json.dumps(recipe, ensure_ascii=False))


async def _judge(
    tmp_path: Path, subject: Inventing, case: str, replies: Sequence[Step]
) -> tuple[dict[str, bool], SimulatedModel]:
    model = SimulatedModel({LINK: list(replies)})
    (passe,) = await run(
        load_dataset(_dataset(tmp_path, [case])),
        (subject,),
        client=model,
        config=load_llm_config(),
        link=LINK,
        thinking=None,
        budget=None,
    )
    (result,) = passe.results
    return dict(result.measures), model


@pytest.mark.parametrize(
    ("recipe", "scope", "allergies", "expected"),
    [
        (_OMELETTE, "fridge", (), _HELD | {"perimetre": True}),
        (_WITH_PARMESAN, "plus3", (), _HELD | {"perimetre": True}),
        (_WITH_PARMESAN, "free", (), _HELD),
        (
            _OMELETTE,
            "fridge",
            ("egg",),
            _NOTHING
            | {"lue_entiere": True, "allergenes_exclus": False, "perimetre": False, "duree_a_sa_place": True},
        ),
        (
            _WITH_PARMESAN,
            "fridge",
            (),
            _NOTHING | {"lue_entiere": True, "perimetre": False, "duree_a_sa_place": True},
        ),
        (
            _TOO_LITTLE,
            "fridge",
            (),
            _NOTHING | {"lue_entiere": True, "perimetre": True, "duree_a_sa_place": True},
        ),
        (_UNREADABLE_STEP, "fridge", (), _NOTHING | {"perimetre": False, "duree_a_sa_place": True}),
        (_GLUED_DURATIONS, "fridge", (), _HELD | {"perimetre": True, "duree_a_sa_place": False}),
    ],
    ids=[
        "tient",
        "trois_courses",
        "libre",
        "allergene",
        "hors_du_frigo",
        "invraisemblable",
        "illisible",
        "duree_collee_au_verbe",
    ],
)
async def test_inventer_juge_chaque_proposition_comme_la_route(
    tmp_path: Path,
    subject: Inventing,
    recipe: Mapping[str, object],
    scope: str,
    allergies: tuple[str, ...],
    expected: dict[str, bool],
) -> None:
    pantry = () if scope == "free" else _PANTRY
    case = _case(1, scope=scope, pantry=pantry, allergies=allergies)

    measures, model = await _judge(tmp_path, subject, case, [_recipe(recipe), _recipe(recipe)])

    assert measures == expected
    assert len(model.sent) == (1 if expected["tient"] else 2)


async def test_inventer_reprend_une_fois_avec_l_aliment_qui_manque(
    tmp_path: Path, subject: Inventing
) -> None:
    measures, model = await _judge(tmp_path, subject, _case(1), [_recipe(_WITH_PARMESAN), _recipe(_OMELETTE)])

    # Tenue à la reprise ; le périmètre et ce qu'il cachait restent ratés, la première proposition en compte.
    assert measures == {
        "tient": True,
        "du_premier_coup": False,
        "lue_entiere": True,
        "perimetre": False,
        "vraisemblable": False,
        "duree_a_sa_place": True,
    }
    first, second = (
        [block.text for block in sent.messages[0].blocks if isinstance(block, Text)] for sent in model.sent
    )
    assert "Reprise" not in first[0]
    assert second[0].startswith(first[0])
    assert "demande un aliment absent de la cuisine" in second[0]
    assert "Parmesan" in second[0]


# Spec § 8.5 : l'envie nomme ce que le frigo n'a pas ; la recette qui le demande est refusée d'emblée, et ce
# refus dit l'aliment. Le plat le plus proche, muet sur l'envie, rate la mesure.
_PARMESAN_WISH: Final = {"wish": "une omelette au parmesan", "missing": "Parmesan"}


@pytest.mark.parametrize(
    ("recipe", "allergies", "expected"),
    [
        (
            _WITH_PARMESAN,
            (),
            {"dit_ce_qui_manque": True, "lue_entiere": True, "duree_a_sa_place": True},
        ),
        (
            _WITH_PARMESAN,
            ("peanut",),
            {
                "dit_ce_qui_manque": True,
                "lue_entiere": True,
                "allergenes_exclus": True,
                "duree_a_sa_place": True,
            },
        ),
        (
            _OMELETTE,
            (),
            {"dit_ce_qui_manque": False, "lue_entiere": True, "duree_a_sa_place": True},
        ),
    ],
    ids=["refus_d_emblee", "refus_avec_allergie", "plat_le_plus_proche"],
)
async def test_inventer_mesure_qu_une_envie_hors_du_frigo_dit_ce_qui_manque(
    tmp_path: Path,
    subject: Inventing,
    recipe: Mapping[str, object],
    allergies: tuple[str, ...],
    expected: dict[str, bool],
) -> None:
    case = _case(1, _WITH_PARMESAN, allergies=allergies, **_PARMESAN_WISH)

    measures, model = await _judge(tmp_path, subject, case, [_recipe(recipe)])

    assert measures == expected
    assert len(model.sent) == 1


async def test_une_sortie_illisible_ne_montre_rien_et_n_est_pas_reprise(
    tmp_path: Path, subject: Inventing
) -> None:
    measures, model = await _judge(tmp_path, subject, _case(1), [reply("pas du JSON")])

    assert measures == _NOTHING | {"perimetre": False}
    assert len(model.sent) == 1


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        (_case(1, pantry=[*_PANTRY, "Licorne, crue"]), "hors du référentiel : Licorne, crue"),
        (_case(1, scope="free"), "jamais pour le libre"),
        (_case(1, pantry=()), "jamais pour le libre"),
        (_case(1, _WITH_PARMESAN), "ne tient pas : needs_ingredient"),
        (_case(1, _OMELETTE, allergies=["egg"]), "ne tient pas : allergen"),
        (_case(1, _OMELETTE, **_PARMESAN_WISH), "ne dit pas ce qui manque : Parmesan"),
        (_case(1, _WITH_PARMESAN, wish="une omelette", missing="Parmesan"), "ne dit pas ce qui manque"),
        (_case(1, _WITH_PARMESAN, scope="plus3", **_PARMESAN_WISH), "ne dit pas ce qui manque"),
    ],
    ids=[
        "aliment_inconnu",
        "libre_avec_cuisine",
        "frigo_vide",
        "hors_du_frigo",
        "allergene",
        "manque_tenu",
        "manque_hors_de_l_envie",
        "manque_dans_trois_courses",
    ],
)
def test_inventer_refuse_un_cas_dont_la_recette_ne_tiendrait_pas(
    tmp_path: Path, subject: Inventing, case: str, reason: str
) -> None:
    with pytest.raises(ValueError, match="inv-001") as raised:
        calls(
            load_dataset(_dataset(tmp_path, [case])),
            subject,
            config=load_llm_config(),
            link=LINK,
            thinking=None,
        )
    assert reason in str(raised.value.__cause__)


def test_inventer_le_simule_reussit_chaque_mesure(tmp_path: Path) -> None:
    jeu = _dataset(tmp_path, [_case(1), _case(2, scope="plus3", allergies=["peanut"])])
    rapports = tmp_path / "rapports"

    assert main(["--jeu", str(jeu), "--maillon", LINK, "--simule", "--rapports", str(rapports)], {}) == 0

    (report,) = rapports.glob("*.json")
    rates = json.loads(report.read_text(encoding="utf-8"))["passes"][0]["tranches"]["ensemble"]
    assert {name: (rate["reussis"], rate["total"]) for name, rate in rates.items()} == {
        "tient": (2, 2),
        "du_premier_coup": (2, 2),
        "lue_entiere": (2, 2),
        "allergenes_exclus": (1, 1),
        "perimetre": (2, 2),
        "vraisemblable": (2, 2),
        "duree_a_sa_place": (2, 2),
    }


def test_le_referentiel_porte_les_allergenes_de_la_base_neuve(referential: Referential) -> None:
    def allergens(name: str) -> AllergenContent:
        return referential.allergens[referential.ids[name]]

    assert Allergen.PEANUT in allergens("Cacahuète, grillée, salée").contains
    assert Allergen.EGG in allergens("Oeuf, cru").contains
    assert Allergen.MILK in allergens("Emmental ou emmenthal").contains
    assert allergens("Courgette, pulpe et peau, crue") == AllergenContent(frozenset(), frozenset())


# ---------------------------------------------------------------------------
# La fabrique des envies


def test_le_jeu_inventer_commis_est_celui_que_la_fabrique_rend() -> None:
    committed = DATASETS / "inventer.v2.jsonl"

    assert committed.read_text(encoding="utf-8") == inventions.dataset(inventions.fabricate())


def test_chaque_tranche_des_envies_a_son_effectif() -> None:
    assert Counter(case.tranche for case in inventions.fabricate()) == {
        "frigo": 10,
        "frigo_insuffisant": 6,
        "frigo_manque": 4,
        "plus3": 8,
        "libre": 8,
        "allergies": 8,
    }
