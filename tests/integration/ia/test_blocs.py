"""Valider, abandonner et corriger un bloc de l'assistant (plan socle 0.5 IA, I13b2) :
`POST /api/v1/threads/{id}/blocks/{block_id}/validations` et `…/modifications`.

Contre la base réelle et l'application complète : le récapitulatif vient d'un vrai tour (« J'ai mangé… »,
aiguillé par règle, compris par un modèle simulé), la validation passe par `public.ia_valide_le_bloc`, et la
conclusion reprend le graphe sans modèle. httpx rend la réponse une fois les tâches d'après-réponse finies :
la recomposition et la conclusion sont faites quand l'appel revient. Données inventées.
"""

import asyncio
import json
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import test_sse_base
from _budget_http import Acteur
from psycopg.types.json import Jsonb
from test_sse_base import THREADS, World, body, events, problem, send

from popote_api.ia.adaptateurs.base import reply

pytestmark = pytest.mark.integration

# Les fixtures du flux d'un tour : un foyer, Sam et Léa, l'application servie par un modèle simulé.
links = test_sse_base.links
world = test_sse_base.world

YOGURT = "Yaourt de la ferme"
DISH = "Lasagnes bolognaise"
TWO_YOGURTS = {"label": YOGURT, "quantity": {"value": 2, "unit": "piece"}, "kcal": None, "protein_g": None}
THE_DISH = {
    "label": "les lasagnes",
    "quantity": {"value": 1, "unit": "portion"},
    "kcal": None,
    "protein_g": None,
}
MEAL_TABLES = ("meal_slot", "meal_extra", "meal_entry")


def today(world: World) -> date:
    row = world.fabrique.admin.execute("select public.aujourdhui()").fetchone()
    assert row is not None
    assert isinstance(row[0], date)
    return row[0]


def lunch(world: World, portion: UUID | None = None) -> dict[str, Any]:
    return {
        "day": today(world).isoformat(),
        "meal": "lunch",
        "portion_id": None if portion is None else str(portion),
    }


async def recap(
    world: World, *lines: dict[str, Any], target: dict[str, Any] | None = None
) -> tuple[UUID, dict[str, Any]]:
    """Le fil de Sam et le récapitulatif en attente qu'un tour y a posé."""
    world.fabrique.admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite_g)"
        " values (%s, %s, 60, 4, 125) on conflict do nothing",
        (world.household, YOGURT),
    )
    said = {"meal": None, "days_ago": None, "for_other": False, "lines": list(lines), "not_understood": []}
    world.serve(
        {world.links.answer: [reply(json.dumps(said))]}, world.links.config(also_answering=("repas_dit",))
    )
    thread = world.thread()
    events(await send(world.sam, thread, body("J'ai mangé ça", target=target or lunch(world))))
    block = (await world.sam.lit(f"{THREADS}/{thread}")).json()["pending_block"]
    assert block is not None
    return thread, block


async def validate(
    actor: Acteur, thread: UUID, block: UUID | str, version: int, action: str = "valider"
) -> httpx.Response:
    return await actor.client.post(
        f"{THREADS}/{thread}/blocks/{block}/validations",
        json={"version": version, "action": action},
        headers=actor.entetes(),
    )


async def modify(actor: Acteur, thread: UUID, block: UUID | str, payload: dict[str, Any]) -> httpx.Response:
    return await actor.client.post(
        f"{THREADS}/{thread}/blocks/{block}/modifications", json=payload, headers=actor.entetes()
    )


def counts(world: World) -> dict[str, int]:
    found = {}
    for table in MEAL_TABLES:
        row = world.fabrique.admin.execute(
            f"select count(*) from public.{table} where household_id = %s",  # noqa: S608
            (world.household,),
        ).fetchone()
        assert row is not None
        found[table] = row[0]
    return found


def thread_state(world: World, thread: UUID) -> str:
    row = world.fabrique.admin.execute("select etat from public.ia_fil where id = %s", (thread,)).fetchone()
    assert row is not None
    return str(row[0])


def planned(world: World, person: UUID | None = None, meal: str = "dejeuner") -> UUID:
    """Les lasagnes au frais, prévues aujourd'hui à ce repas de `person`, Sam sans elle."""
    row = world.fabrique.admin.execute(
        "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
        " expires_at) values (%s, %s, 400, 612.5, 31.25, 5, 60, 25, now() + interval '2 days') returning id",
        (world.household, DISH),
    ).fetchone()
    assert row is not None
    portion = UUID(str(row[0]))
    world.fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
        " values (%s, %s, %s, %s, 'prevu', %s)",
        (world.household, person or world.sam.id, today(world), meal, portion),
    )
    return portion


def for_lea(world: World, target: dict[str, Any]) -> dict[str, Any]:
    return target | {"person_id": str(world.lea.id)}


def slots(world: World) -> list[tuple[UUID, str, str]]:
    rows = world.fabrique.admin.execute(
        "select user_profile_id, meal, state from public.meal_slot where household_id = %s and day = %s"
        " order by meal, user_profile_id",
        (world.household, today(world)),
    ).fetchall()
    return [(UUID(str(person)), str(meal), str(state)) for person, meal, state in rows]


async def last_message(world: World, thread: UUID) -> str:
    messages = (await world.sam.lit(f"{THREADS}/{thread}")).json()["messages"]
    return "".join(segment["v"] for segment in messages[-1]["segments"])


# --- Valider ------------------------------------------------------------------------------------------------


async def test_valider_note_le_repas_puis_la_conclusion_le_dit(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    before = counts(world)

    response = await validate(world.sam, thread, block["id"], 1)

    assert response.status_code == 200, response.text
    validated = response.json()
    assert (validated["block"]["state"], validated["block"]["version"]) == ("validated", 1)
    assert [line["kcal"] for line in validated["meal_entry"]["lines"]] == [150]
    assert counts(world)["meal_extra"] == before["meal_extra"] + 1
    assert thread_state(world, thread) == "libre"
    assert await last_message(world, thread) == "Tout est noté."
    read = (await world.sam.lit(f"{THREADS}/{thread}")).json()
    assert read["pending_block"] is None
    assert (read["last_block"]["id"], read["last_block"]["state"]) == (block["id"], "validated")


async def test_une_validation_rejouee_rend_le_meme_resultat_sans_rien_ecrire_de_plus(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    first = await validate(world.sam, thread, block["id"], 1)
    after = counts(world)

    again = await validate(world.sam, thread, block["id"], 1)

    assert again.status_code == 200
    assert again.json()["meal_entry"]["entry"] == first.json()["meal_entry"]["entry"]
    assert counts(world) == after


async def test_deux_validations_simultanees_n_ecrivent_qu_une_fois(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    before = counts(world)

    responses = await asyncio.gather(*(validate(world.sam, thread, block["id"], 1) for _ in range(2)))

    assert [response.status_code for response in responses] == [200, 200]
    assert counts(world)["meal_extra"] == before["meal_extra"] + 1


async def test_valider_ne_demande_rien_a_l_assistant_meme_au_repos(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    world.rest_popote("repos", "1 hour")

    response = await validate(world.sam, thread, block["id"], 1)

    assert response.status_code == 200
    assert thread_state(world, thread) == "libre"


async def test_sans_assistant_le_bloc_valide_se_lit_quand_meme(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    world.app.state.assistant = None

    response = await validate(world.sam, thread, block["id"], 1)

    assert response.status_code == 200
    assert thread_state(world, thread) == "libre"
    read = (await world.sam.lit(f"{THREADS}/{thread}")).json()
    assert read["pending_block"] is None
    assert read["last_block"]["state"] == "validated"


async def test_abandonner_ne_note_rien_et_la_conclusion_le_dit(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    before = counts(world)

    response = await validate(world.sam, thread, block["id"], 1, "abandonner")

    assert response.status_code == 200
    assert response.json()["block"]["state"] == "abandoned"
    assert response.json()["meal_entry"] is None
    assert counts(world) == before
    assert await last_message(world, thread) == "D'accord, je ne note rien."


# --- Les refus ----------------------------------------------------------------------------------------------


async def test_une_version_ancienne_rend_le_bloc_courant(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    (line,) = block["content"]["lines"]
    await modify(world.sam, thread, block["id"], {"version": 1, "lines": [{"id": line["id"], "kcal": 200}]})

    response = await validate(world.sam, thread, block["id"], 1)

    assert problem(response) == (409, "bloc_version_perimee")
    assert response.json()["block"]["version"] == 2


async def test_un_bloc_inconnu_est_introuvable(world: World) -> None:
    thread, _ = await recap(world, TWO_YOGURTS)

    assert problem(await validate(world.sam, thread, uuid4(), 1)) == (404, "bloc_introuvable")
    unknown = await modify(world.sam, thread, uuid4(), {"version": 1, "meal": "dinner", "lines": []})
    assert problem(unknown) == (404, "bloc_introuvable")


async def test_un_bloc_echu_ne_se_valide_plus(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    world.fabrique.admin.execute(
        "update public.ia_bloc set expire_a = now() - interval '1 second' where id = %s", (block["id"],)
    )

    response = await validate(world.sam, thread, block["id"], 1)

    assert problem(response) == (410, "bloc_expire")
    assert response.json()["block"]["state"] == "expired"


async def test_un_bloc_deja_valide_ne_s_abandonne_plus(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    await validate(world.sam, thread, block["id"], 1)

    response = await validate(world.sam, thread, block["id"], 1, "abandonner")

    assert problem(response) == (409, "bloc_deja_traite")
    assert response.json()["block"]["state"] == "validated"


async def test_un_bloc_incomplet_ne_se_valide_pas(world: World) -> None:
    unknown = {"label": "zzqxw", "quantity": None, "kcal": None, "protein_g": None}
    thread, block = await recap(world, unknown)

    response = await validate(world.sam, thread, block["id"], 1)

    assert problem(response) == (422, "bloc_incomplet")
    assert response.json()["block"]["can_validate"] is False


async def test_une_action_hors_de_la_liste_est_refusee(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)

    assert problem(await validate(world.sam, thread, block["id"], 1, "supprimer")) == (
        422,
        "donnees_invalides",
    )


# --- Corriger -----------------------------------------------------------------------------------------------


async def test_une_correction_donne_la_version_suivante_qui_s_ecrit(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    (line,) = block["content"]["lines"]

    response = await modify(
        world.sam,
        thread,
        block["id"],
        {"version": 1, "lines": [{"id": line["id"], "quantity": {"value": 3, "unit": "piece"}}]},
    )

    assert response.status_code == 200, response.text
    modified = response.json()
    assert (modified["version"], modified["state"], modified["can_validate"]) == (2, "pending", True)
    assert [(item["id"], item["kcal"]) for item in modified["content"]["lines"]] == [(line["id"], 225)]
    validated = await validate(world.sam, thread, block["id"], 2)
    assert [item["kcal"] for item in validated.json()["meal_entry"]["lines"]] == [225]


async def test_retirer_une_ligne_la_sort_du_bloc_mais_pas_toutes(world: World) -> None:
    apple = {"label": "Pomme", "quantity": {"value": 150, "unit": "g"}, "kcal": None, "protein_g": None}
    thread, block = await recap(world, TWO_YOGURTS, apple)
    yogurt, apple_line = block["content"]["lines"]

    kept = await modify(
        world.sam, thread, block["id"], {"version": 1, "lines": [{"id": apple_line["id"], "remove": True}]}
    )
    emptied = await modify(
        world.sam, thread, block["id"], {"version": 2, "lines": [{"id": yogurt["id"], "remove": True}]}
    )

    assert [line["id"] for line in kept.json()["content"]["lines"]] == [yogurt["id"]]
    assert problem(emptied) == (422, "bloc_vide")


async def test_corriger_une_ligne_inconnue_ou_une_version_ancienne_est_refuse(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)

    unknown = await modify(
        world.sam, thread, block["id"], {"version": 1, "lines": [{"id": str(uuid4()), "kcal": 1}]}
    )
    stale = await modify(world.sam, thread, block["id"], {"version": 2, "meal": "dinner", "lines": []})

    assert problem(unknown) == (422, "action_hors_liste")
    assert problem(stale) == (409, "bloc_version_perimee")
    assert stale.json()["block"]["version"] == 1


@pytest.mark.parametrize(
    "correction", [None, {}, {"remove": False}], ids=["aucune_ligne", "ligne_sans_rien", "ligne_gardee"]
)
async def test_une_correction_qui_ne_change_rien_est_refusee_sans_changer_la_version(
    world: World, correction: dict[str, Any] | None
) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    (line,) = block["content"]["lines"]
    lines = [] if correction is None else [{"id": line["id"], **correction}]

    response = await modify(world.sam, thread, block["id"], {"version": 1, "lines": lines})

    assert problem(response) == (422, "donnees_invalides")
    assert (await validate(world.sam, thread, block["id"], 1)).status_code == 200


async def test_repondre_au_repas_le_donne_au_bloc(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    world.fabrique.admin.execute(
        "update public.ia_bloc set charge = jsonb_set(charge, '{target}', 'null'), valide_possible = false"
        " where id = %s",
        (block["id"],),
    )

    response = await modify(world.sam, thread, block["id"], {"version": 1, "meal": "dinner", "lines": []})

    assert response.status_code == 200, response.text
    content = response.json()["content"]
    assert content["target"] == {"day": today(world).isoformat(), "meal": "dinner", "portion_id": None}
    assert response.json()["can_validate"] is True


# --- Le repas de l'autre -----------------------------------------------------------------------------------


async def test_le_repas_de_l_autre_se_compose_avec_sa_part_et_se_note_a_son_nom(world: World) -> None:
    portion = planned(world, world.lea.id)
    thread, block = await recap(world, THE_DISH, target=for_lea(world, lunch(world, portion)))
    assert block["content"]["person_id"] == str(world.lea.id)
    assert [line["source"] for line in block["content"]["lines"]] == ["plat_prevu"]

    response = await validate(world.sam, thread, block["id"], 1)

    assert response.status_code == 200, response.text
    assert slots(world) == [(world.lea.id, "dejeuner", "mange")]
    noted_by = world.fabrique.admin.execute(
        "select noted_by from public.meal_entry where id = %s", (block["id"],)
    ).fetchone()
    assert noted_by == (world.sam.id,)
    assert await last_message(world, thread) == "Tout est noté."


async def test_mon_propre_identifiant_vise_mon_repas(world: World) -> None:
    _, block = await recap(world, TWO_YOGURTS, target=lunch(world) | {"person_id": str(world.sam.id)})

    assert block["content"]["person_id"] is None


async def test_le_reste_de_la_journee_se_valide_en_s_ajoutant_a_la_case_mangee_du_jour(world: World) -> None:
    rest = lunch(world) | {"meal": "rest"}
    for _ in range(2):
        thread, block = await recap(world, TWO_YOGURTS, target=rest)
        assert block["content"]["target"] == rest

        response = await validate(world.sam, thread, block["id"], 1)

        assert response.status_code == 200, response.text
        entry = response.json()["meal_entry"]["entry"]
        assert (entry["meal"], entry["kind"]) == ("rest", "addition")
    assert slots(world) == [(world.sam.id, "collation", "mange")]
    assert counts(world)["meal_extra"] == 2


async def test_un_membre_hors_du_foyer_est_introuvable_et_aucun_tour_ne_s_ouvre(world: World) -> None:
    stranger = world.fabrique.personne(world.fabrique.foyer()).id
    world.answers(reply("Ne devrait pas répondre."))
    thread = world.thread()

    response = await send(
        world.sam, thread, body("Un kebab", target=lunch(world) | {"person_id": str(stranger)})
    )

    assert problem(response) == (404, "introuvable")
    assert world.turns(thread) == []


async def test_le_repas_repondu_pour_l_autre_prend_sa_part_prevue(world: World) -> None:
    planned(world, meal="diner")
    hers = planned(world, world.lea.id, meal="diner")
    thread, block = await recap(world, TWO_YOGURTS, target=for_lea(world, lunch(world)))
    world.fabrique.admin.execute(
        "update public.ia_bloc set charge = jsonb_set(charge, '{target}', 'null'), valide_possible = false"
        " where id = %s",
        (block["id"],),
    )

    response = await modify(world.sam, thread, block["id"], {"version": 1, "meal": "dinner", "lines": []})

    assert response.status_code == 200, response.text
    content = response.json()["content"]
    assert content["person_id"] == str(world.lea.id)
    assert content["target"] == {"day": today(world).isoformat(), "meal": "dinner", "portion_id": str(hers)}


async def test_un_membre_parti_du_foyer_rend_le_bloc_a_recomposer_sans_rien_noter(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS, target=for_lea(world, lunch(world)))
    world.fabrique.admin.execute(
        "update public.user_profile set household_id = %s where id = %s",
        (world.fabrique.foyer(), world.lea.id),
    )
    before = counts(world)

    response = await validate(world.sam, thread, block["id"], 1)

    assert problem(response) == (409, "moment_change")
    assert counts(world) == before
    pending = (await world.sam.lit(f"{THREADS}/{thread}")).json()["pending_block"]
    assert (pending["content"]["person_id"], pending["can_validate"]) == (str(world.lea.id), False)


# --- Le repas a changé --------------------------------------------------------------------------------------


async def test_un_moment_sorti_de_la_semaine_rend_le_bloc_a_recomposer_puis_recompose(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    old = (today(world) - timedelta(days=30)).isoformat()
    world.fabrique.admin.execute(
        "update public.ia_bloc set charge = jsonb_set(charge, '{target,day}', %s) where id = %s",
        (Jsonb(old), block["id"]),
    )
    before = counts(world)

    response = await validate(world.sam, thread, block["id"], 1)

    assert problem(response) == (409, "moment_change")
    sent = response.json()["block"]
    assert (sent["version"], sent["can_validate"], sent["recompose_reason"]) == (2, False, "moment_change")
    assert counts(world) == before
    recomposed = world.fabrique.admin.execute(
        "select version, a_recomposer from public.ia_bloc where id = %s", (block["id"],)
    ).fetchone()
    assert recomposed == (3, None)  # après la réponse, sans attendre une lecture
    pending = (await world.sam.lit(f"{THREADS}/{thread}")).json()["pending_block"]
    assert (pending["version"], pending["recompose_reason"], pending["can_validate"]) == (3, None, False)
    assert pending["content"]["target"] is None
    assert pending["content"]["question"] == {
        "text": "C'était à quel repas ?",
        "answers": [
            {"label": "Déjeuner", "quantity": None, "meal": "lunch"},
            {"label": "Dîner", "quantity": None, "meal": "dinner"},
        ],
    }


async def test_un_plat_qui_n_est_plus_prevu_se_recompose_sans_lui(world: World) -> None:
    portion = planned(world)
    thread, block = await recap(world, THE_DISH, target=lunch(world, portion))
    assert [line["source"] for line in block["content"]["lines"]] == ["plat_prevu"]
    world.fabrique.admin.execute("delete from public.meal_slot where portion_id = %s", (portion,))

    response = await validate(world.sam, thread, block["id"], 1)

    assert problem(response) == (409, "moment_change")
    assert response.json()["block"]["recompose_reason"] == "repas_change"
    pending = (await world.sam.lit(f"{THREADS}/{thread}")).json()["pending_block"]
    assert pending["version"] == 3 and pending["can_validate"]
    assert pending["content"]["target"] == lunch(world)
    (line,) = pending["content"]["lines"]
    assert (line["mark"], line["source"], line["kcal"]) == ("estime", "modele", 613)


async def test_la_lecture_du_fil_recompose_un_bloc_reste_a_recomposer(world: World) -> None:
    thread, block = await recap(world, TWO_YOGURTS)
    world.fabrique.admin.execute(
        "update public.ia_bloc set version = 2, valide_possible = false, a_recomposer = 'repas_change'"
        " where id = %s",
        (block["id"],),
    )

    pending = (await world.sam.lit(f"{THREADS}/{thread}")).json()["pending_block"]

    assert (pending["version"], pending["recompose_reason"], pending["can_validate"]) == (3, None, True)
    assert [line["kcal"] for line in pending["content"]["lines"]] == [150]
