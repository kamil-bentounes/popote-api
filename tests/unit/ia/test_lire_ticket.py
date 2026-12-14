"""Lire la photo d'un ticket (plan socle 0.6, J8 ; C8 du plan d'API Cuisiner).

Le modèle simulé prouve la mécanique : la requête, la clé du cache, et qu'un numéro recopié par le modèle
n'atteint ni la lecture, ni ce que le cache en garde. La qualité de la lecture se mesure dans le jeu `ticket`
sur le vrai maillon (J11).
"""

import json
import re
from uuid import UUID

from _ticket import CARTE, EAN_13

from popote_api.domain.receipt import Receipt
from popote_api.ia.adaptateurs.base import Call, Image, Role, SimulatedModel, reply
from popote_api.ia.charge import GuardedClient
from popote_api.ia.graphes import lire_ticket
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.prix import ensure_input_within
from popote_api.ia.routeur import Request
from popote_api.infra.photos import PreparedPhoto

LIEN = "gemini_payant/gemini-4-hydrogen"
FOYER = UUID("00000000-0000-4000-8000-0000000000f0")
PERSONNE = UUID("00000000-0000-4000-8000-0000000000a1")
LECTURE = UUID("00000000-0000-4000-8000-000000000001")
PHOTO = PreparedPhoto(b"\xff\xd8un ticket")
CONFIG = load_llm_config()


def requete(photo: PreparedPhoto = PHOTO) -> Request:
    return lire_ticket.receipt_request(
        photo, household_id=FOYER, person_id=PERSONNE, reading_id=LECTURE, member_names=("Sam", "Léa")
    )


def test_la_requete_porte_la_photo_seule_sous_la_consigne_du_ticket() -> None:
    request = requete()
    assert (request.graph, request.node, request.task) == ("lire_ticket", "cuisiner_ticket", None)
    assert CONFIG.nodes[request.node] == lire_ticket.TASK == "lire_ticket"
    assert (request.household_id, request.person_id, request.turn_id) == (FOYER, PERSONNE, LECTURE)
    assert request.member_names == ("Sam", "Léa")
    assert request.system == lire_ticket.PROMPT_PATH.read_text(encoding="utf-8")
    [message] = request.messages
    assert message.role == Role.USER
    assert message.blocks == (Image(PHOTO.jpeg, "image/jpeg"),)


def test_une_photo_et_la_consigne_tiennent_dans_l_entree_de_la_tache() -> None:
    request = requete()
    call = Call(LIEN, request.system, request.messages, max_output_tokens=1600, timeout_seconds=20)
    ensure_input_within(call, CONFIG.tasks["lire_ticket"].max_input_tokens)


def test_la_meme_photo_est_la_meme_lecture() -> None:
    cle = lire_ticket.cache_input(PHOTO)
    assert cle == lire_ticket.cache_input(PreparedPhoto(PHOTO.jpeg))
    assert cle.normalized_input == PHOTO.fingerprint
    assert cle.prompt_version == "lire_ticket/lire.v1"
    assert lire_ticket.cache_input(PreparedPhoto(b"\xff\xd8un autre ticket")) != cle


def test_la_tache_garde_ses_lectures() -> None:
    assert CONFIG.tasks["lire_ticket"].result_cache


async def test_un_numero_recopie_par_le_modele_n_atteint_ni_la_lecture_ni_le_cache() -> None:
    sortie = {
        "store": "Marché du coin",
        "lines": [
            {"label": "Poireaux", "quantity": 1, "unit": "kg", "price_cents": 320},
            {"label": f"Chocolat {EAN_13}", "quantity": 1, "unit": None, "price_cents": 189},
            {"label": f"Paiement CB {CARTE}", "quantity": None, "unit": None, "price_cents": None},
            {"label": "Carte fidélité 2501234567", "quantity": None, "unit": None, "price_cents": None},
        ],
        "total_cents": 509,
    }
    modele = SimulatedModel({LIEN: [reply(json.dumps(sortie))]})
    request = requete()
    call = Call(LIEN, request.system, request.messages, max_output_tokens=1600, timeout_seconds=20)
    lecture = (await GuardedClient(modele, request.member_names).structure(call, Receipt)).value
    assert [line.label for line in lecture.lines] == ["Poireaux"]
    gardee = json.dumps(lecture.model_dump(mode="json"))
    assert not re.search(r"\d{8,}", gardee)
