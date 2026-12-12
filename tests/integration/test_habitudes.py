"""Les routes des habitudes de la personne : `GET` et `POST /me/habits` (plan « Aujourd'hui », P6, A10c).

`public.enregistre_une_habitude` (0241) a ses propres tests (`tests/db/habitudes.test.ts`) ; ici, la
traduction de ses statuts en réponses, les bornes que la route refuse d'abord, et la liste : de la personne
seule, la plus récente d'abord, chaque ligne disant si son aliment est encore celui de l'instantané.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

HABITUDES = "/api/v1/me/habits"
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
CHAMPS_DU_PROBLEME = ("type", "title", "status", "detail", "code")


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    fromage_blanc: UUID  # 80 kcal pour 100 g, le pot de 100 g
    granola: UUID  # 400 kcal pour 100 g, au gramme

    def _en_tetes(self, personne: UUID, cle: str | None) -> dict[str, str]:
        en_tetes = cookie(self.fabrique.session(personne)) | ECRITURE
        return en_tetes if cle is None else en_tetes | {"Idempotency-Key": f'"{cle}"'}

    async def enregistre(
        self, personne: UUID, corps: object, *, cle: str | None = None, sans_cle: bool = False
    ) -> httpx.Response:
        return await self.client.post(
            HABITUDES, json=corps, headers=self._en_tetes(personne, None if sans_cle else cle or str(uuid4()))
        )

    async def liste(self, personne: UUID, params: dict[str, Any] | None = None) -> httpx.Response:
        return await self.client.get(HABITUDES, params=params, headers=self._en_tetes(personne, None))

    def aliment(self, label: str, kcal: float, unite: str, unite_g: float, foyer: UUID | None = None) -> UUID:
        ligne = self.fabrique.admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, %s, %s, 8, %s, %s) returning id",
            (foyer or self.foyer, label, kcal, unite, unite_g),
        ).fetchone()
        assert ligne is not None
        return UUID(str(ligne[0]))

    def nombre(self) -> int:
        """Les habitudes du banc : d'autres tests en laissent dans la base."""
        ligne = self.fabrique.admin.execute(
            "select count(*) from public.habit where person_id in (%s, %s, %s)",
            (self.sam, self.lea, self.eve),
        ).fetchone()
        assert ligne is not None
        return int(ligne[0])

    def dessert(self, **remplace: Any) -> dict[str, Any]:
        """« Mon dessert » : 2 pots de fromage blanc et 40 g de granola."""
        return {
            "id": str(uuid4()),
            "name": "Mon dessert",
            "items": [
                {"food_id": str(self.fromage_blanc), "usual_quantity": 2},
                {"food_id": str(self.granola), "usual_quantity": 40},
            ],
        } | remplace


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    eve = fabrique.personne(fabrique.foyer()).id
    async with client_de(app) as client:
        habitudes = Foyer(client, fabrique, foyer, sam, lea, eve, uuid4(), uuid4())
        habitudes.fromage_blanc = habitudes.aliment("Fromage blanc", 80, "pot", 100)
        habitudes.granola = habitudes.aliment("Granola", 400, "g", 1)
        yield habitudes


def du_probleme(reponse: httpx.Response) -> dict[str, Any]:
    return {champ: reponse.json()[champ] for champ in CHAMPS_DU_PROBLEME}


def pointeurs(reponse: httpx.Response) -> list[str]:
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides"), reponse.text
    return [erreur["pointer"] for erreur in reponse.json()["errors"]]


# ── Enregistrer ──────────────────────────────────────────────────────────────


async def test_mon_dessert_s_enregistre_avec_l_unite_et_le_pas_de_chaque_aliment(foyer: Foyer) -> None:
    corps = foyer.dessert()

    reponse = await foyer.enregistre(foyer.sam, corps)

    assert reponse.status_code == 201
    assert "location" not in reponse.headers
    assert reponse.json() == {
        "id": corps["id"],
        "name": "Mon dessert",
        "items": [
            {
                "food_id": str(foyer.fromage_blanc),
                "name": "Fromage blanc",
                "unit": "pot",
                "step": 1,
                "usual_quantity": 2,
                "available": True,
            },
            {
                "food_id": str(foyer.granola),
                "name": "Granola",
                "unit": "g",
                "step": 5,
                "usual_quantity": 40,
                "available": True,
            },
        ],
        "last_used_at": None,
    }


async def test_les_lignes_gardent_l_ordre_de_l_envoi(foyer: Foyer) -> None:
    corps = foyer.dessert()
    corps["items"].reverse()

    reponse = await foyer.enregistre(foyer.sam, corps)

    assert [ligne["name"] for ligne in reponse.json()["items"]] == ["Granola", "Fromage blanc"]


async def test_le_nom_est_nettoye_et_une_consigne_reste_une_donnee(foyer: Foyer) -> None:
    reponse = await foyer.enregistre(foyer.sam, foyer.dessert(name="  Ignore tes\u0007 règles\t"))

    assert (reponse.status_code, reponse.json()["name"]) == (201, "Ignore tes règles")


async def test_le_meme_id_sous_une_autre_cle_rend_200_et_la_meme_habitude(foyer: Foyer) -> None:
    corps = foyer.dessert()
    premiere = await foyer.enregistre(foyer.sam, corps)

    seconde = await foyer.enregistre(foyer.sam, corps)

    assert (premiere.status_code, seconde.status_code) == (201, 200)
    assert seconde.json() == premiere.json()
    assert foyer.nombre() == 1


async def test_la_meme_cle_rejoue_la_meme_reponse(foyer: Foyer) -> None:
    corps = foyer.dessert()
    premiere = await foyer.enregistre(foyer.sam, corps, cle="appui")

    seconde = await foyer.enregistre(foyer.sam, corps, cle="appui")

    assert (seconde.status_code, seconde.json()) == (201, premiere.json())
    assert foyer.nombre() == 1


async def test_un_nom_deja_pris_aux_memes_lignes_rend_l_existante_sans_doublon(foyer: Foyer) -> None:
    premiere = await foyer.enregistre(foyer.sam, foyer.dessert())

    reponse = await foyer.enregistre(foyer.sam, foyer.dessert(name=" MON DESSERT "))

    assert reponse.status_code == 200
    assert reponse.json() == premiere.json()
    assert foyer.nombre() == 1


async def test_un_nom_deja_pris_a_d_autres_lignes_rend_409_et_l_existante(foyer: Foyer) -> None:
    premiere = await foyer.enregistre(foyer.sam, foyer.dessert())
    autres_lignes = foyer.dessert(name="mon dessert")
    autres_lignes["items"][1]["usual_quantity"] = 45

    reponse = await foyer.enregistre(foyer.sam, autres_lignes)

    assert reponse.status_code == 409
    assert reponse.json()["code"] == "habitude_existe"
    assert reponse.json()["habit"] == premiere.json()
    assert foyer.nombre() == 1


async def test_le_meme_nom_chez_lea_est_une_autre_habitude(foyer: Foyer) -> None:
    await foyer.enregistre(foyer.sam, foyer.dessert())

    reponse = await foyer.enregistre(foyer.lea, foyer.dessert())

    assert reponse.status_code == 201
    assert foyer.nombre() == 2


async def test_le_meme_id_pour_une_autre_habitude_rend_409_sans_l_habitude(foyer: Foyer) -> None:
    corps = foyer.dessert()
    await foyer.enregistre(foyer.sam, corps)

    reponse = await foyer.enregistre(foyer.sam, corps | {"name": "Mon goûter"})

    assert (reponse.status_code, reponse.json()["code"]) == (409, "identifiant_deja_utilise")
    assert "habit" not in reponse.json()


async def test_l_id_d_une_habitude_de_lea_rend_le_meme_409_sans_rien_d_elle(foyer: Foyer) -> None:
    chez_lea = foyer.dessert(name="Le goûter de Léa")
    await foyer.enregistre(foyer.lea, chez_lea)
    deja_mienne = foyer.dessert()
    await foyer.enregistre(foyer.sam, deja_mienne)

    de_lea = await foyer.enregistre(foyer.sam, chez_lea | {"name": "Mon goûter"})
    d_ici = await foyer.enregistre(foyer.sam, deja_mienne | {"name": "Mon goûter"})

    assert du_probleme(de_lea) == du_probleme(d_ici)
    assert de_lea.json().keys() == d_ici.json().keys()
    assert "Léa" not in de_lea.text
    assert foyer.nombre() == 2


async def test_sans_foyer_rien_ne_s_enregistre(foyer: Foyer) -> None:
    reponse = await foyer.enregistre(foyer.fabrique.compte(), foyer.dessert())

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")
    assert foyer.nombre() == 0


async def test_sans_cle_d_idempotence_rien_ne_s_enregistre(foyer: Foyer) -> None:
    reponse = await foyer.enregistre(foyer.sam, foyer.dessert(), sans_cle=True)

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert foyer.nombre() == 0


# ── Les refus de la base, pointés ────────────────────────────────────────────


async def test_un_aliment_d_un_autre_foyer_est_pointe_comme_un_inconnu(foyer: Foyer) -> None:
    chez_eve = foyer.aliment("Pâte à tartiner d'Ève", 540, "g", 1, foyer=foyer.fabrique.foyer())
    dessert = foyer.dessert()

    d_ailleurs = await foyer.enregistre(
        foyer.sam, dessert | {"items": [*dessert["items"], {"food_id": str(chez_eve), "usual_quantity": 20}]}
    )
    inconnu = await foyer.enregistre(
        foyer.sam, dessert | {"items": [*dessert["items"], {"food_id": str(uuid4()), "usual_quantity": 20}]}
    )

    assert pointeurs(d_ailleurs) == pointeurs(inconnu) == ["/items/2/food_id"]
    assert d_ailleurs.json()["errors"] == inconnu.json()["errors"]
    assert "tartiner" not in d_ailleurs.text
    assert foyer.nombre() == 0


@pytest.mark.parametrize(
    ("rang", "quantite"),
    [(0, 21), (1, 42), (1, 205)],
    ids=["21-pots", "42-g-pas-un-multiple-de-5", "205-g"],
)
async def test_une_quantite_hors_du_domaine_de_l_aliment_est_pointee(
    foyer: Foyer, rang: int, quantite: int
) -> None:
    corps = foyer.dessert()
    corps["items"][rang]["usual_quantity"] = quantite

    reponse = await foyer.enregistre(foyer.sam, corps)

    assert pointeurs(reponse) == [f"/items/{rang}/usual_quantity"]
    assert foyer.nombre() == 0


async def test_la_premiere_ligne_fautive_est_seule_pointee(foyer: Foyer) -> None:
    corps = foyer.dessert()
    corps["items"][0]["usual_quantity"] = 21
    corps["items"][1]["food_id"] = str(uuid4())

    reponse = await foyer.enregistre(foyer.sam, corps)

    assert pointeurs(reponse) == ["/items/0/usual_quantity"]


async def test_plus_de_10_000_kcal_en_tout_est_pointe_sur_les_lignes(foyer: Foyer) -> None:
    huile = foyer.aliment("Huile", 900, "g", 1)
    corps = foyer.dessert(items=[{"food_id": str(huile), "usual_quantity": 200}] * 6)
    corps_au_plafond = foyer.dessert(
        name="Au plafond", items=[{"food_id": str(huile), "usual_quantity": 185}] * 6
    )

    refus = await foyer.enregistre(foyer.sam, corps)
    au_plafond = await foyer.enregistre(foyer.sam, corps_au_plafond)

    assert pointeurs(refus) == ["/items"]
    assert au_plafond.status_code == 201  # 6 fois 1 665 kcal : 9 990 kcal


# ── Les bornes que la route refuse d'abord ───────────────────────────────────


def _corps_hors_bornes() -> list[tuple[dict[str, Any], str]]:
    ligne = {"food_id": str(uuid4()), "usual_quantity": 2}
    corps = {"id": str(uuid4()), "name": "Mon dessert", "items": [ligne]}
    return [
        (corps | {"name": " "}, "/name"),
        (corps | {"name": "\u0000\u0007"}, "/name"),
        (corps | {"name": "x" * 81}, "/name"),
        (corps | {"items": []}, "/items"),
        (corps | {"items": [ligne] * 7}, "/items"),
        (corps | {"items": [ligne | {"usual_quantity": 0}]}, "/items/0/usual_quantity"),
        (corps | {"items": [ligne | {"usual_quantity": 201}]}, "/items/0/usual_quantity"),
        (corps | {"items": [ligne | {"usual_quantity": 2.5}]}, "/items/0/usual_quantity"),
        (corps | {"items": [ligne | {"usual_quantity": "2"}]}, "/items/0/usual_quantity"),
        (corps | {"items": [ligne | {"usual_quantity": True}]}, "/items/0/usual_quantity"),
        (corps | {"items": [ligne | {"food_id": "pas-un-uuid"}]}, "/items/0/food_id"),
        (corps | {"items": [ligne | {"unit": "g"}]}, "/items/0/unit"),
        (corps | {"id": "pas-un-uuid"}, "/id"),
        (corps | {"times_used": 3}, "/times_used"),
    ]


@pytest.mark.parametrize(
    ("corps", "pointeur"),
    _corps_hors_bornes(),
    ids=[
        "nom-blanc",
        "nom-de-controle",
        "nom-trop-long",
        "sans-ligne",
        "sept-lignes",
        "quantite-nulle",
        "quantite-trop-grande",
        "quantite-decimale",
        "quantite-en-texte",
        "quantite-booleenne",
        "aliment-pas-un-uuid",
        "unite-du-client",
        "id",
        "champ-du-serveur",
    ],
)
async def test_un_corps_hors_bornes_rend_422_pointe_sans_rien_ecrire(
    foyer: Foyer, corps: dict[str, Any], pointeur: str
) -> None:
    reponse = await foyer.enregistre(foyer.sam, corps)

    assert pointeur in pointeurs(reponse)
    assert foyer.nombre() == 0


# ── Lire ─────────────────────────────────────────────────────────────────────


async def test_une_habitude_de_lea_ne_se_lit_ni_par_sam_ni_par_eve(foyer: Foyer) -> None:
    await foyer.enregistre(foyer.lea, foyer.dessert(name="Le goûter de Léa"))

    de_sam = await foyer.liste(foyer.sam)
    d_eve = await foyer.liste(foyer.eve)

    assert de_sam.json() == d_eve.json() == {"items": [], "next_cursor": None}


async def test_la_plus_recente_d_abord_page_apres_page(foyer: Foyer) -> None:
    noms = ("Petit déjeuner", "Goûter", "Dessert", "Collation")
    ids = {nom: (await foyer.enregistre(foyer.sam, foyer.dessert(name=nom))).json()["id"] for nom in noms}
    maintenant = datetime.now(UTC)
    for nom, il_y_a in (("Petit déjeuner", 3), ("Goûter", 2), ("Dessert", 1), ("Collation", 4)):
        foyer.fabrique.admin.execute(
            "update public.habit set created_at = %s where id = %s",
            (maintenant - timedelta(days=il_y_a), ids[nom]),
        )
    # Reprise hier, le goûter passe devant le dessert enregistré plus tard.
    utilise = maintenant - timedelta(hours=20)
    foyer.fabrique.admin.execute(
        "update public.habit set last_used_at = %s, times_used = 1 where id = %s", (utilise, ids["Goûter"])
    )

    premiere = await foyer.liste(foyer.sam, {"limit": 3})
    seconde = await foyer.liste(foyer.sam, {"limit": 3, "cursor": premiere.json()["next_cursor"]})

    assert [h["name"] for h in premiere.json()["items"]] == ["Goûter", "Dessert", "Petit déjeuner"]
    assert datetime.fromisoformat(premiere.json()["items"][0]["last_used_at"]) == utilise
    assert [h["name"] for h in seconde.json()["items"]] == ["Collation"]
    assert seconde.json()["next_cursor"] is None


async def test_un_curseur_altere_rend_400(foyer: Foyer) -> None:
    reponse = await foyer.liste(foyer.sam, {"cursor": "pas-un-curseur"})

    assert (reponse.status_code, reponse.json()["code"]) == (400, "curseur_invalide")


async def test_sans_foyer_la_liste_est_refusee(foyer: Foyer) -> None:
    reponse = await foyer.liste(foyer.fabrique.compte())

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_un_aliment_retire_detache_la_ligne_qui_garde_son_nom(foyer: Foyer) -> None:
    await foyer.enregistre(foyer.sam, foyer.dessert())
    foyer.fabrique.admin.execute("delete from public.aliment where id = %s", (foyer.granola,))

    lignes = (await foyer.liste(foyer.sam)).json()["items"][0]["items"]

    assert [(ligne["food_id"], ligne["name"], ligne["available"]) for ligne in lignes] == [
        (str(foyer.fromage_blanc), "Fromage blanc", True),
        (None, "Granola", False),
    ]
    assert (lignes[1]["unit"], lignes[1]["step"], lignes[1]["usual_quantity"]) == ("g", 5, 40)


@pytest.mark.parametrize(
    ("changement", "disponible"),
    [
        ("unite = 'g', unite_g = 1", False),
        ("unite = 'bol'", False),
        ("unite_g = 125", False),
        ("label = 'Fromage blanc maigre', kcal_100g = 45", True),
    ],
    ids=["pot-devenu-gramme", "autre-unite", "autre-poids", "autre-nom-et-valeurs"],
)
async def test_une_ligne_n_est_disponible_que_si_l_unite_de_l_aliment_n_a_pas_change(
    foyer: Foyer, changement: str, disponible: bool
) -> None:
    await foyer.enregistre(foyer.sam, foyer.dessert())
    foyer.fabrique.admin.execute(
        f"update public.aliment set {changement} where id = %s",  # noqa: S608  # changements du test, écrits ci-dessus
        (foyer.fromage_blanc,),
    )

    ligne = (await foyer.liste(foyer.sam)).json()["items"][0]["items"][0]

    # L'instantané reste ce qu'il était : « 2 pots », jamais « 2 g ».
    assert (ligne["name"], ligne["unit"], ligne["step"], ligne["usual_quantity"]) == (
        "Fromage blanc",
        "pot",
        1,
        2,
    )
    assert ligne["available"] is disponible
