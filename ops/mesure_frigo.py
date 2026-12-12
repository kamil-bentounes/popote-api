#!/usr/bin/env python3
"""Mesure le p95 de `public.frigo_etat` sur un foyer d'un an d'historique (plan « Semaine et Frigo », W8d).

La preuve se fait sur l'essai : la borne est de 100 ms côté base. `tests/integration/test_frigo_perf.py`
rejoue la même mesure en local, à chaque CI. Le script ne tourne pas en CI contre l'essai.

Tout se passe dans une transaction, toujours annulée : rien ne reste, ni le foyer, ni ses personnes, ni
les statistiques de `analyze`.
1. Le chargement : un foyer de deux personnes, Sam et Léa, et un an d'historique jusqu'à aujourd'hui : leurs
   midis et leurs dîners mangés (1 464 cases), 360 barquettes mangées au dîner, 20 jetées. Puis 40
   barquettes vivantes : 4 plats de 4 au frigo, cuits aujourd'hui, dont 2 de chacun prévues demain ou
   après-demain ; 6 plats de 4 au congélateur, dont 2 de chacun des 4 premiers prévues de J+3 à J+6 (« à
   sortir » sur la carte, pas encore demain). Enfin 20 produits par lieu : 5 dont la date est passée, 10
   datés, 5 sans date.
2. Le pire cas, à toute heure : rien à jeter, rien à sortir demain, aucun devenir en attente, rien à manger
   aujourd'hui. La bulle passe donc toutes ses situations avant de dire `all_fresh`.
3. La mesure : 300 appels de `public.frigo_etat`, sous le rôle `authenticated`, avec la revendication de
   Sam, chacun dans `explain (analyze, buffers)`. La durée d'un appel est mesurée par la base :
   planification plus exécution, sans le trajet réseau.
4. La sortie : p50, p95 et p99 (rang le plus proche), puis le plan de l'appel le plus lent. Ce plan ne
   montre que l'appel (durée et pages lues) : une fonction `security definer` ne se déplie pas.

Usage :
    uv run python ops/mesure_frigo.py      # la base locale
    set -a; . ~/.config/popote/secrets.env; set +a
    MESURE_FRIGO_DSN="$ESSAI_DSN" uv run python ops/mesure_frigo.py   # l'essai

Environnement :
- `MESURE_FRIGO_DSN` : la base mesurée (la base locale si la variable est vide). Elle n'est jamais affichée.
- `ESSAI_REF` ou `ESSAI_SUPABASE_URL` : la liste blanche d'une base distante.
Garde-fous : la prod est refusée, de même que toute base distante hors de la liste blanche, avant toute
connexion.
Codes de sortie : 0 p95 dans la borne, 1 p95 au-delà, 2 refus d'un garde-fou ou accès impossible.
"""

import json
import math
import os
import re
import sys
from collections.abc import Mapping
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

LOCAL_DATABASE: Final = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
CALLS: Final = 300
P95_LIMIT_MS: Final = 100.0
HISTORY_DAYS: Final = 365
DURATION = re.compile(r"(Planning|Execution) Time: ([0-9.]+) ms")

# Les identifiants dérivent de la graine, le foyer en texte (`md5(graine || ...)::uuid`) : les lignes se
# relient sans table de passage. Paramètres : foyer, graine, sam, lea, historique (le nombre de jours passés).
# Le jour est celui de la base (`public.aujourdhui()`), celui que `frigo_etat` lira. Un plat vivant est une
# recette cuite (ou congelée) à un seul instant : ses quatre barquettes ont le même `dish_id`.
LOAD: Final[tuple[LiteralString, ...]] = (
    "insert into public.household (id, name) values (%(foyer)s, 'Mesure Frigo')",
    """
    insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
    select '00000000-0000-0000-0000-000000000000', personne, 'authenticated', 'authenticated',
           'mesure-' || replace(personne::text, '-', '') || '@example.com', now(), now(), now()
      from unnest(array[%(sam)s, %(lea)s]::uuid[]) as personne
    """,
    """
    insert into public.user_profile (id, household_id, display_name)
    values (%(sam)s, %(foyer)s, 'Sam'), (%(lea)s, %(foyer)s, 'Léa')
    """,
    """
    insert into public.recipe (id, owner_household_id, origin, visibility, title)
    select md5(%(graine)s || ':recette:' || n)::uuid, %(foyer)s, 'manuelle', 'privee', 'Plat ' || n
      from generate_series(0, 9) as n
    """,
    # Les barquettes des 180 derniers jours, une par personne et par jour : le dîner les mange plus bas.
    """
    insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g,
                                fat_g, prepared_at, expires_at)
    select md5(%(graine)s || ':part:' || jour || ':' || personne)::uuid, %(foyer)s,
           md5(%(graine)s || ':recette:' || jour %% 10)::uuid, 'Plat ' || jour %% 10, 340, 480, 31, 5, 40, 15,
           public.aujourdhui() - jour - 1, public.aujourdhui() - jour + 3
      from generate_series(1, 180) as jour, generate_series(0, 1) as personne
    """,
    """
    insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, state,
                                prepared_at, expires_at)
    select %(foyer)s, 'Plat jeté ' || n, 340, 480, 31, 5, 40, 15, 'jetee',
           public.aujourdhui() - 10 * n, public.aujourdhui() - 10 * n + 4
      from generate_series(1, 20) as n
    """,
    """
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, eaten_at)
    select %(foyer)s, case personne when 0 then %(sam)s::uuid else %(lea)s::uuid end,
           public.aujourdhui() - jour, repas, 'mange',
           case when repas = 'diner' and jour between 1 and 180
                then md5(%(graine)s || ':part:' || jour || ':' || personne)::uuid end,
           least(now(), (public.aujourdhui() - jour
                         + case repas when 'diner' then time '20:00' else time '12:30' end)
                        at time zone 'Europe/Paris')
      from generate_series(0, %(historique)s) as jour, unnest(array['dejeuner', 'diner']) as repas,
           generate_series(0, 1) as personne
    """,
    # Au frigo, les plats 0 à 3 cuits aujourd'hui : à jeter à J+4 seulement, rien à manger aujourd'hui.
    """
    insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g,
                                fat_g, prepared_at)
    select md5(%(graine)s || ':vivante:' || plat || ':' || n)::uuid, %(foyer)s,
           md5(%(graine)s || ':recette:' || plat)::uuid, 'Plat ' || plat, 340, 480, 31, 5, 40, 15, now()
      from generate_series(0, 3) as plat, generate_series(0, 3) as n
    """,
    # Au congélateur, les plats 4 à 9, congelés il y a dix jours : bons encore 80 jours.
    """
    insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g,
                                fat_g, location, prepared_at, frozen_at)
    select md5(%(graine)s || ':vivante:' || plat || ':' || n)::uuid, %(foyer)s,
           md5(%(graine)s || ':recette:' || plat)::uuid, 'Plat ' || plat, 340, 480, 31, 5, 40, 15,
           'congelateur', now() - interval '11 days', now() - interval '10 days'
      from generate_series(4, 9) as plat, generate_series(0, 3) as n
    """,
    # Deux barquettes de chacun des plats 0 à 7, une par personne : les plats du frigo demain ou après-demain,
    # midi ou soir ; ceux du congélateur à midi de J+3 à J+6, jamais demain (rien à sortir, à toute heure).
    """
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    select %(foyer)s, case personne when 0 then %(sam)s::uuid else %(lea)s::uuid end,
           public.aujourdhui() + case when plat < 4 then 1 + plat / 2 else plat - 1 end,
           case when plat < 4 and plat %% 2 = 1 then 'diner' else 'dejeuner' end, 'prevu',
           md5(%(graine)s || ':vivante:' || plat || ':' || personne)::uuid
      from generate_series(0, 7) as plat, generate_series(0, 1) as personne
    """,
    """
    insert into public.stock_item (household_id, label, quantity, unit, location, frozen_at, expires_at)
    select %(foyer)s, 'Produit ' || lieu || ' ' || n, n + 1, 'pot', lieu,
           case lieu when 'congelateur' then now() - interval '30 days' end,
           case when n < 5 then now() - (n + 1) * interval '1 day'
                when n < 15 then now() + n * interval '1 day' end
      from unnest(array['frigo', 'congelateur', 'placard']) as lieu, generate_series(0, 19) as n
    """,
    # Sans statistiques, le planificateur jugerait des tables vides ; elles s'annulent avec la transaction.
    "analyze public.portion, public.meal_slot, public.stock_item, public.part_fate_pending",
)

COUNT_VOLUME: Final[LiteralString] = """
    select (select count(*) from public.meal_slot where household_id = %(foyer)s),
           (select count(*) from public.portion where household_id = %(foyer)s),
           (select count(*) from public.portion where household_id = %(foyer)s
                                                  and state in ('au_frais', 'decongelee')),
           (select count(*) from public.stock_item where household_id = %(foyer)s)
"""
CLAIM: Final[LiteralString] = "select set_config('request.jwt.claims', %s, true)"
READ_FRIDGE: Final[LiteralString] = "select public.frigo_etat(null)"
EXPLAIN_FRIDGE: Final[LiteralString] = "explain (analyze, buffers) select public.frigo_etat(null)"


class EmptyFridgeError(Exception):
    pass


@dataclass(frozen=True)
class Volume:
    slots: int
    portions: int
    live_portions: int
    products: int


@dataclass(frozen=True)
class Result:
    household: UUID
    volume: Volume
    fridge: Mapping[str, Any]
    durations_ms: tuple[float, ...]
    slowest_plan: str

    def percentile(self, rank: int) -> float:
        """Le centile au rang le plus proche : une durée vraiment mesurée, jamais une interpolation."""
        ordered = sorted(self.durations_ms)
        return ordered[math.ceil(rank / 100 * len(ordered)) - 1]


def measure(connection: psycopg.Connection[Any]) -> Result:
    """Charge le foyer, mesure, puis annule tout : la base ressort telle qu'elle était entrée."""
    household, sam, lea = uuid4(), uuid4(), uuid4()
    parameters = {
        "foyer": household,
        "graine": str(household),
        "sam": sam,
        "lea": lea,
        "historique": HISTORY_DAYS,
    }
    with connection.transaction(force_rollback=True):
        connection.execute("set local statement_timeout = '30s'; set local lock_timeout = '5s'")
        for statement in LOAD:
            connection.execute(statement, parameters)
        counts = connection.execute(COUNT_VOLUME, parameters).fetchone()
        assert counts is not None  # noqa: S101  # un `select` sans `from` rend une ligne
        volume = Volume(*counts)
        connection.execute("set local role authenticated")
        connection.execute(CLAIM, (json.dumps({"sub": str(sam), "role": "authenticated"}),))
        row = connection.execute(READ_FRIDGE).fetchone()
        if row is None or row[0] is None:
            raise EmptyFridgeError("le frigo de Sam est vide : la mesure ne mesurerait rien")
        plans = [_explain(connection) for _ in range(CALLS)]
    _, slowest_plan = max(plans, key=lambda plan: plan[0])
    return Result(
        household=household,
        volume=volume,
        fridge=row[0],
        durations_ms=tuple(duration for duration, _ in plans),
        slowest_plan=slowest_plan,
    )


def _explain(connection: psycopg.Connection[Any]) -> tuple[float, str]:
    plan = "\n".join(str(line[0]) for line in connection.execute(EXPLAIN_FRIDGE))
    return sum(float(duration) for _, duration in DURATION.findall(plan)), plan


def main() -> int:
    dsn = os.environ.get("MESURE_FRIGO_DSN") or LOCAL_DATABASE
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
    except EmptyFridgeError as error:
        print(f"mesure impossible : {error}", file=sys.stderr)
        return 2
    except psycopg.Error as error:
        # Ni le message ni la cause : celui d'une connexion refusée cite l'hôte et l'utilisateur.
        print(f"accès impossible : {type(error).__name__} {error.sqlstate or ''}", file=sys.stderr)
        return 2
    print(
        f"{len(result.durations_ms)} appels ; {result.volume} ; p50 {result.percentile(50):.1f} ms, "
        f"p95 {result.percentile(95):.1f} ms, p99 {result.percentile(99):.1f} ms (borne du p95 : "
        f"{P95_LIMIT_MS:.0f} ms)"
    )
    print("Plan de l'appel le plus lent :")
    print(result.slowest_plan)
    return 0 if result.percentile(95) <= P95_LIMIT_MS else 1


if __name__ == "__main__":
    sys.exit(main())
