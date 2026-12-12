"""Le banc des comptes perso : le foyer A, ses charges, un joint et deux perso lus pour de vrai.

Le foyer A a un joint lu par Sam, un poste Courses et une charge EDF à deux ; Sam a deux charges
« à moi » (Mes restos, la salle de sport) et un compte perso, Léa le sien. Les opérations arrivent par
de vraies lectures, le 2 du mois réel du banc : le suivi d'un perso part du mois de son branchement,
dont la date est figée.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_banque import Scene, compte
from _budget_foyers import pose
from psycopg.types.json import Jsonb

CORRIGE = "select public.budget_corrige_une_operation_perso(%s, %s, %s, %s, %s)"
ETIQUETTE = "select public.budget_etiquette_une_operation(%s, %s, %s, %s, %s)"
CHOIX = "select public.budget_choix_d_etiquette(%s)"
VALIDE = "select public.budget_valide_les_operations(%s)"
ETAT = "select private.budget_etat_operations(%s, %s, %s)"


@dataclass
class Perso:
    scene: Scene
    joint: tuple[UUID, UUID]
    sam: tuple[UUID, UUID]
    lea: tuple[UUID, UUID]
    courses: UUID
    edf: UUID
    restos: UUID
    salle: UUID
    restos_de_lea: UUID
    mois: date
    lectures: dict[UUID, int] = field(default_factory=lambda: defaultdict(int))

    @property
    def instant(self) -> datetime:
        return datetime.combine(self.mois + timedelta(days=1), time(10), UTC)

    def jour(self, n: int) -> str:
        return (self.mois + timedelta(days=n - 1)).isoformat()

    def avant(self, n: int) -> str:
        """Le jour `n` du mois d'avant le suivi : de l'historique."""
        return (self.mois - timedelta(days=1)).replace(day=n).isoformat()

    def etat(self, qui: UUID) -> Any:
        ligne = self.scene.un(ETAT, self.scene.f.a, qui, self.mois)
        assert ligne is not None
        return ligne[0]


@pytest.fixture
def perso(scene: Scene) -> Perso:
    f = scene.f
    ligne = scene.un("select date_trunc('month', now() at time zone 'Europe/Paris')::date")
    assert ligne is not None
    mois: date = ligne[0]
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)",
        (datetime.combine(mois + timedelta(days=1), time(10), UTC).isoformat(),),
    )
    scene.cx.execute(
        "update public.budget_plan set state = 'posed', posed_at = now(), tracking_from = %s"
        " where household_id = %s",
        ((mois - timedelta(days=1)).replace(day=1), f.a),
    )
    poste = {"nature": "post", "theme": 4}
    courses = pose(f, label="Courses", code="groceries", amount_cents=50000, natural_key="courses", **poste)
    edf = pose(f, label="EDF Électricité", amount_cents=6900, natural_key="edf")
    a_sam = {"scope": "seat", "owner_seat_id": f.place_sam}
    restos = pose(
        f, label="Mes restos", code="restaurants", amount_cents=6000, natural_key="restos", **a_sam, **poste
    )
    salle = pose(f, label="Salle de sport Gymnase", amount_cents=2990, natural_key="salle", **a_sam)
    restos_de_lea = pose(
        f, label="Restos", code="restaurants", amount_cents=4000, natural_key="restos", scope="seat",
        owner_seat_id=f.place_lea, **poste,
    )  # fmt: skip
    joint, sam, lea = (branche(scene, qui, usage, n) for n, (qui, usage) in
                       enumerate(((f.sam, "joint"), (f.sam, "personal"), (f.lea, "personal"))))  # fmt: skip
    return Perso(scene, joint, sam, lea, courses, edf, restos, salle, restos_de_lea, mois)


def branche(scene: Scene, personne: UUID, usage: str, ordinal: int) -> tuple[UUID, UUID]:
    connexion, (compte_lu,) = scene.branche(personne, usage=usage, comptes=[compte(ordinal)])
    return connexion, compte_lu


def lis(p: Perso, branchement: tuple[UUID, UUID], *operations: tuple[str, int, str]) -> list[UUID]:
    """Une lecture du matin de ce branchement, un jour plus tard à chaque fois : (date, centimes, libellé)."""
    connexion, compte_lu = branchement
    p.lectures[connexion] += 1
    instant = p.instant + timedelta(days=p.lectures[connexion])
    p.scene.en_tant_que("service_role")
    lecture = p.scene.appel(
        "select public.budget_reserve_une_lecture_de_service(%s, 'morning', %s)", connexion, instant
    )["read_id"]
    lues = [{"op_date": d, "amount_cents": c, "label": t, "undated": False, "dedupe_key": uuid4().hex * 2}
            for d, c, t in operations]  # fmt: skip
    p.scene.en_tant_que("popote_api")
    resultat = p.scene.appel(
        "select public.budget_range_une_lecture(null, %s, %s, 1, 1, 1, 'ok', %s, false)",
        lecture, Jsonb([{"account_id": str(compte_lu), "operations": lues, "pending_count": 0}]),
        instant + timedelta(seconds=30),
    )  # fmt: skip
    assert resultat["status"] == "ok", resultat
    return [UUID(i) for i in resultat["new_operation_ids"]]


def rangee(p: Perso, op: UUID) -> tuple[Any, ...] | None:
    """État, étiquette, charge, estimée, question, mois compté, version : ce que tout le foyer lit."""
    return p.scene.un(
        "select state, label_kind, charge_id, estimated, household_question, counted_month::text, version"
        " from public.budget_operation where id = %s",
        op,
    )


def version(p: Perso, op: UUID) -> int:
    ligne = p.scene.un("select version from public.budget_operation where id = %s", op)
    assert ligne is not None
    return int(ligne[0])


def corrige(p: Perso, qui: UUID, op: UUID, genre: str, ref: UUID | None, *, retiens: bool = False) -> Any:
    v = version(p, op)
    p.scene.moi(qui)
    return p.scene.appel(CORRIGE, op, genre, ref, retiens, v)


def valide(p: Perso, qui: UUID, *ops: UUID) -> list[str]:
    lignes = Jsonb([{"id": str(op), "version": version(p, op)} for op in ops])
    p.scene.moi(qui)
    resultat = p.scene.appel(VALIDE, lignes)
    assert resultat["status"] == "ok", resultat
    return [r["result"] for r in resultat["results"]]
