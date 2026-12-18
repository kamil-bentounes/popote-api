"""Le dressage (spec Cuisiner § 12.1, K13 ; critères 19, 37, 48).

Partage, poids, valeurs, diagnostic et complément ; les vecteurs d'or sont calculés à la main.
"""

import json
import random
import re
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest

from popote_api.domain.dressing import (
    Complement,
    CookedRecipe,
    DailyTargets,
    Diagnosis,
    Dressing,
    IngredientWeight,
    Member,
    Nutrients,
    dress,
    estimate_weight,
    needs_confirmation,
)

VECTORS = json.loads((Path(__file__).parent / "dressing_vectors.json").read_text(encoding="utf-8"))


def _id(name: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"popote:{name}")


SAM = Member(_id("sam"), 0, DailyTargets(Decimal(2430), Decimal(120)))
LEA = Member(_id("lea"), 1, DailyTargets(Decimal(1995), Decimal(85)))
LASAGNES = CookedRecipe(
    _id("lasagnes"),
    containers=4,
    estimated_g=Decimal(1100),
    totals=Nutrients(Decimal(2900), Decimal(124), Decimal(18), Decimal(220), Decimal(80)),
)


def _grams(dressing: Dressing, person: Member) -> list[int]:
    return [
        container.grams
        for recipe in dressing.recipes
        for container in recipe.containers
        if container.for_person_id == person.person_id
    ]


def _kcal(dressing: Dressing) -> Decimal:
    return sum(
        (
            container.values.kcal
            for recipe in dressing.recipes
            for container in recipe.containers
            if container.values
        ),
        Decimal(0),
    )


def test_critere_19_peser_change_les_grammes_pas_les_valeurs_totales() -> None:
    before = dress([LASAGNES], [SAM, LEA])
    after = dress([LASAGNES.weigh(1180)], [SAM, LEA])

    assert sum(_grams(before, SAM) + _grams(before, LEA)) == 1100
    assert sum(_grams(after, SAM) + _grams(after, LEA)) == 1180
    assert _grams(after, SAM) == [324, 324] and _grams(after, LEA) == [266, 266]
    assert _kcal(before) == _kcal(after) == 2900
    assert after.recipes[0].weighed and not before.recipes[0].weighed


def test_deux_barquettes_par_personne_pesent_comme_les_repas_vises() -> None:
    sam, lea = _grams(dress([LASAGNES], [SAM, LEA]), SAM), _grams(dress([LASAGNES], [SAM, LEA]), LEA)

    assert len(sam) == len(lea) == 2
    assert abs(Decimal(sam[0]) / lea[0] - Decimal(2430) / 1995) < Decimal("0.01")


def test_critere_48_ce_que_voit_une_personne_ne_contient_aucun_objectif() -> None:
    dressing = dress([LASAGNES.weigh(1180)], [SAM, LEA])

    for person in (SAM, LEA):
        seen = re.sub(r"UUID\('[0-9a-f-]{36}'\)", "UUID", repr(dressing.for_member(person.person_id)))
        for secret in ("2430", "1995", "120", "85", "850.5", "698.25", "42", "29.75", "target", "kcal"):
            assert secret not in seen


def test_le_complement_et_le_diagnostic_ne_vont_qu_a_la_personne_concernee() -> None:
    dressing = dress([LASAGNES.weigh(1180)], [SAM, LEA])
    [sam_view], [lea_view] = dressing.for_member(SAM.person_id), dressing.for_member(LEA.person_id)

    assert sam_view.complement == Complement("skyr", 100)
    assert lea_view.complement is None
    assert [share.grams for share in lea_view.shares] == [(324, 324), (266, 266)]


@pytest.mark.parametrize(
    ("weighed_g", "expected"),
    [(400, True), (589, True), (590, False), (1180, False), (2360, False), (2361, True)],
)
def test_critere_37_un_poids_hors_de_la_moitie_au_double_demande_confirmation(
    weighed_g: int, expected: bool
) -> None:
    assert needs_confirmation(weighed_g, estimated_g=Decimal(1180), containers=4) is expected


@pytest.mark.parametrize(
    ("weighed_g", "expected"),
    [(319, True), (320, False), (2000, False), (4800, False), (4801, True), (20000, True)],
)
def test_sans_estimation_un_poids_hors_des_bornes_d_une_part_par_barquette_demande_confirmation(
    weighed_g: int, expected: bool
) -> None:
    # Vérification monde Cuisiner : « 20000 » pour 4 barquettes, un zéro de trop, passait sans un mot.
    assert needs_confirmation(weighed_g, estimated_g=None, containers=4) is expected


def test_le_poids_estime_corrige_ce_que_la_cuisson_change() -> None:
    rice, chicken, sauce = (
        IngredientWeight(Decimal(200), Decimal("2.5")),
        IngredientWeight(Decimal(400), Decimal("0.75")),
        IngredientWeight(Decimal(150), None),
    )
    assert estimate_weight([rice, chicken, sauce]) == Decimal(950)


def test_un_ingredient_sans_poids_laisse_le_plat_a_peser() -> None:
    # « 2 boîtes de pois chiches » sans poids de boîte : 96 g de houmous seraient faux, pas estimés.
    tahini, chickpeas = IngredientWeight(Decimal(45), None), IngredientWeight(None, None)

    assert estimate_weight([tahini, chickpeas]) is None


def _member(row: list[Any]) -> Member:
    name, rank, kcal, protein = row
    targets = None if kcal is None else DailyTargets(Decimal(kcal), Decimal(protein))
    return Member(_id(name), rank, targets)


def _recipe(row: dict[str, Any]) -> CookedRecipe:
    totals = row.get("totals")
    return CookedRecipe(
        _id(row["id"]),
        containers=row["containers"],
        estimated_g=Decimal(row["estimated_g"]),
        weighed_g=row.get("weighed_g"),
        totals=None if totals is None else Nutrients(*(Decimal(value) for value in totals)),
        split=None if "split" not in row else {_id(name): count for name, count in row["split"].items()},
    )


@pytest.mark.parametrize("case", VECTORS["cases"], ids=[case["name"] for case in VECTORS["cases"]])
def test_vecteur_d_or_du_dressage(case: dict[str, Any]) -> None:
    members = [_member(row) for row in case["members"]]
    dressing = dress([_recipe(row) for row in case["recipes"]], members)
    names = {_id(row[0]): row[0] for row in case["members"]}
    recipe_names = {_id(row["id"]): row["id"] for row in case["recipes"]}

    assert {
        recipe_names[recipe.recipe_id]: {
            "weighed": recipe.weighed,
            "containers": [
                [
                    names[container.for_person_id],
                    container.grams,
                    None
                    if container.values is None
                    else [
                        str(container.values.kcal),
                        str(container.values.protein_g),
                        str(container.values.fiber_g),
                        str(container.values.carb_g),
                        str(container.values.fat_g),
                    ],
                ]
                for container in recipe.containers
            ],
        }
        for recipe in dressing.recipes
    } == case["expected"]["recipes"]
    assert [
        [names[person], recipe_names[recipe.recipe_id], diagnosis.kind, diagnosis.proposed_count]
        for recipe in dressing.recipes
        for person, diagnosis in recipe.diagnoses.items()
    ] == case["expected"]["diagnoses"]
    assert [
        [names[person], recipe_names[recipe.recipe_id], complement.grams]
        for recipe in dressing.recipes
        for person, complement in recipe.complements.items()
    ] == case["expected"]["complements"]


@pytest.mark.parametrize(
    ("kcal_per_container", "expected"),
    [
        (559, Diagnosis("light", 3)),
        (560, None),
        (840, None),
        (841, Diagnosis("heavy", 5)),
    ],
)
def test_le_diagnostic_se_declenche_sous_80_et_au_dessus_de_120_pour_cent(
    kcal_per_container: int, expected: Diagnosis | None
) -> None:
    sam = Member(_id("sam"), 0, DailyTargets(Decimal(2000), Decimal(0)))
    recipe = CookedRecipe(
        _id("plat"),
        containers=4,
        estimated_g=Decimal(1000),
        totals=Nutrients(Decimal(4 * kcal_per_container), Decimal(0), Decimal(0), Decimal(0), Decimal(0)),
    )
    assert dress([recipe], [sam]).recipes[0].diagnoses.get(sam.person_id) == expected


@pytest.mark.parametrize(
    ("containers", "kcal_per_container", "expected"),
    [
        # 700 g pesés pour deux barquettes : 1 seule serait copieuse (140 %), 2 sont légères (70 %).
        (2, 490, None),
        (1, 980, None),
        # Le nombre proposé peut rester du même côté (4 barquettes à 50 %, 3 à 67 %) ou tomber juste.
        (4, 350, Diagnosis("light", 3)),
        (3, 1050, Diagnosis("heavy", 4)),
        (2, 385, Diagnosis("light", 1)),
    ],
)
def test_le_nombre_propose_ne_passe_jamais_de_l_autre_cote(
    containers: int, kcal_per_container: int, expected: Diagnosis | None
) -> None:
    sam = Member(_id("sam"), 0, DailyTargets(Decimal(2000), Decimal(0)))
    recipe = CookedRecipe(
        _id("plat"),
        containers=containers,
        estimated_g=Decimal(1000),
        totals=Nutrients(
            Decimal(containers * kcal_per_container), Decimal(0), Decimal(0), Decimal(0), Decimal(0)
        ),
    )
    assert dress([recipe], [sam]).recipes[0].diagnoses.get(sam.person_id) == expected


def test_le_nombre_propose_se_juge_sur_le_partage_egal_que_oui_refait() -> None:
    # Trois barquettes pour Sam (2 551,5 kcal visées) : 2 000 kcal sont légères (78 %). « Oui » en refait 2,
    # une chacun (1 548,75 kcal visées) : 129 %, copieux ; deux pour Sam seul auraient fait 118 %.
    recipe = CookedRecipe(
        _id("plat"),
        containers=3,
        estimated_g=Decimal(1000),
        totals=Nutrients(Decimal(2000), Decimal(0), Decimal(0), Decimal(0), Decimal(0)),
        split={SAM.person_id: 3},
    )
    assert dress([recipe], [SAM, LEA]).recipes[0].diagnoses == {}


@pytest.mark.parametrize(
    ("protein_per_container", "expected"),
    [
        (Decimal("31.4"), Complement("skyr", 50)),
        (Decimal("31.5"), None),
        (Decimal(10), Complement("skyr", 250)),
    ],
)
def test_le_complement_arrondi_a_25_g_sous_90_pour_cent_des_proteines(
    protein_per_container: Decimal, expected: Complement | None
) -> None:
    sam = Member(_id("sam"), 0, DailyTargets(Decimal(2000), Decimal(100)))
    recipe = CookedRecipe(
        _id("plat"),
        containers=2,
        estimated_g=Decimal(1000),
        totals=Nutrients(Decimal(1400), 2 * protein_per_container, Decimal(0), Decimal(0), Decimal(0)),
    )
    assert dress([recipe], [sam]).recipes[0].complements.get(sam.person_id) == expected


def test_sans_objectifs_ni_diagnostic_ni_complement() -> None:
    noe = Member(_id("noe"), 2, None)
    recipe = CookedRecipe(
        _id("plat"),
        containers=2,
        estimated_g=Decimal(1000),
        totals=Nutrients(Decimal(100), Decimal(0), Decimal(0), Decimal(0), Decimal(0)),
    )
    dressing = dress([recipe], [SAM, noe])

    assert noe.person_id not in dressing.recipes[0].diagnoses
    assert noe.person_id not in dressing.recipes[0].complements


@pytest.mark.parametrize(
    ("recipe", "members", "by_goals"),
    [
        pytest.param(LASAGNES, [SAM, LEA], True, id="objectifs-chez-tous"),
        pytest.param(LASAGNES, [SAM, Member(_id("noe"), 1, None)], True, id="objectifs-chez-un-seul"),
        pytest.param(
            LASAGNES, [Member(_id("noe"), 0, None), Member(_id("tom"), 1, None)], False, id="chez-personne"
        ),
        pytest.param(
            CookedRecipe(_id("soupe"), containers=2, estimated_g=Decimal(800)),
            [SAM, LEA],
            False,
            id="sans-valeurs",
        ),
    ],
)
def test_les_poids_ne_suivent_des_objectifs_que_si_quelqu_un_en_a(
    recipe: CookedRecipe, members: list[Member], by_goals: bool
) -> None:
    """§ 12.1 : sans objectifs chez personne, ou sans les valeurs du plat, les poids sont égaux et l'écran ne
    dit pas « selon vos objectifs »."""
    dressing = dress([recipe], members)

    assert {view.by_goals for member in members for view in dressing.for_member(member.person_id)} == {
        by_goals
    }


@pytest.mark.parametrize(
    ("recipes", "members"),
    [
        pytest.param([LASAGNES], [], id="aucun-membre"),
        pytest.param([LASAGNES], [SAM, Member(_id("lea"), 0, None)], id="rang-en-double"),
        pytest.param([LASAGNES], [SAM, Member(SAM.person_id, 1, None)], id="personne-en-double"),
        pytest.param([LASAGNES, LASAGNES], [SAM], id="recette-en-double"),
        pytest.param([CookedRecipe(_id("x"), 0, Decimal(100))], [SAM], id="zero-barquette"),
        pytest.param([CookedRecipe(_id("x"), 2, Decimal(0))], [SAM], id="estimation-nulle"),
        pytest.param([CookedRecipe(_id("x"), 2, Decimal(100), weighed_g=0)], [SAM], id="pesee-nulle"),
        pytest.param([CookedRecipe(_id("x"), 2, Decimal("0.4"))], [SAM], id="moins-d-un-gramme"),
        pytest.param(
            [
                CookedRecipe(
                    _id("x"),
                    2,
                    Decimal(100),
                    totals=Nutrients(Decimal(-1), Decimal(0), Decimal(0), Decimal(0), Decimal(0)),
                )
            ],
            [SAM],
            id="valeur-negative",
        ),
        pytest.param(
            [CookedRecipe(_id("x"), 2, Decimal(100), split={SAM.person_id: 1})], [SAM], id="partage-incomplet"
        ),
        pytest.param(
            [CookedRecipe(_id("x"), 2, Decimal(100), split={SAM.person_id: 3, LEA.person_id: -1})],
            [SAM, LEA],
            id="partage-negatif",
        ),
        pytest.param(
            [CookedRecipe(_id("x"), 2, Decimal(100), split={_id("inconnu"): 2})],
            [SAM],
            id="partage-a-un-inconnu",
        ),
        pytest.param(
            [LASAGNES], [Member(_id("sam"), 0, DailyTargets(Decimal(0), Decimal(0)))], id="energie-nulle"
        ),
        pytest.param(
            [LASAGNES],
            [Member(_id("sam"), 0, DailyTargets(Decimal(2000), Decimal(-1)))],
            id="proteines-negatives",
        ),
    ],
)
def test_une_entree_hors_domaine_est_refusee(recipes: list[CookedRecipe], members: list[Member]) -> None:
    with pytest.raises(ValueError):
        dress(recipes, members)


def _draw(rng: random.Random) -> tuple[list[CookedRecipe], list[Member]]:
    members = [
        Member(
            _id(f"m{rank}"),
            rank,
            None
            if rng.random() < 0.3
            else DailyTargets(Decimal(rng.randint(1200, 3500)), Decimal(rng.randint(0, 180))),
        )
        for rank in rng.sample(range(10), rng.randint(1, 4))
    ]
    recipes = []
    for index in range(rng.randint(1, 4)):
        containers = rng.randint(1, 8)
        split = None
        if rng.random() < 0.3:
            counts = [0] * len(members)
            for _ in range(containers):
                counts[rng.randrange(len(members))] += 1
            split = {member.person_id: count for member, count in zip(members, counts, strict=True)}
        recipes.append(
            CookedRecipe(
                _id(f"r{index}"),
                containers=containers,
                estimated_g=Decimal(rng.randint(containers * 40, 4000)) / rng.choice((1, 10)),
                weighed_g=rng.choice((None, rng.randint(containers * 40, 4000))),
                totals=None
                if rng.random() < 0.2
                else Nutrients(*(Decimal(rng.randint(0, 40000)) / 10 for _ in range(5))),
                split=split,
            )
        )
    return recipes, members


@pytest.mark.parametrize("seed", range(500))
def test_proprietes_du_dressage(seed: int) -> None:
    rng = random.Random(seed)
    recipes, members = _draw(rng)
    dressing = dress(recipes, members)

    assert dress(recipes, list(reversed(members))) == dressing
    for recipe, dressed in zip(recipes, dressing.recipes, strict=True):
        total = recipe.weighed_g or int(recipe.estimated_g.to_integral_value("ROUND_HALF_UP"))
        assert len(dressed.containers) == recipe.containers
        assert sum(container.grams for container in dressed.containers) == total
        assert all(container.grams >= 0 for container in dressed.containers)
        for member in members:
            grams = [c.grams for c in dressed.containers if c.for_person_id == member.person_id]
            assert not grams or max(grams) - min(grams) <= 1
            if recipe.split is not None:
                assert len(grams) == recipe.split.get(member.person_id, 0)
        counts = [sum(c.for_person_id == member.person_id for c in dressed.containers) for member in members]
        if recipe.split is None:
            assert max(counts) - min(counts) <= 1
        if recipe.totals is None:
            assert dressed.values_unknown and all(c.values is None for c in dressed.containers)
            assert not dressed.diagnoses and not dressed.complements
        else:
            kcal = sum((c.values.kcal for c in dressed.containers if c.values), Decimal(0))
            protein = sum((c.values.protein_g for c in dressed.containers if c.values), Decimal(0))
            assert kcal == recipe.totals.kcal.quantize(Decimal(1), "ROUND_HALF_UP")
            assert protein == recipe.totals.protein_g.quantize(Decimal("0.1"), "ROUND_HALF_UP")
