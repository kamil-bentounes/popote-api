"""Aides des tests de la mise en place du Budget : deux foyers (Sam et Léa ; Eve), leurs places et plans.

Données inventées. Les lignes se posent en administrateur ; les gardes se jouent comme une fonction
`security definer` (le propriétaire, avec l'identité de l'appelant dans les claims).
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_API, connecte
from _fabrique import Fabrique
from psycopg import sql

Ligne = tuple[Any, ...]
ZERO = UUID(int=0)


@dataclass
class Foyers:
    admin: psycopg.Connection[Ligne]
    a: UUID
    sam: UUID
    lea: UUID
    b: UUID
    eve: UUID
    place_sam: UUID
    place_lea: UUID
    place_eve: UUID


@pytest.fixture
def foyers(fabrique: Fabrique) -> Foyers:
    admin = fabrique.admin
    a, b = fabrique.foyer(), fabrique.foyer()
    sam, lea, eve = fabrique.personne(a).id, fabrique.personne(a).id, fabrique.personne(b).id
    admin.execute(
        "insert into public.budget_plan (household_id, author_id) values (%s, %s), (%s, %s)", (a, sam, b, eve)
    )
    places: list[UUID] = []
    for foyer, slot, personne in ((a, 1, sam), (a, 2, lea), (b, 1, eve)):
        ligne = admin.execute(
            "insert into public.budget_seat (household_id, slot, person_id, income_cents)"
            " values (%s, %s, %s, 260000) returning id",
            (foyer, slot, personne),
        ).fetchone()
        assert ligne is not None
        places.append(ligne[0])
    return Foyers(admin, a, sam, lea, b, eve, *places)


@contextmanager
def comme(
    admin: psycopg.Connection[Ligne],
    personne: UUID | None,
    *,
    accord: bool = False,
    role: str | None = None,
    garde: bool = False,
) -> Iterator[psycopg.Cursor[Ligne]]:
    """Une transaction comme la personne ; `accord` pose le réglage d'accord ; `garde` la valide."""
    with admin.transaction(force_rollback=not garde), admin.cursor() as curseur:
        if personne:
            curseur.execute(
                "select set_config('request.jwt.claims', %s, true)",
                (json.dumps({"sub": str(personne), "role": "authenticated"}),),
            )
        if accord:
            curseur.execute("select set_config('popote.budget_accord', 'on', true)")
        if role:
            curseur.execute(sql.SQL("set local role {}").format(sql.Identifier(role)))
        yield curseur


def charge(foyers: Foyers, **colonnes: Any) -> tuple[sql.Composed, list[Any]]:
    valeurs: dict[str, Any] = {
        "id": uuid4(), "household_id": foyers.a, "scope": "shared", "label": "Internet", "theme": 2,
        "amount_cents": 3000, "period": "month", "nature": "fixed", "natural_key": "internet",
    }  # fmt: skip
    valeurs.update(colonnes)
    texte = sql.SQL("insert into public.budget_charge ({}) values ({})").format(
        sql.SQL(", ").join(sql.Identifier(nom) for nom in valeurs),
        sql.SQL(", ").join(sql.Placeholder() * len(valeurs)),
    )
    return texte, list(valeurs.values())


def pose(foyers: Foyers, **colonnes: Any) -> UUID:
    texte, parametres = charge(foyers, **colonnes)
    foyers.admin.execute(texte, parametres)
    return UUID(str(parametres[0]))


def version_du_plan(foyers: Foyers, foyer: UUID | None = None) -> int:
    ligne = foyers.admin.execute(
        "select version from public.budget_plan where household_id = %s", (foyer or foyers.a,)
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])


CHANGE_L_ETAT = (
    "update public.budget_plan set state = %s, posed_at = coalesce(posed_at, now()) where household_id = %s"
)


def change_l_etat(foyers: Foyers, vers: str) -> None:
    foyers.admin.execute(
        CHANGE_L_ETAT,
        (vers, foyers.a),
    )


def appelle(personne: UUID, texte: str, *parametres: Any) -> dict[str, Any]:
    """Appelle une fonction publique du Budget comme l'API : rôle `authenticated`, identité de la personne."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        ligne = cx.execute(texte, parametres).fetchone()
        cx.commit()
    assert ligne is not None
    resultat: dict[str, Any] = ligne[0]
    return resultat


def reglage_apres(personne: UUID, texte: str, *parametres: Any) -> str | None:
    """La valeur de `popote.budget_accord` dans la même transaction, juste après l'appel."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        cx.execute(texte, parametres)
        ligne = cx.execute("select current_setting('popote.budget_accord', true)").fetchone()
        cx.rollback()
    return ligne[0] if ligne else None


@pytest.fixture
def duo(fabrique: Fabrique) -> Foyers:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    appelle(sam, "select public.budget_demarre()")
    ligne = fabrique.admin.execute(
        "select id from public.budget_seat where household_id = %s order by slot", (foyer,)
    ).fetchall()
    return Foyers(fabrique.admin, foyer, sam, lea, foyer, sam, ligne[0][0], ligne[1][0], ligne[0][0])


def appelle_a(personne: UUID, instant: str, texte: str, *parametres: Any) -> dict[str, Any]:
    """Comme `appelle`, à une heure jouée : `popote.maintenant` fige `public.maintenant()` pour l'appel."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        cx.execute("select set_config('popote.maintenant', %s, true)", (instant,))
        ligne = cx.execute(texte, parametres).fetchone()
        cx.commit()
    assert ligne is not None
    resultat: dict[str, Any] = ligne[0]
    return resultat


def revenus(foyers: Foyers, sam: int | None, lea: int | None) -> None:
    """Pose les deux revenus (centimes) en administrateur."""
    with comme(foyers.admin, None, accord=True, garde=True) as curseur:
        for place, montant in ((foyers.place_sam, sam), (foyers.place_lea, lea)):
            curseur.execute("update public.budget_seat set income_cents = %s where id = %s", (montant, place))


def charges_du_vecteur(foyers: Foyers) -> None:
    """Huit charges à deux qui font 1 062,40 € par mois : le vecteur de la spec (parts 691 et 372)."""
    montants = [(60000, "month"), (12000, "month"), (6000, "month"), (3000, "month"), (2640, "month"),
                (2500, "month"), (12100, "month"), (24000, "quarter")]  # fmt: skip
    for rang, (montant, periode) in enumerate(montants):
        echeance = None if periode == "month" else 1
        pose(foyers, label=f"Charge {rang}", natural_key=f"charge-{rang}", amount_cents=montant,
             period=periode, due_month=echeance)  # fmt: skip


def appelle_lignes(personne: UUID, texte: str, *parametres: Any) -> list[Ligne]:
    """Comme `appelle`, pour une fonction qui rend des lignes."""
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne), "role": "authenticated"}),),
        )
        lignes = cx.execute(texte, parametres).fetchall()
        cx.commit()
    return lignes
