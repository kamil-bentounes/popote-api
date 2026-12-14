"""Noter un repas à deux (A7d) : la dernière part, et l'ordre des verrous entre les deux membres d'un foyer.

Courses déterministes (`_course.py`) : A, une connexion au nom d'un membre, tient ses verrous sans valider ;
B, la route pour l'autre membre, démarre ; le test attend que `pg_stat_activity` montre B en attente derrière
A, valide A, et lit le sort de B. Aucun `sleep` comme preuve. Une attente qui n'arrive pas fait échouer le
test : les deux appels se seraient croisés sans se voir.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _course import attend_un_verrou
from _fabrique import Fabrique
from psycopg.types.json import Jsonb

from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ENTREES = "/api/v1/me/meal-entries"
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

    def parts(self, nombre: int) -> list[UUID]:
        ids = sorted(uuid4() for _ in range(nombre))
        # À rebours : l'ordre du disque n'est pas celui des identifiants, un verrou pris sans tri se voit.
        for identifiant in reversed(ids):
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g,"
                " carb_g, fat_g, expires_at)"
                " values (%s, %s, %s, 340, 480, 31, 5, 40, 15, now() + interval '3 days')",
                (identifiant, self.id, LASAGNES),
            )
        return ids

    def prevoit(self, personne: UUID, portion: UUID) -> None:
        self.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, 'diner', 'prevu', %s)",
            (self.id, personne, self.jour, portion),
        )

    def yaourt(self) -> UUID:
        ligne = self.fabrique.admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, 'Yaourt nature', 80, 8, 'pot', 100) returning id",
            (self.id,),
        ).fetchone()
        assert ligne is not None and isinstance(ligne[0], UUID)
        return ligne[0]

    def ce_qui_reste(self, portion: UUID) -> Ligne | None:
        """L'état de la part, et la personne dont la case du soir la porte."""
        return self.fabrique.admin.execute(
            "select p.state, (select s.user_profile_id from public.meal_slot s"
            "                  where s.portion_id = p.id and s.day = %s)"
            " from public.portion p where p.id = %s",
            (self.jour, portion),
        ).fetchone()

    def saisies(self, personne: UUID) -> int:
        ligne = self.fabrique.admin.execute(
            "select count(*) from public.meal_entry where person_id = %s and cancelled_at is null",
            (personne,),
        ).fetchone()
        assert ligne is not None and isinstance(ligne[0], int)
        return ligne[0]

    def mange_du_stock(self, a: psycopg.Connection[Ligne]) -> None:
        """« Mangé » de l'ancienne appli, toujours en service : un plat du stock par `mange_une_part`."""
        a.execute(
            "select public.mange_une_part(null, %s, 'frigo', 'au_frais', %s, 'diner', public.maintenant())",
            (LASAGNES, self.jour),
        )

    async def note(self, personne: UUID, *items: dict[str, Any]) -> httpx.Response:
        corps = {"id": str(uuid4()), "day": self.jour.isoformat(), "meal": "dinner", "items": list(items)}
        en_tetes = cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
        return await self.client.post(ENTREES, json=corps, headers=en_tetes)

    def noter(self, *items: dict[str, Any]) -> Geste:
        """Le geste de A : noter le dîner comme la route, sans valider."""

        def geste(a: psycopg.Connection[Ligne]) -> None:
            ligne = a.execute(
                "select public.note_un_repas(%s, %s, 'diner', %s, 'diner', null, %s) ->> 'status'",
                (uuid4(), self.jour, self.jour, Jsonb(list(items))),
            ).fetchone()
            assert ligne == ("ok",)

        return geste

    async def course(
        self,
        premier: UUID,
        ouvre_a: Geste,
        second: UUID,
        lignes: list[dict[str, Any]],
        puis_a: Geste = lambda a: None,
    ) -> httpx.Response:
        """`premier` tient ses verrous ; `second` passe par la route et attend ; `premier` finit et valide."""
        with connecte(DSN_API) as a:
            a.execute("set local role authenticated")
            a.execute(
                "select set_config('request.jwt.claims', %s, true)",
                (f'{{"sub": "{premier}", "role": "authenticated"}}',),
            )
            ouvre_a(a)
            tache = asyncio.create_task(self.note(second, *lignes))
            try:
                await attend_un_verrou(self.fabrique.admin, "note_un_repas", a.info.backend_pid)
                puis_a(a)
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
    jour = datetime.now(PARIS).date()
    instant = datetime.combine(jour, time(19), PARIS)
    app.state.horloge = lambda: instant
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, jour)


def du_stock() -> dict[str, Any]:
    return {
        "type": "stock_dish",
        "dish": {"recipe_id": None, "label": LASAGNES, "location": "frigo", "state": "au_frais"},
    }


def tient(portion: UUID) -> Geste:
    def geste(a: psycopg.Connection[Ligne]) -> None:
        a.execute("select 1 from public.portion where id = %s for update", (portion,))

    return geste


def mange(portion: UUID) -> dict[str, Any]:
    return {"type": "planned_dish", "portion_id": str(portion)}


def yaourt(aliment: UUID) -> dict[str, Any]:
    return {"type": "food", "food_id": str(aliment), "quantity": {"amount": 1, "unit": "pot"}}


@pytest.mark.parametrize("sam_d_abord", [True, False], ids=["Sam puis Léa", "Léa puis Sam"])
async def test_la_derniere_part_prise_a_deux_va_au_premier_et_l_autre_recoit_l_etat_a_jour(
    foyer: Foyer, sam_d_abord: bool
) -> None:
    (derniere,) = foyer.parts(1)
    premier, second = (foyer.sam, foyer.lea) if sam_d_abord else (foyer.lea, foyer.sam)

    reponse = await foyer.course(premier, foyer.noter(du_stock()), second, [du_stock()])

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_plus_disponible")
    assert reponse.json()["today"]["worlds"]["fridge"]["portions"] == 0
    assert foyer.ce_qui_reste(derniere) == ("mangee", premier)
    assert (foyer.saisies(premier), foyer.saisies(second)) == (1, 0)


@pytest.mark.parametrize("sam_d_abord", [True, False], ids=["Sam puis Léa", "Léa puis Sam"])
@pytest.mark.parametrize("aliment_d_abord", [True, False], ids=["aliment puis plat", "plat puis aliment"])
async def test_un_plat_du_stock_et_un_aliment_contre_mange_attendent_sans_interblocage(
    foyer: Foyer, sam_d_abord: bool, aliment_d_abord: bool
) -> None:
    """Parts triées, puis cases : ni l'ordre des lignes ni celui des appuis ne compte."""
    celle_de_lea, l_autre = foyer.parts(2)
    foyer.prevoit(foyer.lea, celle_de_lea)
    lignes_de_sam = [yaourt(foyer.yaourt()), du_stock()]
    if not aliment_d_abord:
        lignes_de_sam.reverse()
    lignes_de_lea = [mange(celle_de_lea)]

    if sam_d_abord:
        reponse = await foyer.course(foyer.sam, foyer.noter(*lignes_de_sam), foyer.lea, lignes_de_lea)
    else:
        reponse = await foyer.course(foyer.lea, foyer.noter(*lignes_de_lea), foyer.sam, lignes_de_sam)

    assert reponse.status_code == 201, reponse.text
    assert foyer.ce_qui_reste(celle_de_lea) == ("mangee", foyer.lea)
    assert foyer.ce_qui_reste(l_autre) == ("mangee", foyer.sam)
    assert (foyer.saisies(foyer.sam), foyer.saisies(foyer.lea)) == (1, 1)


async def test_sam_mange_avec_l_ancienne_appli_la_part_que_lea_note_sans_interblocage(foyer: Foyer) -> None:
    """`mange_une_part` verrouille la part, puis libère la case de Léa qui la réclamait : Léa attend la part
    sans tenir sa case, sinon les deux s'attendent (`40P01`, `503`)."""
    (celle_de_lea,) = foyer.parts(1)
    foyer.prevoit(foyer.lea, celle_de_lea)

    reponse = await foyer.course(
        foyer.sam, tient(celle_de_lea), foyer.lea, [mange(celle_de_lea)], foyer.mange_du_stock
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_plus_disponible")
    assert foyer.ce_qui_reste(celle_de_lea) == ("mangee", foyer.sam)
    assert (foyer.saisies(foyer.sam), foyer.saisies(foyer.lea)) == (0, 0)


async def test_sam_avec_l_ancienne_appli_et_lea_prennent_chacun_une_part_du_meme_plat(foyer: Foyer) -> None:
    """Les deux fonctions trient les parts du plat : Léa attend la première sans tenir la seconde."""
    premiere, seconde = foyer.parts(2)

    reponse = await foyer.course(foyer.sam, tient(premiere), foyer.lea, [du_stock()], foyer.mange_du_stock)

    assert reponse.status_code == 201, reponse.text
    assert {foyer.ce_qui_reste(premiere), foyer.ce_qui_reste(seconde)} == {
        ("mangee", foyer.sam),
        ("mangee", foyer.lea),
    }
