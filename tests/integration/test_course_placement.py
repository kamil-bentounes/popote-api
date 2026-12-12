"""Poser un placement à deux (W11d) : deux téléphones du même foyer ne se bloquent jamais et ne posent jamais
deux fois.

Courses déterministes (`_course.py`) : A, une connexion au nom d'un membre, tient ses verrous sans valider ;
B, une route pour l'autre membre (ou le même, sur un autre téléphone), démarre ; le test attend que
`pg_stat_activity` montre B en attente derrière A, valide A, et lit le sort de B. Aucun `sleep` comme preuve.
Un `40P01` deviendrait un `503`.

Les verrous de `public.pose_un_placement` (0279) sont éprouvés en base par
`tests/db/placement-ecriture.test.ts` ; ici, les routes de bout en bout. Les cas se comptent depuis le jour de
la base et ne remplissent que des soirs.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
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

from popote_api.domain.moment import REPAS_BASE
from popote_api.formats import PARIS
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SETTINGS = "/api/v1/me/placement-settings"
PROPOSAL = "/api/v1/me/placement-proposal"
PLACEMENTS = "/api/v1/me/placements"
ENTRIES = "/api/v1/me/meal-entries"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
LASAGNES = "Lasagnes aux légumes"
PLACEMENT_FIELDS = ("day", "meal", "person_id", "portion_id", "portion_version", "slot_version")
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

    async def ecrit(self, chemin: str, personne: UUID, corps: Any) -> httpx.Response:
        entetes = cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
        return await self.client.post(chemin, json=corps, headers=entetes)

    async def regle(self, personne: UUID, *, dinner: bool) -> None:
        corps = {"fill_meals": {"lunch": False, "dinner": dinner}}
        entetes = cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}
        reponse = await self.client.put(SETTINGS, json=corps, headers=entetes)
        assert reponse.status_code == 200, reponse.text

    async def propose(self, personne: UUID) -> dict[str, Any]:
        reponse = await self.client.get(PROPOSAL, headers=cookie(self.fabrique.session(personne)))
        assert reponse.status_code == 200, reponse.text
        proposition: dict[str, Any] = reponse.json()
        return proposition

    def parts(self, nombre: int) -> list[UUID]:
        """`nombre` parts de lasagnes au frigo, bonnes encore trois jours."""
        ids = [uuid4() for _ in range(nombre)]
        for identifiant in ids:
            self.fabrique.admin.execute(
                "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g,"
                " carb_g, fat_g, due_on) values (%s, %s, %s, 340, 480, 31, 5, 40, 15, %s)",
                (identifiant, self.id, LASAGNES, self.jour + timedelta(days=3)),
            )
        return ids

    def version(self, portion: UUID) -> int:
        ligne = self.fabrique.admin.execute(
            "select version from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None and isinstance(ligne[0], int)
        return ligne[0]

    def cases_prevues(self) -> list[Ligne]:
        """Les cases qui portent une part : convive, jour, part, auteur."""
        return self.fabrique.admin.execute(
            "select user_profile_id, day, portion_id, set_by from public.meal_slot"
            " where household_id = %s and state = 'prevu' and portion_id is not null"
            " order by user_profile_id, day",
            (self.id,),
        ).fetchall()

    def etat(self, portion: UUID) -> object:
        ligne = self.fabrique.admin.execute(
            "select state from public.portion where id = %s", (portion,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]

    def repas_tenus(self, pid: int) -> object:
        """Les clés de repas (`private.verrouille_le_repas`) que le backend `pid` tient déjà."""
        ligne = self.fabrique.admin.execute(
            "select count(*) from pg_locks where pid = %s and locktype = 'advisory' and granted"
            " and objsubid = 2 and classid = hashtext('repas')::oid",
            (pid,),
        ).fetchone()
        assert ligne is not None
        return ligne[0]

    async def course(
        self,
        premier: UUID,
        ouvre_a: Geste,
        b: Callable[[], Awaitable[httpx.Response]],
        motif_de_b: str,
        pendant: Callable[[int], object] = lambda pid: None,
    ) -> httpx.Response:
        """`premier` tient ses verrous sans valider ; B attend derrière lui ; `pendant` voit B attendre ;
        `premier` valide ; rend la réponse de B. B écrit sa trace de rejeu avant ses verrous : le contrôle
        « rien d'écrit avant d'attendre » de `_course.course` ne s'applique pas."""
        with connecte(DSN_API) as a:
            a.execute("set local role authenticated")
            a.execute(
                "select set_config('request.jwt.claims', %s, true)",
                (f'{{"sub": "{premier}", "role": "authenticated"}}',),
            )
            ouvre_a(a)
            tache = asyncio.create_task(b())
            try:
                pendant(await attend_un_verrou(self.fabrique.admin, motif_de_b, a.info.backend_pid))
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
    jour = ligne[0]
    instant = datetime.combine(jour, time(19), PARIS)
    app.state.horloge = lambda: instant
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, jour)


def placement_de(affectations: list[dict[str, Any]]) -> dict[str, Any]:
    """Ce que le front envoie à « Ça me va »."""
    return {
        "id": str(uuid4()),
        "assignments": [{k: a[k] for k in PLACEMENT_FIELDS} for a in affectations],
        "fresh_cursor": None,
    }


def pose(affectations: list[dict[str, Any]]) -> Geste:
    """Le geste de A : « Ça me va » comme la route, sans valider."""
    en_base = [a | {"meal": REPAS_BASE[a["meal"]]} for a in placement_de(affectations)["assignments"]]

    def geste(a: psycopg.Connection[Ligne]) -> None:
        ligne = a.execute(
            "select public.pose_un_placement(%s, %s, null) ->> 'status'", (uuid4(), Jsonb(en_base))
        ).fetchone()
        assert ligne == ("ok",)

    return geste


def note_les_lasagnes(jour: date) -> Geste:
    """Le geste de A : « Mangé » d'« Aujourd'hui » au dîner, une part de lasagnes du frigo, sans valider."""
    lasagnes = {
        "type": "stock_dish",
        "dish": {"recipe_id": None, "label": LASAGNES, "location": "frigo", "state": "au_frais"},
    }

    def geste(a: psycopg.Connection[Ligne]) -> None:
        ligne = a.execute(
            "select public.note_un_repas(%s, %s, 'diner', %s, 'diner', null, %s) ->> 'status'",
            (uuid4(), jour, jour, Jsonb([lasagnes])),
        ).fetchone()
        assert ligne == ("ok",)

    return geste


def servis(proposition: dict[str, Any]) -> set[tuple[str, str]]:
    return {(a["person_id"], a["day"]) for a in proposition["assignments"]}


@pytest.mark.parametrize("sam_d_abord", [True, False], ids=["Sam puis Léa", "Léa puis Sam"])
async def test_deux_ca_me_va_sur_la_meme_proposition_ne_posent_qu_une_fois(
    foyer: Foyer, sam_d_abord: bool
) -> None:
    await foyer.regle(foyer.sam, dinner=True)
    await foyer.regle(foyer.lea, dinner=True)
    foyer.parts(2)
    proposition = await foyer.propose(foyer.sam)
    assert servis(proposition) == {(str(p), foyer.jour.isoformat()) for p in (foyer.sam, foyer.lea)}
    premier, second = (foyer.sam, foyer.lea) if sam_d_abord else (foyer.lea, foyer.sam)

    reponse = await foyer.course(
        premier,
        pose(proposition["assignments"]),
        lambda: foyer.ecrit(PLACEMENTS, second, placement_de(proposition["assignments"])),
        "pose_un_placement",
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "semaine_changee")
    assert reponse.json()["proposal"]["state"] == "nothing_to_place"
    assert foyer.cases_prevues() == sorted(
        (UUID(a["person_id"]), foyer.jour, UUID(a["portion_id"]), premier) for a in proposition["assignments"]
    )


async def test_une_part_visee_par_deux_placements_n_est_posee_qu_une_fois(foyer: Foyer) -> None:
    """Deux repas différents, la même part : seule la part les fait se croiser."""
    (part,) = foyer.parts(1)
    demain = foyer.jour + timedelta(days=1)

    def affectation(personne: UUID, jour: date) -> dict[str, Any]:
        return {
            "day": jour.isoformat(),
            "meal": "dinner",
            "person_id": str(personne),
            "portion_id": str(part),
            "portion_version": foyer.version(part),
            "slot_version": 0,
        }

    reponse = await foyer.course(
        foyer.sam,
        pose([affectation(foyer.sam, foyer.jour)]),
        lambda: foyer.ecrit(PLACEMENTS, foyer.lea, placement_de([affectation(foyer.lea, demain)])),
        "pose_un_placement",
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "semaine_changee")
    assert foyer.cases_prevues() == [(foyer.sam, foyer.jour, part, foyer.sam)]


async def test_le_placement_attend_le_repas_que_lea_note_puis_refait_sa_proposition(foyer: Foyer) -> None:
    await foyer.regle(foyer.sam, dinner=True)
    await foyer.regle(foyer.lea, dinner=True)
    parts = foyer.parts(2)
    proposition = await foyer.propose(foyer.sam)

    reponse = await foyer.course(
        foyer.lea,
        note_les_lasagnes(foyer.jour),
        lambda: foyer.ecrit(PLACEMENTS, foyer.sam, placement_de(proposition["assignments"])),
        "pose_un_placement",
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "semaine_changee")
    (restante,) = [p for p in parts if foyer.etat(p) == "au_frais"]
    refaite = reponse.json()["proposal"]["assignments"]
    assert [(a["person_id"], a["day"], a["portion_id"]) for a in refaite] == [
        (str(foyer.sam), foyer.jour.isoformat(), str(restante))
    ]
    assert foyer.cases_prevues() == []


async def test_lea_note_le_repas_que_sam_est_en_train_de_placer(foyer: Foyer) -> None:
    await foyer.regle(foyer.sam, dinner=True)
    await foyer.regle(foyer.lea, dinner=True)
    foyer.parts(2)
    proposition = await foyer.propose(foyer.sam)
    portion = {UUID(a["person_id"]): UUID(a["portion_id"]) for a in proposition["assignments"]}
    mange = {"type": "planned_dish", "portion_id": str(portion[foyer.lea])}
    note = {"id": str(uuid4()), "day": foyer.jour.isoformat(), "meal": "dinner", "items": [mange]}

    reponse = await foyer.course(
        foyer.sam,
        pose(proposition["assignments"]),
        lambda: foyer.ecrit(ENTRIES, foyer.lea, note),
        "note_un_repas",
    )

    assert reponse.status_code == 201, reponse.text
    assert (foyer.etat(portion[foyer.lea]), foyer.etat(portion[foyer.sam])) == ("mangee", "au_frais")
    assert foyer.cases_prevues() == [(foyer.sam, foyer.jour, portion[foyer.sam], foyer.sam)]


async def test_un_placement_qui_attend_un_repas_ne_tient_pas_les_suivants(foyer: Foyer) -> None:
    """Les repas se prennent triés, quel que soit l'ordre de l'envoi : B attend ce soir sans tenir demain
    soir, sinon un geste qui prend les deux dans l'ordre l'attendrait à son tour (`40P01`)."""
    await foyer.regle(foyer.sam, dinner=True)
    await foyer.regle(foyer.lea, dinner=False)
    parts = foyer.parts(2)
    proposition = await foyer.propose(foyer.sam)
    demain = (foyer.jour + timedelta(days=1)).isoformat()
    assert servis(proposition) == {(str(foyer.sam), foyer.jour.isoformat()), (str(foyer.sam), demain)}
    a_rebours = sorted(proposition["assignments"], key=lambda a: a["day"], reverse=True)
    tenus: list[object] = []

    reponse = await foyer.course(
        foyer.sam,
        note_les_lasagnes(foyer.jour),
        lambda: foyer.ecrit(PLACEMENTS, foyer.sam, placement_de(a_rebours)),
        "pose_un_placement",
        lambda pid: tenus.append(foyer.repas_tenus(pid)),
    )

    assert tenus == [0]
    assert (reponse.status_code, reponse.json()["code"]) == (409, "semaine_changee")
    (restante,) = [p for p in parts if foyer.etat(p) == "au_frais"]
    refaite = reponse.json()["proposal"]["assignments"]
    assert [(a["day"], a["portion_id"]) for a in refaite] == [(demain, str(restante))]
