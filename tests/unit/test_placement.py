"""Le placement des parts dans la semaine (spec Semaine § 5.1, plan « Semaine et Frigo » W2)."""

import itertools
import random
from collections import Counter
from datetime import date, timedelta
from uuid import UUID, uuid5

import pytest

from popote_api.domain.placement import (
    Freezability,
    MealToFill,
    Placement,
    Portion,
    PortionState,
    place,
)

SAM = UUID(int=1)
LEA = UUID(int=2)
RANK = {SAM: 0, LEA: 1}
SUNDAY = date(2026, 11, 15)
_DISHES = UUID("00000000-0000-0000-0000-00000000d15e")
_portion_ids = itertools.count(1000)


def day(offset: int) -> date:
    return SUNDAY + timedelta(days=offset)


def dish_id(name: str) -> UUID:
    return uuid5(_DISHES, name)


def portions(
    name: str,
    count: int,
    state: PortionState,
    due_on: date,
    *,
    age_on: date = SUNDAY,
    for_person_id: UUID | None = None,
    freezable: Freezability = "no",
) -> list[Portion]:
    return [
        Portion(
            portion_id=UUID(int=next(_portion_ids)),
            version=1,
            dish_id=dish_id(name),
            dish_name=name,
            state=state,
            due_on=due_on,
            for_person_id=for_person_id,
            age_on=age_on,
            freezable=freezable,
        )
        for _ in range(count)
    ]


def dinners(first: int, last: int, *people: UUID) -> list[MealToFill]:
    return [
        MealToFill(day=day(offset), meal="dinner", person_id=person, slot_version=0)
        for offset in range(first, last + 1)
        for person in people
    ]


def run(portions_: list[Portion], meals: list[MealToFill]) -> Placement:
    return place(portions_, meals, today=SUNDAY, person_rank=RANK, horizon_end=day(6))


def table(placement: Placement) -> dict[tuple[date, UUID], str]:
    return {(a.meal.day, a.meal.person_id): a.portion.dish_name for a in placement.assignments}


def test_le_vecteur_d_or_du_dimanche_15_novembre() -> None:
    parts = [
        *portions("lasagnes", 4, "fridge", day(4)),
        *portions("gratin", 2, "fridge", day(4)),
        *portions("curry", 4, "freezer", date(2027, 1, 1), age_on=date(2026, 10, 3)),
        *portions("chili", 12, "freezer", date(2027, 1, 18), age_on=date(2026, 10, 20)),
    ]
    placement = run(parts, dinners(0, 4, SAM, LEA))
    menu = ["lasagnes", "lasagnes", "gratin", "curry", "curry"]
    assert table(placement) == {
        (day(offset), person): menu[offset] for offset in range(5) for person in (SAM, LEA)
    }
    assert placement.left_free == ((dish_id("chili"), "freezer", 12),)
    assert placement.wont_last == ()


def test_les_parts_sorties_passent_d_abord_et_aucune_ne_finit_a_jeter() -> None:
    parts = [
        *portions("curry", 2, "taken_out", day(2)),
        *portions("lasagnes", 4, "fridge", day(4)),
        *portions("gratin", 2, "fridge", day(4)),
    ]
    placement = run(parts, dinners(0, 4, SAM, LEA))
    menu = {0: "curry", 1: "lasagnes", 2: "lasagnes", 3: "gratin"}
    assert table(placement) == {
        (day(offset), person): menu[offset] for offset in menu for person in (SAM, LEA)
    }
    assert placement.left_free == ()
    assert placement.wont_last == ()


def test_une_part_pressante_isolee_sert_un_seul_convive() -> None:
    parts = [*portions("lasagnes", 1, "fridge", day(1)), *portions("curry", 6, "fridge", day(4))]
    placement = run(parts, dinners(0, 1, SAM, LEA))
    assert table(placement) == {
        (day(0), SAM): "lasagnes",
        (day(0), LEA): "curry",
        (day(1), SAM): "curry",
        (day(1), LEA): "curry",
    }
    assert placement.left_free == ((dish_id("curry"), "fridge", 3),)


def test_deux_plats_d_une_part_chacun_servent_les_deux_convives() -> None:
    parts = [*portions("lasagnes", 1, "fridge", day(3)), *portions("gratin", 1, "fridge", day(4))]
    placement = run(parts, dinners(0, 0, SAM, LEA))
    assert table(placement) == {(day(0), SAM): "lasagnes", (day(0), LEA): "gratin"}


def test_aucune_part_congelee_sur_un_repas_d_aujourd_hui() -> None:
    parts = portions("chili", 2, "freezer", date(2027, 1, 18))
    placement = run(parts, dinners(0, 1, SAM))
    assert table(placement) == {(day(1), SAM): "chili"}


def test_une_part_va_avant_sa_date_jamais_le_jour_meme() -> None:
    avant_jeudi = portions("gratin", 1, "fridge", day(4))
    assert table(run(avant_jeudi, dinners(3, 4, SAM))) == {(day(3), SAM): "gratin"}
    jeudi_seulement = run(avant_jeudi, dinners(4, 4, SAM))
    assert jeudi_seulement.assignments == ()
    assert jeudi_seulement.wont_last == ((dish_id("gratin"), 1, day(4), "no"),)


def test_a_date_egale_le_plat_qui_a_le_plus_de_parts_puis_son_nom() -> None:
    plus_de_parts = [*portions("blanquette", 2, "fridge", day(4)), *portions("lasagnes", 3, "fridge", day(4))]
    assert table(run(plus_de_parts, dinners(0, 0, SAM))) == {(day(0), SAM): "lasagnes"}
    autant = [*portions("lasagnes", 2, "fridge", day(4)), *portions("blanquette", 2, "fridge", day(4))]
    assert table(run(autant, dinners(0, 0, SAM))) == {(day(0), SAM): "blanquette"}


def test_le_congelateur_du_plus_ancien_au_plus_recent() -> None:
    parts = [
        *portions("chili", 1, "freezer", date(2027, 1, 18), age_on=date(2026, 10, 20)),
        *portions("curry", 1, "freezer", date(2027, 1, 30), age_on=date(2026, 10, 3)),
    ]
    assert table(run(parts, dinners(1, 1, SAM))) == {(day(1), SAM): "curry"}


def test_chacun_sa_part_puis_une_part_pour_personne_puis_celle_de_l_autre() -> None:
    parts = [
        *portions("lasagnes", 1, "fridge", day(3), for_person_id=LEA),
        *portions("lasagnes", 1, "fridge", day(3)),
    ]
    placement = run(parts, dinners(0, 0, SAM, LEA))
    kinds = {a.meal.person_id: (a.kind, a.portion.for_person_id) for a in placement.assignments}
    assert kinds == {SAM: ("none", None), LEA: ("own", LEA)}


def test_les_parts_que_la_date_force_vont_d_abord_a_qui_elles_sont_dressees() -> None:
    # Les deux parts de Sam viennent avant celle de Léa dans l'ordre des parts : la seconde ne doit pas
    # partir chez Léa tant que la sienne attend.
    parts = [
        *portions("croque", 2, "fridge", day(1), for_person_id=SAM),
        *portions("croque", 1, "fridge", day(1), for_person_id=LEA),
    ]
    placement = run(parts, dinners(0, 0, LEA, SAM))
    kinds = {a.meal.person_id: (a.kind, a.portion.for_person_id) for a in placement.assignments}
    assert kinds == {SAM: ("own", SAM), LEA: ("own", LEA)}
    assert placement.left_free == ((dish_id("croque"), "fridge", 1),)


def test_le_frigo_passe_avant_le_congelateur_meme_quand_la_part_congelee_est_la_sienne() -> None:
    parts = [
        *portions("salade", 1, "fridge", day(4), for_person_id=SAM),
        *portions("salade", 2, "fridge", day(4), for_person_id=LEA),
        *portions("salade", 1, "freezer", date(2027, 1, 18), for_person_id=SAM),
    ]
    placement = run(parts, dinners(1, 2, SAM))
    served = [(a.meal.day, a.portion.state, a.kind) for a in placement.assignments]
    assert served == [(day(1), "fridge", "own"), (day(2), "fridge", "other")]
    assert placement.left_free == (
        (dish_id("salade"), "freezer", 1),
        (dish_id("salade"), "fridge", 1),
    )


def test_la_part_de_l_autre_faute_de_mieux_est_dite() -> None:
    placement = run(portions("lasagnes", 1, "fridge", day(3), for_person_id=LEA), dinners(0, 0, SAM))
    assert [(a.meal.person_id, a.kind) for a in placement.assignments] == [(SAM, "other")]


def test_la_part_de_l_autre_ne_passe_pas_devant_le_meme_plat_quand_une_des_siennes_attend() -> None:
    parts = [
        *portions("curry", 2, "fridge", day(4), for_person_id=LEA),
        *portions("poelee", 1, "fridge", day(4), for_person_id=SAM),
    ]
    placement = run(parts, dinners(0, 0, SAM, LEA))
    kinds = {a.meal.person_id: (a.portion.dish_name, a.kind) for a in placement.assignments}
    assert kinds == {SAM: ("poelee", "own"), LEA: ("curry", "own")}


def test_la_derniere_part_va_a_qui_elle_est_dressee_meme_quand_l_autre_est_plus_a_court() -> None:
    # Le banc du 17/12 : lundi soir, il ne reste que la soupe de Léa. Sam, sans aucune part à lui, se sert le
    # premier ; il ne prend pas pour autant à Léa, assise à la même table, la part qui lui est dressée.
    parts = portions("soupe", 1, "freezer", date(2027, 1, 18), for_person_id=LEA)
    placement = run(parts, dinners(1, 1, SAM, LEA))
    assert [(a.meal.person_id, a.kind) for a in placement.assignments] == [(LEA, "own")]


def test_la_part_pour_personne_va_a_qui_n_a_pas_assez_des_siennes() -> None:
    # Le banc du 16/12 : Léa, la plus ancienne, a 3 soirs et 3 parts à elle ; Sam a 7 repas et 4 parts à lui.
    # Les lasagnes pour personne vont à Sam ; personne ne mange la part de l'autre, les soirs restent communs.
    parts = [
        *portions("lasagnes", 3, "fridge", day(2)),
        *portions("curry", 2, "fridge", day(4), for_person_id=SAM),
        *portions("curry", 2, "fridge", day(4), for_person_id=LEA),
        *portions("poelee", 2, "fridge", day(4), for_person_id=SAM),
        *portions("poelee", 1, "fridge", day(4), for_person_id=LEA),
    ]
    sam_lunches = [MealToFill(day=day(n), meal="lunch", person_id=SAM, slot_version=0) for n in (1, 2, 3)]
    placement = place(
        parts,
        [*dinners(0, 0, SAM), *sam_lunches, *dinners(1, 3, SAM, LEA)],
        today=SUNDAY,
        person_rank={LEA: 0, SAM: 1},
        horizon_end=day(6),
    )
    served = {
        (a.meal.day, a.meal.meal, a.meal.person_id): (a.portion.dish_name, a.kind)
        for a in placement.assignments
    }
    assert served == {
        (day(0), "dinner", SAM): ("lasagnes", "none"),
        (day(1), "lunch", SAM): ("lasagnes", "none"),
        (day(1), "dinner", SAM): ("lasagnes", "none"),
        (day(1), "dinner", LEA): ("curry", "own"),
        (day(2), "lunch", SAM): ("curry", "own"),
        (day(2), "dinner", SAM): ("curry", "own"),
        (day(2), "dinner", LEA): ("curry", "own"),
        (day(3), "lunch", SAM): ("poelee", "own"),
        (day(3), "dinner", SAM): ("poelee", "own"),
        (day(3), "dinner", LEA): ("poelee", "own"),
    }


def test_un_plat_entame_se_finit_sauf_si_une_date_l_interdit() -> None:
    parts = [*portions("curry", 3, "taken_out", day(3)), *portions("gratin", 1, "fridge", day(2))]
    placement = run(parts, dinners(0, 1, SAM, LEA))
    assert table(placement) == {
        (day(0), SAM): "curry",
        (day(0), LEA): "curry",
        (day(1), SAM): "gratin",
        (day(1), LEA): "curry",
    }


def test_un_plat_entame_ne_fait_pas_sortir_le_congelateur_quand_le_frigo_ne_tiendra_pas() -> None:
    """verif-parcours (l.730) : le poulet entamé n'a plus, pour Léa, que ses parts congelées ; son gâteau du
    frigo, à manger avant la fin des repas, passe d'abord (règle 2), et une part de moins se perd."""
    parts = [
        *portions("poulet", 3, "fridge", day(5), for_person_id=SAM),
        *portions("poulet", 2, "fridge", day(5), for_person_id=LEA),
        *portions("poulet", 2, "freezer", date(2027, 1, 18), for_person_id=LEA),
        *portions("gâteau", 1, "fridge", day(5), for_person_id=SAM),
        *portions("gâteau", 5, "fridge", day(5), for_person_id=LEA),
    ]
    lunches = [
        MealToFill(day=day(offset), meal="lunch", person_id=SAM, slot_version=0) for offset in range(1, 5)
    ]
    placement = run(parts, lunches + dinners(1, 4, LEA))
    lea = [a.portion.dish_name for a in placement.assignments if a.meal.person_id == LEA]
    assert lea == ["poulet", "poulet", "gâteau", "gâteau"]
    assert all(a.portion.state == "fridge" for a in placement.assignments)
    assert placement.wont_last == ((dish_id("gâteau"), 3, day(5), "no"),)


def test_ce_qui_ne_tiendra_pas_est_dit_avec_sa_congelabilite() -> None:
    parts = [
        *portions("lasagnes", 2, "fridge", day(3), freezable="yes"),
        *portions("gratin", 1, "fridge", day(3), freezable="check"),
        *portions("curry", 1, "taken_out", day(2), freezable="yes"),
        *portions("chili", 1, "freezer", date(2027, 1, 18), freezable="yes"),
        *portions("blanquette", 1, "fridge", day(8), freezable="yes"),
    ]
    placement = run(parts, [])
    assert placement.assignments == ()
    assert set(placement.wont_last) == {
        (dish_id("lasagnes"), 2, day(3), "yes"),
        (dish_id("gratin"), 1, day(3), "check"),
        (dish_id("curry"), 1, day(2), "taken_out"),
    }


def test_une_part_sortie_dit_qu_elle_est_sortie_meme_d_un_plat_qui_se_congele() -> None:
    """verif-monde-semaine (l.782) : la part de gâteau sortie aujourd'hui ne se recongèle pas parce
    qu'elle est sortie, pas parce que le plat ne se congèle pas ; une part du frigo d'un plat qui ne se
    congèle pas reste « no »."""
    parts = [
        *portions("gâteau", 1, "taken_out", day(2), freezable="yes"),
        *portions("gratin", 1, "fridge", day(2), freezable="no"),
    ]
    assert set(run(parts, []).wont_last) == {
        (dish_id("gâteau"), 1, day(2), "taken_out"),
        (dish_id("gratin"), 1, day(2), "no"),
    }


def test_un_foyer_d_une_personne() -> None:
    placement = place(
        portions("lasagnes", 2, "fridge", day(4)),
        dinners(0, 1, SAM),
        today=SUNDAY,
        person_rank={SAM: 0},
        horizon_end=day(6),
    )
    assert table(placement) == {(day(0), SAM): "lasagnes", (day(1), SAM): "lasagnes"}


def test_sans_repas_vide_la_proposition_est_vide() -> None:
    placement = run(portions("lasagnes", 2, "fridge", day(9)), [])
    assert placement == Placement(
        assignments=(), left_free=((dish_id("lasagnes"), "fridge", 2),), wont_last=()
    )


def test_la_part_de_l_autre_attend_son_repas_quand_il_en_a_un_avant_sa_date() -> None:
    # Le banc du 18/12, sur quatre jours : Sam remplit midis et soirs, Léa ses soirs. Au quatrième midi,
    # Sam seul à table n'a plus rien à lui ; le dernier curry de Léa remplirait son soir : il l'y attend.
    parts = [
        *portions("lasagnes", 3, "fridge", day(2)),
        *portions("curry", 2, "fridge", day(4), for_person_id=SAM),
        *portions("curry", 2, "fridge", day(4), for_person_id=LEA),
        *portions("poelee", 2, "fridge", day(4), for_person_id=SAM),
        *portions("poelee", 1, "fridge", day(4), for_person_id=LEA),
    ]
    sam_lunches = [MealToFill(day=day(n), meal="lunch", person_id=SAM, slot_version=0) for n in range(4)]
    placement = run(parts, [*sam_lunches, *dinners(0, 3, SAM, LEA)])
    served = {(a.meal.day, a.meal.meal, a.meal.person_id): a.kind for a in placement.assignments}
    assert served[(day(3), "dinner", LEA)] == "own"
    assert (day(3), "lunch", SAM) not in served
    assert "other" not in served.values()


def test_la_part_que_la_date_force_au_midi_attend_le_soir_de_qui_elle_est_dressee() -> None:
    parts = portions("soupe", 1, "fridge", day(1), for_person_id=LEA)
    sam_lunch = MealToFill(day=day(0), meal="lunch", person_id=SAM, slot_version=0)
    placement = run(parts, [sam_lunch, *dinners(0, 0, LEA)])
    assert [(a.meal.meal, a.meal.person_id, a.kind) for a in placement.assignments] == [
        ("dinner", LEA, "own")
    ]


def test_un_convive_sans_rang_est_une_erreur() -> None:
    inconnu = MealToFill(day=day(0), meal="dinner", person_id=UUID(int=3), slot_version=0)
    with pytest.raises(KeyError):
        run(portions("lasagnes", 1, "fridge", day(4)), [inconnu])


def _situation(rng: random.Random) -> tuple[list[Portion], list[MealToFill]]:
    states: list[PortionState] = ["taken_out", "fridge", "freezer"]
    freezabilities: list[Freezability] = ["yes", "check", "no"]
    names = ["blanquette", "chili", "curry", "gratin", "lasagnes"]
    portions_: list[Portion] = []
    for _ in range(rng.randrange(0, 16)):
        name = rng.choice(names)
        state = rng.choice(states)
        portions_.append(
            Portion(
                portion_id=UUID(int=rng.getrandbits(128)),
                version=rng.randrange(1, 5),
                dish_id=dish_id(name),
                dish_name=name,
                state=state,
                due_on=day(rng.randrange(1, 10)),
                for_person_id=rng.choice([None, SAM, LEA]),
                age_on=day(-rng.randrange(0, 60)),
                freezable=rng.choice(freezabilities),
            )
        )
    meals = [
        MealToFill(day=day(offset), meal=meal, person_id=person, slot_version=rng.randrange(0, 3))
        for offset in range(7)
        for meal in ("lunch", "dinner")
        for person in (SAM, LEA)
        if rng.random() < 0.4
    ]
    return portions_, meals


def test_proprietes_sur_500_situations() -> None:
    rng = random.Random(20261115)
    for _ in range(500):
        portions_, meals = _situation(rng)
        placement = run(portions_, meals)
        shuffled_portions, shuffled_meals = portions_[:], meals[:]
        rng.shuffle(shuffled_portions)
        rng.shuffle(shuffled_meals)
        assert run(shuffled_portions, shuffled_meals) == placement

        placed = [a.portion.portion_id for a in placement.assignments]
        assert len(placed) == len(set(placed))
        seats = [(a.meal.day, a.meal.meal, a.meal.person_id) for a in placement.assignments]
        assert len(seats) == len(set(seats))
        assert set(seats) <= {(m.day, m.meal, m.person_id) for m in meals}
        free = Counter({(dish, state): count for dish, state, count in placement.left_free})
        assert len(placed) + sum(free.values()) == len(portions_)
        assert free + Counter((a.portion.dish_id, a.portion.state) for a in placement.assignments) == Counter(
            (p.dish_id, p.state) for p in portions_
        )
        for assignment in placement.assignments:
            assert assignment.meal.day < assignment.portion.due_on
            # La part de l'autre, seulement à défaut : jamais quand l'autre, à la même table, reste sans rien.
            if assignment.kind == "other":
                owner = (assignment.meal.day, assignment.meal.meal, assignment.portion.for_person_id)
                assert owner not in {(m.day, m.meal, m.person_id) for m in meals} or owner in seats
            assert not (assignment.portion.state == "freezer" and assignment.meal.day == SUNDAY)
