"""« Ranger » en une phrase (W18b ; S10) : `POST /api/v1/stock-recaps`.

Sam a un foyer ; Eve, un autre. Le modèle est remplacé par un lecteur qui rend un brouillon écrit d'avance :
ici, ce que le serveur en fait (« connu », le stock d'avant, la coupe à 30 lignes, rien hors du foyer, rien
d'écrit). Les bornes du brouillon et du récapitulatif sont éprouvées par
`tests/unit/test_recapitulatif_schema.py` ; `popote_au_repos`, que ce banc ne peut provoquer sans déranger les
autres, par `tests/unit/test_recapitulatif_statuts.py`.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.infra.db import Base
from popote_api.schemas.recapitulatif import RecapDraft

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
ROUTE = "/api/v1/stock-recaps"


@dataclass
class Lecture:
    text: str
    household_id: UUID
    person_id: UUID
    recap_id: UUID
    member_names: tuple[str, ...]


@dataclass
class LecteurEcrit:
    """Rend le brouillon qu'on lui donne, et garde ce qu'on lui a demandé de lire."""

    items: list[dict[str, Any]] | None = field(default_factory=list)
    lectures: list[Lecture] = field(default_factory=list)

    async def read(
        self, text: str, *, household_id: UUID, person_id: UUID, recap_id: UUID, member_names: tuple[str, ...]
    ) -> RecapDraft | None:
        self.lectures.append(Lecture(text, household_id, person_id, recap_id, member_names))
        return None if self.items is None else RecapDraft.model_validate({"items": self.items})


@dataclass
class Foyer:
    app: FastAPI
    client: httpx.AsyncClient
    fabrique: Fabrique
    lecteur: LecteurEcrit
    foyer: UUID
    autre: UUID
    sam: UUID
    eve: UUID

    def produit(self, label: str, quantite: float | None, unite: str | None, **faits: Any) -> UUID:
        lieu, foyer, expire = (
            faits.get("lieu", "placard"),
            faits.get("foyer", self.foyer),
            faits.get("expire"),
        )
        ligne = self.fabrique.admin.execute(
            "insert into public.stock_item (household_id, label, quantity, unit, location, expires_at)"
            " values (%s, %s, %s, %s, %s, %s) returning id",
            (foyer, label, quantite, unite, lieu, expire),
        ).fetchone()
        assert ligne is not None
        identifiant: UUID = ligne[0]
        return identifiant

    def aliment(
        self, label: str, *, kcal_100g: float, protein_100g: float, unite_g: float, foyer: UUID | None = None
    ) -> None:
        self.fabrique.admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, %s, %s, %s, 'part', %s)",
            (foyer or self.foyer, label, kcal_100g, protein_100g, unite_g),
        )

    def comptes(self) -> tuple[int, ...]:
        ligne = self.fabrique.admin.execute(
            "select (select count(*) from public.stock_item where household_id = %(f)s),"
            " (select coalesce(sum(version), 0) from public.stock_item where household_id = %(f)s),"
            " (select count(*) from public.aliment where household_id = %(f)s),"
            " (select count(*) from public.portion where household_id = %(f)s)",
            {"f": self.foyer},
        ).fetchone()
        assert ligne is not None
        return tuple(int(valeur) for valeur in ligne)

    async def range(self, corps: Any, *, par: UUID | None = None) -> httpx.Response:
        entetes = cookie(self.fabrique.session(par or self.sam)) | ECRITURE
        return await self.client.post(ROUTE, json=corps, headers=entetes)

    async def lit(self, *items: dict[str, Any], par: UUID | None = None) -> dict[str, Any]:
        self.lecteur.items = list(items)
        reponse = await self.range({"id": str(uuid4()), "text": "J'ai rangé des courses."}, par=par)
        assert reponse.status_code == 200, reponse.text
        corps: dict[str, Any] = reponse.json()
        return corps


@pytest.fixture
async def foyer(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, popote_available: str
) -> AsyncIterator[Foyer]:
    # Sans les réglages de l'assistant ni le miroir, qu'un autre banc peut retirer pendant ce test, Popote
    # se reposerait.
    del popote_available
    app = application_de_test(base, monkeypatch)
    lecteur = LecteurEcrit()
    app.state.stock_recap_reader = lecteur
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam, eve = fabrique.personne(foyer).id, fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Foyer(app, client, fabrique, lecteur, foyer, autre, sam, eve)


def plat(**faits: Any) -> dict[str, Any]:
    return {
        "type": "dish",
        "label": "Lasagnes",
        "parts": 4,
        "place": "fridge",
        "kcal_per_part": 650,
        "protein_per_part": 32.0,
    } | faits


def produit(**faits: Any) -> dict[str, Any]:
    return {"type": "product", "name": "Yaourts", "quantity": 4, "unit": "pot", "place": "fridge"} | faits


def changement(**faits: Any) -> dict[str, Any]:
    apres = {"quantity": 200, "unit": "g"}
    return {"type": "stock_change", "name": "Café", "place": "pantry", "after": apres} | faits


async def test_sans_lecteur_la_phrase_ne_se_lit_pas(foyer: Foyer) -> None:
    foyer.app.state.stock_recap_reader = None

    reponse = await foyer.range({"id": str(uuid4()), "text": "deux yaourts"})

    assert (reponse.status_code, reponse.json()["code"]) == (503, "lecture_indisponible")


async def test_un_modele_qui_ne_lit_pas_la_phrase_rend_503(foyer: Foyer) -> None:
    foyer.lecteur.items = None

    reponse = await foyer.range({"id": str(uuid4()), "text": "deux yaourts"})

    assert (reponse.status_code, reponse.json()["code"]) == (503, "lecture_indisponible")


@pytest.mark.parametrize(
    "corps",
    [
        {"id": str(uuid4()), "text": ""},
        {"id": str(uuid4()), "text": " \n\u0007 "},
        {"id": str(uuid4()), "text": "a" * 501},
        {"id": str(uuid4()), "text": "deux yaourts", "place": "fridge"},
        {"text": "deux yaourts"},
    ],
)
async def test_un_corps_hors_contrat_est_refuse_avant_le_modele(foyer: Foyer, corps: dict[str, Any]) -> None:
    reponse = await foyer.range(corps)

    assert reponse.status_code == 422
    assert foyer.lecteur.lectures == []


async def test_sans_foyer_rien_n_est_lu(foyer: Foyer) -> None:
    sans_foyer = foyer.fabrique.compte()

    reponse = await foyer.range({"id": str(uuid4()), "text": "deux yaourts"}, par=sans_foyer)

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
    assert foyer.lecteur.lectures == []


async def test_le_lecteur_recoit_la_phrase_la_personne_son_foyer_ses_prenoms_et_l_identifiant(
    foyer: Foyer,
) -> None:
    lea = foyer.fabrique.personne(foyer.foyer).id
    for personne, prenom in ((foyer.sam, "Sam"), (lea, "Léa"), (foyer.eve, "Eve")):
        foyer.fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (prenom, personne)
        )
    recap_id = uuid4()

    reponse = await foyer.range({"id": str(recap_id), "text": "  deux yaourts\nun\u0007café\t au frigo "})

    assert reponse.status_code == 200
    # Les prénoms à masquer : ceux du foyer, jamais ceux d'un autre.
    assert foyer.lecteur.lectures == [
        Lecture("deux yaourts un café au frigo", foyer.foyer, foyer.sam, recap_id, ("Léa", "Sam"))
    ]


async def test_une_phrase_de_500_caracteres_se_lit(foyer: Foyer) -> None:
    reponse = await foyer.range({"id": str(uuid4()), "text": "a" * 500})

    assert reponse.status_code == 200


async def test_une_phrase_ou_rien_n_est_reconnu_rend_un_recapitulatif_vide(foyer: Foyer) -> None:
    assert await foyer.lit() == {"understood": False, "items": [], "warnings": []}


async def test_un_produit_de_nos_produits_est_connu_les_autres_non(foyer: Foyer) -> None:
    foyer.aliment("Yaourt nature", kcal_100g=60, protein_100g=4, unite_g=125)

    connu, inconnu = (await foyer.lit(produit(name="yaourt NATURE"), produit(name="Kéfir")))["items"]

    assert (connu["name"], connu["values"]) == ("yaourt NATURE", "known")
    assert inconnu["values"] == "none"


async def test_un_plat_connu_prend_les_valeurs_d_une_unite_de_nos_produits(foyer: Foyer) -> None:
    foyer.aliment("Lasagnes", kcal_100g=135, protein_100g=7.33, unite_g=400)

    ligne = (await foyer.lit(plat(kcal_per_part=4000, protein_per_part=1)))["items"][0]

    assert (ligne["values"], ligne["kcal_per_part"], ligne["protein_per_part"]) == ("known", 540, 29.3)


async def test_un_changement_de_stock_prend_le_produit_sa_version_et_l_avant_dans_le_stock(
    foyer: Foyer,
) -> None:
    cafe = foyer.produit("Café moulu", 250, "g")
    foyer.fabrique.admin.execute("update public.stock_item set quantity = 300 where id = %s", (cafe,))

    ligne = (await foyer.lit(changement(name="cafe moulu")))["items"][0]

    assert ligne == {
        "type": "stock_change",
        "name": "cafe moulu",
        "place": "pantry",
        "product_id": str(cafe),
        "product_version": 2,
        "before": {"quantity": 300, "unit": "g"},
        "after": {"quantity": 200, "unit": "g"},
    }


async def test_un_produit_absent_de_ce_lieu_n_est_pas_trouve(foyer: Foyer) -> None:
    foyer.produit("Café", 250, "g", lieu="frigo")

    ligne = (await foyer.lit(changement()))["items"][0]

    assert (ligne["product_id"], ligne["product_version"], ligne["before"]) == (None, None, None)


async def test_de_deux_produits_du_meme_nom_le_premier_de_l_ecran_est_pris(foyer: Foyer) -> None:
    foyer.produit("Café", 1, "paquet", expire="2099-01-01T00:00:00+01:00")
    premier = foyer.produit("café", 2, "paquet", expire="2098-06-01T00:00:00+02:00")
    foyer.produit("CAFÉ", 3, "paquet")

    ligne = (await foyer.lit(changement()))["items"][0]

    assert (ligne["product_id"], ligne["before"]) == (str(premier), {"quantity": 2, "unit": "paquet"})


async def test_deux_ecritures_d_un_meme_nom_sont_rapprochees_toutes_deux(foyer: Foyer) -> None:
    cafe = foyer.produit("Café", 250, "g")

    lignes = (await foyer.lit(changement(name="Café"), changement(name="café")))["items"]

    assert [ligne["product_id"] for ligne in lignes] == [str(cafe), str(cafe)]


async def test_une_quantite_hors_bornes_redemande_combien(foyer: Foyer) -> None:
    ligne = (await foyer.lit(produit(quantity=5000)))["items"][0]

    assert ligne["quantity"] is None


async def test_au_dela_de_30_lignes_le_recapitulatif_coupe_et_le_dit(foyer: Foyer) -> None:
    recapitulatif = await foyer.lit(*(produit(name=f"Produit {rang}") for rang in range(31)))

    assert len(recapitulatif["items"]) == 30
    assert recapitulatif["warnings"] == ["truncated"]


async def test_rien_n_est_rapproche_hors_du_foyer(foyer: Foyer) -> None:
    foyer.aliment("Yaourts", kcal_100g=60, protein_100g=4, unite_g=125, foyer=foyer.autre)
    foyer.aliment("Lasagnes", kcal_100g=135, protein_100g=7, unite_g=400, foyer=foyer.autre)
    chez_eve = foyer.produit("Café", 250, "g", foyer=foyer.autre)

    plat_lu, produit_lu, changement_lu = (await foyer.lit(plat(), produit(), changement()))["items"]

    assert (plat_lu["values"], plat_lu["kcal_per_part"]) == ("estimated", 650)
    assert produit_lu["values"] == "none"
    assert changement_lu["product_id"] is None
    assert str(chez_eve) not in str(changement_lu)


async def test_ranger_une_phrase_n_ecrit_rien(foyer: Foyer) -> None:
    foyer.aliment("Yaourts", kcal_100g=60, protein_100g=4, unite_g=125)
    foyer.produit("Café", 250, "g")
    avant = foyer.comptes()

    await foyer.lit(plat(), produit(), changement(), changement(after=None))

    assert foyer.comptes() == avant
