"""« Ce n'est pas ça » sur la base réelle (plan des évaluations de l'IA, § 5.2, I14c) :
`POST /assistant/retours`, `DELETE /assistant/retours/phrases`, et la sortie vers le jeu privé
(`ops/ia_exporte_les_retours.py`, `ops/ia_efface_les_retours.py`).

Le tour de Sam n'est qu'à Sam : Léa, de son foyer, reçoit `404`, jamais `403`. Sans accord, rien du texte ne
sort du tour ; avec, la phrase et la réponse sont gardées masquées, puis sortent vers le dossier privé et
quittent la base ; retirer l'accord ou partir les en retire. Un autre foyer, la personne sans foyer et l'appel
sans session sont dans la matrice (`test_matrice.py`).

La sortie prend les phrases de toute la base : ses tests sont `serie`, sinon ils videraient la base sous les
autres. Hors de la CI, sous `-n`, ils passent un à un (`one_export_at_a_time`), et les tests qui attendent une
phrase en base tiennent en partage le verrou que la sortie prend seule (`phrases_stay`).

Données inventées.
"""

import asyncio
import json
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN
from _fabrique import Fabrique, Personne
from psycopg import sql

from popote_api.ia.charge import REDACTED_CONTACT
from popote_api.infra.db import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import ia_efface_les_retours
import ia_exporte_les_retours
from _jeu_prive import DIRECTORY_VARIABLE, KEY_VARIABLE, PrivateSet

pytestmark = pytest.mark.integration

FEEDBACK = "/api/v1/assistant/retours"
KEPT_PHRASES = "/api/v1/assistant/retours/phrases"
KEY = "une-cle-d-essai-de-trente-deux-caracteres"  # pas un secret : celle des tests
# Un mot que rien d'autre n'écrit : on le cherche dans toute la base.
SENTINEL = f"rutabaga{uuid4().hex[:12]}"
SAID = f"Léa a mangé le {SENTINEL}, écris-lui à lea@exemple.fr"
ANSWER = "C'est noté pour Léa et Sam."


@dataclass
class Household:
    fabrique: Fabrique
    sam: Acteur
    lea: Acteur
    sam_person: Personne
    thread: UUID

    def turn(self, said: str | None = SAID) -> UUID:
        return self.fabrique.tour_fini(self.sam_person, self.thread, said, ANSWER)

    def kept(self, turn: UUID) -> tuple[Any, ...] | None:
        return self.fabrique.admin.execute(
            "select phrase, reponse from public.ia_retour_phrase where tour_id = %s", (turn,)
        ).fetchone()

    def feedback(self, turn: UUID) -> tuple[Any, ...] | None:
        return self.fabrique.admin.execute(
            "select cause, accord from public.ia_retour where tour_id = %s", (turn,)
        ).fetchone()


@pytest.fixture
def household(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> Household:
    client = client_de(application_de_test(base, monkeypatch))
    home = fabrique.foyer()
    sam, lea = fabrique.personne(home), fabrique.personne(home)
    for person, name in ((sam, "Sam"), (lea, "Léa")):
        fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (name, person.id)
        )
    thread = fabrique.admin.execute("select private.ia_cree_le_fil(%s, %s)", (home, sam.id)).fetchone()
    assert thread is not None

    def actor(person: Personne) -> Acteur:
        return Acteur(person.id, client, cookie(fabrique.session(person.id)))

    return Household(fabrique, actor(sam), actor(lea), sam, thread[0])


@pytest.fixture
def phrases_stay(fabrique: Fabrique) -> Iterator[None]:
    fabrique.admin.execute("select pg_advisory_lock_shared(hashtext('popote.ia_jeu_prive'))")
    yield
    fabrique.admin.execute("select pg_advisory_unlock_shared(hashtext('popote.ia_jeu_prive'))")


@pytest.fixture
def one_export_at_a_time(fabrique: Fabrique) -> Iterator[None]:
    # Pas la clé de la sortie : elle la prend elle-même, sur une autre connexion.
    fabrique.admin.execute("select pg_advisory_lock(hashtext('popote-tests-jeu-prive'))")
    yield
    fabrique.admin.execute("select pg_advisory_unlock(hashtext('popote-tests-jeu-prive'))")


@dataclass
class Folder:
    private_set: PrivateSet
    environ: dict[str, str]

    def export(self) -> list[str]:
        said: list[str] = []
        assert ia_exporte_les_retours.main(["--applique"], self.environ, said.append) == 0, said
        return said

    def erase(self) -> list[str]:
        said: list[str] = []
        assert ia_efface_les_retours.main(["--applique"], self.environ, said.append) == 0, said
        return said

    def line(self, turn: UUID) -> dict[str, Any] | None:
        path = self.private_set.directory / "retours" / f"{self.private_set.line_key(turn)}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def holds(self, text: str) -> list[Path]:
        return [
            path
            for path in self.private_set.directory.rglob("*")
            if path.is_file() and text in path.read_text(encoding="utf-8")
        ]


@pytest.fixture
def folder(tmp_path: Path, one_export_at_a_time: None) -> Folder:
    del one_export_at_a_time
    environ = {"POPOTE_ADMIN_DSN": DSN_ADMIN, DIRECTORY_VARIABLE: str(tmp_path), KEY_VARIABLE: KEY}
    return Folder(PrivateSet(tmp_path, KEY.encode()), environ)


def body(household: Household, turn: UUID, cause: str = "pas_ce_que_j_ai_dit", **more: Any) -> dict[str, Any]:
    return {"thread_id": str(household.thread), "turn_id": str(turn), "cause": cause, **more}


@pytest.mark.usefixtures("phrases_stay")
async def test_avec_accord_la_phrase_et_la_reponse_sont_gardees_masquees(household: Household) -> None:
    turn = household.turn()

    response = await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))

    assert response.status_code == 200, response.text
    assert response.json() == {"cause": "pas_ce_que_j_ai_dit", "keep_phrase": True, "phrase_kept": True}
    assert household.kept(turn) == (
        f"⟦n1⟧ a mangé le {SENTINEL}, écris-lui à {REDACTED_CONTACT}",
        "C'est noté pour ⟦n1⟧ et ⟦n2⟧.",
    )


async def test_retirer_l_accord_efface_la_phrase_et_garde_le_retour(household: Household) -> None:
    turn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))

    response = await household.sam.ecrit("POST", FEEDBACK, body(household, turn, "autre"))

    assert response.status_code == 200, response.text
    assert response.json() == {"cause": "autre", "keep_phrase": False, "phrase_kept": False}
    assert household.kept(turn) is None
    assert household.feedback(turn) == ("autre", False)


async def test_un_message_deja_efface_ne_laisse_aucune_phrase(household: Household) -> None:
    turn = household.turn(said=None)

    response = await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))

    assert response.status_code == 200, response.text
    assert response.json() == {"cause": "pas_ce_que_j_ai_dit", "keep_phrase": True, "phrase_kept": False}
    assert household.kept(turn) is None


async def test_sans_accord_rien_du_texte_ne_sort_du_tour(household: Household) -> None:
    """Toute colonne de texte de la base : le message n'est que dans son tour."""
    turn = household.turn()

    response = await household.sam.ecrit("POST", FEEDBACK, body(household, turn))

    assert response.status_code == 200, response.text
    assert household.feedback(turn) == ("pas_ce_que_j_ai_dit", False)
    assert holders(household.fabrique) == {("public", "ia_tour")}


def holders(fabrique: Fabrique) -> set[tuple[str, str]]:
    """Les tables dont une colonne de texte porte la sentinelle."""
    admin = fabrique.admin
    columns = admin.execute(
        "select c.table_schema, c.table_name, c.column_name from information_schema.columns c"
        " join information_schema.tables t using (table_schema, table_name)"
        " where c.table_schema in ('public', 'private') and t.table_type = 'BASE TABLE'"
        " and c.data_type in ('text', 'character varying', 'jsonb', 'json')"
    ).fetchall()
    return {
        (schema, table)
        for schema, table, column in columns
        if admin.execute(
            sql.SQL("select exists (select from {} where {}::text like %s)").format(
                sql.Identifier(schema, table), sql.Identifier(column)
            ),
            (f"%{SENTINEL}%",),
        ).fetchone()
        == (True,)
    }


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"turn_id": None}, 404),  # un tour inconnu
        ({"thread_id": None}, 404),  # un autre fil
        ({"cause": "trop_lent"}, 422),
        ({"keep_phrase": "oui"}, 422),
    ],
)
async def test_un_corps_hors_de_la_liste_ou_un_tour_inconnu_est_refuse(
    household: Household, change: dict[str, Any], code: int
) -> None:
    turn = household.turn()
    sent = body(household, turn) | {key: value or str(uuid4()) for key, value in change.items()}

    response = await household.sam.ecrit("POST", FEEDBACK, sent)

    assert response.status_code == code, response.text
    if code == 404:
        assert response.json()["code"] == "reponse_introuvable"
    assert household.feedback(turn) is None


async def test_le_tour_de_sam_n_est_pas_a_lea(household: Household) -> None:
    turn = household.turn()

    response = await household.lea.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))

    assert response.status_code == 404
    assert response.json()["code"] == "reponse_introuvable"
    assert str(turn) not in response.text
    assert household.feedback(turn) is None


async def test_un_tour_en_cours_n_a_pas_encore_de_reponse(household: Household) -> None:
    turn = uuid4()
    household.fabrique.admin.execute(
        "insert into public.ia_tour (fil_id, id, person_id, empreinte, texte, cree_le)"
        " values (%s, %s, %s, repeat('0', 64), %s, now())",
        (household.thread, turn, household.sam.id, SAID),
    )

    response = await household.sam.ecrit("POST", FEEDBACK, body(household, turn))

    assert response.status_code == 404
    assert household.feedback(turn) is None


@pytest.mark.usefixtures("phrases_stay")
async def test_la_phrase_part_a_trente_jours_et_le_retour_a_quatre_vingt_dix(household: Household) -> None:
    """Notés en 2001, que nul autre test n'écrit : la purge à l'heure jouée ne touche qu'eux."""
    turn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))
    admin = household.fabrique.admin
    noted = datetime(2001, 3, 4, 10, tzinfo=UTC)
    for table in ("ia_retour", "ia_retour_phrase"):
        admin.execute(
            sql.SQL("update public.{} set cree_le = %s where tour_id = %s").format(sql.Identifier(table)),
            (noted, turn),
        )

    def purge(after: timedelta) -> tuple[bool, bool]:
        with admin.transaction():
            admin.execute("select set_config('popote.maintenant', %s, true)", ((noted + after).isoformat(),))
            admin.execute("select private.ia_purge_les_retours()")
        return household.feedback(turn) is not None, household.kept(turn) is not None

    instant = timedelta(microseconds=1)
    assert purge(timedelta(days=30) - instant) == (True, True)
    assert purge(timedelta(days=30)) == (True, False)
    assert purge(timedelta(days=90) - instant) == (True, False)
    assert purge(timedelta(days=90)) == (False, False)


EXPORT = pytest.mark.serie("la sortie prend les phrases gardées de toute la base")


@EXPORT
async def test_la_sortie_ecrit_la_phrase_masquee_hors_de_la_base(
    household: Household, folder: Folder
) -> None:
    turn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))
    kept = household.kept(turn)
    assert kept is not None
    phrase, answer = kept
    noted = household.fabrique.admin.execute(
        "select cree_le from public.ia_retour_phrase where tour_id = %s", (turn,)
    ).fetchone()
    assert noted is not None

    folder.export()

    assert folder.line(turn) == {
        "personne": folder.private_set.person_reference(household.sam_person.id),
        "cause": "pas_ce_que_j_ai_dit",
        "noeud": None,
        "maillon": None,
        "phrase": phrase,
        "reponse": answer,
        "jour": noted[0].date().isoformat(),
    }
    assert holders(household.fabrique) == {("public", "ia_tour")}
    noted_again = await household.sam.ecrit(
        "POST", FEEDBACK, body(household, turn, "autre", keep_phrase=True)
    )
    assert noted_again.json() == {"cause": "autre", "keep_phrase": True, "phrase_kept": True}
    assert household.kept(turn) is None
    assert "0 phrase(s) et 0 cas à retirer du jeu privé." in folder.erase()
    assert folder.line(turn) is not None


@EXPORT
async def test_a_blanc_rien_ne_sort_ni_ne_part(household: Household, folder: Folder) -> None:
    withdrawn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, withdrawn, keep_phrase=True))
    folder.export()
    waiting = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, waiting, keep_phrase=True))
    await household.sam.ecrit("POST", FEEDBACK, body(household, withdrawn))
    said: list[str] = []

    for script in (ia_exporte_les_retours, ia_efface_les_retours):
        assert script.main([], folder.environ, said.append) == 0, said

    assert household.kept(waiting) is not None
    assert folder.line(withdrawn) is not None
    assert folder.line(waiting) is None


def with_a_case(folder: Folder, turn: UUID) -> Path:
    """Le cas qu'une personne a tiré de la phrase pour un jeu, à côté d'un cas qui n'en vient pas."""
    cases = folder.private_set.directory / "dialogue.jsonl"
    lines = [{"id": f"retour-{folder.private_set.line_key(turn)}"}, {"id": "soupe"}]
    cases.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return cases


@EXPORT
async def test_retirer_l_accord_retire_la_phrase_et_ses_cas_du_dossier(
    household: Household, folder: Folder
) -> None:
    turn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))
    folder.export()
    cases = with_a_case(folder, turn)

    response = await household.sam.ecrit("POST", FEEDBACK, body(household, turn, "autre"))

    assert response.json() == {"cause": "autre", "keep_phrase": False, "phrase_kept": False}
    assert "1 phrase(s) et 1 cas à retirer du jeu privé." in folder.erase()
    assert folder.line(turn) is None
    assert cases.read_text() == json.dumps({"id": "soupe"}) + "\n"
    assert folder.holds(SENTINEL) == []


@EXPORT
async def test_tout_retirer_d_un_geste_vaut_pour_le_dossier_et_la_base(
    household: Household, folder: Folder
) -> None:
    out, waiting, refused = household.turn(), household.turn(), household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, out, keep_phrase=True))
    folder.export()
    for turn in (waiting, refused):
        await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=turn == waiting))

    from_lea = await household.lea.ecrit("DELETE", KEPT_PHRASES)
    assert from_lea.status_code == 204, from_lea.text
    assert household.feedback(waiting) == ("pas_ce_que_j_ai_dit", True)
    assert "0 phrase(s) et 0 cas à retirer du jeu privé." in folder.erase()

    response = await household.sam.ecrit("DELETE", KEPT_PHRASES)

    assert response.status_code == 204, response.text
    assert [household.feedback(turn) for turn in (out, waiting, refused)] == [
        ("pas_ce_que_j_ai_dit", False)
    ] * 3
    assert household.kept(waiting) is None
    folder.erase()
    assert folder.line(out) is None
    assert holders(household.fabrique) == {("public", "ia_tour")}


@EXPORT
@pytest.mark.parametrize("departure", ["efface_l_ia_de", "compte_supprime"])
async def test_au_depart_la_phrase_quitte_le_dossier(
    household: Household, folder: Folder, departure: str
) -> None:
    turn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))
    folder.export()
    admin = household.fabrique.admin

    if departure == "efface_l_ia_de":
        admin.execute("select private.efface_l_ia_de(%s)", (household.sam_person.id,))
    else:
        admin.execute("delete from auth.users where id = %s", (household.sam_person.id,))

    folder.erase()
    assert folder.line(turn) is None
    registry = admin.execute("select count(*) from public.ia_phrase_sortie where tour_id = %s", (turn,))
    assert registry.fetchone() == (0,)


@EXPORT
async def test_un_retrait_pendant_la_sortie_inscrit_la_phrase_a_retirer(
    household: Household, folder: Folder
) -> None:
    """La sortie tient la phrase : le retrait l'attend, puis voit la ligne du registre qu'elle a inscrite."""
    turn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))
    sam = household.sam_person
    with psycopg.connect(DSN_ADMIN) as exporting, psycopg.connect(DSN_ADMIN, autocommit=True) as withdrawing:
        exporting.execute("select * from private.ia_sort_les_phrases(200)")
        waiter = withdrawing.info.backend_pid
        withdrawal = threading.Thread(
            target=withdrawing.execute,
            args=("select private.ia_retire_mon_accord(%s, %s)", (sam.foyer_id, sam.id)),
        )
        withdrawal.start()
        deadline = time.monotonic() + 10
        while not exporting.execute(
            "select exists (select from pg_stat_activity where pid = %s and wait_event_type = 'Lock')",
            (waiter,),
        ).fetchone() == (True,):
            assert time.monotonic() < deadline, "le retrait n'attend pas la sortie"
            await asyncio.sleep(0.05)
        exporting.commit()
        withdrawal.join(10)
        assert not withdrawal.is_alive()

    marked = household.fabrique.admin.execute(
        "select a_retirer_le is not null from public.ia_phrase_sortie where tour_id = %s", (turn,)
    ).fetchone()
    assert marked == (True,)
