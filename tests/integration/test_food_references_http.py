"""`GET /api/v1/food-references` de bout en bout : accents, préfixes, ordre, bornes, cache. Données inventées.

Chaque test pose ses aliments sous un mot inventé de consonnes seules (ni s, ni t, ni x, ni z) : le
radicaliseur français le laisse tel quel, et la recherche ne trouve que les lignes du test. Un nom réel tapé
avec lui trouve aussi le référentiel, après les lignes du test, qui ont tous les mots.
"""

import secrets
from collections.abc import Callable, Iterator
from uuid import UUID

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

URL = "/api/v1/food-references"

Aliments = Callable[..., list[UUID]]


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def mot() -> str:
    return "".join(secrets.choice("bcdfghjklmnpqrvw") for _ in range(12))


@pytest.fixture
def aliments(fabrique: Fabrique) -> Iterator[Aliments]:
    poses: list[UUID] = []

    def pose(*noms: str) -> list[UUID]:
        ids = []
        for nom in noms:
            ligne = fabrique.admin.execute(
                "insert into public.food (source, source_code, name) values ('off', %s, %s) returning id",
                (f"test-{secrets.token_hex(8)}", nom),
            ).fetchone()
            assert ligne is not None
            ids.append(ligne[0])
        poses.extend(ids)
        return ids

    yield pose
    fabrique.admin.execute("delete from public.food where id = any(%s)", (poses,))


@pytest.fixture
def entetes(fabrique: Fabrique) -> dict[str, str]:
    return cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))


async def _noms(
    application: httpx.AsyncClient, entetes: dict[str, str], **parametres: str | int
) -> list[str]:
    reponse = await application.get(URL, params=parametres, headers=entetes)
    assert reponse.status_code == 200, reponse.text
    return [aliment["name"] for aliment in reponse.json()["items"]]


async def test_les_accents_et_la_casse_ne_comptent_ni_dans_le_nom_ni_dans_la_recherche(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    # Le mot seul, plus court, passerait d'abord si un mot accentué n'était pas trouvé.
    aliments(f"Crème fraîche {mot}", f"PATES {mot}", mot)
    assert (await _noms(application, entetes, q=f"creme FRAICHE {mot}"))[0] == f"Crème fraîche {mot}"
    assert (await _noms(application, entetes, q=f"pâtes {mot}"))[0] == f"PATES {mot}"


async def test_une_ligature_tapee_trouve_le_nom_ecrit_en_deux_lettres(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    aliments(f"Oeuf dur {mot}", f"Boeuf {mot}", mot)
    assert (await _noms(application, entetes, q=f"Œuf {mot}"))[0] == f"Oeuf dur {mot}"
    assert (await _noms(application, entetes, q=f"bœuf {mot}"))[0] == f"Boeuf {mot}"


async def test_chaque_mot_tape_est_un_debut_de_mot(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    aliments(f"{mot}ette crue", f"{mot}e", "Concombre")
    assert await _noms(application, entetes, q=mot) == [f"{mot}e", f"{mot}ette crue"]


async def test_les_noms_qui_ont_le_plus_de_mots_tapes_passent_d_abord(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    # « fromage râpé » ne trouvait que le seul nom qui avait les deux mots. Aucun de ces noms n'est assez
    # proche de la recherche pour que la lecture d'une ligne le rattache sans demander.
    second, third, fourth = mot[::-1], mot[1:] + mot[0], mot[2:] + mot[:2]
    aliments(f"Spécialité {mot} ou {second} {third}", f"{second} {third} {fourth}", mot)
    assert await _noms(application, entetes, q=f"{mot} {second} {third}") == [
        f"Spécialité {mot} ou {second} {third}",
        f"{second} {third} {fourth}",
        mot,
    ]


async def test_un_nom_qui_commence_par_le_mot_entier_passe_avant_un_debut_de_mot(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    # « lait » rendait « Laitue, crue » avant « Lait écrémé, UHT », plus long.
    aliments(f"{mot}ue, crue", f"{mot} écrémé, UHT", f"{mot}, entier")
    assert await _noms(application, entetes, q=mot) == [
        f"{mot}, entier",
        f"{mot} écrémé, UHT",
        f"{mot}ue, crue",
    ]


async def test_le_nom_qui_commence_par_la_recherche_passe_d_abord_puis_le_plus_court(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    aliments(f"Riz au {mot}", f"{mot} demi-écrémé", f"{mot}", f"{mot} entier")
    assert await _noms(application, entetes, q=mot) == [
        mot,
        f"{mot} entier",
        f"{mot} demi-écrémé",
        f"Riz au {mot}",
    ]


async def test_a_longueur_egale_l_ordre_est_celui_du_nom(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    aliments(f"{mot} c", f"{mot} a", f"{mot} b")
    assert await _noms(application, entetes, q=mot) == [f"{mot} a", f"{mot} b", f"{mot} c"]


async def test_vingt_aliments_au_plus_et_limit_les_reduit(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    aliments(*(f"{mot} {numero:02d}" for numero in range(21)))
    assert await _noms(application, entetes, q=mot) == [f"{mot} {numero:02d}" for numero in range(20)]
    assert await _noms(application, entetes, q=mot, limit=3) == [f"{mot} 00", f"{mot} 01", f"{mot} 02"]


async def test_un_aliment_rend_son_identifiant_et_son_nom(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    [aliment_id] = aliments(f"Poireau {mot}")
    reponse = await application.get(URL, params={"q": mot}, headers=entetes)
    assert reponse.json() == {"items": [{"id": str(aliment_id), "name": f"Poireau {mot}"}]}


# Le référentiel semé (`npm run seed`) : les mots de tous les jours de l'essai du 14/12 (#1198).
@pytest.mark.parametrize(
    ("q", "en_tete"),
    [
        ("crème fraîche", "Crème de lait"),
        ("crème liquide", "Crème de lait"),
        ("crème", "Crème de lait"),
        ("farine", "Farine de blé"),
        ("oeufs", "Oeuf, cru"),
        # Vérification finale du 18/12 : la tomate crue passait devant le concentré, sûre.
        ("concentré de tomate", "Tomate, concentré"),
        ("pâte de tomates", "Tomate, concentré"),
        # La forme tapée choisit l'aliment comme dans une ligne de recette.
        ("tomate concentrée", "Tomate, concentré"),
        ("pois chiches cuits", "Pois chiche, bouilli"),
        ("thon en boîte", "Thon, au naturel"),
    ],
)
async def test_un_mot_de_tous_les_jours_trouve_d_abord_l_aliment_que_la_ligne_reconnaitrait(
    application: httpx.AsyncClient, entetes: dict[str, str], q: str, en_tete: str
) -> None:
    noms = await _noms(application, entetes, q=q)
    assert noms[0].startswith(en_tete), noms
    assert len(set(noms)) == len(noms) <= 20


async def test_limit_compte_aussi_les_aliments_reconnus(
    application: httpx.AsyncClient, entetes: dict[str, str]
) -> None:
    assert await _noms(application, entetes, q="oeufs", limit=1) == ["Oeuf, cru"]


async def test_un_aliment_retire_ou_renomme_ne_se_trouve_plus(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, fabrique: Fabrique, mot: str
) -> None:
    [retire, renomme] = aliments(mot, f"{mot}e")
    assert await _noms(application, entetes, q=mot) == [mot, f"{mot}e"]
    fabrique.admin.execute("delete from public.food where id = %s", (retire,))
    fabrique.admin.execute("update public.food set name = %s where id = %s", (f"{mot}ette", renomme))
    assert await _noms(application, entetes, q=mot) == [f"{mot}ette"]


@pytest.mark.parametrize(
    "parametres",
    [{}, {"q": "a"}, {"q": "a" * 81}, {"q": "lait", "limit": 0}, {"q": "lait", "limit": 21}],
    ids=["sans-q", "q-trop-court", "q-trop-long", "limit-nul", "limit-au-dela-de-20"],
)
async def test_une_recherche_hors_bornes_est_refusee(
    application: httpx.AsyncClient, entetes: dict[str, str], parametres: dict[str, str | int]
) -> None:
    reponse = await application.get(URL, params=parametres, headers=entetes)
    assert reponse.status_code == 422


@pytest.mark.parametrize("q", ["de la", "  ", "!&|", "a\\'b:* & !(", "http://ex.fr/a'b\\c"])
async def test_une_recherche_ne_se_lit_jamais_comme_une_requete(
    application: httpx.AsyncClient, entetes: dict[str, str], q: str
) -> None:
    reponse = await application.get(URL, params={"q": q}, headers=entetes)
    assert reponse.status_code == 200, reponse.text


async def test_des_mots_vides_seuls_ne_trouvent_rien(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments
) -> None:
    aliments("De la")
    assert await _noms(application, entetes, q="de la") == []


async def test_une_apostrophe_dans_un_mot_se_cherche_telle_quelle(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    # Une adresse est l'un des rares textes dont le mot garde son apostrophe (`ex.fr/…'q`).
    aliments(f"http://ex.fr/{mot}'q", mot)
    assert await _noms(application, entetes, q=f"http://ex.fr/{mot}'q") == [f"http://ex.fr/{mot}'q"]


async def test_la_reponse_se_garde_une_heure_et_se_relit_en_304(
    application: httpx.AsyncClient, entetes: dict[str, str], aliments: Aliments, mot: str
) -> None:
    aliments(f"Navet {mot}")
    premiere = await application.get(URL, params={"q": mot}, headers=entetes)
    assert premiere.headers["cache-control"] == "private, max-age=3600"
    etag = premiere.headers["etag"]
    seconde = await application.get(URL, params={"q": mot}, headers={**entetes, "If-None-Match": etag})
    assert (seconde.status_code, seconde.headers["etag"], seconde.content) == (304, etag, b"")
    assert seconde.headers["cache-control"] == "private, max-age=3600"
