"""Le domaine et la base disent les mêmes allergènes : un code connu d'un seul côté ne s'écrirait pas en base,
ou ne se lirait pas dans le domaine."""

import re
from typing import Any

import psycopg
import pytest

from popote_api.domain.allergens import Allergen

pytestmark = pytest.mark.integration


def test_the_database_allows_exactly_the_allergens_of_the_domain(connexion: psycopg.Connection[Any]) -> None:
    definitions = [
        row[0]
        for row in connexion.execute(
            "select pg_get_constraintdef(oid) from pg_constraint"
            " where conrelid = 'public.food_allergen'::regclass and contype = 'c'"
        ).fetchall()
    ]
    codes = [set(re.findall(r"'(\w+)'::text", definition)) for definition in definitions]
    assert [found for found in codes if found] == [set(Allergen)]
