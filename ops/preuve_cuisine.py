#!/usr/bin/env python3
"""Prouve sous charge, sur l'essai, la cuisine d'une session (Cuisiner S14).

Ce que le script fait, et vérifie lui-même :
1. 25 foyers de deux cuisiniers et un foyer de quatre, chacun avec une session prête : quatre recettes de
   trois gestes des mains de 5 minutes, sans appareil ni attente ; puis dix foyers dont la session porte le
   plus grand menu que le plan accepte (`ops/measure_plan.py`), avec quatre cuisiniers et trois appareils ;
2. k6 : les 26 premières sessions demandent leur plan, le suivent jusqu'au bout et lancent la cuisine ;
3. k6 : les 50 cuisiniers des 25 foyers lisent chacun sa cuisine pendant 2 minutes, une lecture toutes les
   6 s, en renvoyant l'`ETag` : p95 sous 300 ms, rien d'autre que `200` et `304`, une majorité de `304`.
   L'écran relit toutes les 3 s : à ce rythme, 50 personnes passeraient les 600 lectures par minute d'une
   seule adresse (`security/debit.py`) ;
4. la course au « Fait », dans le foyer de quatre : 25 téléphones, six ou sept par cuisinier, appuient sur
   « Fait » sur leur carte tant qu'ils en ont une. Le plan donne trois étapes à chacun ; les 12 étapes ne se
   font qu'une fois : 12 « Fait » acceptés, les autres refusés `409 plan_perime` (la carte est passée) ou
   `409 session_etat_incompatible` (tout est cuit), et la base garde 12 étapes faites, 12 gestes, et la
   session à ranger. Elle part après les lectures : ses écritures et celles des départs tomberaient sinon
   dans la même minute, au-delà des 120 écritures par minute d'une adresse ;
5. k6 : les dix grands plans sont demandés ensemble pendant que deux lecteurs relisent `/api/healthz` toutes
   les 0,5 s : les dix sont calculés, et le service garde un p95 sous 300 ms pendant le calcul ;
6. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

Le pire cas d'un seul calcul est l'affaire de `ops/measure_plan.py`, lancé sur le conteneur.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a   # lu sans rien afficher
    uv run python ops/preuve_cuisine.py --a-blanc    # lectures seules
    uv run python ops/preuve_cuisine.py              # la preuve, sur l'essai
    uv run python ops/preuve_cuisine.py --locale     # la répétition, en local

Environnement : `ESSAI_DSN` (base de l'essai, administrateur), et k6 installé. Le script ne lit aucune autre
variable.
Garde-fous : l'API visée est écrite en dur (`essai.notre-popote.fr`) ; la base doit être celle de l'essai
(empreinte de sa référence), jamais la prod. Rien n'est affiché que des comptes, des durées et des statuts.
Codes de sortie : 0 preuve complète (ou à blanc réussi), 1 écart ou reste après la preuve, 2 refus d'un
garde-fou, k6 absent ou accès impossible.
"""

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final
from uuid import UUID, uuid4

import measure_plan
from _charge import (
    READ_DURATION,
    Bench,
    Discrepancy,
    K6Run,
    Person,
    Runner,
    Say,
    Target,
    prove,
    read_load,
    run_k6,
)

from popote_api.domain.plan.scaling import Recipe, RecipeStep
from popote_api.domain.recipes.durations import ScaleRule, StepNature, load_type_of

READER_HOUSEHOLDS: Final = 25
RACE_FIRST_NAMES: Final = ("Sam", "Léa", "Noé", "Inès")
RACE_COOKS: Final = len(RACE_FIRST_NAMES)
STEPS_PER_COOK: Final = 3
STEPS: Final = RACE_COOKS * STEPS_PER_COOK
PRESSERS: Final = 25
PLANS: Final = 10
SERVINGS: Final = measure_plan.SERVINGS
STEP_MINUTES: Final = Decimal(5)
START_POLL_S: Final = 1
PLAN_POLL_S: Final = 2  # l'écran relit le travail « chaque seconde ou deux »
PLAN_DEADLINE_S: Final = 300
RACE_DEADLINE_S: Final = 60
HEALTH_READERS: Final = 2
HEALTH_PAUSE_S: Final = 0.5
HEALTH_DURATION: Final = "2m"
HEALTH_P95_TARGET_MS: Final = 300
KITCHEN_PATH: Final = "/api/v1/cooking-sessions/{id}/kitchen"


@dataclass(frozen=True, slots=True)
class Kitchen:
    session: UUID
    members: tuple[UUID, ...]  # les cuisiniers 1, 2… de la session


def kitchen_path(session: UUID) -> str:
    return KITCHEN_PATH.format(id=session)


def chain(title: str) -> Recipe:
    """Trois gestes des mains de 5 minutes, chacun après le précédent : le plan le plus court en donne une
    chaîne à chaque cuisinier de la course, aucun n'attend un autre."""
    steps = tuple(
        RecipeStep(
            rank=rank,
            nature=StepNature.HANDS,
            minutes=STEP_MINUTES,
            scale_rule=ScaleRule.LINEAR,
            appliance=None,
            temperature=None,
            chained=False,
            depends_on=(),
            food=None,
            gesture=None,
            cut=None,
        )
        for rank in range(1, STEPS_PER_COOK + 1)
    )
    return Recipe(title, SERVINGS, steps)


def _ready_session(bench: Bench, household: UUID, menu: Sequence[Recipe]) -> UUID:
    """Une session prête du foyer, son menu écrit en recettes du foyer comme une recette gardée."""
    session = uuid4()
    bench.connection.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, %s, current_date)",
        (session, household, SERVINGS),
    )
    bench.connection.execute("update public.cook_session set state = 'ready' where id = %s", (session,))
    for position, recipe in enumerate(menu):
        recipe_id = uuid4()
        bench.connection.execute(
            "insert into public.recipe (id, owner_household_id, origin, visibility, title, yield_servings)"
            " values (%s, %s, 'manuelle', 'privee', %s, %s)",
            (recipe_id, household, recipe.id, recipe.servings),
        )
        with bench.connection.cursor() as cursor:
            cursor.executemany(
                "insert into public.recipe_step (recipe_id, ordinal, text, load_type, duration_min,"
                " scale_rule, appliance_type, temperature_c, chained)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        recipe_id,
                        step.rank,
                        f"Étape {step.rank}",
                        load_type_of(step.nature),
                        step.minutes,
                        step.scale_rule.value,
                        step.appliance,
                        step.temperature,
                        step.chained,
                    )
                    for step in recipe.steps
                ],
            )
        bench.connection.execute(
            "insert into public.cook_session_recipe (session_id, recipe_id, servings, position)"
            " values (%s, %s, %s, %s)",
            (session, recipe_id, SERVINGS, position),
        )
    return session


def seed_kitchen(bench: Bench, first_names: Sequence[str]) -> Kitchen:
    """Un foyer dont chaque personne est un cuisinier d'une session prête : une chaîne par cuisinier de la
    course."""
    household, members = bench.add_household(first_names)
    with bench.connection.transaction():
        session = _ready_session(
            bench, household, [chain(f"Plat {rank}") for rank in range(1, RACE_COOKS + 1)]
        )
        for rank, member in enumerate(members, start=1):
            bench.connection.execute(
                "insert into public.cook_session_cook (session_id, person_id, rank, present)"
                " values (%s, %s, %s, true)",
                (session, member, rank),
            )
    return Kitchen(session, tuple(members))


def seed_plan_kitchen(bench: Bench, recipe_steps: int | None = None) -> Kitchen:
    """Un foyer d'une personne, dont la session porte le début du menu maximal de `ops/measure_plan.py`
    (par défaut le plus long qu'il accepte), avec ses quatre cuisiniers et ses appareils."""
    household, members = bench.add_household(["Sam"])
    steps = measure_plan.largest_accepted_recipe_steps() if recipe_steps is None else recipe_steps
    with bench.connection.transaction():
        session = _ready_session(bench, household, measure_plan.sized_recipes(steps))
        for rank in range(1, len(measure_plan.COOKS) + 1):
            bench.connection.execute(
                "insert into public.cook_session_cook (session_id, person_id, display_name, rank, present)"
                " values (%s, %s, %s, %s, true)",
                (session, members[0] if rank == 1 else None, None if rank == 1 else f"Invité {rank}", rank),
            )
        for appliance, places in measure_plan.APPLIANCES.items():
            bench.connection.execute(
                "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
                " values (%s, %s, %s, true)",
                (session, appliance, places),
            )
    return Kitchen(session, tuple(members))


def plan_load(
    target: Target,
    kitchens: Sequence[tuple[UUID, Person]],
    *,
    start: bool,
    health: bool = False,
    run: Runner = subprocess.run,
) -> K6Run:
    """Chaque session demande son plan et le suit jusqu'au bout, puis lance la cuisine si `start` ; avec
    `health`, `/api/healthz` est relu pendant ce temps."""
    return run_k6(
        "plans.js",
        {
            "api": target.api,
            "origin": target.origin,
            "sessions": [{"id": str(session), "token": person.token} for session, person in kitchens],
            "start": start,
            "poll_s": START_POLL_S if start else PLAN_POLL_S,
            "deadline_s": PLAN_DEADLINE_S,
            "health": {
                "vus": HEALTH_READERS,
                "pause_s": HEALTH_PAUSE_S,
                "duration": HEALTH_DURATION,
                "p95_ms": HEALTH_P95_TARGET_MS,
            }
            if health
            else None,
        },
        run=run,
    )


def start_kitchens(bench: Bench, target: Target, kitchens: Sequence[Kitchen], say: Say) -> None:
    result = plan_load(
        target,
        [(kitchen.session, bench.open_session(kitchen.members[0])) for kitchen in kitchens],
        start=True,
    )
    started = round(result.value("lancees", "count"))
    cooking = bench.count(
        "select count(*) from public.cook_session where id = any(%s) and state = 'cooking'",
        ([kitchen.session for kitchen in kitchens],),
    )
    if not result.passed or started != len(kitchens) or cooking != len(kitchens):
        raise Discrepancy(f"{started} cuisines lancées sur {len(kitchens)}, {cooking} en cuisine en base")
    say(
        f"   {started} plans calculés et cuisines lancées"
        f" (calcul p95 {result.value('calcul', 'p(95)'):.0f} ms)."
    )


def steps_per_cook(bench: Bench, session: UUID) -> list[int]:
    """Les étapes que le plan lancé donne à chaque cuisinier."""
    return [
        row[0]
        for row in bench.connection.execute(
            "select count(*) from public.cook_step_state where session_id = %s group by cook_index"
            " order by cook_index",
            (session,),
        )
    ]


@dataclass(frozen=True, slots=True)
class Cooked:
    steps_done: int
    gestures: int  # les « Fait » acceptés que la base garde
    state: str


def read_cooked(bench: Bench, session: UUID) -> Cooked:
    row = bench.connection.execute(
        "select (select count(*) from public.cook_step_state"
        "   where session_id = %(session)s and state = 'done'),"
        " (select count(*) from public.cook_gesture where session_id = %(session)s and kind = 'done'),"
        " (select state from public.cook_session where id = %(session)s)",
        {"session": session},
    ).fetchone()
    assert row is not None  # noqa: S101  # un `select` sans `from` rend une ligne
    return Cooked(*row)


def done_discrepancy(done: int, cooked: Cooked) -> str | None:
    """L'écart à « chaque étape faite une fois, puis la session à ranger », ou rien."""
    if done != STEPS:
        return f"{done} « Fait » acceptés pour {STEPS} étapes"
    if (cooked.steps_done, cooked.gestures) != (STEPS, STEPS):
        return (
            f"la base garde {cooked.steps_done} étapes faites et {cooked.gestures} gestes « Fait »"
            f" pour {STEPS} étapes"
        )
    if cooked.state != "to_store":
        return f"après la dernière étape, la session est `{cooked.state}`"
    return None


def done_race(bench: Bench, target: Target, kitchen: Kitchen, say: Say) -> None:
    shares = steps_per_cook(bench, kitchen.session)
    if shares != [STEPS_PER_COOK] * RACE_COOKS:
        # Le débit par personne ne tient la course que pour trois étapes par cuisinier.
        raise Discrepancy(f"le plan donne {shares} étapes aux cuisiniers, au lieu de {STEPS_PER_COOK} chacun")
    people = [bench.open_session(member) for member in kitchen.members]
    result = run_k6(
        "faits.js",
        {
            "api": target.api,
            "origin": target.origin,
            "session": str(kitchen.session),
            "tokens": [person.token for person in people],
            "pressers": PRESSERS,
            "deadline_s": RACE_DEADLINE_S,
        },
    )
    done, refused = round(result.value("faits", "count")), round(result.value("refus", "count"))
    discrepancy = done_discrepancy(done, read_cooked(bench, kitchen.session))
    if discrepancy is None and not result.passed:
        discrepancy = "un « Fait » ou une lecture a reçu une autre réponse que celles attendues"
    if discrepancy is not None:
        raise Discrepancy(discrepancy)
    say(
        f"   {done} « Fait » acceptés, {refused} refusés (carte passée ou tout cuit),"
        f" {round(result.value('reprises', 'count'))} reprises ; la base garde {STEPS} étapes faites."
    )


def plans_under_load(bench: Bench, target: Target, kitchens: Sequence[Kitchen], say: Say) -> bool:
    result = plan_load(
        target,
        [(kitchen.session, bench.open_session(kitchen.members[0])) for kitchen in kitchens],
        start=False,
        health=True,
    )
    planned = round(result.value("plans_faits", "count"))
    computed = bench.count(
        "select count(*) from public.cook_session where id = any(%s) and current_plan_id is not null",
        ([kitchen.session for kitchen in kitchens],),
    )
    if planned != len(kitchens) or computed != len(kitchens):
        raise Discrepancy(f"{planned} plans calculés sur {len(kitchens)}, {computed} en base")
    p95 = result.value("http_req_duration{scenario:sante}", "p(95)")
    say(
        f"   {planned} plans calculés, le dernier en {result.value('calcul', 'max') / 1000:.0f} s ;"
        f" /api/healthz p95 {p95:.0f} ms (cible {HEALTH_P95_TARGET_MS} ms) :"
        f" {'tenu' if result.passed else 'DÉPASSÉ'}."
    )
    return result.passed


def stages(bench: Bench, target: Target, say: Say) -> bool:
    say(f"1. {READER_HOUSEHOLDS + 1} cuisines prêtes et {PLANS} sessions au plus grand menu accepté.")
    readers = [seed_kitchen(bench, RACE_FIRST_NAMES[:2]) for _ in range(READER_HOUSEHOLDS)]
    race_kitchen = seed_kitchen(bench, RACE_FIRST_NAMES)
    largest = [seed_plan_kitchen(bench) for _ in range(PLANS)]
    say(f"2. {len(readers) + 1} plans demandés, puis « C'est parti ! » :")
    start_kitchens(bench, target, [*readers, race_kitchen], say)
    cooks = [(kitchen.session, member) for kitchen in readers for member in kitchen.members]
    say(f"3. {len(cooks)} cuisiniers lisent leur cuisine pendant {READ_DURATION} :")
    held = read_load(
        target,
        [bench.open_session(member) for _, member in cooks],
        KITCHEN_PATH,
        say,
        paths=[kitchen_path(session) for session, _ in cooks],
        revalidate=True,
    )
    say(f"4. {PRESSERS} téléphones font « Fait » sur les {STEPS} étapes d'une même cuisine :")
    done_race(bench, target, race_kitchen, say)
    say(f"5. {PLANS} plus grands plans ensemble, /api/healthz relu pendant le calcul :")
    return plans_under_load(bench, target, largest, say) and held


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(argv, environ, say, description="Preuve de charge de la cuisine (S14).", stages=stages)


if __name__ == "__main__":
    sys.exit(main())
