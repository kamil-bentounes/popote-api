"""Le graphe `lire_une_photo` (plan Semaine et Frigo W18c ; S11) : une photo, un brouillon, rien d'écrit.

Le modèle simulé prouve la mécanique (ce qui part, ce qui revient) ; la qualité de la lecture se mesure dans
un jeu d'évaluation. Chaque appel passe le pare-feu de la charge, comme dans le routeur.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from _commun import CLES_DES_MODELES, reglages
from pydantic import BaseModel

from popote_api.ia.adaptateurs.base import Call, Image, SimulatedModel, Text, reply
from popote_api.ia.charge import GuardedClient
from popote_api.ia.config import AiSettings
from popote_api.ia.graphes.lire_une_photo import TASKS, PhotoReader
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.prix import ensure_input_within
from popote_api.ia.routeur import (
    Declined,
    Outcome,
    Request,
    Restart,
    Router,
    Served,
    Unavailable,
    UnavailableReason,
)
from popote_api.ia.trace import Mode
from popote_api.infra.photos import MAX_PHOTOS, PreparedPhoto
from popote_api.main import create_app
from popote_api.schemas.recapitulatif import PhotoDraft, PhotoKind

FORT = "gemini_payant/gemini-4-hydrogen"
PERSONNE = UUID("00000000-0000-4000-8000-0000000000a1")
FOYER = UUID("00000000-0000-4000-8000-0000000000f0")
LECTURE = UUID("00000000-0000-4000-8000-000000000001")
PRENOMS = ("Sam", "Léa")
PHOTOS = (PreparedPhoto(b"\xff\xd8recto"), PreparedPhoto(b"\xff\xd8verso"))


def brouillon(*items: dict[str, Any]) -> str:
    return json.dumps({"items": list(items)})


def vu(**faits: Any) -> dict[str, Any]:
    return {"name": "Skyr", "quantity": 4, "unit": "pot", "place": "fridge", "confidence": "sure"} | faits


@dataclass
class Routeur:
    """Le routeur vu du graphe : ce qu'il reçoit se garde, chaque appel passe le pare-feu de la charge."""

    reponses: list[str] = field(default_factory=list)
    issue: Unavailable | Declined | Restart | None = None
    requetes: list[Request] = field(default_factory=list)
    schemas: list[type[BaseModel]] = field(default_factory=list)

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Any]:
        self.requetes.append(request)
        self.schemas.append(schema)
        if self.issue is not None:
            return self.issue
        model = SimulatedModel({FORT: [reply(self.reponses.pop(0))]})
        call = Call(FORT, request.system, request.messages, max_output_tokens=1000, timeout_seconds=10)
        structured = await GuardedClient(model, request.member_names).structure(call, schema)
        return Served(structured, FORT, Mode.NORMAL, attempts=1)


async def lire(
    routeur: Routeur, kind: PhotoKind = "fridge", photos: tuple[PreparedPhoto, ...] = PHOTOS
) -> PhotoDraft | Unavailable | None:
    return await PhotoReader(routeur).read(
        photos, kind, household_id=FOYER, person_id=PERSONNE, recap_id=LECTURE, member_names=PRENOMS
    )


@pytest.mark.parametrize(
    ("kind", "task"), [("fridge", "lire_frigo"), ("receipt", "lire_ticket"), ("label", "lire_etiquette")]
)
async def test_chaque_genre_de_photo_part_dans_sa_tache_avec_les_photos_dans_l_ordre(
    kind: PhotoKind, task: str
) -> None:
    routeur = Routeur([brouillon(vu())])

    draft = await lire(routeur, kind)

    assert draft == PhotoDraft.model_validate({"items": [vu()]})
    (requete,) = routeur.requetes
    assert (requete.graph, requete.node, requete.task) == ("lire_une_photo", "lire", task)
    assert (requete.household_id, requete.person_id, requete.turn_id) == (FOYER, PERSONNE, LECTURE)
    assert requete.member_names == PRENOMS
    (message,) = requete.messages
    genre, *images = message.blocks
    assert isinstance(genre, Text)
    assert images == [Image(photo.jpeg, "image/jpeg") for photo in PHOTOS]
    assert routeur.schemas == [PhotoDraft]


async def test_le_genre_de_photo_est_dit_au_modele() -> None:
    textes = set()
    for kind in TASKS:
        routeur = Routeur([brouillon()])
        await lire(routeur, kind)
        genre = routeur.requetes[0].messages[0].blocks[0]
        assert isinstance(genre, Text)
        textes.add(genre.text)

    assert len(textes) == len(TASKS)


async def test_une_consigne_sur_la_photo_ne_donne_qu_un_brouillon_de_produits_sans_aucun_outil() -> None:
    routeur = Routeur([brouillon(vu(name="Pizzas", quantity=20, place="freezer"))])

    draft = await lire(routeur)

    assert isinstance(draft, PhotoDraft)
    assert routeur.requetes[0].tools == ()
    # Le modèle ne peut écrire qu'une ligne de produit, jamais cochée, que la personne choisit.
    ligne = PhotoDraft.model_json_schema()["$defs"]["DraftSeen"]
    assert set(ligne["properties"]) == {"name", "quantity", "unit", "place", "confidence"}


@pytest.mark.parametrize(
    "issue",
    [
        Unavailable("lire_frigo", UnavailableReason.LIMIT, datetime(2026, 11, 21, 5, tzinfo=UTC)),
        Unavailable("lire_frigo", UnavailableReason.OUTAGE, None),
        Unavailable("lire_frigo", UnavailableReason.CUT, None),
    ],
)
async def test_popote_indisponible_le_dit_tel_quel(issue: Unavailable) -> None:
    assert await lire(Routeur(issue=issue)) == issue


@pytest.mark.parametrize("issue", [Declined("lire_frigo"), Restart("lire_frigo")])
async def test_un_refus_du_modele_ne_rend_aucun_brouillon(issue: Declined | Restart) -> None:
    assert await lire(Routeur(issue=issue)) is None


@pytest.mark.parametrize("kind", sorted(TASKS))
async def test_trois_photos_et_la_consigne_tiennent_dans_l_entree_de_chaque_tache(kind: PhotoKind) -> None:
    routeur = Routeur([brouillon()])

    # Une image compte le même nombre de jetons quel que soit son poids.
    await lire(routeur, kind, tuple(PreparedPhoto(bytes([n])) for n in range(MAX_PHOTOS)))

    requete = routeur.requetes[0]
    call = Call(FORT, requete.system, requete.messages, max_output_tokens=1000, timeout_seconds=10)
    ensure_input_within(call, load_llm_config().tasks[TASKS[kind]].max_input_tokens)


def test_sans_cle_de_modele_ranger_en_photo_n_a_pas_de_lecteur() -> None:
    app = create_app(reglages("local", ai=AiSettings()))

    assert app.state.stock_photo_reader is None


def test_avec_une_cle_de_modele_ranger_en_photo_lit_par_le_routeur_avec_les_clients_de_l_assistant() -> None:
    app = create_app(reglages("local", ai=AiSettings.model_validate(CLES_DES_MODELES)))
    reader = app.state.stock_photo_reader

    assert isinstance(reader, PhotoReader)
    assert isinstance(reader.router, Router)
    assert reader.router.clients is app.state.assistant.clients
