"""Changer ou retirer une ligne du jour, ou en donner les vraies valeurs (plan « Semaine et Frigo », W14 ;
spec § 6 ; A-7, A-10).

`public.change_une_ligne`, `public.donne_les_valeurs` et `public.retire_une_ligne` décident sous leurs
verrous et rendent un statut ; leurs cas (les valeurs qui suivent la copie, le libellé, les parts, les
verrous) sont dans `tests/db/edite-une-ligne.test.ts`. Ici, les routes : la version par `If-Match` ou dans
le corps, le statut traduit, `today` sur un `409`, la garde du foyer, et le stock qui suit à travers
`POST /me/meal-entries`.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

LIGNES = "/api/v1/meal-lines"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CLES_DU_MORCEAU = {"meal_row", "journey", "streak", "chore", "worlds", "server_now"}
KEBAB = {
    "type": "free",
    "label": "Kebab-frites",
    "kcal": 950,
    "protein_g": 38,
    "grams": None,
    "estimated": True,
}
DESSERT = KEBAB | {"label": "Tarte aux pommes", "kcal": 300, "protein_g": 4}


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    aujourdhui: date

    @property
    def hier(self) -> date:
        return self.aujourdhui - timedelta(days=1)

    def _en_tetes(self, personne: UUID) -> dict[str, str]:
        return cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{uuid4()}"'}

    async def note(self, personne: UUID, meal: str, *items: dict[str, Any]) -> UUID:
        """Note le repas d'hier (`lunch`, `dinner`) par la route ; rend l'identifiant de la saisie."""
        entree = uuid4()
        reponse = await self.client.post(
            "/api/v1/me/meal-entries",
            json={"id": str(entree), "day": self.hier.isoformat(), "meal": meal, "items": list(items)},
            headers=self._en_tetes(personne),
        )
        assert reponse.status_code == 201, reponse.text
        return entree

    async def change(
        self, personne: UUID, ligne: UUID, quantite: dict[str, Any], version: int | None = 1
    ) -> httpx.Response:
        return await self.patch(personne, ligne, {"quantity": quantite}, version)

    async def donne(
        self, personne: UUID, ligne: UUID, valeurs: dict[str, Any], version: int = 1
    ) -> httpx.Response:
        return await self.patch(personne, ligne, {"values": valeurs}, version)

    async def patch(
        self, personne: UUID, ligne: UUID, corps: dict[str, Any], version: int | None
    ) -> httpx.Response:
        en_tetes = self._en_tetes(personne)
        if version is not None:
            en_tetes |= {"If-Match": f'"v{version}"'}
        return await self.client.patch(f"{LIGNES}/{ligne}", json=corps, headers=en_tetes)

    async def retire(self, personne: UUID, ligne: UUID, version: int = 1) -> httpx.Response:
        return await self.client.post(
            f"{LIGNES}/{ligne}/removals", json={"line_version": version}, headers=self._en_tetes(personne)
        )

    async def lignes_d_hier(self, personne: UUID, meal: str = "lunch") -> list[dict[str, Any]]:
        reponse = await self.client.get(
            f"/api/v1/days/{self.hier.isoformat()}", headers=cookie(self.fabrique.session(personne))
        )
        assert reponse.status_code == 200, reponse.text
        return reponse.json()["blocks"][meal]["lines"]  # type: ignore[no-any-return]

    def un(self, requete: str, parametres: tuple[object, ...]) -> Any:
        ligne = self.fabrique.admin.execute(requete, parametres).fetchone()
        assert ligne is not None
        return ligne[0]

    def aliment(self, label: str, kcal: int, protein: int) -> UUID:
        """Un aliment du foyer, au pot de 150 g."""
        return self.un(  # type: ignore[no-any-return]
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, %s, %s, %s, 'pot', 150) returning id",
            (self.foyer, label, kcal, protein),
        )

    def produit(self, label: str, quantite: int, unite: str) -> UUID:
        """Un produit rangé ; il se lie à l'aliment du même nom."""
        return self.un(  # type: ignore[no-any-return]
            "insert into public.stock_item (household_id, label, quantity, unit, location)"
            " values (%s, %s, %s, %s, 'placard') returning id",
            (self.foyer, label, quantite, unite),
        )

    def stock(self, produit: UUID) -> float:
        return float(self.un("select quantity from public.stock_item where id = %s", (produit,)))

    def part(self, label: str, due_on: date) -> UUID:
        return self.un(  # type: ignore[no-any-return]
            "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
            " due_on) values (%s, %s, 340, 480, 31, 5, 40, 15, %s) returning id",
            (self.foyer, label, due_on),
        )

    def case(self, personne: UUID, meal: str, portion: UUID | None = None) -> UUID:
        return self.un(  # type: ignore[no-any-return]
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, %s, 'prevu', %s) returning id",
            (self.foyer, personne, self.hier, meal, portion),
        )

    def ligne_ancienne(self, jours: int) -> UUID:
        """Une ligne libre de 100 g, notée au dîner d'il y a `jours` jours (la route ne note pas si loin)."""
        jour = self.aujourdhui - timedelta(days=jours)
        entree = uuid4()
        self.fabrique.admin.execute(
            "insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)"
            " values (%s, %s, %s, %s, 'diner', 'addition', true, %s)",
            (entree, self.foyer, self.sam, jour, bytes(32)),
        )
        case = self.un(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
            " values (%s, %s, %s, 'diner', 'prevu') returning id",
            (self.foyer, self.sam, jour),
        )
        extra: UUID = self.un(
            "insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g)"
            " values (%s, %s, 'Pain', 100, 250, 8) returning id",
            (self.foyer, case),
        )
        self.fabrique.admin.execute(
            "insert into public.meal_entry_line (entry_id, extra_id, item_index, amount, unit, unit_g)"
            " values (%s, %s, 0, 100, 'g', 1)",
            (entree, extra),
        )
        return extra

    def extras(self, entree: UUID) -> list[UUID]:
        return [
            ligne[0]
            for ligne in self.fabrique.admin.execute(
                "select extra_id from public.meal_entry_line where entry_id = %s order by item_index",
                (entree,),
            ).fetchall()
        ]

    def annulee(self, entree: UUID) -> bool:
        return self.un(  # type: ignore[no-any-return]
            "select cancelled_at is not null from public.meal_entry where id = %s", (entree,)
        )


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    eve = fabrique.personne(fabrique.foyer()).id
    aujourdhui = fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
    assert aujourdhui is not None
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, eve, aujourdhui[0])


def des_amandes(aliment: UUID, grammes: int) -> dict[str, Any]:
    return {"type": "food", "food_id": str(aliment), "quantity": {"amount": grammes, "unit": "g"}}


async def test_30_g_d_amandes_passent_a_50_g_les_valeurs_les_jauges_et_le_stock_suivent(foyer: Foyer) -> None:
    amandes = foyer.aliment("Amandes", 600, 20)
    sachet = foyer.produit("Amandes", 200, "g")
    entree = await foyer.note(foyer.sam, "lunch", des_amandes(amandes, 30))
    (ligne,) = foyer.extras(entree)
    assert foyer.stock(sachet) == 170

    reponse = await foyer.change(foyer.sam, ligne, {"amount": 50, "unit": "g"})

    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["etag"] == '"v2"'
    corps = reponse.json()
    assert corps["line"] == {
        "line_id": str(ligne),
        "kind": "food",
        "provenance": "known_food",
        "label": "Amandes, 50 g",
        "quantity": {"amount": 50, "unit": "g"},
        "kcal": 300,
        "protein_g": 10.0,
        "estimated": False,
        "values_unknown": False,
        "entry_id": str(entree),
        "line_version": 2,
        "editable": True,
    }
    assert (corps["gauges"]["energy_kcal"], corps["gauges"]["protein_g"]) == (300, 10)
    assert set(corps["patch"]) == CLES_DU_MORCEAU
    assert foyer.stock(sachet) == 150
    assert await foyer.lignes_d_hier(foyer.sam) == [corps["line"]]


async def test_deux_pots_de_skyr_passent_a_un_le_pot_rendu_revient_au_stock(foyer: Foyer) -> None:
    skyr = foyer.aliment("Skyr", 60, 10)
    pots = foyer.produit("Skyr", 4, "pot")
    entree = await foyer.note(
        foyer.sam, "lunch", {"type": "food", "food_id": str(skyr), "quantity": {"amount": 2, "unit": "pot"}}
    )
    assert foyer.stock(pots) == 2

    reponse = await foyer.change(foyer.sam, foyer.extras(entree)[0], {"amount": 1, "unit": "pot"})

    assert reponse.status_code == 200, reponse.text
    assert (reponse.json()["line"]["quantity"], reponse.json()["line"]["kcal"]) == (
        {"amount": 1, "unit": "pot"},
        90,
    )
    assert foyer.stock(pots) == 3


async def test_sans_if_match_428_puis_une_version_lue_perimee_412_avec_la_ligne_a_jour(foyer: Foyer) -> None:
    entree = await foyer.note(foyer.sam, "lunch", des_amandes(foyer.aliment("Amandes", 600, 20), 30))
    (ligne,) = foyer.extras(entree)

    sans_version = await foyer.change(foyer.sam, ligne, {"amount": 50, "unit": "g"}, version=None)
    assert (sans_version.status_code, sans_version.json()["code"]) == (428, "precondition_requise")
    assert (await foyer.change(foyer.lea, ligne, {"amount": 40, "unit": "g"})).status_code == 200

    perimee = await foyer.change(foyer.sam, ligne, {"amount": 50, "unit": "g"})

    assert (perimee.status_code, perimee.json()["code"]) == (412, "precondition_echouee")
    assert perimee.headers["etag"] == '"v2"'
    assert perimee.json()["current"] == (await foyer.lignes_d_hier(foyer.sam))[0]
    assert perimee.json()["current"]["label"] == "Amandes, 40 g"


async def test_l_autre_membre_change_et_retire_ma_ligne_un_autre_foyer_ne_la_trouve_pas(foyer: Foyer) -> None:
    entree = await foyer.note(foyer.sam, "dinner", KEBAB, DESSERT)
    kebab, tarte = foyer.extras(entree)

    for reponse in (
        await foyer.change(foyer.eve, tarte, {"amount": 100, "unit": "g"}),
        await foyer.retire(foyer.eve, kebab),
        await foyer.retire(foyer.sam, uuid4()),
    ):
        assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
        assert "today" not in reponse.json()
        assert str(foyer.foyer) not in reponse.text
    retiree = await foyer.retire(foyer.lea, kebab)

    assert retiree.status_code == 200, retiree.text
    assert [ligne["line_id"] for ligne in await foyer.lignes_d_hier(foyer.sam, "dinner")] == [str(tarte)]


async def test_une_part_ou_une_ligne_sans_quantite_ne_se_change_pas_409_avec_l_etat_a_jour(
    foyer: Foyer,
) -> None:
    gratin = foyer.part("Gratin", foyer.aujourdhui + timedelta(days=2))
    foyer.case(foyer.sam, "dejeuner", gratin)
    entree = await foyer.note(foyer.sam, "lunch", {"type": "planned_dish", "portion_id": str(gratin)}, KEBAB)
    (kebab,) = foyer.extras(entree)

    for ligne in (gratin, kebab):
        reponse = await foyer.change(foyer.sam, ligne, {"amount": 100, "unit": "g"})

        assert (reponse.status_code, reponse.json()["code"]) == (409, "ligne_non_modifiable")
        assert set(reponse.json()["today"]) == CLES_DU_MORCEAU


async def test_au_dela_de_7_jours_rien_ne_change_ni_ne_part(foyer: Foyer) -> None:
    vieille, a_7_jours = foyer.ligne_ancienne(8), foyer.ligne_ancienne(7)

    for reponse in (
        await foyer.change(foyer.sam, vieille, {"amount": 50, "unit": "g"}),
        await foyer.retire(foyer.sam, vieille),
    ):
        assert (reponse.status_code, reponse.json()["code"]) == (422, "cible_impossible")
        assert "today" not in reponse.json()
    assert foyer.un("select grams from public.meal_extra where id = %s", (vieille,)) == 100
    assert (await foyer.change(foyer.sam, a_7_jours, {"amount": 50, "unit": "g"})).status_code == 200


@pytest.mark.parametrize(
    "quantite",
    [
        {"amount": 2, "unit": "pot"},
        {"amount": 5001, "unit": "g"},
        {"amount": 1.5, "unit": "pot"},
        {"amount": 50},
    ],
    ids=["autre unité que la ligne", "plus de 5 kg", "pièces non entières", "sans unité"],
)
async def test_une_quantite_hors_de_la_ligne_rend_422_sans_rien_changer(
    foyer: Foyer, quantite: dict[str, Any]
) -> None:
    entree = await foyer.note(foyer.sam, "lunch", des_amandes(foyer.aliment("Amandes", 600, 20), 30))
    (ligne,) = foyer.extras(entree)

    reponse = await foyer.change(foyer.sam, ligne, quantite)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert (await foyer.lignes_d_hier(foyer.sam))[0]["line_version"] == 1


async def test_je_les_donne_les_valeurs_dites_remplacent_l_estimation_d_une_ligne_libre(foyer: Foyer) -> None:
    entree = await foyer.note(foyer.sam, "lunch", KEBAB)
    (kebab,) = foyer.extras(entree)

    reponse = await foyer.donne(foyer.lea, kebab, {"kcal": 1100, "protein_g": 42.5})

    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["etag"] == '"v2"'
    corps = reponse.json()
    assert corps["line"] == {
        "line_id": str(kebab),
        "kind": "free",
        "provenance": "estimate",
        "label": "Kebab-frites",
        "quantity": None,
        "kcal": 1100,
        "protein_g": 42.5,
        "estimated": False,
        "values_unknown": False,
        "entry_id": str(entree),
        "line_version": 2,
        "editable": True,
    }
    assert corps["gauges"]["energy_kcal"] == 1100
    assert set(corps["patch"]) == CLES_DU_MORCEAU
    assert await foyer.lignes_d_hier(foyer.sam) == [corps["line"]]
    perimee = await foyer.donne(foyer.sam, kebab, {"kcal": 900, "protein_g": 30})
    assert (perimee.status_code, perimee.json()["current"]) == (412, corps["line"])


async def test_un_aliment_connu_garde_les_valeurs_de_sa_copie_409_valeurs_connues(foyer: Foyer) -> None:
    entree = await foyer.note(foyer.sam, "lunch", des_amandes(foyer.aliment("Amandes", 600, 20), 30))
    (ligne,) = foyer.extras(entree)

    reponse = await foyer.donne(foyer.sam, ligne, {"kcal": 100, "protein_g": 5})

    assert (reponse.status_code, reponse.json()["code"]) == (409, "valeurs_connues")
    assert set(reponse.json()["today"]) == CLES_DU_MORCEAU
    assert (await foyer.lignes_d_hier(foyer.sam))[0]["kcal"] == 180


@pytest.mark.parametrize(
    "corps",
    [
        {"quantity": {"amount": 50, "unit": "g"}, "values": {"kcal": 900, "protein_g": 30}},
        {},
        {"values": {"kcal": 5001, "protein_g": 30}},
        {"values": {"kcal": 900.5, "protein_g": 30}},
        {"values": {"kcal": 900, "protein_g": 30.25}},
        {"values": {"kcal": 900, "protein_g": 500.1}},
        {"values": {"kcal": 900}},
    ],
    ids=[
        "quantité et valeurs",
        "ni l'une ni les autres",
        "plus de 5000 kcal",
        "kcal non entières",
        "protéines au centième",
        "plus de 500 g de protéines",
        "sans protéines",
    ],
)
async def test_un_changement_hors_contrat_rend_422_sans_rien_changer(
    foyer: Foyer, corps: dict[str, Any]
) -> None:
    entree = await foyer.note(foyer.sam, "lunch", KEBAB | {"grams": 400})
    (kebab,) = foyer.extras(entree)

    reponse = await foyer.patch(foyer.sam, kebab, corps, version=1)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert (await foyer.lignes_d_hier(foyer.sam))[0]["line_version"] == 1


async def test_retirer_une_ligne_parmi_d_autres_puis_la_derniere_annule_la_saisie(foyer: Foyer) -> None:
    entree = await foyer.note(foyer.sam, "dinner", KEBAB, DESSERT)
    kebab, tarte = foyer.extras(entree)

    premiere = await foyer.retire(foyer.sam, tarte)

    assert premiere.status_code == 200, premiere.text
    corps = premiere.json()
    assert set(corps["patch"]) == CLES_DU_MORCEAU
    assert {cle: valeur for cle, valeur in corps.items() if cle != "patch"} == {
        "removed": "line",
        "restored_portion": None,
        "ask_discarded": False,
        "lost_meals": [],
    }
    assert not foyer.annulee(entree)

    derniere = await foyer.retire(foyer.sam, kebab)

    assert (derniere.status_code, derniere.json()["removed"]) == (200, "entry")
    assert foyer.annulee(entree)
    assert await foyer.lignes_d_hier(foyer.sam, "dinner") == []


async def test_retirer_la_part_mangee_dont_la_date_est_passee_demande_si_elle_est_jetee(foyer: Foyer) -> None:
    gratin = foyer.part("Gratin", foyer.aujourdhui)
    foyer.case(foyer.sam, "dejeuner", gratin)
    entree = await foyer.note(foyer.sam, "lunch", {"type": "planned_dish", "portion_id": str(gratin)})

    reponse = await foyer.retire(foyer.sam, gratin)

    assert reponse.status_code == 200, reponse.text
    assert (reponse.json()["removed"], reponse.json()["ask_discarded"]) == ("entry", True)
    restituee = reponse.json()["restored_portion"]
    assert (restituee["portion_id"], restituee["dish_id"]) == (
        str(gratin),
        str(foyer.un("select dish_id from public.portion where id = %s", (gratin,))),
    )
    assert restituee["version"] >= 2
    assert (restituee["taken_out"], restituee["due_on"]) == (False, foyer.aujourdhui.isoformat())
    assert foyer.annulee(entree)


async def test_retirer_une_ligne_sous_un_dessert_rend_saisie_non_derniere(foyer: Foyer) -> None:
    repas = await foyer.note(foyer.sam, "dinner", KEBAB)
    await foyer.note(foyer.sam, "dinner", DESSERT)

    reponse = await foyer.retire(foyer.sam, foyer.extras(repas)[0])

    assert (reponse.status_code, reponse.json()["code"]) == (409, "saisie_non_derniere")
    assert set(reponse.json()["today"]) == CLES_DU_MORCEAU
    assert not foyer.annulee(repas)


async def test_retirer_une_ligne_changee_depuis_la_lecture_rend_saisie_perimee(foyer: Foyer) -> None:
    entree = await foyer.note(foyer.sam, "lunch", des_amandes(foyer.aliment("Amandes", 600, 20), 30))
    (ligne,) = foyer.extras(entree)
    assert (await foyer.change(foyer.lea, ligne, {"amount": 40, "unit": "g"})).status_code == 200

    reponse = await foyer.retire(foyer.sam, ligne, version=1)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "saisie_perimee")
    assert not foyer.annulee(entree)


@pytest.mark.parametrize(
    "corps",
    [{"line_version": 0}, {"line_version": 2**31}, {"line_version": "1"}, {}, {"line_version": 1, "x": 1}],
    ids=["zero", "hors d'un integer", "texte", "absente", "champ en trop"],
)
async def test_un_retrait_hors_contrat_rend_422_avant_la_base(foyer: Foyer, corps: dict[str, Any]) -> None:
    entree = await foyer.note(foyer.sam, "dinner", KEBAB)

    reponse = await foyer.client.post(
        f"{LIGNES}/{foyer.extras(entree)[0]}/removals", json=corps, headers=foyer._en_tetes(foyer.sam)
    )

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert reponse.json()["errors"]
    assert not foyer.annulee(entree)
