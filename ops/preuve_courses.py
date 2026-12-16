#!/usr/bin/env python3
"""Mesure le p95 de la liste de courses et de « Tout ranger » sur un an d'historique (Cuisiner C10).

La preuve se fait sur l'essai : la borne est de 100 ms côté base, pour chacune des deux fonctions.
`tests/integration/test_courses_perf.py` rejoue la même mesure en local, à chaque CI. Le script ne tourne pas
en CI contre l'essai.

Tout se passe dans une transaction, toujours annulée : rien ne reste, ni le foyer, ni ses personnes, ni
les statistiques de `analyze`.
1. Le chargement : un foyer de deux personnes, Sam et Léa, 40 recettes de 10 ingrédients chacune, et un an
   de sessions rangées, une par semaine, de 3 recettes (52). Leurs listes d'avant ont laissé 60 lignes
   cochées sur des aliments que le menu du moment ne demande plus : la liste revérifie chacune contre
   l'historique. Trois sessions ouvertes : une en courses (4 recettes), une au menu (4 recettes) et une à
   ranger (3 recettes, « C'est cuit ! » dit) : 60 aliments à acheter, à prendre au placard ou à réserver
   pour la cuisine. Le placard tient 30 de ces aliments, 15 assez pour les couvrir, et 30 produits sans
   aliment. Chaque aliment du menu a son prix, vu il y a un à dix mois. Puis Léa coche 30 lignes et ajoute
   5 articles d'entretien ou d'hygiène, sous leur nom du catalogue : un article d'un autre rayon compte comme
   alimentaire, et son prix inconnu ôterait l'estimation de la liste.
2. La liste : 300 appels de `public.cuisiner_lit_la_liste` (la lecture de `GET /api/v1/shopping-list`), sous
   le rôle `authenticated`, avec la revendication de Sam. Le cas courant du magasin : deux personnes qui
   relisent la liste pendant qu'elles cochent.
3. Le rangement : 300 appels de `public.cuisiner_range_la_session` sur la session à ranger (12 barquettes, le
   placard débité de ses 20 aliments), chacun dans un point de sauvegarde annulé : chaque appel range pour la
   première fois. La fonction est `security definer` : l'appel sous le rôle de connexion exécute le même code
   que sous `popote_api`, seul celui-ci a le droit de l'appeler.
4. La durée d'un appel est mesurée par la base, dans `explain (analyze, buffers)` : planification plus
   exécution, sans le trajet réseau. La sortie : p50, p95 et p99 (rang le plus proche) de chaque fonction,
   puis le plan de leur appel le plus lent. Ce plan ne montre que l'appel (durée et pages lues) : une
   fonction `security definer` ne se déplie pas.

Usage :
    uv run python ops/preuve_courses.py      # la base locale
    set -a; . ~/.config/popote/secrets.env; set +a
    PREUVE_COURSES_DSN="$ESSAI_DSN" uv run python ops/preuve_courses.py   # l'essai

Environnement :
- `PREUVE_COURSES_DSN` : la base mesurée (la base locale si la variable est vide). Elle n'est jamais affichée.
- `ESSAI_REF` ou `ESSAI_SUPABASE_URL` : la liste blanche d'une base distante.
Garde-fous : la prod est refusée, de même que toute base distante hors de la liste blanche, avant toute
connexion.
Codes de sortie : 0 les deux p95 dans la borne, 1 l'un au-delà, 2 refus d'un garde-fou ou accès impossible.
"""

import json
import math
import os
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

import psycopg
from aligne_droits import (
    AlignmentError,
    allowed_refs_for_dsn,
    check_target_dsn,
    check_target_dsn_allowed,
)
from psycopg.types.json import Jsonb

LOCAL_DATABASE: Final = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
CALLS: Final = 300
P95_LIMIT_MS: Final = 100.0
HISTORY_WEEKS: Final = 52
CHECKED_LINES: Final = 30
MANUAL_ARTICLES: Final = ("Piles", "Éponges", "Papier toilette", "Lessive", "Sacs congélation")
DURATION = re.compile(r"(Planning|Execution) Time: ([0-9.]+) ms")

# Les identifiants dérivent de la graine, le foyer en texte (`md5(graine || ...)::uuid`) : les lignes se
# relient sans table de passage. Paramètres : foyer, graine, sam, lea, semaines (l'historique), et les trois
# sessions ouvertes : en_courses, au_menu, a_ranger.
# La recette r prend les aliments 5r à 5r + 9 : deux recettes voisines en partagent cinq, comme l'oignon et
# l'huile d'un vrai menu. Les sessions ouvertes prennent les recettes 0 à 10, donc les aliments 0 à 59.
LOAD: Final[tuple[LiteralString, ...]] = (
    "insert into public.household (id, name) values (%(foyer)s, 'Preuve Courses')",
    """
    insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
    select '00000000-0000-0000-0000-000000000000', personne, 'authenticated', 'authenticated',
           'preuve-' || replace(personne::text, '-', '') || '@example.com', now(), now(), now()
      from unnest(array[%(sam)s, %(lea)s]::uuid[]) as personne
    """,
    """
    insert into public.user_profile (id, household_id, display_name)
    values (%(sam)s, %(foyer)s, 'Sam'), (%(lea)s, %(foyer)s, 'Léa')
    """,
    # Les mêmes aliments sur toutes les bases, par leur code CIQUAL (l'identifiant naît au semis). Des noms
    # distincts et courts : le prix d'un foyer est unique par libellé, une ligne de liste a 80 caractères au
    # plus.
    """
    create temporary table preuve_aliment on commit drop as
    select (row_number() over (order by f.source_code) - 1)::int as n, f.id, f.name
      from (select distinct on (lower(f.name)) f.id, f.name, f.source_code
              from public.food f
             where char_length(f.name) <= 80
             order by lower(f.name), f.source_code) f
     order by f.source_code
     limit 120
    """,
    """
    insert into public.recipe (id, owner_household_id, origin, visibility, title)
    select md5(%(graine)s || ':recette:' || r)::uuid, %(foyer)s, 'manuelle', 'privee', 'Plat ' || r
      from generate_series(0, 39) as r
    """,
    """
    insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference)
    select md5(%(graine)s || ':recette:' || r)::uuid, k, (50 + 10 * k) || ' g ' || a.name, a.id,
           50 + 10 * k, 'g', 50 + 10 * k
      from generate_series(0, 39) as r, generate_series(0, 9) as k
      join preuve_aliment a on true
     where a.n = (5 * r + k) %% 120
    """,
    # Une session par semaine, née au menu : la garde de `cook_session` refuse toute autre naissance.
    """
    insert into public.cook_session (id, household_id, created_by, target_servings, day, created_on,
                                     created_at)
    select md5(%(graine)s || ':rangee:' || w)::uuid, %(foyer)s, %(sam)s, 12, public.aujourdhui() - 7 * w,
           public.aujourdhui() - 7 * w - 1, now() - (7 * w + 1) * interval '1 day'
      from generate_series(1, %(semaines)s) as w
    """,
    """
    insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)
    select md5(%(graine)s || ':rangee:' || w)::uuid,
           md5(%(graine)s || ':recette:' || (3 * w + j) %% 40)::uuid, 'Plat ' || (3 * w + j) %% 40, 4, j
      from generate_series(1, %(semaines)s) as w, generate_series(0, 2) as j
    """,
    """
    insert into public.cook_session (id, household_id, created_by, target_servings, created_on, created_at)
    select s.id, %(foyer)s, %(sam)s, 16, public.aujourdhui(), now() - (4 - s.rank) * interval '1 hour'
      from unnest(array[%(en_courses)s, %(au_menu)s, %(a_ranger)s]::uuid[]) with ordinality as s (id, rank)
    """,
    """
    insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)
    select case r / 4 when 0 then %(en_courses)s::uuid when 1 then %(au_menu)s::uuid
                      else %(a_ranger)s::uuid end,
           md5(%(graine)s || ':recette:' || r)::uuid, 'Plat ' || r, 4, r %% 4
      from generate_series(0, 10) as r
    """,
    # Au menu, puis prêtes : toutes, sauf celle qui reste au menu (une session prête n'y revient pas).
    """
    update public.cook_session set state = 'ready'
     where household_id = %(foyer)s and id <> %(au_menu)s
    """,
    "update public.cook_session set state = 'shopping' where id = %(en_courses)s",
    # Les aliments pairs du menu, au placard : un sur deux assez pour couvrir tout le menu, l'autre en reste.
    """
    insert into public.stock_item (household_id, label, food_id, quantity, unit, location)
    select %(foyer)s, a.name, a.id, case when a.n %% 4 = 0 then 2000 else 50 end, 'g', 'placard'
      from preuve_aliment a
     where a.n < 60 and a.n %% 2 = 0
    """,
    """
    insert into public.stock_item (household_id, label, quantity, unit, location)
    select %(foyer)s, 'Produit ' || n, n %% 3 + 1, 'pot', 'placard'
      from generate_series(0, 29) as n
    """,
    """
    insert into public.household_price (household_id, label, food_id, unit, avg_price_eur, last_price_eur,
                                        observations, last_seen_at)
    select %(foyer)s, a.name, a.id, 'kg', 3 + a.n %% 7, 3.2 + a.n %% 7, 4,
           now() - (a.n %% 10 + 1) * interval '30 days'
      from preuve_aliment a
     where a.n < 60
    """,
    # Les lignes cochées des listes d'avant, sur des aliments que le menu du moment ne demande plus.
    """
    insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at)
    select %(foyer)s, 'food:' || a.id, a.id, a.name, '[{"amount": 250, "unit": "g"}]',
           case when a.n %% 2 = 0 then %(sam)s::uuid else %(lea)s::uuid end,
           now() - (a.n %% 50 + 2) * interval '7 days'
      from preuve_aliment a
     where a.n >= 60
    """,
)
SESSION_STEPS: Final[tuple[LiteralString, ...]] = (
    "update public.cook_session set state = 'cooking', started_at = created_at where id = %s",
    "update public.cook_session_recipe set cooked = true where session_id = %s",
    "update public.cook_session set state = 'to_store', ended_at = created_at + interval '3 hours'"
    " where id = %s",
)
STORE_THE_SESSION: Final[LiteralString] = "update public.cook_session set state = 'stored' where id = %s"
PREPARE_THE_DRESSING: Final[LiteralString] = "select private.cuisiner_prepare_le_dressage(%s)"
HISTORY: Final[LiteralString] = """
    select id from public.cook_session
     where household_id = %(foyer)s and state = 'ready' and id <> %(a_ranger)s
     order by created_at
"""
# Sans statistiques, le planificateur jugerait des tables vides ; elles s'annulent avec la transaction.
ANALYZE: Final[LiteralString] = (
    "analyze public.cook_session, public.cook_session_recipe, public.recipe, public.recipe_ingredient,"
    " public.stock_item, public.household_price, public.shopping_line, public.cook_dressing_recipe"
)

COUNT_VOLUME: Final[LiteralString] = """
    select (select count(*) from public.cook_session where household_id = %(foyer)s),
           (select count(*) from public.cook_session
             where household_id = %(foyer)s and state not in ('stored', 'stopped', 'cancelled')),
           (select count(*) from public.recipe where owner_household_id = %(foyer)s),
           (select count(*) from public.stock_item where household_id = %(foyer)s),
           (select count(*) from public.household_price where household_id = %(foyer)s),
           (select count(*) from public.shopping_line where household_id = %(foyer)s)
"""
AS_PERSON: Final[LiteralString] = "set local role authenticated"
AS_CONNECTION: Final[LiteralString] = "reset role"
CLAIM: Final[LiteralString] = "select set_config('request.jwt.claims', %s, true)"
READ_LIST: Final[LiteralString] = "select public.cuisiner_lit_la_liste()"
EXPLAIN_LIST: Final[LiteralString] = "explain (analyze, buffers) select public.cuisiner_lit_la_liste()"
CHECK: Final[LiteralString] = "select public.cuisiner_coche(%s, %s, %s)"
ADD: Final[LiteralString] = "select public.cuisiner_ajoute_un_article(%s, %s, null)"
# Les barquettes que la route calcule à partir du dressage : une par part, l'une à Sam, l'autre à Léa.
LOTS: Final[LiteralString] = """
    select jsonb_agg(jsonb_build_object(
             'recipe_id', d.recipe_id, 'for_user_id', case when n %% 2 = 0 then %(sam)s else %(lea)s end,
             'location', case when n <= 2 then 'frigo' else 'congelateur' end, 'grams', 350, 'kcal', 520,
             'protein_g', 32, 'fiber_g', 6, 'carb_g', 55, 'fat_g', 16, 'kcal_margin', 40,
             'protein_g_margin', 4))
      from public.cook_dressing_recipe d
     cross join generate_series(1, d.containers) as n
     where d.session_id = %(a_ranger)s and d.cooked
"""
DEBITS: Final[LiteralString] = """
    select jsonb_agg(jsonb_build_object('kind', 'consume', 'food_id', i.food_id, 'measure', 'mass',
                                        'remove', 100)
                     order by i.food_id)
      from (select distinct i.food_id
              from public.cook_session_recipe c
              join public.recipe_ingredient i on i.recipe_id = c.recipe_id
             where c.session_id = %(a_ranger)s) i
"""
STORAGE_INPUT: Final[LiteralString] = """
    select dressing_version, (public.maintenant() at time zone 'Europe/Paris')::date
      from public.cook_session where id = %(a_ranger)s
"""
STORE: Final[LiteralString] = "select public.cuisiner_range_la_session(%s, %s, %s, %s, %s, %s, %s)"
EXPLAIN_STORE: Final[LiteralString] = (
    "explain (analyze, buffers) select public.cuisiner_range_la_session(%s, %s, %s, %s, %s, %s, %s)"
)


class ImpossibleMeasureError(Exception):
    pass


@dataclass(frozen=True)
class Volume:
    sessions: int
    open_sessions: int
    recipes: int
    products: int
    prices: int
    lines: int


@dataclass(frozen=True)
class Timing:
    durations_ms: tuple[float, ...]
    slowest_plan: str

    def percentile(self, rank: int) -> float:
        """Le centile au rang le plus proche : une durée vraiment mesurée, jamais une interpolation."""
        ordered = sorted(self.durations_ms)
        return ordered[math.ceil(rank / 100 * len(ordered)) - 1]


@dataclass(frozen=True)
class Result:
    household: UUID
    volume: Volume
    shopping_list: Mapping[str, Any]
    storage: Mapping[str, Any]
    shopping_list_ms: Timing
    storage_ms: Timing


def household_parameters() -> dict[str, Any]:
    """Les paramètres de `LOAD` pour un foyer neuf."""
    household = uuid4()
    return {
        "foyer": household,
        "graine": str(household),
        "sam": uuid4(),
        "lea": uuid4(),
        "semaines": HISTORY_WEEKS,
        "en_courses": uuid4(),
        "au_menu": uuid4(),
        "a_ranger": uuid4(),
    }


def load_household(connection: psycopg.Connection[Any], parameters: Mapping[str, Any]) -> None:
    """Le chargement de l'étape 1, dans la transaction de l'appelant (sa table de travail meurt avec elle).

    Les tables restent sans statistiques fraîches : à l'appelant de lancer `ANALYZE` une fois chargé.
    """
    for statement in LOAD:
        connection.execute(statement, parameters)
    _store_the_history(connection, parameters)
    for step in SESSION_STEPS:
        connection.execute(step, (parameters["a_ranger"],))
    connection.execute(PREPARE_THE_DRESSING, (parameters["a_ranger"],))
    _shop_as(connection, parameters["lea"])


def measure(connection: psycopg.Connection[Any]) -> Result:
    """Charge le foyer, mesure, puis annule tout : la base ressort telle qu'elle était entrée."""
    parameters = household_parameters()
    with connection.transaction(force_rollback=True):
        connection.execute("set local statement_timeout = '30s'; set local lock_timeout = '5s'")
        load_household(connection, parameters)
        connection.execute(ANALYZE)
        counts = connection.execute(COUNT_VOLUME, parameters).fetchone()
        assert counts is not None  # noqa: S101  # un `select` sans `from` rend une ligne
        storage, storage_ms = _measure_storage(connection, parameters)
        _act_as(connection, parameters["sam"])
        row = connection.execute(READ_LIST).fetchone()
        if row is None or row[0] is None:
            raise ImpossibleMeasureError("la liste de Sam est vide : la mesure ne mesurerait rien")
        shopping_list_ms = _timing(connection, EXPLAIN_LIST, lambda: ())
    return Result(
        household=parameters["foyer"],
        volume=Volume(*counts),
        shopping_list=row[0],
        storage=storage,
        shopping_list_ms=shopping_list_ms,
        storage_ms=storage_ms,
    )


def _store_the_history(connection: psycopg.Connection[Any], parameters: Mapping[str, Any]) -> None:
    """Une session à la fois : un foyer n'en a qu'une en cuisine (`cook_session_une_active`)."""
    for (session,) in connection.execute(HISTORY, parameters).fetchall():
        for step in SESSION_STEPS:
            connection.execute(step, (session,))
        connection.execute(STORE_THE_SESSION, (session,))


def _act_as(connection: psycopg.Connection[Any], person: UUID) -> None:
    connection.execute(AS_PERSON)
    connection.execute(CLAIM, (json.dumps({"sub": str(person), "role": "authenticated"}),))


def read_list_as(connection: psycopg.Connection[Any], person: UUID) -> Mapping[str, Any]:
    """La liste que lit `person`, par la fonction de la route ; la connexion reprend ensuite son rôle."""
    _act_as(connection, person)
    row = connection.execute(READ_LIST).fetchone()
    connection.execute(AS_CONNECTION)
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    return row[0]


def lines_to_buy(shopping_list: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Les lignes encore à acheter, dans l'ordre de leur clé."""
    return sorted(
        (line for aisle in shopping_list["aisles"] for line in aisle["lines"] if line["state"] == "to_buy"),
        key=lambda line: line["line_key"],
    )


def _shop_as(connection: psycopg.Connection[Any], person: UUID) -> None:
    """Coche les premières lignes à acheter, puis ajoute les articles, par les fonctions des routes."""
    to_buy = lines_to_buy(read_list_as(connection, person))
    _act_as(connection, person)
    if len(to_buy) < CHECKED_LINES:
        raise ImpossibleMeasureError(
            f"{len(to_buy)} lignes à acheter, moins que les {CHECKED_LINES} à cocher"
        )
    for line in to_buy[:CHECKED_LINES]:
        _expect_ok(connection, CHECK, (line["line_key"], Jsonb(line["to_buy"]), line["version"]))
    for label in MANUAL_ARTICLES:
        _expect_ok(connection, ADD, (uuid4(), label))
    connection.execute(AS_CONNECTION)


def _expect_ok(
    connection: psycopg.Connection[Any], statement: LiteralString, arguments: tuple[Any, ...]
) -> None:
    row = connection.execute(statement, arguments).fetchone()
    if row is None or row[0]["status"] != "ok":
        raise ImpossibleMeasureError(f"le chargement a été refusé : {row[0] if row else None}")


def _measure_storage(
    connection: psycopg.Connection[Any], parameters: Mapping[str, Any]
) -> tuple[Mapping[str, Any], Timing]:
    lots = connection.execute(LOTS, parameters).fetchone()
    debits = connection.execute(DEBITS, parameters).fetchone()
    version = connection.execute(STORAGE_INPUT, parameters).fetchone()
    assert lots is not None and debits is not None and version is not None  # noqa: S101  # des agrégats
    dressing_version, cooked_on = version

    def call() -> tuple[Any, ...]:
        # Une clé neuve : un appel qui la trouverait déjà rendrait le rejeu, pas le rangement mesuré.
        key = uuid4()
        return (
            parameters["sam"],
            parameters["a_ranger"],
            key,
            dressing_version,
            cooked_on,
            Jsonb(lots[0]),
            Jsonb(debits[0]),
        )

    with connection.transaction(force_rollback=True):
        row = connection.execute(STORE, call()).fetchone()
    assert row is not None  # noqa: S101  # un `select` de fonction rend toujours une ligne
    if row[0]["status"] != "ok":
        raise ImpossibleMeasureError(f"la session ne se range pas : {row[0]}")
    storage = {"status": row[0]["status"], "portions": len(row[0]["portion_ids"])}
    return storage, _timing(connection, EXPLAIN_STORE, call)


def _timing(
    connection: psycopg.Connection[Any], statement: LiteralString, arguments: Callable[[], tuple[Any, ...]]
) -> Timing:
    """Chaque appel dans un point de sauvegarde annulé : le rangement repart de la même session à chaque fois.

    La liste, en lecture seule, n'en a pas besoin ; le point de sauvegarde reste hors de la durée mesurée.
    """
    plans = []
    for _ in range(CALLS):
        with connection.transaction(force_rollback=True):
            plans.append(_explain(connection, statement, arguments()))
    _, slowest_plan = max(plans, key=lambda plan: plan[0])
    return Timing(durations_ms=tuple(duration for duration, _ in plans), slowest_plan=slowest_plan)


def _explain(
    connection: psycopg.Connection[Any], statement: LiteralString, arguments: tuple[Any, ...]
) -> tuple[float, str]:
    plan = "\n".join(str(line[0]) for line in connection.execute(statement, arguments))
    return sum(float(duration) for _, duration in DURATION.findall(plan)), plan


def _report(name: str, timing: Timing) -> str:
    return (
        f"{name} : {len(timing.durations_ms)} appels ; p50 {timing.percentile(50):.1f} ms, "
        f"p95 {timing.percentile(95):.1f} ms, p99 {timing.percentile(99):.1f} ms (borne du p95 : "
        f"{P95_LIMIT_MS:.0f} ms)"
    )


def main() -> int:
    dsn = os.environ.get("PREUVE_COURSES_DSN") or LOCAL_DATABASE
    try:
        check_target_dsn(dsn)
        check_target_dsn_allowed(dsn, allowed_refs_for_dsn())
    except AlignmentError as refusal:
        print(f"refusé : {refusal}", file=sys.stderr)
        return 2
    try:
        # Pas d'instruction préparée : le pooler (mode transaction) change de serveur entre deux transactions.
        with psycopg.connect(dsn, prepare_threshold=None, connect_timeout=15) as connection:
            result = measure(connection)
    except ImpossibleMeasureError as error:
        print(f"mesure impossible : {error}", file=sys.stderr)
        return 2
    except psycopg.Error as error:
        # Ni le message ni la cause : celui d'une connexion refusée cite l'hôte et l'utilisateur.
        print(f"accès impossible : {type(error).__name__} {error.sqlstate or ''}", file=sys.stderr)
        return 2
    print(result.volume)
    for name, timing in (("La liste", result.shopping_list_ms), ("Le rangement", result.storage_ms)):
        print(_report(name, timing))
        print("Plan de l'appel le plus lent :")
        print(timing.slowest_plan)
    within = all(
        timing.percentile(95) <= P95_LIMIT_MS for timing in (result.shopping_list_ms, result.storage_ms)
    )
    return 0 if within else 1


if __name__ == "__main__":
    sys.exit(main())
