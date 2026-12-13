"""Les routes des habitudes de la personne : `GET` et `POST /me/habits` (plan « Aujourd'hui », P6, A10c),
`PATCH` et `DELETE /me/habits/{habit_id}` (plan « Foyer et réglages », G10b).

`public.enregistre_une_habitude` (0241) a ses propres tests (`tests/db/habitudes.test.ts`) ; ici, la
traduction de ses statuts en réponses, les bornes que la route refuse d'abord, et la liste : de la personne
seule, la plus récente d'abord, chaque ligne disant si son aliment est encore celui de l'instantané. Corriger
et supprimer (0304) : la version, la personne seule, les lignes jugées comme à l'enregistrement.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _course import attend_un_verrou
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

    async def corrige(
        self, personne: UUID, habitude: object, corps: object, *, version: int | None, cle: str | None = None
    ) -> httpx.Response:
        return await self.client.patch(
            f"{HABITUDES}/{habitude}",
            json=corps,
            headers=self._en_tetes(personne, cle or str(uuid4())) | _si_la_version(version),
        )

    async def supprime(self, personne: UUID, habitude: object, *, version: int | None) -> httpx.Response:
        return await self.client.delete(
            f"{HABITUDES}/{habitude}", headers=self._en_tetes(personne, None) | _si_la_version(version)
        )

    def nom_et_version(self, habitude: object) -> tuple[Any, ...] | None:
        """Ce que la base garde de l'habitude ; rien quand elle n'existe plus."""
        return self.fabrique.admin.execute(
            "select name, version from public.habit where id = %s", (habitude,)
        ).fetchone()

    def lignes(self, habitude: object) -> list[tuple[Any, ...]]:
        return self.fabrique.admin.execute(
            "select food_id, usual_quantity::int from public.habit_item where habit_id = %s"
            " order by position",
            (habitude,),
        ).fetchall()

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


def _si_la_version(version: int | None) -> dict[str, str]:
    return {} if version is None else {"If-Match": f'"v{version}"'}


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
        "version": 1,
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


# ── Corriger et supprimer ────────────────────────────────────────────────────


async def _enregistree(foyer: Foyer, **remplace: Any) -> str:
    corps = foyer.dessert(**remplace)
    assert (await foyer.enregistre(foyer.sam, corps)).status_code == 201
    return str(corps["id"])


async def test_corriger_le_nom_et_les_lignes_rend_l_habitude_a_jour_et_sa_nouvelle_version(
    foyer: Foyer,
) -> None:
    habitude = await _enregistree(foyer)

    reponse = await foyer.corrige(
        foyer.sam,
        habitude,
        {"name": "  Mon goûter ", "items": [{"food_id": str(foyer.granola), "usual_quantity": 30}]},
        version=1,
    )

    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["etag"] == '"v2"'
    assert reponse.json() == {
        "id": habitude,
        "name": "Mon goûter",
        "items": [
            {
                "food_id": str(foyer.granola),
                "name": "Granola",
                "unit": "g",
                "step": 5,
                "usual_quantity": 30,
                "available": True,
            }
        ],
        "last_used_at": None,
        "version": 2,
    }
    assert (await foyer.liste(foyer.sam)).json()["items"] == [reponse.json()]


async def test_le_nom_seul_garde_les_lignes_telles_qu_enregistrees(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    foyer.fabrique.admin.execute(
        "update public.aliment set unite = 'bol', unite_g = 125 where id = %s", (foyer.fromage_blanc,)
    )

    reponse = await foyer.corrige(foyer.sam, habitude, {"name": "Mon dessert du soir"}, version=1)

    ligne = reponse.json()["items"][0]
    assert (ligne["unit"], ligne["usual_quantity"], ligne["available"]) == ("pot", 2, False)
    assert reponse.json()["version"] == 2


async def test_des_lignes_corrigees_reprennent_l_aliment_tel_qu_il_est(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    foyer.fabrique.admin.execute(
        "update public.aliment set label = 'Skyr', unite = 'bol', unite_g = 125 where id = %s",
        (foyer.fromage_blanc,),
    )

    reponse = await foyer.corrige(
        foyer.sam,
        habitude,
        {"items": [{"food_id": str(foyer.fromage_blanc), "usual_quantity": 1}]},
        version=1,
    )

    [ligne] = reponse.json()["items"]
    assert (ligne["name"], ligne["unit"], ligne["usual_quantity"], ligne["available"]) == (
        "Skyr",
        "bol",
        1,
        True,
    )
    assert reponse.json()["name"] == "Mon dessert"


async def test_un_corps_vide_ou_qui_ne_change_rien_garde_la_version(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    memes_lignes = foyer.dessert()["items"]

    vide = await foyer.corrige(foyer.sam, habitude, {}, version=1)
    identique = await foyer.corrige(
        foyer.sam, habitude, {"name": "Mon dessert", "items": memes_lignes}, version=1
    )
    casse = await foyer.corrige(foyer.sam, habitude, {"name": "MON DESSERT"}, version=1)

    assert (vide.status_code, vide.headers["etag"], vide.json()["version"]) == (200, '"v1"', 1)
    assert (identique.status_code, identique.json()["version"]) == (200, 1)
    # Son propre nom, autrement écrit : un changement, jamais un conflit avec elle-même.
    assert (casse.status_code, casse.json()["name"], casse.json()["version"]) == (200, "MON DESSERT", 2)


async def test_reprendre_l_habitude_pour_un_repas_ne_change_pas_sa_version(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    # L'écriture même de `public.note_un_repas` (0241) quand un repas reprend l'habitude.
    foyer.fabrique.admin.execute(
        "update public.habit set times_used = times_used + 1, last_used_at = now() where id = %s", (habitude,)
    )

    corrigee = await foyer.corrige(foyer.sam, habitude, {"name": "Mon goûter"}, version=1)
    supprimee = await foyer.supprime(foyer.sam, habitude, version=2)

    assert corrigee.status_code == 200, corrigee.text
    assert supprimee.status_code == 204


async def test_une_version_perimee_rend_412_et_l_habitude_a_jour_sans_rien_ecrire(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    a_jour = (await foyer.corrige(foyer.sam, habitude, {"name": "Mon goûter"}, version=1)).json()

    corrigee = await foyer.corrige(foyer.sam, habitude, {"name": "Mon encas"}, version=1)
    supprimee = await foyer.supprime(foyer.sam, habitude, version=1)

    for reponse in (corrigee, supprimee):
        assert (reponse.status_code, reponse.json()["code"]) == (412, "precondition_echouee")
        assert reponse.headers["etag"] == '"v2"'
        assert reponse.json()["current"] == a_jour
    assert foyer.nom_et_version(habitude) == ("Mon goûter", 2)
    assert foyer.lignes(habitude) == [(foyer.fromage_blanc, 2), (foyer.granola, 40)]


@pytest.mark.parametrize("ecriture", ["corrige", "supprime"])
async def test_sans_if_match_rend_428_sans_rien_ecrire(foyer: Foyer, ecriture: str) -> None:
    habitude = await _enregistree(foyer)

    if ecriture == "corrige":
        reponse = await foyer.corrige(foyer.sam, habitude, {"name": "Mon goûter"}, version=None)
    else:
        reponse = await foyer.supprime(foyer.sam, habitude, version=None)

    assert (reponse.status_code, reponse.json()["code"]) == (428, "precondition_requise")
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


@pytest.mark.parametrize("ecriture", ["corrige", "supprime"])
@pytest.mark.parametrize("qui", ["lea", "eve"])
async def test_l_habitude_d_un_autre_rend_le_meme_404_qu_une_inconnue(
    foyer: Foyer, ecriture: str, qui: str
) -> None:
    habitude = await _enregistree(foyer)
    personne = getattr(foyer, qui)

    async def ecrit(cible: object) -> httpx.Response:
        if ecriture == "corrige":
            return await foyer.corrige(personne, cible, {"name": "Le goûter de Léa"}, version=1)
        return await foyer.supprime(personne, cible, version=1)

    d_un_autre, inconnue = await ecrit(habitude), await ecrit(uuid4())

    assert (d_un_autre.status_code, d_un_autre.json()["code"]) == (404, "habitude_introuvable")
    assert du_probleme(d_un_autre) == du_probleme(inconnue)
    assert d_un_autre.json().keys() == inconnue.json().keys()
    assert "dessert" not in d_un_autre.text.casefold()
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


@pytest.mark.parametrize("ecriture", ["corrige", "supprime"])
async def test_sans_foyer_rien_ne_se_corrige_ni_ne_se_supprime(foyer: Foyer, ecriture: str) -> None:
    sans_foyer = foyer.fabrique.compte()

    if ecriture == "corrige":
        reponse = await foyer.corrige(sans_foyer, uuid4(), {"name": "Mon goûter"}, version=1)
    else:
        reponse = await foyer.supprime(sans_foyer, uuid4(), version=1)

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


async def test_un_nom_pris_par_une_autre_de_mes_habitudes_rend_409_avec_elle(foyer: Foyer) -> None:
    gouter = (await foyer.enregistre(foyer.sam, foyer.dessert(name="Goûter"))).json()
    habitude = await _enregistree(foyer)

    reponse = await foyer.corrige(foyer.sam, habitude, {"name": " goûter "}, version=1)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "habitude_existe")
    assert reponse.json()["habit"] == gouter
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


async def test_un_nom_pris_pendant_la_correction_rend_409_avec_l_habitude_qui_l_a_pris(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    gouter = uuid4()

    def enregistre_le_gouter_sans_valider(a: Any) -> None:
        a.execute("set local role authenticated")
        a.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (f'{{"sub": "{foyer.sam}", "role": "authenticated"}}',),
        )
        a.execute(
            "select public.enregistre_une_habitude(%s, 'Goûter', %s, %s)", (gouter, [foyer.granola], [30])
        )

    # `enregistre_une_habitude` ne prend pas le verrou de la personne : la correction bute sur l'index unique.
    with connecte(DSN_API) as a:
        enregistre_le_gouter_sans_valider(a)
        correction = asyncio.create_task(foyer.corrige(foyer.sam, habitude, {"name": "goûter"}, version=1))
        try:
            await attend_un_verrou(foyer.fabrique.admin, "corrige_une_habitude", a.info.backend_pid)
        except BaseException:
            a.rollback()
            await asyncio.gather(correction, return_exceptions=True)
            raise
        a.commit()
        reponse = await correction

    assert (reponse.status_code, reponse.json()["code"]) == (409, "habitude_existe")
    assert reponse.json()["habit"]["id"] == str(gouter)
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


async def test_un_aliment_d_un_autre_foyer_dans_la_correction_est_pointe(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    ailleurs = foyer.aliment("Granola d'Ève", 400, "g", 1, foyer.fabrique.foyer())
    lignes = [
        {"food_id": str(foyer.granola), "usual_quantity": 40},
        {"food_id": str(ailleurs), "usual_quantity": 40},
    ]

    reponse = await foyer.corrige(foyer.sam, habitude, {"items": lignes}, version=1)

    assert pointeurs(reponse) == ["/items/1/food_id"]
    assert "Ève" not in reponse.text
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


async def test_une_quantite_hors_du_domaine_de_l_aliment_est_pointee_dans_la_correction(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)

    reponse = await foyer.corrige(
        foyer.sam, habitude, {"items": [{"food_id": str(foyer.granola), "usual_quantity": 42}]}, version=1
    )

    assert pointeurs(reponse) == ["/items/0/usual_quantity"]
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


async def test_plus_de_10_000_kcal_dans_la_correction_est_pointe_sur_les_lignes(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    huile = foyer.aliment("Huile", 900, "g", 1)

    reponse = await foyer.corrige(
        foyer.sam, habitude, {"items": [{"food_id": str(huile), "usual_quantity": 200}] * 6}, version=1
    )

    assert pointeurs(reponse) == ["/items"]
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


@pytest.mark.parametrize(
    ("corps", "pointeur"),
    [
        ({"name": None}, "/name"),
        ({"name": " "}, "/name"),
        ({"name": "\u0000\u0007"}, "/name"),
        ({"name": "x" * 81}, "/name"),
        ({"items": None}, "/items"),
        ({"items": []}, "/items"),
        ({"items": [{"food_id": str(uuid4()), "usual_quantity": 2}] * 7}, "/items"),
        ({"items": [{"food_id": str(uuid4()), "usual_quantity": 0}]}, "/items/0/usual_quantity"),
        ({"items": [{"food_id": str(uuid4()), "usual_quantity": "2"}]}, "/items/0/usual_quantity"),
        ({"items": [{"food_id": str(uuid4())}]}, "/items/0/usual_quantity"),
        ({"id": str(uuid4())}, "/id"),
        ({"times_used": 3}, "/times_used"),
    ],
    ids=[
        "nom-nul",
        "nom-blanc",
        "nom-de-controle",
        "nom-trop-long",
        "lignes-nulles",
        "sans-ligne",
        "sept-lignes",
        "quantite-nulle",
        "quantite-en-texte",
        "quantite-absente",
        "id",
        "champ-du-serveur",
    ],
)
async def test_une_correction_hors_contrat_rend_422_pointe_sans_rien_ecrire(
    foyer: Foyer, corps: dict[str, Any], pointeur: str
) -> None:
    habitude = await _enregistree(foyer)

    reponse = await foyer.corrige(foyer.sam, habitude, corps, version=1)

    assert pointeur in pointeurs(reponse)
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


async def test_sans_cle_d_idempotence_rien_n_est_corrige(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)

    reponse = await foyer.client.patch(
        f"{HABITUDES}/{habitude}",
        json={"name": "Mon goûter"},
        headers=cookie(foyer.fabrique.session(foyer.sam)) | ECRITURE | {"If-Match": '"v1"'},
    )

    assert (reponse.status_code, reponse.json()["code"]) == (400, "cle_idempotence_manquante")
    assert foyer.nom_et_version(habitude) == ("Mon dessert", 1)


async def test_la_meme_cle_rejoue_la_correction_au_lieu_d_un_412(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)

    premiere = await foyer.corrige(foyer.sam, habitude, {"name": "Mon goûter"}, version=1, cle="appui")
    rejouee = await foyer.corrige(foyer.sam, habitude, {"name": "Mon goûter"}, version=1, cle="appui")

    assert (rejouee.status_code, rejouee.json()) == (200, premiere.json())
    assert foyer.nom_et_version(habitude) == ("Mon goûter", 2)


async def test_deux_corrections_de_la_meme_version_ensemble_n_en_ecrivent_qu_une(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)

    reponses = await asyncio.gather(
        foyer.corrige(foyer.sam, habitude, {"name": "Mon goûter"}, version=1),
        foyer.corrige(foyer.sam, habitude, {"name": "Mon encas"}, version=1),
    )

    assert sorted(r.status_code for r in reponses) == [200, 412]
    gagnante = next(r for r in reponses if r.status_code == 200)
    assert foyer.nom_et_version(habitude) == (gagnante.json()["name"], 2)
    assert next(r for r in reponses if r.status_code == 412).json()["current"] == gagnante.json()


async def test_une_habitude_supprimee_ne_se_lit_plus_et_ne_se_supprime_pas_deux_fois(foyer: Foyer) -> None:
    habitude = await _enregistree(foyer)
    gardee = await _enregistree(foyer, name="Goûter")
    chez_lea = (await foyer.enregistre(foyer.lea, foyer.dessert())).json()["id"]

    reponse = await foyer.supprime(foyer.sam, habitude, version=1)
    encore = await foyer.supprime(foyer.sam, habitude, version=1)

    assert (reponse.status_code, reponse.content) == (204, b"")
    assert (foyer.nom_et_version(habitude), foyer.lignes(habitude)) == (None, [])
    assert [h["id"] for h in (await foyer.liste(foyer.sam)).json()["items"]] == [gardee]
    assert [h["id"] for h in (await foyer.liste(foyer.lea)).json()["items"]] == [chez_lea]
    assert (encore.status_code, encore.json()["code"]) == (404, "habitude_introuvable")
