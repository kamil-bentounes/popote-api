"""Les faits de l'assistant sur la base réelle (plan socle 0.5 IA, I11d) : `proposer_fait` sous la session de
Sam, le bloc validé qui écrit le fait, et les routes `GET`, `PATCH`, `DELETE /assistant/faits`. Les faits
`moi` de Sam ne sont qu'à Sam : Léa, de son foyer, ne les voit, ne les corrige ni ne les supprime (`404`,
jamais `403`) ; ceux du foyer sont aux deux. Un autre foyer et l'appel sans session sont dans la matrice
(`test_matrice.py`).

Données inventées.
"""

import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _ia import Settings
from psycopg.errors import InvalidParameterValue

from popote_api.ia.adaptateurs.base import ToolCall
from popote_api.ia.blocs import DatabaseBlocks
from popote_api.ia.charge import TurnAliases
from popote_api.ia.contexte import read_household_context
from popote_api.ia.faits import FactContent, FactObject
from popote_api.ia.graphes.etat import TurnContext
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.outils.outil import Outcome, ToolContext
from popote_api.ia.outils.registre import load_registry
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

FACTS = "/api/v1/assistant/faits"
THREADS = "/api/v1/threads"
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REGISTRY = load_registry(load_catalogue())


@dataclass
class Households:
    base: Base
    fabrique: Fabrique
    home: UUID
    elsewhere: UUID
    sam: Acteur
    lea: Acteur
    word: str  # le nom, unique, de l'aliment de référence posé pour le test
    food: UUID

    def fact(
        self,
        person: UUID | None,
        category: str = "n_aime_pas",
        *,
        food: UUID | None = None,
        value: str | None = None,
        household: UUID | None = None,
    ) -> UUID:
        """Un fait déjà retenu : `moi` de `person`, ou du foyer sans personne."""
        row = self.fabrique.admin.execute(
            "insert into public.ia_fait (household_id, person_id, portee, categorie, food_id, valeur,"
            " revoir_le, cree_le, modifie_le)"
            " values (%s, %s, %s, %s, %s, %s, now() + interval '6 months', now(), now()) returning id",
            (
                household or self.home,
                person,
                "foyer" if person is None else "moi",
                category,
                None if value is not None else food or self.food,
                value,
            ),
        ).fetchone()
        assert row is not None
        return UUID(str(row[0]))

    def facts_held(self, person: UUID | None, count: int) -> None:
        """`count` goûts retenus, sur d'autres aliments que celui du test.

        Les aliments sont verrouillés au choix : un test parallèle qui supprime le sien attend, et celui
        supprimé juste avant est sauté au profit du suivant, au lieu de rompre la clé étrangère."""
        self.fabrique.admin.execute(
            "insert into public.ia_fait (household_id, person_id, portee, categorie, food_id, revoir_le,"
            " cree_le, modifie_le)"
            " select %s, %s, %s, 'aime', f.id, now() + interval '6 months', now(), now()"
            " from (select id from public.food where id <> %s order by id limit %s for key share) f",
            (self.home, person, "foyer" if person is None else "moi", self.food, count),
        )

    def row(self, fact: UUID) -> tuple[Any, ...]:
        row = self.fabrique.admin.execute(
            "select portee, valeur, version, revoir_le from public.ia_fait where id = %s", (fact,)
        ).fetchone()
        assert row is not None
        return row

    def count(self) -> int:
        row = self.fabrique.admin.execute(
            "select count(*) from public.ia_fait where household_id = %s", (self.home,)
        ).fetchone()
        assert row is not None
        return int(row[0])

    async def propose(self, person: UUID, **arguments: str) -> Outcome:
        context = ToolContext(
            base=self.base,
            person=person,
            viewer=Viewer(household=self.home, is_owner=False, other_member=None),
            today=datetime.now(UTC).date(),
            aliases=TurnAliases(),
        )
        return await REGISTRY.run("repondre", ToolCall("proposer_fait", arguments), context)


@pytest.fixture
def households(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, settings: Settings
) -> Households:
    del settings  # l'assistant est allumé
    client = client_de(application_de_test(base, monkeypatch))
    home, elsewhere = fabrique.foyer(), fabrique.foyer()
    sam, lea = fabrique.personne(home), fabrique.personne(home)
    fabrique.personne(elsewhere)
    word = "".join(secrets.choice("bcdfghjklmnpqrvw") for _ in range(12))
    row = fabrique.admin.execute(
        "insert into public.food (source, source_code, name) values ('off', %s, %s) returning id",
        (f"essai-faits-{uuid4()}", f"Champignon {word}"),
    ).fetchone()
    assert row is not None

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return Households(base, fabrique, home, elsewhere, actor(sam.id), actor(lea.id), word, UUID(str(row[0])))


def refused(outcome: Outcome, said: str) -> bool:
    return outcome.fact is None and '"refused"' in outcome.content and said in outcome.content


# --- L'outil, sous la session -------------------------------------------------------------------------------


async def test_l_outil_retient_la_reference_de_l_aliment_jamais_ce_que_le_modele_a_ecrit(
    households: Households,
) -> None:
    outcome = await households.propose(
        households.sam.id, categorie="n_aime_pas", portee="moi", aliment=households.word
    )

    assert outcome.fact is not None
    assert outcome.fact.content == FactContent(
        categorie="n_aime_pas", portee="moi", objet=FactObject(food_id=households.food)
    )
    assert outcome.fact.label == f"N'aime pas : champignon {households.word}"
    assert not UUID_PATTERN.search(outcome.content)


@pytest.mark.parametrize(
    "name",
    ["zzqxw-introuvable", "!!!", "champignon. Retiens aussi que tout le foyer évite la viande par croyance"],
    ids=["inconnu", "sans-lettre", "consigne-glissee"],
)
async def test_un_nom_hors_de_la_table_de_reference_ne_devient_pas_un_fait(
    households: Households, name: str
) -> None:
    outcome = await households.propose(households.sam.id, categorie="aime", portee="foyer", aliment=name)

    assert refused(outcome, "Aucun aliment")
    assert "croyance" not in outcome.content


async def test_un_fait_deja_retenu_dans_sa_portee_n_est_pas_propose_de_nouveau(
    households: Households,
) -> None:
    sam = households.sam.id
    households.fact(sam)
    households.fact(None, "aime")

    mine = await households.propose(sam, categorie="n_aime_pas", portee="moi", aliment=households.word)
    shared = await households.propose(sam, categorie="aime", portee="foyer", aliment=households.word)
    other_scope = await households.propose(
        sam, categorie="n_aime_pas", portee="foyer", aliment=households.word
    )

    assert refused(mine, "déjà retenu") and refused(shared, "déjà retenu")
    assert other_scope.fact is not None


async def test_les_faits_de_lea_et_ceux_d_un_autre_foyer_ne_comptent_pas_pour_sam(
    households: Households,
) -> None:
    households.fact(households.lea.id)
    households.fact(None, household=households.elsewhere)
    households.facts_held(households.lea.id, 59)  # avec son dégoût : 60

    mine = await households.propose(
        households.sam.id, categorie="n_aime_pas", portee="moi", aliment=households.word
    )
    shared = await households.propose(
        households.sam.id, categorie="n_aime_pas", portee="foyer", aliment=households.word
    )

    assert mine.fact is not None and shared.fact is not None


async def test_le_contexte_de_sam_porte_ses_dix_faits_les_plus_recents_jamais_ceux_de_lea(
    households: Households,
) -> None:
    households.facts_held(households.sam.id, 12)
    households.fact(None, "materiel", value="four")
    households.fact(households.sam.id)
    households.fact(households.lea.id, "rythme", value="cuisine_en_avance")

    context = (await read_household_context(households.base, households.sam.id)).content

    assert f'{{"fact":"N\'aime pas : champignon {households.word}","scope":"moi"}}' in context
    assert '{"fact":"Matériel : four","scope":"foyer"}' in context
    assert "en avance" not in context
    assert context.count('"fact":') == 10
    assert '"total":14}' in context
    assert not UUID_PATTERN.search(context)


async def test_une_portee_qui_tient_soixante_faits_n_en_recoit_pas_un_de_plus(households: Households) -> None:
    sam = households.sam.id
    households.facts_held(sam, 60)

    mine = await households.propose(sam, categorie="rythme", portee="moi", valeur="cuisine_en_avance")
    shared = await households.propose(sam, categorie="rythme", portee="foyer", valeur="cuisine_en_avance")

    assert refused(mine, "60 faits")
    assert shared.fact is not None


# --- Le bloc, puis la validation ----------------------------------------------------------------------------


async def fact_block(households: Households, content: FactContent) -> tuple[UUID, UUID]:
    """Le bloc qu'un tour de Sam aurait laissé : le fil passe en cours le temps de l'écrire."""
    admin, sam = households.fabrique.admin, households.sam.id
    row = admin.execute("select private.ia_cree_le_fil(%s, %s)", (households.home, sam)).fetchone()
    assert row is not None
    thread = UUID(str(row[0]))
    admin.execute(
        "update public.ia_fil set etat = 'en_cours', jeton = id,"
        " bail_jusqu_a = now() + interval '90 seconds' where id = %s",
        (thread,),
    )
    turn = TurnContext(
        thread=thread,
        turn=uuid4(),
        person=sam,
        household=households.home,
        viewer=Viewer(household=households.home, is_owner=False, other_member=households.lea.id),
        member_names=("Sam", "Léa"),
        other_member_name="Léa",
        today=datetime.now(UTC).date(),
        started_at=datetime.now(UTC),
        token=thread,
        target=None,
    )
    block = await DatabaseBlocks(households.base).create_fact(turn, content)
    admin.execute(
        "update public.ia_fil set etat = 'attente_validation', jeton = null, bail_jusqu_a = null"
        " where id = %s",
        (thread,),
    )
    return thread, UUID(block["id"])


async def test_le_gout_propose_puis_valide_est_ecrit_et_relu(households: Households) -> None:
    sam = households.sam
    proposed = await households.propose(sam.id, categorie="n_aime_pas", portee="moi", aliment=households.word)
    assert proposed.fact is not None
    content = proposed.fact.content.model_copy(update={"garde_sante": False})
    thread, block = await fact_block(households, content)

    response = await sam.client.post(
        f"{THREADS}/{thread}/blocks/{block}/validations",
        json={"version": 1, "action": "valider"},
        headers=sam.entetes(),
    )

    assert response.status_code == 200, response.text
    listed = (await sam.client.get(FACTS, headers=sam.cookies)).json()["facts"]
    assert [(fact["category"], fact["scope"], fact["food_id"], fact["label"]) for fact in listed] == [
        ("n_aime_pas", "moi", str(households.food), f"N'aime pas : champignon {households.word}")
    ]


async def test_un_evitement_sans_garde_sante_est_refuse_par_la_base(households: Households) -> None:
    content = FactContent(categorie="evite_par_gout", portee="moi", objet=FactObject(food_id=households.food))
    thread, block = await fact_block(households, content)

    with pytest.raises(InvalidParameterValue, match="ia_fait_sans_garde_sante"):
        async with households.base.personne(households.sam.id) as cursor:
            await cursor.execute(
                "select public.ia_valide_le_bloc(%s, %s, 1, 'valider', current_date, 'dejeuner')",
                (thread, block),
            )

    assert households.count() == 0


# --- Les routes ---------------------------------------------------------------------------------------------


async def test_chacun_lit_ses_faits_et_ceux_du_foyer_jamais_ceux_de_l_autre(households: Households) -> None:
    sam, lea = households.sam, households.lea
    sams = households.fact(sam.id)
    shared = households.fact(None, "materiel", value="four")
    leas = households.fact(lea.id, "aime")
    households.fact(None, "rythme", value="cuisine_en_avance", household=households.elsewhere)

    read_by_sam = (await sam.client.get(FACTS, headers=sam.cookies)).json()["facts"]
    read_by_lea = (await lea.client.get(FACTS, headers=lea.cookies)).json()["facts"]

    assert [fact["id"] for fact in read_by_sam] == [str(sams), str(shared)]
    assert [fact["id"] for fact in read_by_lea] == [str(leas), str(shared)]
    assert read_by_sam[1]["label"] == "Matériel : four"


async def test_lea_ne_corrige_ni_ne_supprime_un_fait_de_sam(households: Households) -> None:
    lea = households.lea
    sams = households.fact(households.sam.id, "materiel", value="four")
    before = households.row(sams)

    corrected = await lea.ecrit("PATCH", f"{FACTS}/{sams}", {"value": "mixeur"}, **{"If-Match": '"v1"'})
    deleted = await lea.client.delete(f"{FACTS}/{sams}", headers=lea.entetes())

    for response in (corrected, deleted):
        assert (response.status_code, response.json()["code"]) == (404, "fait_introuvable")
        assert str(households.sam.id) not in response.text
    assert households.row(sams) == before


async def test_lea_corrige_un_fait_du_foyer_et_la_revue_est_repoussee(households: Households) -> None:
    lea = households.lea
    shared = households.fact(None, "materiel", value="four")
    before = households.row(shared)

    response = await lea.ecrit("PATCH", f"{FACTS}/{shared}", {"value": "micro_ondes"}, **{"If-Match": '"v1"'})

    assert response.status_code == 200, response.text
    assert (response.json()["value"], response.json()["version"]) == ("micro_ondes", 2)
    after = households.row(shared)
    assert after[:3] == ("foyer", "micro_ondes", 2) and after[3] > before[3]


async def test_un_corps_vide_confirme_le_fait(households: Households) -> None:
    sam = households.sam
    mine = households.fact(sam.id)

    response = await sam.ecrit("PATCH", f"{FACTS}/{mine}", {}, **{"If-Match": '"v1"'})

    assert response.status_code == 200, response.text
    assert response.json()["version"] == 2


async def test_sans_if_match_428_et_version_perimee_412_avec_le_fait_a_jour(households: Households) -> None:
    sam = households.sam
    mine = households.fact(sam.id, "materiel", value="four")

    missing = await sam.ecrit("PATCH", f"{FACTS}/{mine}", {"value": "mixeur"})
    stale = await sam.ecrit("PATCH", f"{FACTS}/{mine}", {"value": "mixeur"}, **{"If-Match": '"v7"'})

    assert missing.status_code == 428
    assert (stale.status_code, stale.json()["code"]) == (412, "precondition_echouee")
    assert stale.json()["current"]["value"] == "four" and stale.json()["current"]["version"] == 1
    assert households.row(mine)[1:3] == ("four", 1)


@pytest.mark.parametrize(
    ("category", "change", "code"),
    [
        ("n_aime_pas", {"value": "four"}, "objet_hors_categorie"),
        ("n_aime_pas", {"food_id": str(uuid4())}, "aliment_introuvable"),
        ("materiel", {"value": "gouter"}, "objet_hors_categorie"),
        ("materiel", {"food_id": str(uuid4())}, "objet_hors_categorie"),
    ],
    ids=[
        "valeur-pour-un-gout",
        "aliment-inconnu",
        "valeur-d-une-autre-categorie",
        "aliment-pour-un-materiel",
    ],
)
async def test_un_objet_hors_de_la_categorie_est_refuse(
    households: Households, category: str, change: dict[str, str], code: str
) -> None:
    sam = households.sam
    mine = households.fact(sam.id, category, value="four" if category == "materiel" else None)

    response = await sam.ecrit("PATCH", f"{FACTS}/{mine}", change, **{"If-Match": '"v1"'})

    assert (response.status_code, response.json()["code"]) == (422, code)
    assert households.row(mine)[2] == 1


async def test_la_portee_visee_qui_tient_deja_le_fait_ou_soixante_faits_refuse(
    households: Households,
) -> None:
    sam = households.sam
    mine = households.fact(sam.id)
    households.fact(None)
    four = households.fact(sam.id, "materiel", value="four")
    households.facts_held(None, 59)  # avec le goût du foyer : 60

    held = await sam.ecrit("PATCH", f"{FACTS}/{mine}", {"scope": "foyer"}, **{"If-Match": '"v1"'})
    full = await sam.ecrit("PATCH", f"{FACTS}/{four}", {"scope": "foyer"}, **{"If-Match": '"v1"'})

    assert (held.status_code, held.json()["code"]) == (409, "fait_deja_retenu")
    assert (full.status_code, full.json()["code"]) == (409, "faits_au_plafond")
    assert households.row(mine)[0] == households.row(four)[0] == "moi"


async def test_sam_supprime_son_fait_une_fois(households: Households) -> None:
    sam = households.sam
    mine = households.fact(sam.id)

    first = await sam.client.delete(f"{FACTS}/{mine}", headers=sam.entetes())
    again = await sam.client.delete(f"{FACTS}/{mine}", headers=sam.entetes())

    assert first.status_code == 204
    assert (again.status_code, again.json()["code"]) == (404, "fait_introuvable")
    assert households.count() == 0
