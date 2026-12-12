"""Les gestes de la fiche à deux (W15d, D10) : deux téléphones du même foyer ne se bloquent jamais et ne
jettent, ne sortent ni ne congèlent jamais deux fois la même part.

Courses déterministes (`_course.py`) : A, une connexion au nom d'un membre, tient ses verrous sans valider ;
B, une route pour l'autre membre, démarre ; le test attend que `pg_stat_activity` montre B en attente derrière
A, valide A, et lit le sort de B. Aucun `sleep` comme preuve. Un `40P01` deviendrait un `503`.

L'ordre des verrous de chaque geste est éprouvé en base par `tests/db/gestes-sur-des-parts.test.ts` ; ici, les
routes de bout en bout, contre les autres écritures qui prennent les mêmes repas et les mêmes parts.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, LiteralString
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _course import attend_un_verrou
from _fabrique import Fabrique
from psycopg.types.json import Jsonb

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
LASAGNES = "Lasagnes aux légumes"
Ligne = tuple[object, ...]
Geste = Callable[[psycopg.Connection[Ligne]], object]


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    id: UUID
    sam: UUID
    lea: UUID
    jour: date

    def parts(self, nombre: int, *, lieu: str = "frigo") -> list[UUID]:
        """`nombre` parts de lasagnes cuites aujourd'hui, triées ; posées à rebours pour qu'un verrou pris
        sans tri se voie."""
        ids = sorted(uuid4() for _ in range(nombre))
        for identifiant in reversed(ids):
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g,"
                " carb_g, fat_g, cooked_on, due_on, location, frozen_at)"
                " values (%s, %s, %s, 340, 480, 31, 5, 40, 15, %s, %s, %s,"
                " case when %s = 'congelateur' then now() end)",
                (
                    identifiant,
                    self.id,
                    LASAGNES,
                    self.jour,
                    self.jour + timedelta(days=60 if lieu == "congelateur" else 3),
                    lieu,
                    lieu,
                ),
            )
        return ids

    def plat(self, part: UUID) -> UUID:
        ligne = self.fabrique.admin.execute(
            "select dish_id from public.portion where id = %s", (part,)
        ).fetchone()
        assert ligne is not None and isinstance(ligne[0], UUID)
        return ligne[0]

    def choisies(self, *parts: UUID) -> list[dict[str, Any]]:
        lignes = self.fabrique.admin.execute(
            "select id, version from public.portion where id = any(%s) order by id", (list(parts),)
        ).fetchall()
        return [{"portion_id": str(identifiant), "version": version} for identifiant, version in lignes]

    def etat(self, part: UUID) -> Ligne | None:
        return self.fabrique.admin.execute(
            "select location, state from public.portion where id = %s", (part,)
        ).fetchone()

    def gestes_sur(self, part: UUID) -> object:
        ligne = self.fabrique.admin.execute(
            "select count(*) from public.portion_gesture_item where portion_id = %s", (part,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]

    def soirs_prevus(self) -> list[Ligne]:
        return self.fabrique.admin.execute(
            "select user_profile_id, day, portion_id from public.meal_slot"
            " where household_id = %s and state = 'prevu' and portion_id is not null"
            " order by user_profile_id",
            (self.id,),
        ).fetchall()

    async def ecrit(self, chemin: str, personne: UUID, corps: Any) -> httpx.Response:
        entetes = cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
        return await self.client.post(chemin, json=corps, headers=entetes)

    async def course(
        self, premier: UUID, ouvre_a: Geste, b: Callable[[], Awaitable[httpx.Response]], motif_de_b: str
    ) -> httpx.Response:
        """`premier` tient ses verrous sans valider ; B attend derrière lui ; `premier` valide ; rend la
        réponse de B. B écrit sa trace de rejeu avant ses verrous : le contrôle « rien d'écrit avant
        d'attendre » de `_course.course` ne s'applique pas."""
        with connecte(DSN_API) as a:
            a.execute("set local role authenticated")
            a.execute(
                "select set_config('request.jwt.claims', %s, true)",
                (f'{{"sub": "{premier}", "role": "authenticated"}}',),
            )
            ouvre_a(a)
            tache = asyncio.create_task(b())
            try:
                await attend_un_verrou(self.fabrique.admin, motif_de_b, a.info.backend_pid)
            except BaseException:
                tache.cancel()
                a.rollback()
                await asyncio.gather(tache, return_exceptions=True)
                raise
            a.commit()
            return await tache


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    ligne = fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
    assert ligne is not None and isinstance(ligne[0], date)
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, ligne[0])


def ecriture(requete: LiteralString, *parametres: object) -> Geste:
    """Le geste de A : une écriture publique qui rend son statut, comme la route, sans valider."""

    def geste(a: psycopg.Connection[Ligne]) -> None:
        assert a.execute(requete, parametres).fetchone() == ("ok",)

    return geste


@pytest.mark.parametrize(
    ("geste", "fonction", "de_a", "lieu", "laissee"),
    [
        (
            "discards",
            "jette_des_parts",
            "select public.jette_des_parts(%s, %s, %s) ->> 'status'",
            "frigo",
            ("frigo", "jetee"),
        ),
        (
            "take-outs",
            "sort_des_parts",
            "select public.sort_des_parts(%s, %s, %s) ->> 'status'",
            "congelateur",
            ("frigo", "decongelee"),
        ),
        (
            "freezings",
            "congele_des_parts",
            "select public.congele_des_parts(%s, %s, %s, true) ->> 'status'",
            "frigo",
            ("congelateur", "au_frais"),
        ),
    ],
    ids=["discards", "take-outs", "freezings"],
)
async def test_sam_et_lea_sur_la_meme_part_un_seul_geste_la_prend(
    foyer: Foyer, geste: str, fonction: str, de_a: LiteralString, lieu: str, laissee: Ligne
) -> None:
    visee, autre = foyer.parts(2, lieu=lieu)
    lues = foyer.choisies(visee)
    corps: dict[str, Any] = {"id": str(uuid4()), "parts": lues}
    if geste == "freezings":
        corps["release_planned"] = True

    reponse = await foyer.course(
        foyer.lea,
        ecriture(de_a, uuid4(), foyer.plat(visee), Jsonb(lues)),
        lambda: foyer.ecrit(f"/api/v1/dishes/{foyer.plat(visee)}/{geste}", foyer.sam, corps),
        fonction,
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees"), reponse.text
    assert str(autre) in [part["portion_id"] for part in reponse.json()["dish"]["portions"]]
    assert foyer.etat(visee) == laissee
    assert foyer.gestes_sur(visee) == 1
    assert foyer.gestes_sur(autre) == 0


async def test_jeter_la_part_que_l_autre_mange_est_refuse(foyer: Foyer) -> None:
    (part,) = foyer.parts(1)
    du_stock = {
        "type": "stock_dish",
        "dish": {"recipe_id": None, "label": LASAGNES, "location": "frigo", "state": "au_frais"},
    }
    corps = {"id": str(uuid4()), "parts": foyer.choisies(part)}

    reponse = await foyer.course(
        foyer.lea,
        ecriture(
            "select public.note_un_repas(%s, %s, 'diner', %s, 'diner', null, %s) ->> 'status'",
            uuid4(),
            foyer.jour,
            foyer.jour,
            Jsonb([du_stock]),
        ),
        lambda: foyer.ecrit(f"/api/v1/dishes/{foyer.plat(part)}/discards", foyer.sam, corps),
        "jette_des_parts",
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees"), reponse.text
    assert reponse.json()["dish"] is None
    assert foyer.etat(part) == ("frigo", "mangee")
    assert foyer.gestes_sur(part) == 0


async def test_jeter_les_parts_qu_un_repas_a_deux_vient_de_prendre_est_refuse(foyer: Foyer) -> None:
    parts = foyer.parts(2)
    demain = foyer.jour + timedelta(days=1)
    plan = {"kind": "portion", "dish_id": str(foyer.plat(parts[0]))}
    convives = [
        {"person_id": str(personne), "slot_version": 0, "plan": plan} for personne in (foyer.sam, foyer.lea)
    ]
    corps = {"id": str(uuid4()), "parts": foyer.choisies(*parts)}

    reponse = await foyer.course(
        foyer.lea,
        ecriture(
            "select public.change_un_repas(%s, %s, 'dinner', %s) ->> 'status'",
            uuid4(),
            demain,
            Jsonb(convives),
        ),
        lambda: foyer.ecrit(f"/api/v1/dishes/{foyer.plat(parts[0])}/discards", foyer.sam, corps),
        "jette_des_parts",
    )

    # Poser une part la change : Sam a lu les parts libres, la fiche relue les montre prévues.
    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees"), reponse.text
    prevues = [part["planned_on"]["day"] for part in reponse.json()["dish"]["portions"]]
    assert prevues == [demain.isoformat()] * 2
    assert sorted(personne for personne, _, _ in foyer.soirs_prevus()) == sorted((foyer.sam, foyer.lea))
    assert [foyer.etat(part) for part in parts] == [("frigo", "au_frais")] * 2


async def test_poser_une_part_que_l_autre_jette_est_refuse(foyer: Foyer) -> None:
    (part,) = foyer.parts(1)
    demain = foyer.jour + timedelta(days=1)
    affectation = {
        "day": demain.isoformat(),
        "meal": "dinner",
        "person_id": str(foyer.sam),
        "portion_id": str(part),
        "portion_version": foyer.choisies(part)[0]["version"],
        "slot_version": 0,
    }
    placement = {"id": str(uuid4()), "assignments": [affectation], "fresh_cursor": None}

    reponse = await foyer.course(
        foyer.lea,
        ecriture(
            "select public.jette_des_parts(%s, %s, %s) ->> 'status'",
            uuid4(),
            foyer.plat(part),
            Jsonb(foyer.choisies(part)),
        ),
        lambda: foyer.ecrit("/api/v1/me/placements", foyer.sam, placement),
        "pose_un_placement",
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "semaine_changee"), reponse.text
    assert foyer.soirs_prevus() == []
    assert foyer.etat(part) == ("frigo", "jetee")


@pytest.mark.parametrize(
    ("route", "fonction", "corps"),
    [
        ("corrections", "corrige_des_parts", {"for_person_id": None}),
        ("removals", "retire_des_parts", {"reason": "fewer"}),
    ],
    ids=["corrections", "removals"],
)
async def test_corriger_ou_retirer_la_part_que_l_autre_jette_est_refuse(
    foyer: Foyer, route: str, fonction: str, corps: dict[str, Any]
) -> None:
    (part,) = foyer.parts(1)
    lues = foyer.choisies(part)

    reponse = await foyer.course(
        foyer.lea,
        ecriture(
            "select public.jette_des_parts(%s, %s, %s) ->> 'status'", uuid4(), foyer.plat(part), Jsonb(lues)
        ),
        lambda: foyer.ecrit(
            f"/api/v1/dishes/{foyer.plat(part)}/{route}", foyer.sam, {"parts": lues, **corps}
        ),
        fonction,
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees"), reponse.text
    assert reponse.json()["dish"] is None
    assert foyer.etat(part) == ("frigo", "jetee")
