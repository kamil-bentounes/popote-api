"""« Ce n'est pas ça » sur la base réelle (plan des évaluations de l'IA, § 5.2, I14c) :
`POST /assistant/retours`.

Le tour de Sam n'est qu'à Sam : Léa, de son foyer, reçoit `404`, jamais `403`. Sans accord, rien du texte ne
sort du tour ; avec, la phrase et la réponse sont gardées masquées. Un autre foyer, la personne sans foyer et
l'appel sans session sont dans la matrice (`test_matrice.py`).

Données inventées.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from psycopg import sql

from popote_api.ia.charge import REDACTED_CONTACT
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

FEEDBACK = "/api/v1/assistant/retours"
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


def body(household: Household, turn: UUID, cause: str = "pas_ce_que_j_ai_dit", **more: Any) -> dict[str, Any]:
    return {"thread_id": str(household.thread), "turn_id": str(turn), "cause": cause, **more}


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
    admin = household.fabrique.admin
    columns = admin.execute(
        "select c.table_schema, c.table_name, c.column_name from information_schema.columns c"
        " join information_schema.tables t using (table_schema, table_name)"
        " where c.table_schema in ('public', 'private') and t.table_type = 'BASE TABLE'"
        " and c.data_type in ('text', 'character varying', 'jsonb', 'json')"
    ).fetchall()
    holders = {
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
    assert holders == {("public", "ia_tour")}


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


async def test_la_phrase_part_a_trente_jours_et_le_retour_a_quatre_vingt_dix(household: Household) -> None:
    turn = household.turn()
    await household.sam.ecrit("POST", FEEDBACK, body(household, turn, keep_phrase=True))
    admin = household.fabrique.admin
    noted = admin.execute("select cree_le from public.ia_retour where tour_id = %s", (turn,)).fetchone()
    assert noted is not None

    def purge(after: timedelta) -> tuple[bool, bool]:
        with admin.transaction():
            now = (noted[0] + after).isoformat()
            admin.execute("select set_config('popote.maintenant', %s, true)", (now,))
            admin.execute("select private.ia_purge_les_retours()")
        return household.feedback(turn) is not None, household.kept(turn) is not None

    instant = timedelta(microseconds=1)
    assert purge(timedelta(days=30) - instant) == (True, True)
    assert purge(timedelta(days=30)) == (True, False)
    assert purge(timedelta(days=90) - instant) == (True, False)
    assert purge(timedelta(days=90)) == (False, False)
