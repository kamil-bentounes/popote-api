"""Ce que Popote apprend du foyer et de la personne, semé à la main pour « Ce que j'ai retenu » (0294, 0540),
et les fonctions publiques appelées comme l'API les appelle. Données inventées."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
from _connexions import DSN_API, connecte
from psycopg import sql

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


def fait(
    admin: Admin,
    foyer: UUID,
    personne: UUID | None,
    categorie: str,
    *,
    aliment: UUID | None = None,
    valeur: str | None = None,
) -> UUID:
    """Un fait de l'assistant, comme sa validation l'écrit (0324) ; sans personne, il est du foyer."""
    ligne = admin.execute(
        "insert into public.ia_fait (household_id, person_id, portee, categorie, food_id, valeur, revoir_le,"
        " cree_le, modifie_le) values (%s, %s, %s, %s, %s, %s, now() + interval '12 months', now(), now())"
        " returning id",
        (foyer, personne, "foyer" if personne is None else "moi", categorie, aliment, valeur),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def habitude(admin: Admin, foyer: UUID, personne: UUID, nom: str, *produits: UUID | None) -> UUID:
    """Une habitude d'« Aujourd'hui » (0241), une ligne d'un pot par produit (`None` : un produit retiré)."""
    identifiant = uuid4()
    admin.execute(
        "insert into public.habit (id, household_id, person_id, name) values (%s, %s, %s, %s)",
        (identifiant, foyer, personne, nom),
    )
    for position, produit in enumerate(produits):
        admin.execute(
            "insert into public.habit_item (habit_id, position, food_id, name, mode, unit_label, unit_g,"
            " usual_quantity) values (%s, %s, %s, %s, 'unit', 'pot', 125, 1)",
            (identifiant, position, produit, f"Produit {position + 1}"),
        )
    return identifiant


def produit(admin: Admin, foyer: UUID, label: str) -> UUID:
    """Un produit du foyer (`public.aliment`), que reprend une ligne d'habitude."""
    ligne = admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
        " values (%s, %s, 95, 4, 'pot', 125) returning id",
        (foyer, label),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


FENETRE = timedelta(seconds=10)


def comme(personne: UUID, texte: str, *parametres: Any, a: datetime | None = None) -> list[tuple[Any, ...]]:
    """Une fonction publique comme l'API l'appelle ; `a` joue l'heure de la base (`public.maintenant()`)."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        if a is not None:
            cx.execute("select set_config('popote.maintenant', %s, true)", (a.isoformat(),))
        rendues = cx.execute(texte, parametres).fetchall()
        cx.commit()
    return rendues


def resume(personne: UUID, *, a: datetime | None = None) -> Any:
    ((etat,),) = comme(personne, "select public.retenu_resume()", a=a)
    return etat


def page(
    personne: UUID, genre: str, apres: str | None = None, limite: int = 50
) -> tuple[str, Any, str | None]:
    ((etat, items, suivant),) = comme(
        personne, "select etat, items, suivant from public.retenu_page(%s, %s, %s)", genre, apres, limite
    )
    return etat, items, suivant


def oublie(
    personne: UUID,
    oubli: UUID,
    genre: str,
    item: UUID | None,
    *,
    tout: bool = False,
    a: datetime | None = None,
) -> tuple[str, int | None, datetime | None]:
    ((etat, compte, jusqu_a),) = comme(
        personne,
        "select etat, count, undo_until from public.retenu_oublie(%s, %s, %s, %s)",
        oubli,
        genre,
        item,
        tout,
        a=a,
    )
    return etat, compte, jusqu_a


def annule(personne: UUID, oubli: UUID, *, a: datetime | None = None) -> str:
    ((etat,),) = comme(personne, "select public.retenu_annule_l_oubli(%s)", oubli, a=a)
    return str(etat)


def lignes(
    admin: Admin, table: str, cle: UUID, *, colonne: str = "household_id", sans: tuple[str, ...] = ()
) -> list[Any]:
    """Les lignes du foyer (ou de `colonne`), en JSON trié, pour les comparer avant et après."""
    requete = sql.SQL(
        "select to_jsonb(t){retire} from {table} t where {colonne} = %s order by to_jsonb(t)::text"
    ).format(
        retire=sql.SQL("").join(sql.SQL(" - {}").format(sql.Literal(nom)) for nom in sans),
        table=sql.Identifier("public", table),
        colonne=sql.Identifier(colonne),
    )
    return [ligne[0] for ligne in admin.execute(requete, (cle,)).fetchall()]


def un_seul(items: list[dict[str, Any]], **attendu: Any) -> dict[str, Any]:
    (trouve,) = [i for i in items if all(i.get(k) == v for k, v in attendu.items())]
    return trouve


def maintenant() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def oublie_tout_de_moi(
    personne: UUID, oubli: UUID, *, a: datetime | None = None
) -> tuple[str, int | None, datetime | None]:
    ((etat, compte, jusqu_a),) = comme(
        personne, "select etat, count, undo_until from public.retenu_oublie_tout_de_moi(%s)", oubli, a=a
    )
    return etat, compte, jusqu_a
