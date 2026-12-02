"""`/budget/label-rules` : ce que le classement a retenu. Sam et Léa ont un foyer ; Eve, un autre."""

from uuid import UUID, uuid4

import pytest
from _budget_http import Acteur, Monde

pytestmark = pytest.mark.integration

REGLES = "/api/v1/budget/label-rules"


def foyer_de(monde: Monde, acteur: Acteur) -> UUID:
    ligne = monde.fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", (acteur.id,)
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def retient(
    monde: Monde, acteur: Acteur, motif: str, cible: str = "other", charge: UUID | None = None
) -> UUID:
    identifiant = uuid4()
    monde.fabrique.admin.execute(
        "insert into public.budget_label_rule (id, household_id, pattern, target_kind, charge_id, source,"
        " created_by)"
        " values (%s, %s, %s, %s, %s, 'correction', %s)",
        (identifiant, foyer_de(monde, acteur), motif, cible, charge, acteur.id),
    )
    return identifiant


async def test_le_foyer_lit_ses_regles_la_plus_recente_d_abord(monde: Monde) -> None:
    await monde.sam.brouillon()
    courses = uuid4()
    monde.fabrique.admin.execute(
        "insert into public.budget_charge (id, household_id, scope, label, theme, amount_cents, period,"
        " nature, natural_key)"
        " values (%s, %s, 'shared', 'Courses', 4, 50000, 'month', 'post', 'courses')",
        (courses, foyer_de(monde, monde.sam)),
    )
    retient(monde, monde.sam, "cheque")
    retient(monde, monde.lea, "carrefour", "post", courses)
    reponse = await monde.lea.lit(REGLES)
    assert reponse.status_code == 200
    corps = reponse.json()
    assert [r["pattern"] for r in corps["items"]] == ["carrefour", "cheque"]
    carrefour = corps["items"][0]
    assert carrefour["target"] == {
        "kind": "post", "charge_id": str(courses), "charge_label": "Courses",
        "seat_id": None, "seat_name": None,
    }  # fmt: skip
    auteurs = [i["created_by"]["is_me"] for i in corps["items"]]
    assert (carrefour["source"], auteurs) == ("correction", [True, False])
    assert corps["next_cursor"] is None


async def test_la_liste_se_pagine(monde: Monde) -> None:
    await monde.sam.brouillon()
    for rang in range(3):
        retient(monde, monde.sam, f"motif {rang}")
    premiere = (await monde.sam.client.get(f"{REGLES}?limit=2", headers=monde.sam.cookies)).json()
    assert len(premiere["items"]) == 2 and premiere["next_cursor"]
    suite = (
        await monde.sam.client.get(
            f"{REGLES}?limit=2&cursor={premiere['next_cursor']}", headers=monde.sam.cookies
        )
    ).json()
    assert len(suite["items"]) == 1 and suite["next_cursor"] is None


async def test_une_regle_d_un_autre_foyer_ne_se_voit_ni_ne_se_retire(monde: Monde) -> None:
    await monde.sam.brouillon()
    await monde.eve.brouillon()
    d_eve = retient(monde, monde.eve, "secret d eve")
    assert "secret" not in (await monde.sam.lit(REGLES)).text
    refus = await monde.sam.ecrit("DELETE", f"{REGLES}/{d_eve}")
    assert (refus.status_code, refus.json()["code"]) == (404, "regle_introuvable")
    assert len((await monde.eve.lit(REGLES)).json()["items"]) == 1


async def test_oublier_une_regle_du_foyer_la_retire_et_le_rejeu_est_introuvable(monde: Monde) -> None:
    await monde.sam.brouillon()
    identifiant = retient(monde, monde.lea, "carrefour")
    assert (await monde.sam.ecrit("DELETE", f"{REGLES}/{identifiant}")).status_code == 204
    assert (await monde.sam.lit(REGLES)).json()["items"] == []
    assert (await monde.sam.ecrit("DELETE", f"{REGLES}/{identifiant}")).status_code == 404


async def test_sans_foyer_la_liste_est_refusee(monde: Monde) -> None:
    reponse = await monde.orpheline.lit(REGLES)
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
