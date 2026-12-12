"""Ce que Popote apprend du foyer, semé à la main pour « Ce que j'ai retenu » (0294). Données inventées."""

from uuid import UUID, uuid4

import psycopg

Admin = psycopg.Connection[tuple[object, ...]]


class Aliments:
    """Des aliments du référentiel, qui n'est à aucun foyer : `retire` les enlève à la fin du test."""

    def __init__(self, admin: Admin) -> None:
        self._admin = admin
        self._crees: list[UUID] = []

    def __call__(self, nom: str) -> UUID:
        identifiant = uuid4()
        self._admin.execute(
            "insert into public.food (id, source, source_code, name) values (%s, 'off', %s, %s)",
            (identifiant, f"test-{identifiant.hex}", nom),
        )
        self._crees.append(identifiant)
        return identifiant

    def retire(self) -> None:
        self._admin.execute("delete from public.food where id = any(%s)", (self._crees,))


def pese(admin: Admin, foyer: UUID, aliment: UUID, unite: str, *grammes: int) -> None:
    for g in grammes:
        admin.execute(
            "insert into public.weighing (household_id, food_id, qty_observed, unit_observed, grams)"
            " values (%s, %s, 1, %s, %s)",
            (foyer, aliment, unite, g),
        )


def magasin(admin: Admin, foyer: UUID, nom: str, *rayons: str) -> UUID:
    ligne = admin.execute(
        "insert into public.store (household_id, name) values (%s, %s) returning id", (foyer, nom)
    ).fetchone()
    assert ligne is not None
    store = UUID(str(ligne[0]))
    for rang, rayon in enumerate(rayons):
        admin.execute(
            "insert into public.aisle_order (household_id, store_id, aisle, position)"
            " values (%s, %s, %s, %s)",
            (foyer, store, rayon, rang + 0.5),
        )
    return store


def durees(admin: Admin, foyer: UUID, combien: int) -> None:
    for rang in range(combien):
        admin.execute(
            "insert into public.duration_observation (household_id, verb, planned_min, actual_min)"
            " values (%s, 'cuire', 10, %s)",
            (foyer, 11 + rang),
        )
