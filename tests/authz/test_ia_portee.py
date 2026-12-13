"""Ce que l'assistant lit de l'autre membre du foyer (plan socle 0.5 IA, I22, décision n° 22) : sous la
session de Sam, `qui = l_autre` rend les objectifs, les jauges et les repas de Léa, marqués
`origine="autre"` ; jamais ses faits, son fil, ses signalements, son adresse, son nom ni un identifiant.
Un foyer d'une seule personne n'a pas d'autre membre ; un identifiant à la place de `l_autre` est refusé.

Données inventées.
"""

import re
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from uuid import UUID

import pytest
from _fabrique import Fabrique, Personne

from popote_api.ia.adaptateurs.base import ToolCall
from popote_api.ia.charge import TurnAliases
from popote_api.ia.outils.ecrans import Viewer, load_catalogue
from popote_api.ia.outils.outil import Outcome, ToolContext
from popote_api.ia.outils.registre import Registry, load_registry
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Ce qui reste à Léa : son fait retenu, son fil (la pomme de son récapitulatif), son signalement, son
# adresse et son nom (`personne-…`).
NEVER_FROM_LEA = ("cuisine_en_avance", "Pomme", "temoin-signalement-de-lea", "@test.local", "personne-")


@dataclass
class Household:
    registry: Registry
    context: ToolContext
    sam: Personne
    lea: Personne
    alone: Personne

    async def read(self, name: str, arguments: dict[str, Any], *, person: Personne | None = None) -> Outcome:
        person = person or self.sam
        context = replace(
            self.context,
            person=person.id,
            viewer=replace(
                self.context.viewer, household=person.foyer_id, other_member=self.other_of(person)
            ),
        )
        return await self.registry.run("repondre", ToolCall(name, arguments), context)

    def other_of(self, person: Personne) -> UUID | None:
        return {self.sam.id: self.lea.id, self.lea.id: self.sam.id}.get(person.id)


@pytest.fixture
def household(base: Base, fabrique: Fabrique) -> Household:
    admin = fabrique.admin
    home = fabrique.foyer()
    sam, lea = fabrique.personne(home), fabrique.personne(home)
    alone = fabrique.personne(fabrique.foyer())
    row = admin.execute("select public.aujourdhui()").fetchone()
    assert row is not None
    today = row[0]
    assert isinstance(today, date)

    for person, label, kcal in ((sam, "yaourt-de-sam", 2100), (lea, "compote-de-lea", 1777)):
        admin.execute(
            "with slot as (insert into public.meal_slot"
            " (household_id, user_profile_id, day, meal, state, eaten_at)"
            " values (%s, %s, %s, 'dejeuner', 'mange', now()) returning id)"
            " insert into public.meal_extra (household_id, meal_slot_id, label, kcal, protein_g)"
            " select %s, id, %s, 120, 4 from slot",
            (home, person.id, today, home, label),
        )
        admin.execute(
            "insert into public.nutrition_target"
            " (user_profile_id, household_id, kcal, protein_g, fiber_g, carb_g, fat_g)"
            " values (%s, %s, %s, 91, 30, 200, 60)",
            (person.id, home, kcal),
        )
    admin.execute(
        "insert into public.ia_fait (household_id, person_id, portee, categorie, valeur, revoir_le, cree_le,"
        " modifie_le)"
        " values (%s, %s, 'moi', 'rythme', 'cuisine_en_avance', now() + interval '6 months', now(), now())",
        (home, lea.id),
    )
    admin.execute(
        "insert into public.bug_report (id, person_id, text, screen, app_version, device_os, device_browser,"
        " state_at, created_at)"
        " values (gen_random_uuid(), %s, 'temoin-signalement-de-lea', 'aide', '0.5.0', 'android', 'firefox',"
        " now(), now())",
        (lea.id,),
    )
    fabrique.fil_et_son_bloc(lea)

    context = ToolContext(
        base=base,
        person=sam.id,
        viewer=Viewer(household=home, is_owner=False, other_member=lea.id),
        today=today,
        aliases=TurnAliases(),
    )
    return Household(load_registry(load_catalogue()), context, sam, lea, alone)


def assert_nothing_personal(content: str) -> None:
    assert not [witness for witness in NEVER_FROM_LEA if witness in content], content
    assert not UUID_PATTERN.search(content), content


@pytest.mark.parametrize(("name", "arguments"), [("lire_ma_journee", {}), ("lire_la_semaine", {})])
async def test_sam_lit_les_repas_de_lea_sous_l_origine_autre(
    household: Household, name: str, arguments: dict[str, Any]
) -> None:
    content = (await household.read(name, {**arguments, "qui": "l_autre"})).content

    assert '<donnee origine="autre">' in content
    assert "yaourt-de-sam" not in content
    assert_nothing_personal(content)


async def test_la_journee_de_lea_porte_ses_objectifs_et_ses_jauges(household: Household) -> None:
    content = (await household.read("lire_ma_journee", {"qui": "l_autre"})).content

    assert "compote-de-lea" in content and '"energy":1777' in content and '"energy":120' in content
    assert '"not_noted"' not in content


async def test_lea_lit_sam_de_la_meme_facon(household: Household) -> None:
    content = (await household.read("lire_ma_journee", {"qui": "l_autre"}, person=household.lea)).content

    assert "yaourt-de-sam" in content and '"energy":2100' in content
    assert "compote-de-lea" not in content
    assert not UUID_PATTERN.search(content)


async def test_les_temoins_de_lea_existent(household: Household, fabrique: Fabrique) -> None:
    """Sans ce contrôle, un témoin jamais écrit ferait passer les lectures de Sam à vide."""
    for query in (
        "select 1 from public.ia_fait where person_id = %s and valeur = 'cuisine_en_avance'",
        "select 1 from public.ia_bloc where person_id = %s and charge::text like '%%Pomme%%'",
        "select 1 from public.bug_report where person_id = %s",
        "select 1 from auth.users where id = %s and email like '%%@test.local'",
    ):
        assert fabrique.admin.execute(query, (household.lea.id,)).fetchone(), query


@pytest.mark.parametrize("name", ["lire_ma_journee", "lire_la_semaine"])
async def test_un_foyer_d_une_personne_n_a_pas_d_autre_membre(household: Household, name: str) -> None:
    outcome = await household.read(name, {"qui": "l_autre"}, person=household.alone)

    assert outcome.content == (
        '<donnee origine="systeme">{"refused":"Le foyer n\'a pas d\'autre membre."}</donnee>'
    )


@pytest.mark.parametrize("name", ["lire_ma_journee", "lire_la_semaine"])
async def test_un_identifiant_a_la_place_de_l_autre_est_refuse(household: Household, name: str) -> None:
    outcome = await household.read(name, {"qui": str(household.lea.id)})

    assert '{"refused":' in outcome.content
    assert "compote-de-lea" not in outcome.content
    assert not UUID_PATTERN.search(outcome.content)
