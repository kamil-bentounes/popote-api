"""Les objectifs datés (0301, 0302) : l'horloge jouée, les deux membres et les appels comme une route."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
from _connexions import DSN_ADMIN, DSN_API, connecte
from _fabrique import Fabrique

from popote_api.formats import PARIS

Connexion = psycopg.Connection[tuple[Any, ...]]

JOUR = date(2031, 3, 12)
LENDEMAIN = JOUR + timedelta(days=1)
VEILLE = JOUR - timedelta(days=1)


def a_paris(jour: date, heure: int, minute: int = 0) -> datetime:
    return datetime.combine(jour, time(heure, minute), PARIS)


@dataclass(frozen=True)
class Foyer:
    sam: UUID
    lea: UUID


def deux_membres(fabrique: Fabrique) -> Foyer:
    foyer_id = fabrique.foyer()
    return Foyer(fabrique.personne(foyer_id).id, fabrique.personne(foyer_id).id)


def identite(cx: Connexion, personne: UUID, instant: datetime) -> None:
    cx.execute(
        "select set_config('request.jwt.claims', %s, true), set_config('popote.maintenant', %s, true)",
        (json.dumps({"sub": str(personne), "role": "authenticated"}), instant.isoformat()),
    )


@contextmanager
def comme(personne: UUID, instant: datetime) -> Iterator[Connexion]:
    """Une transaction de la personne, sous `authenticated` comme une route, validée à la sortie."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        identite(cx, personne, instant)
        yield cx


@contextmanager
def en_proprietaire(personne: UUID, instant: datetime) -> Iterator[Connexion]:
    """Les lectures de `private` tournent sous leur propriétaire, comme sous l'écran : défait à la fin."""
    with connecte(DSN_ADMIN) as cx:
        identite(cx, personne, instant)
        yield cx
        cx.rollback()


def regle(
    personne: UUID,
    instant: datetime,
    energie: int,
    proteines: int,
    effet: date | None,
    id_: UUID | None = None,
) -> tuple[str, date | None]:
    with comme(personne, instant) as cx:
        ligne = cx.execute(
            "select outcome, effective_from from public.regle_mes_objectifs(%s, %s, %s, %s)",
            (id_ or uuid4(), energie, proteines, effet),
        ).fetchone()
    assert ligne is not None
    return ligne[0], ligne[1]


def mange(fabrique: Fabrique, personne: UUID, jour: date, kcal: str, proteines: str) -> None:
    foyer_id = fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", (personne,)
    ).fetchone()
    assert foyer_id is not None
    case = fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at)"
        " values (%s, %s, %s, 'diner', 'mange', %s) returning id",
        (foyer_id[0], personne, jour, a_paris(jour, 20)),
    ).fetchone()
    assert case is not None
    fabrique.admin.execute(
        "insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g, fiber_g,"
        " carb_g, fat_g) values (%s, %s, 'Pomme', 150, %s, %s, 1, 1, 1)",
        (foyer_id[0], case[0], kcal, proteines),
    )


def quitte_le_foyer(personne: UUID) -> None:
    with comme(personne, a_paris(JOUR, 12)) as cx:
        assert cx.execute("select issue from public.quitte_le_foyer()").fetchone() == ("ok",)
