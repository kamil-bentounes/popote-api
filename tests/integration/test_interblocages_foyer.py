"""G24 : les écritures de « Foyer et réglages » ne s'interbloquent pas (verrous : foyer, personne, lignes).

Chaque couple parmi {renommer, couleur, appareil, retirer un produit, oublier}, dans les deux ordres :
A (Sam) joue la première sans valider ; B (Sam sur un autre appareil, ou Léa) joue la seconde. B attend
si et seulement si les deux prennent un même verrou, et il attend avant d'avoir écrit une ligne
(`_course.py`, preuve par `pg_stat_activity`) ; A valide, B aboutit, jamais `40P01`. Aucun `sleep` ne sert
de preuve.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from itertools import product
from uuid import UUID, uuid4

import psycopg
import pytest
from _course import course, ne_fait_pas_attendre
from _fabrique import Fabrique, Personne

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]


class Verrou(StrEnum):
    FOYER = "foyer"
    PERSONNE = "personne"


@dataclass(frozen=True)
class Ecriture:
    motif: str  # ce que `pg_stat_activity` montre de la requête de B
    verrous: frozenset[Verrou]
    requete: Callable[["Acteur", int], tuple[str, tuple[object, ...]]]  # l'acteur, la version du nom


@dataclass(frozen=True)
class Acteur:
    personne: Personne
    appareil: UUID
    produit: UUID
    couleur: int
    nom: str


ECRITURES: dict[str, Ecriture] = {
    "renommer": Ecriture(
        "renomme_le_foyer",
        frozenset({Verrou.FOYER}),
        lambda qui, version_du_nom: (
            "select o_status as statut from public.renomme_le_foyer(%s, %s)",
            (qui.nom, version_du_nom),
        ),
    ),
    "couleur": Ecriture(
        "regle_la_couleur",
        frozenset({Verrou.FOYER}),
        lambda qui, _: (
            "select o_status as statut from public.regle_la_couleur(%s, %s)",
            (qui.personne.id, qui.couleur),
        ),
    ),
    "appareil": Ecriture(
        "regle_la_preference_de_l_appareil",
        frozenset({Verrou.PERSONNE}),
        lambda qui, _: (
            "select etat as statut from public.regle_la_preference_de_l_appareil(%s, 'hands_free', true)",
            (qui.appareil,),
        ),
    ),
    "retirer un produit": Ecriture(
        "retire_un_produit",
        frozenset({Verrou.FOYER}),
        lambda qui, _: ("select etat as statut from public.retire_un_produit(%s, 1)", (qui.produit,)),
    ),
    "oublier": Ecriture(
        "retenu_oublie",
        frozenset({Verrou.FOYER, Verrou.PERSONNE}),
        lambda qui, _: (
            "select etat as statut from public.retenu_oublie(%s, 'aisle_order', null, true)",
            (uuid4(),),
        ),
    ),
}
COUPLES = list(product(ECRITURES, repeat=2))


def produit_du_foyer(admin: psycopg.Connection[Ligne], foyer: UUID) -> UUID:
    ligne = admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
        " values (%s, %s, 80, 8, 'pot', 100) returning id",
        (foyer, f"Yaourt {uuid4().hex[:6]}"),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def acteur(fabrique: Fabrique, personne: Personne, couleur: int, nom: str) -> Acteur:
    return Acteur(
        personne,
        fabrique.session(personne.id).id,
        produit_du_foyer(fabrique.admin, personne.foyer_id),
        couleur,
        nom,
    )


def en_tant_que(cx: psycopg.Connection[Ligne], personne: UUID) -> None:
    cx.execute(
        "select set_config('request.jwt.claims', %s, true)",
        (json.dumps({"sub": str(personne), "role": "authenticated"}),),
    )
    cx.execute("set local role authenticated")


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique, sam: Personne) -> Personne:
    return fabrique.personne(sam.foyer_id)


@pytest.fixture
def version_du_nom(fabrique: Fabrique, sam: Personne) -> int:
    ligne = fabrique.admin.execute(
        "select name_version from public.household where id = %s", (sam.foyer_id,)
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])  # type: ignore[call-overload]


async def joue_en_concurrence(
    base: Base,
    admin: psycopg.Connection[Ligne],
    version_du_nom: int,
    a: Acteur,
    b: Acteur,
    premiere: str,
    seconde: str,
) -> object:
    ecriture_a, ecriture_b = ECRITURES[premiere], ECRITURES[seconde]
    requete_a, requete_b = ecriture_a.requete(a, version_du_nom), ecriture_b.requete(b, version_du_nom)

    def ouvre_a(cx: psycopg.Connection[Ligne]) -> None:
        en_tant_que(cx, a.personne.id)
        assert cx.execute(*requete_a).fetchone() is not None

    async def joue_b() -> object:
        async with base.personne(b.personne.id) as curseur:
            await curseur.execute(*requete_b)
            ligne = await curseur.fetchone()
        assert ligne is not None
        return ligne["statut"]

    verrous_de_b = ecriture_b.verrous
    if b.personne.id != a.personne.id:
        verrous_de_b = verrous_de_b - {Verrou.PERSONNE}
    if ecriture_a.verrous & verrous_de_b:
        return await course(admin, ouvre_a, joue_b, ecriture_b.motif)
    return await ne_fait_pas_attendre(ouvre_a, joue_b)


def statut_de_b(premiere: str, seconde: str) -> str:
    # Deux renommages partis de la même version : le second trouve celle que le premier a montée.
    return "version_perimee" if premiere == seconde == "renommer" else "ok"


@pytest.mark.parametrize(("premiere", "seconde"), COUPLES)
async def test_sur_deux_appareils_de_la_meme_personne(
    base: Base, fabrique: Fabrique, sam: Personne, version_du_nom: int, premiere: str, seconde: str
) -> None:
    a = acteur(fabrique, sam, 5, "Chez nous")
    b = acteur(fabrique, sam, 6, "Notre cuisine")
    statut = await joue_en_concurrence(base, fabrique.admin, version_du_nom, a, b, premiere, seconde)
    assert statut == statut_de_b(premiere, seconde)


@pytest.mark.parametrize(("premiere", "seconde"), COUPLES)
async def test_entre_les_deux_membres_du_foyer(
    base: Base,
    fabrique: Fabrique,
    sam: Personne,
    lea: Personne,
    version_du_nom: int,
    premiere: str,
    seconde: str,
) -> None:
    a = acteur(fabrique, sam, 5, "Chez nous")
    b = acteur(fabrique, lea, 6, "Notre cuisine")
    statut = await joue_en_concurrence(base, fabrique.admin, version_du_nom, a, b, premiere, seconde)
    assert statut == statut_de_b(premiere, seconde)
