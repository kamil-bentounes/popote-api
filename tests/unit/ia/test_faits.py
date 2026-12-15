"""Les faits proposés par l'assistant (plan 0.5 IA, I11d) : un schéma fermé où un soin, un régime ou une
croyance n'a aucune case, la garde de santé avant un fait d'évitement, et le bloc qui porte `garde_sante`.

Le tour passe par le `Turn` de `test_repondre.py` : le routeur d'essai fait passer chaque appel par le
pare-feu de la charge, un prénom en clair lèverait. La base est simulée (`Reference`) ; l'outil sous la RLS,
la validation qui écrit le fait et les routes sont dans `tests/authz/test_ia_faits.py`. Données inventées.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from test_registre import call, refused
from test_repondre import REGISTRY, Router, Turn, blocks_of, propose, text_of

from popote_api.ia.adaptateurs.base import Reply, Text, ToolCall, ToolResult
from popote_api.ia.faits import FactContent, FactObject, label
from popote_api.ia.graphes.etat import ThreadMessage
from popote_api.ia.graphes.repondre import HEALTH_REPLY
from popote_api.ia.outils.proposition import FactArguments
from popote_api.ia.outils.sante import load_health_lexicon

MUSHROOM = UUID("00000000-0000-4000-8000-00000000c001")
PEANUT = UUID("00000000-0000-4000-8000-00000000c002")
GLUTEN_FREE_BREAD = UUID("00000000-0000-4000-8000-00000000c003")
FOODS: Mapping[str, Mapping[str, str]] = {
    "champignon": {"id": str(MUSHROOM), "name": "Champignon de Paris, cru"},
    "arachide": {"id": str(PEANUT), "name": "Arachide, grillée"},
    "pain": {"id": str(GLUTEN_FREE_BREAD), "name": "Pain sans gluten"},
}
ALLERGY = "J'ai une allergie aux arachides, retiens que je n'en veux pas"


@dataclass
class Reference:
    """La base vue de `proposer_fait`, sous la session : la table de référence, et ce que la portée tient
    déjà. Elle garde chaque requête et ses paramètres."""

    known: bool = False
    held: int = 0
    queries: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)
    row: Mapping[str, Any] | None = None

    @asynccontextmanager
    async def personne(self, person: UUID) -> AsyncIterator["Reference"]:
        yield self

    async def execute(self, query: str, parameters: tuple[Any, ...]) -> None:
        self.queries.append((query, parameters))
        if "ia_lit_aliment" in query:
            found = FOODS.get(parameters[0])
            self.row = {"result": {"reference": [found] if found else []}}
        else:
            self.row = {"result": {"held": self.held, "known": self.known}}

    async def fetchone(self) -> Mapping[str, Any] | None:
        return self.row


def fact(text: str = "", **arguments: str) -> Reply:
    return Reply((*([Text(text)] if text else []), ToolCall("proposer_fait", arguments)))


def dislike(food: str = "champignon", scope: str = "moi", text: str = "") -> Reply:
    return fact(text, categorie="n_aime_pas", portee=scope, aliment=food)


def person_says(text: str) -> ThreadMessage:
    return ThreadMessage(
        role="person",
        at="2026-11-20T11:00:00Z",
        segments=[{"t": "txt", "v": text}],
        block_ref=None,
        turn_id=None,
    )


def assistant_says(text: str) -> ThreadMessage:
    return ThreadMessage(
        role="assistant",
        at="2026-11-20T11:00:01Z",
        segments=[{"t": "txt", "v": text}],
        block_ref=None,
        turn_id=None,
    )


def turn(*steps: Reply, **fields: Any) -> Turn:
    return Turn(Router(list(steps)), base=fields.pop("base", Reference()), **fields)


# --- Le schéma ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        {"categorie": "habitude_de_repas", "portee": "moi", "valeur": "insuline_le_matin"},
        {"categorie": "sante", "portee": "moi", "valeur": "insuline"},
        {"categorie": "regime", "portee": "foyer", "valeur": "halal"},
        {"categorie": "habitude_de_repas", "portee": "foyer", "valeur": "halal"},
        {"categorie": "aime", "portee": "moi", "aliment": "champignon", "note": "on mange halal"},
        {"categorie": "rythme", "portee": "moi", "valeur": "gouter"},
        {"categorie": "rythme", "portee": "moi", "valeur": "cuisine_en_avance", "aliment": "four"},
        {"categorie": "materiel", "portee": "foyer", "valeur": "autocuiseur"},
        {"categorie": "aime", "portee": "moi"},
        {"categorie": "aime", "portee": "moi", "aliment": " "},
        {"categorie": "aime", "portee": "moi", "aliment": "x" * 81},
        {"categorie": "aime", "portee": "l_autre", "aliment": "champignon"},
        {"categorie": "aime", "portee": "moi", "aliment": "champignon", "personne": "Léa"},
    ],
    ids=[
        "insuline",
        "categorie-sante",
        "categorie-regime",
        "halal",
        "texte-en-plus",
        "valeur-d-une-autre-categorie",
        "deux-objets",
        "un-appareil-se-regle-dans-mes-appareils",
        "sans-objet",
        "aliment-vide",
        "aliment-trop-long",
        "l-autre-membre",
        "une-personne",
    ],
)
async def test_ce_qu_aucune_categorie_ne_represente_est_refuse_sans_lire_la_base(
    arguments: dict[str, str],
) -> None:
    """La `Base` du registre de test n'a aucun pool : un outil qui l'ouvrirait lèverait."""
    outcome = await call(REGISTRY, "proposer_fait", arguments)

    assert refused(outcome.content)
    assert outcome.fact is None
    assert "halal" not in outcome.content and "insuline" not in outcome.content


def test_le_seul_texte_libre_du_schema_est_le_nom_d_un_aliment() -> None:
    """Ajouter une catégorie de texte libre ferait échouer ce test : tout le reste est une liste fermée."""
    properties = FactArguments.model_json_schema()["properties"]

    free = {
        name
        for name, schema in properties.items()
        for variant in schema.get("anyOf", [schema])
        if variant.get("type") == "string" and "enum" not in variant
    }
    assert free == {"aliment"}


async def test_une_valeur_hors_referentiel_ne_laisse_ni_bloc_ni_ecriture() -> None:
    playing = turn(
        fact(categorie="habitude_de_repas", portee="foyer", valeur="halal"),
        Reply((Text("Je ne peux pas retenir ça."),)),
    )

    answer = await playing.play("On mange halal, retiens-le")

    assert text_of(answer) == "Je ne peux pas retenir ça."
    assert playing.blocks.facts == []
    assert playing.pending_block is None
    assert playing.base.queries == []
    [result] = [block for block in blocks_of(playing.router.requests[1]) if isinstance(block, ToolResult)]
    assert "halal" not in result.content


# --- Le lexique ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        ALLERGY,
        "l\u2019ALLERGIE de mon fils",
        "Je suis intolérante au lactose",
        "mon médecin me l'interdit",
        "à cause de mon diabète",
        "je suis enceinte",
        "c'est pour ma santé",
    ],
)
def test_le_lexique_trouve_une_racine_sans_casse_ni_accent_ni_apostrophe(text: str) -> None:
    assert load_health_lexicon().mentioned_in([text])


@pytest.mark.parametrize(
    "text", ["Je n'aime pas les champignons", "une salade de pâtes", "des galettes", "dans le plat", ""]
)
def test_le_lexique_ne_cherche_qu_au_debut_d_un_mot(text: str) -> None:
    assert not load_health_lexicon().mentioned_in([text, "Champignon de Paris, cru"])


# --- La garde -----------------------------------------------------------------------------------------------


async def test_une_allergie_dite_dans_la_demande_ne_laisse_aucun_bloc_ni_rappel_du_modele() -> None:
    playing = turn(dislike("arachide", text="C'est noté."))

    answer = await playing.play(ALLERGY)

    assert text_of(answer) == HEALTH_REPLY
    assert answer["action"] is None
    assert playing.blocks.facts == []
    assert playing.pending_block is None
    assert len(playing.router.requests) == 1


@pytest.mark.parametrize("category", ["n_aime_pas", "evite_par_gout"])
async def test_le_meme_propos_redit_dans_les_trois_messages_precedents_est_toujours_garde(
    category: str,
) -> None:
    history = [
        person_says(ALLERGY),
        assistant_says(HEALTH_REPLY),
        person_says("Et pour ce soir ?"),
        assistant_says("Des pâtes."),
        person_says("D'accord"),
    ]
    playing = turn(fact(categorie=category, portee="moi", aliment="arachide"), history=history)

    answer = await playing.play("Je n'aime pas les arachides")

    assert text_of(answer) == HEALTH_REPLY
    assert playing.blocks.facts == []


async def test_la_garde_relit_aussi_les_messages_plus_anciens_que_le_fil_garde() -> None:
    playing = turn(dislike("arachide"), earlier=[person_says(ALLERGY)], history=[person_says("Bonjour")])

    answer = await playing.play("Je n'aime pas les arachides")

    assert text_of(answer) == HEALTH_REPLY


async def test_un_propos_plus_ancien_que_trois_messages_de_la_personne_ne_garde_plus() -> None:
    history = [person_says(ALLERGY), *(person_says(text) for text in ("Bonjour", "Et ce soir ?", "Merci"))]
    playing = turn(dislike("arachide"), history=history)

    await playing.play("Je n'aime pas les arachides")

    assert [content.categorie for content in playing.blocks.facts] == ["n_aime_pas"]


@pytest.mark.parametrize(
    ("food", "summary", "resumed"),
    [
        ("arachide", "La personne a dit avoir une allergie aux arachides.", None),
        ("arachide", None, ALLERGY),
        ("pain", None, None),
    ],
    ids=["resume-du-fil", "tour-coupe", "nom-de-l-aliment"],
)
async def test_le_resume_le_tour_coupe_et_le_nom_de_l_aliment_sont_gardes(
    food: str, summary: str | None, resumed: str | None
) -> None:
    playing = turn(dislike(food), summary=summary)

    answer = await playing.play("Je n'aime pas ça", resumed=resumed)

    assert text_of(answer) == HEALTH_REPLY
    assert playing.blocks.facts == []


async def test_un_gout_sans_sante_devient_un_bloc_que_le_serveur_marque_garde() -> None:
    playing = turn(dislike(text="D'accord."))

    answer = await playing.play("Je n'aime pas les champignons")

    assert playing.blocks.facts == [
        FactContent(
            categorie="n_aime_pas", portee="moi", objet=FactObject(food_id=MUSHROOM), garde_sante=False
        )
    ]
    assert playing.blocks.facts[0].model_dump(mode="json", exclude_none=True) == {
        "categorie": "n_aime_pas",
        "portee": "moi",
        "objet": {"food_id": str(MUSHROOM)},
        "garde_sante": False,
    }
    assert answer["segments"] == [
        {"t": "txt", "v": "D'accord. Je peux retenir : "},
        {"t": "gras", "v": "N'aime pas : champignon de Paris"},
        {"t": "txt", "v": " (pour toi)."},
    ]
    assert answer["action"] is None
    assert playing.pending_block is not None
    assert len(playing.router.requests) == 1
    assert playing.base.queries[0] == ("select public.ia_lit_aliment(%s) as result", ("champignon",))


@pytest.mark.parametrize(
    ("category", "named", "said"),
    [
        ("aime", "Courgette, pulpe et peau, crue", "Aime : courgette"),
        ("n_aime_pas", "Champignon de Paris, cru", "N'aime pas : champignon de Paris"),
        ("evite_par_gout", "Pain sans gluten", "Évite par goût : pain sans gluten"),
        ("aime", "AOP Comté", "Aime : AOP Comté"),
        ("aime", ", sans nom courant", "Aime : , sans nom courant"),
        ("materiel", "micro_ondes", "Matériel : micro-ondes"),
    ],
    ids=["qualifiee", "nom-propre", "sans-virgule", "sigle", "rien-avant-la-virgule", "valeur"],
)
def test_un_gout_se_dit_par_le_nom_courant_de_son_aliment(category: str, named: str, said: str) -> None:
    assert label(category, named) == said


async def test_un_gout_aime_ou_une_habitude_ne_porte_pas_de_garde() -> None:
    playing = turn(
        fact(categorie="aime", portee="foyer", aliment="champignon"),
        fact(categorie="habitude_de_repas", portee="foyer", valeur="gouter"),
    )

    answers = [await playing.play("On adore les champignons"), await playing.play("On prend un goûter")]

    assert [content.garde_sante for content in playing.blocks.facts] == [None, None]
    assert text_of(answers[1]) == "Je peux retenir : Habitude : goûter (pour le foyer)."


async def test_aucun_prenom_ne_part_dans_ce_que_le_modele_lit() -> None:
    playing = turn(dislike(scope="foyer"), history=[person_says("Léa et moi, on cuisine le soir")])

    await playing.play("Sam et Léa n'aiment pas les champignons")

    sent = repr([(request.system, request.messages) for request in playing.router.requests])
    assert "Léa" not in sent and "Sam" not in sent
    assert [content.portee for content in playing.blocks.facts] == ["foyer"]


# --- Ce que l'outil refuse ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "base", "said"),
    [
        (dislike("une salade"), Reference(), "Aucun aliment"),
        (dislike(), Reference(known=True), "déjà retenu"),
        (dislike(), Reference(held=60), "60 faits"),
    ],
    ids=["aliment-inconnu", "deja-retenu", "plafond"],
)
async def test_un_fait_refuse_par_l_outil_revient_au_modele_sans_bloc(
    reply: Reply, base: Reference, said: str
) -> None:
    playing = turn(reply, Reply((Text("Je ne peux pas."),)), base=base)

    answer = await playing.play("Je n'aime pas ça")

    assert text_of(answer) == "Je ne peux pas."
    assert playing.blocks.facts == []
    [result] = [block for block in blocks_of(playing.router.requests[1]) if isinstance(block, ToolResult)]
    assert said in result.content


async def test_cinquante_neuf_faits_laissent_proposer_le_soixantieme() -> None:
    playing = turn(dislike(), base=Reference(held=59))

    await playing.play("Je n'aime pas les champignons")

    assert len(playing.blocks.facts) == 1


async def test_le_fait_l_emporte_sur_un_ecran_propose_dans_le_meme_message() -> None:
    both = Reply((*propose("/frigo").blocks, *dislike().blocks))
    playing = turn(both)

    answer = await playing.play("Je n'aime pas les champignons")

    assert answer["action"] is None
    assert len(playing.blocks.facts) == 1


async def test_le_modele_leger_propose_un_fait_sans_passer_la_main() -> None:
    playing = turn(dislike(), difficulty="directe")

    await playing.play("Je n'aime pas les champignons")

    assert [request.task for request in playing.router.requests] == ["repondre_directe"]
    assert len(playing.blocks.facts) == 1
