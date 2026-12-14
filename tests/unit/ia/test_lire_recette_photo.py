"""Le lecteur d'une recette en photo (plan socle 0.6, J10 ; R8 du plan Cuisiner) : 1 à 3 photos préparées
partent seules sous la consigne, le modèle recopie la recette, le serveur en fait le `Written` d'un texte.

Le modèle simulé prouve la mécanique ; la qualité de la lecture se mesure dans le jeu `recette_photo` sur le
vrai maillon (J11). Recettes inventées.
"""

import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel

from popote_api.domain.recipes.reading import Failure, Written
from popote_api.ia.adaptateurs.base import Call, Image, InputTooLongError, Role, SimulatedModel, reply
from popote_api.ia.charge import GuardedClient
from popote_api.ia.graphes.lire_une_recette import PHOTO_NODE, PHOTO_PROMPT_PATH, PHOTO_TASK, RecipeReader
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.prix import ensure_input_within
from popote_api.ia.routeur import Declined, Outcome, Request, Restart, Served, Unavailable, UnavailableReason
from popote_api.ia.trace import Mode
from popote_api.infra.photos import MAX_PHOTOS, PreparedPhoto

LINK = "gemini_payant/gemini-4-hydrogen"
PERSON = UUID("00000000-0000-4000-8000-0000000000a1")
HOUSEHOLD = UUID("00000000-0000-4000-8000-0000000000f0")
MEMBERS = ("Léa", "Sam")
CONFIG = load_llm_config()
PAGE = PreparedPhoto(b"\xff\xd8la page du gateau")
BACK = PreparedPhoto(b"\xff\xd8le verso de la page")


def said(
    *,
    is_recipe: bool = True,
    title: str | None = "Le gâteau de Léa",
    servings: int | None = 6,
    ingredients: tuple[str, ...] = ("200 g de farine", "3 oeufs"),
    steps: tuple[str, ...] = ("Mélanger la farine et les oeufs.", "Enfourner 35 minutes."),
) -> str:
    return json.dumps(
        {
            "is_recipe": is_recipe,
            "title": title,
            "servings": servings,
            "ingredients": list(ingredients),
            "steps": list(steps),
        }
    )


@dataclass
class FakeRouter:
    """Le routeur vu du lecteur : ce qu'il reçoit se garde, chaque appel passe le pare-feu de la charge."""

    answers: list[str] = field(default_factory=list)
    outcome: Unavailable | Declined | Restart | None = None
    error: Exception | None = None
    requests: list[Request] = field(default_factory=list)

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Any]:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if self.outcome is not None:
            return self.outcome
        model = SimulatedModel({LINK: [reply(self.answers.pop(0))]})
        call = Call(LINK, request.system, request.messages, max_output_tokens=3000, timeout_seconds=20)
        structured = await GuardedClient(model, request.member_names).structure(call, schema)
        return Served(structured, LINK, Mode.NORMAL, attempts=1)


async def read(router: FakeRouter, *photos: PreparedPhoto) -> Written | Failure | Unavailable:
    return await RecipeReader(router).read_photos(
        photos or (PAGE,), household_id=HOUSEHOLD, person_id=PERSON, member_names=MEMBERS
    )


async def test_les_photos_partent_seules_et_deviennent_le_meme_brouillon_qu_un_texte() -> None:
    router = FakeRouter([said()])

    written = await read(router, PAGE, BACK)

    assert written == Written(
        title="Le gâteau de Léa",
        servings=6,
        servings_written=True,
        lines=("200 g de farine", "3 oeufs"),
        steps=("Mélanger la farine et les oeufs.", "Enfourner 35 minutes."),
    )
    (request,) = router.requests
    assert (request.node, request.task) == (PHOTO_NODE, PHOTO_TASK)
    assert (request.household_id, request.person_id, request.member_names) == (HOUSEHOLD, PERSON, MEMBERS)
    assert request.system == PHOTO_PROMPT_PATH.read_text(encoding="utf-8")
    (message,) = request.messages
    assert message.role == Role.USER
    assert message.blocks == (Image(PAGE.jpeg, "image/jpeg"), Image(BACK.jpeg, "image/jpeg"))


async def test_trois_photos_et_la_consigne_tiennent_dans_l_entree_de_la_tache() -> None:
    router = FakeRouter([said()])

    await read(router, *(PreparedPhoto(bytes([0xFF, 0xD8, number])) for number in range(MAX_PHOTOS)))

    request = router.requests[0]
    call = Call(LINK, request.system, request.messages, max_output_tokens=3000, timeout_seconds=20)
    ensure_input_within(call, CONFIG.tasks[PHOTO_TASK].max_input_tokens)


async def test_des_parts_qui_ne_sont_pas_ecrites_sont_supposees() -> None:
    """Critère 5 : sans nombre de parts sur la photo, le brouillon le demande en tête."""
    written = await read(FakeRouter([said(servings=None)]))

    assert isinstance(written, Written)
    assert (written.servings, written.servings_written) == (None, False)


async def test_ce_que_le_modele_recopie_est_nettoye_et_le_vide_retire() -> None:
    router = FakeRouter(
        [said(title="  Le\tgâteau\x00 ", ingredients=("200 g\nde farine", "  "), steps=(" ",))]
    )

    written = await read(router)

    assert isinstance(written, Written)
    assert (written.title, written.lines, written.steps) == ("Le gâteau", ("200 g de farine",), ())


async def test_une_photo_qui_n_est_pas_une_recette_est_illisible() -> None:
    router = FakeRouter([said(is_recipe=False, title=None, ingredients=(), steps=())])

    assert await read(router) is Failure.ILLEGIBLE


async def test_une_entree_trop_longue_pour_le_modele_est_trop_grande() -> None:
    assert await read(FakeRouter(error=InputTooLongError())) is Failure.TOO_LARGE


@pytest.mark.parametrize("outcome", [Declined(PHOTO_TASK), Restart(PHOTO_TASK)])
async def test_un_refus_du_modele_est_illisible(outcome: Declined | Restart) -> None:
    assert await read(FakeRouter(outcome=outcome)) is Failure.ILLEGIBLE


async def test_l_assistant_indisponible_se_dit_tel_quel() -> None:
    unavailable = Unavailable(PHOTO_TASK, UnavailableReason.LIMIT, None)

    assert await read(FakeRouter(outcome=unavailable)) is unavailable
