"""`/api/v1/me/remembered` et `/api/v1/me/forgettings` de bout en bout (G10a, R5) : lire, oublier, annuler.

L'heure de l'oubli est celle de la base : « 9 s » et « 11 s » reculent son instantané. Données inventées.
"""

from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _fabrique import Fabrique, Personne, SessionDeTest
from _retenu import Admin, Aliments, durees, fait, habitude, magasin, pese, produit
from _suppression import en_tant_que, nombre, seme_foyer
from psycopg import sql

from popote_api.infra.db import Base
from popote_api.schemas.remembered import SCOPE_BY_GENRE

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
RETENU = "/api/v1/me/remembered"
OUBLIS = "/api/v1/me/forgettings"
DE_MOI = f"{OUBLIS}/about-me"


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique, sam: Personne) -> Personne:
    return fabrique.personne(sam.foyer_id)


@pytest.fixture
def aliment(fabrique: Fabrique) -> Iterator[Callable[[str], UUID]]:
    aliments = Aliments(fabrique.admin)
    yield aliments
    aliments.retire()


def cle() -> dict[str, str]:
    return {"Idempotency-Key": f'"{uuid4()}"'}


async def lis(
    client: httpx.AsyncClient, session: SessionDeTest, genre: str | None = None, **page: Any
) -> Any:
    reponse = await client.get(
        RETENU if genre is None else f"{RETENU}/{genre}", headers=cookie(session), params=page
    )
    assert reponse.status_code == 200, reponse.text
    return reponse.json()


async def oublie(
    client: httpx.AsyncClient,
    session: SessionDeTest,
    genre: str,
    item: UUID | None,
    *,
    oubli: UUID | None = None,
    idempotence: dict[str, str] | None = None,
) -> httpx.Response:
    corps = {"id": str(oubli or uuid4()), "genre": genre, "item_id": None if item is None else str(item)}
    return await client.post(OUBLIS, json=corps, headers=cookie(session) | ECRITURE | (idempotence or cle()))


async def oublie_tout_de_moi(
    client: httpx.AsyncClient,
    session: SessionDeTest,
    *,
    oubli: UUID | None = None,
    idempotence: dict[str, str] | None = None,
) -> httpx.Response:
    return await client.post(
        DE_MOI,
        json={"id": str(oubli or uuid4())},
        headers=cookie(session) | ECRITURE | (idempotence or cle()),
    )


async def annule(client: httpx.AsyncClient, session: SessionDeTest, oubli: UUID | str) -> httpx.Response:
    return await client.delete(f"{OUBLIS}/{oubli}", headers=cookie(session) | ECRITURE)


def recule(admin: Admin, oubli: UUID | str, secondes: int) -> None:
    """L'oubli a eu lieu `secondes` plus tôt, à l'horloge de la base."""
    admin.execute(
        "update private.retenu_oubli set created_at = created_at - make_interval(secs => %s) where id = %s",
        (secondes, oubli),
    )


def refus(reponse: httpx.Response) -> tuple[int, str]:
    return reponse.status_code, reponse.json()["code"]


# ── Lire ────────────────────────────────────────────────────────────────────


async def test_le_resume_compte_ce_que_le_foyer_a_appris(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    session = fabrique.session(sam.id)
    assert await lis(client, session) == {"total": 0, "genres": []}
    pese(fabrique.admin, sam.foyer_id, aliment("Yaourt nature"), "pot", 125)
    durees(fabrique.admin, sam.foyer_id, 3)
    magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais", "Épicerie")
    reponse = await client.get(RETENU, headers=cookie(session))
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.json() == {
        "total": 3,
        "genres": [
            {"genre": "unit_weight", "scope": "household", "count": 1, "can_forget_all": False},
            {"genre": "step_duration", "scope": "household", "count": 1, "can_forget_all": True},
            {"genre": "aisle_order", "scope": "household", "count": 1, "can_forget_all": True},
        ],
    }
    deja_vu = await client.get(RETENU, headers=cookie(session) | {"If-None-Match": reponse.headers["etag"]})
    assert deja_vu.status_code == 304


async def test_chaque_genre_rend_ce_que_le_front_affiche(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    session = fabrique.session(sam.id)
    yaourt = aliment("<b>Yaourt</b> nature")
    pese(fabrique.admin, sam.foyer_id, yaourt, "pot", 125)
    durees(fabrique.admin, sam.foyer_id, 3)
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais", "Épicerie")
    poids = await lis(client, session, "unit_weight")
    assert poids["next_cursor"] is None
    (pot,) = poids["items"]
    assert pot == {
        "id": pot["id"],
        "genre": "unit_weight",
        "scope": "household",
        "food_id": str(yaourt),
        "food_name": "<b>Yaourt</b> nature",
        "unit": "pot",
        "grams": 125,
        "kind": "container",
        "in_use": False,
    }
    (ligne,) = (await lis(client, session, "step_duration"))["items"]
    assert ligne == {"id": ligne["id"], "genre": "step_duration", "scope": "household", "observations": 3}
    assert (await lis(client, session, "aisle_order"))["items"] == [
        {
            "id": str(marche),
            "genre": "aisle_order",
            "scope": "household",
            "store_name": "Le marché",
            "aisles": ["Frais", "Épicerie"],
        }
    ]


async def test_l_aliment_d_un_mot_rend_ce_que_le_front_affiche(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    creme = aliment("Crème liquide 30 %")
    fabrique.admin.execute(
        "insert into public.household_term_food (household_id, term, word, food_id)"
        " values (%s, 'creme', 'Crème', %s)",
        (sam.foyer_id, creme),
    )

    (mot,) = (await lis(client, fabrique.session(sam.id), "ingredient_word"))["items"]

    assert mot == {
        "id": mot["id"],
        "genre": "ingredient_word",
        "scope": "household",
        "term": "creme",
        "word": "Crème",
        "food_id": str(creme),
        "food_name": "Crème liquide 30 %",
    }


async def test_une_page_vide_a_son_etag(client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne) -> None:
    session = fabrique.session(sam.id)
    reponse = await client.get(f"{RETENU}/aisle_order", headers=cookie(session))
    assert reponse.json() == {"items": [], "next_cursor": None}
    deja_vue = await client.get(
        f"{RETENU}/aisle_order", headers=cookie(session) | {"If-None-Match": reponse.headers["etag"]}
    )
    assert deja_vue.status_code == 304


async def test_la_page_suit_son_curseur_sans_doublon_ni_trou(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    session = fabrique.session(sam.id)
    for nom in ("Ail", "Banane", "Céleri"):
        pese(fabrique.admin, sam.foyer_id, aliment(nom), "pièce", 50)
    premiere = await lis(client, session, "unit_weight", limit=2)
    assert [i["food_name"] for i in premiere["items"]] == ["Ail", "Banane"]
    suite = await lis(client, session, "unit_weight", limit=2, cursor=premiere["next_cursor"])
    assert ([i["food_name"] for i in suite["items"]], suite["next_cursor"]) == (["Céleri"], None)


async def test_un_curseur_altere_ou_d_un_autre_genre_est_refuse(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    for nom in ("Le marché", "La halle"):
        magasin(fabrique.admin, sam.foyer_id, nom, "Frais")
    curseur = (await lis(client, session, "aisle_order", limit=1))["next_cursor"]
    for genre, essai in (("unit_weight", curseur), ("aisle_order", curseur[:-2]), ("aisle_order", "abc")):
        reponse = await client.get(f"{RETENU}/{genre}", headers=cookie(session), params={"cursor": essai})
        assert refus(reponse) == (400, "curseur_invalide")


@pytest.mark.parametrize("limite", [0, 101])
async def test_une_limite_hors_bornes_est_refusee(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, limite: int
) -> None:
    reponse = await client.get(
        f"{RETENU}/aisle_order", headers=cookie(fabrique.session(sam.id)), params={"limit": limite}
    )
    assert reponse.status_code == 422


async def test_un_genre_inconnu_est_introuvable(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    assert refus(await client.get(f"{RETENU}/pantry_level", headers=cookie(session))) == (
        404,
        "genre_inconnu",
    )
    assert refus(await oublie(client, session, "pantry_level", None)) == (404, "genre_inconnu")
    assert (await client.get(f"{RETENU}/Fact", headers=cookie(session))).status_code == 422


@pytest.mark.serie(
    "déclare un genre pour toute la base : un résumé lu en même temps appellerait ses fonctions retirées"
)
async def test_un_genre_que_l_api_ne_sait_pas_decrire_reste_hors_de_vue(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    """Une migration peut déclarer un genre avant que l'API ne sache le décrire : ni 500, ni ligne vide."""
    magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    foyer = sql.Literal(str(sam.foyer_id))
    fonctions = [
        sql.SQL(
            "create function private.retenu_lit_en_avance(uuid, uuid, text, integer)"
            " returns table (id uuid, sort_key text, item jsonb) language sql"
            " as $$ select gen_random_uuid(), 'a', '{{}}'::jsonb where $2 = {foyer}::uuid $$"
        ).format(foyer=foyer),
        sql.SQL(
            "create function private.retenu_oublie_en_avance(uuid, uuid, uuid) returns jsonb language sql"
            " as $$ select '[{}]'::jsonb $$"
        ),
        sql.SQL(
            "create function private.retenu_restaure_en_avance(uuid, uuid, jsonb) returns text language sql"
            " as $$ select 'ok' $$"
        ),
    ]
    try:
        for fonction in fonctions:
            fabrique.admin.execute(fonction)
        fabrique.admin.execute("select private.declare_un_genre_retenu('en_avance', true, 99)")
        session = fabrique.session(sam.id)
        assert await lis(client, session) == {
            "total": 1,
            "genres": [{"genre": "aisle_order", "scope": "household", "count": 1, "can_forget_all": True}],
        }
        assert refus(await client.get(f"{RETENU}/en_avance", headers=cookie(session))) == (
            404,
            "genre_inconnu",
        )
        assert refus(await oublie(client, session, "en_avance", None)) == (404, "genre_inconnu")
    finally:
        fabrique.admin.execute("delete from private.retenu_genre where genre = 'en_avance'")
        for nom in ("lit", "oublie", "restaure"):
            fabrique.admin.execute(
                sql.SQL("drop function if exists private.{}").format(
                    sql.Identifier(f"retenu_{nom}_en_avance")
                )
            )


# ── Oublier, puis annuler ───────────────────────────────────────────────────


async def test_un_pot_oublie_puis_annule_a_neuf_secondes_revient(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    """Critère 12 : « Un pot, c'est 125 g » retiré, puis « Annuler »."""
    session = fabrique.session(sam.id)
    pese(fabrique.admin, sam.foyer_id, aliment("Yaourt nature"), "pot", 125)
    (pot,) = (await lis(client, session, "unit_weight"))["items"]
    oubli = uuid4()
    reponse = await oublie(client, session, "unit_weight", pot["id"], oubli=oubli)
    assert reponse.status_code == 201, reponse.text
    assert reponse.headers["location"] == f"{OUBLIS}/{oubli}"
    assert reponse.json() == {"id": str(oubli), "count": 1, "undo_until": reponse.json()["undo_until"]}
    assert await lis(client, session) == {"total": 0, "genres": []}
    recule(fabrique.admin, oubli, 9)
    annulation = await annule(client, session, oubli)
    assert (annulation.status_code, annulation.content) == (204, b"")
    assert (await annule(client, session, oubli)).status_code == 204
    assert (await lis(client, session, "unit_weight"))["items"] == [pot]


async def test_annuler_a_onze_secondes_est_trop_tard(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    session = fabrique.session(sam.id)
    pese(fabrique.admin, sam.foyer_id, aliment("Yaourt nature"), "pot", 125)
    (pot,) = (await lis(client, session, "unit_weight"))["items"]
    oubli = uuid4()
    await oublie(client, session, "unit_weight", pot["id"], oubli=oubli)
    recule(fabrique.admin, oubli, 11)
    assert refus(await annule(client, session, oubli)) == (409, "annulation_expiree")
    assert (await lis(client, session, "unit_weight"))["items"] == []


async def test_un_double_appui_n_oublie_qu_une_fois(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    oubli, idempotence = uuid4(), cle()
    premiere = await oublie(client, session, "aisle_order", marche, oubli=oubli, idempotence=idempotence)
    rejeu = await oublie(client, session, "aisle_order", marche, oubli=oubli, idempotence=idempotence)
    # Une autre clé, le même identifiant : la base reconnaît l'oubli.
    reessai = await oublie(client, session, "aisle_order", marche, oubli=oubli)
    assert premiere.status_code == rejeu.status_code == reessai.status_code == 201
    assert premiere.json() == rejeu.json() == reessai.json()
    assert (
        nombre(fabrique.admin, "select count(*) from private.retenu_oubli where person_id = %s", sam.id) == 1
    )


async def test_un_rejeu_tardif_rend_la_reponse_gardee(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    """Passé les 15 s de l'instantané, la base a oublié l'oubli : seule la clé reconnaît le rejeu."""
    session = fabrique.session(sam.id)
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    oubli, idempotence = uuid4(), cle()
    premiere = await oublie(client, session, "aisle_order", marche, oubli=oubli, idempotence=idempotence)
    recule(fabrique.admin, oubli, 16)
    await lis(client, session)  # chaque appel de la personne purge ses instantanés
    rejeu = await oublie(client, session, "aisle_order", marche, oubli=oubli, idempotence=idempotence)
    assert (rejeu.status_code, rejeu.json()) == (201, premiere.json())
    reessai = await oublie(client, session, "aisle_order", marche, oubli=oubli)
    assert refus(reessai) == (404, "element_introuvable")


async def test_tout_oublier_d_un_genre_qui_le_permet(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    session = fabrique.session(sam.id)
    for nom in ("Le marché", "La halle"):
        magasin(fabrique.admin, sam.foyer_id, nom, "Frais")
    pese(fabrique.admin, sam.foyer_id, aliment("Yaourt nature"), "pot", 125)
    tout = await oublie(client, session, "aisle_order", None)
    assert (tout.status_code, tout.json()["count"]) == (201, 2)
    assert refus(await oublie(client, session, "unit_weight", None)) == (422, "oubli_total_impossible")
    assert (await lis(client, session))["genres"] == [
        {"genre": "unit_weight", "scope": "household", "count": 1, "can_forget_all": False}
    ]


@pytest.mark.parametrize(
    "corps",
    [
        {"id": str(uuid4()), "genre": "aisle_order"},
        {"id": str(uuid4()), "genre": "aisle_order", "item_id": None, "household_id": str(uuid4())},
        {"genre": "aisle_order", "item_id": None},
        {"id": "pas-un-uuid", "genre": "aisle_order", "item_id": None},
    ],
    ids=["sans item_id", "champ en trop", "sans id", "id illisible"],
)
async def test_le_corps_dit_exactement_ce_qu_il_oublie(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, corps: dict[str, Any]
) -> None:
    magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    reponse = await client.post(
        OUBLIS, json=corps, headers=cookie(fabrique.session(sam.id)) | ECRITURE | cle()
    )
    assert reponse.status_code == 422
    assert (
        nombre(fabrique.admin, "select count(*) from private.retenu_oubli where person_id = %s", sam.id) == 0
    )


async def test_oublier_exige_une_cle_d_idempotence(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    corps = {"id": str(uuid4()), "genre": "aisle_order", "item_id": None}
    reponse = await client.post(OUBLIS, json=corps, headers=cookie(fabrique.session(sam.id)) | ECRITURE)
    assert refus(reponse) == (400, "cle_idempotence_manquante")


async def test_une_chose_introuvable_rend_404(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    reponse = await oublie(client, fabrique.session(sam.id), "aisle_order", uuid4())
    assert refus(reponse) == (404, "element_introuvable")


async def test_l_identifiant_d_un_autre_oubli_est_refuse(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    halle = magasin(fabrique.admin, sam.foyer_id, "La halle", "Frais")
    oubli = uuid4()
    await oublie(client, fabrique.session(sam.id), "aisle_order", marche, oubli=oubli)
    reponse = await oublie(client, fabrique.session(lea.id), "aisle_order", halle, oubli=oubli)
    assert refus(reponse) == (409, "identifiant_pris")
    assert len((await lis(client, fabrique.session(lea.id), "aisle_order"))["items"]) == 1


async def test_lea_n_annule_pas_l_oubli_de_sam(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    oubli = uuid4()
    await oublie(client, fabrique.session(sam.id), "aisle_order", marche, oubli=oubli)
    for essai in (oubli, uuid4()):
        assert refus(await annule(client, fabrique.session(lea.id), essai)) == (404, "oubli_introuvable")
    assert (await annule(client, fabrique.session(sam.id), "pas-un-uuid")).status_code == 422
    assert (await lis(client, fabrique.session(lea.id), "aisle_order"))["items"] == []


async def test_annuler_ce_qui_a_ete_reappris_ne_l_ecrase_pas(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    session = fabrique.session(sam.id)
    yaourt = aliment("Yaourt nature")
    pese(fabrique.admin, sam.foyer_id, yaourt, "pot", 125)
    (pot,) = (await lis(client, session, "unit_weight"))["items"]
    oubli = uuid4()
    await oublie(client, session, "unit_weight", pot["id"], oubli=oubli)
    pese(fabrique.admin, sam.foyer_id, yaourt, "pot", 130)
    assert refus(await annule(client, session, oubli)) == (409, "deja_reappris")
    assert [i["grams"] for i in (await lis(client, session, "unit_weight"))["items"]] == [130]


async def test_annuler_l_oubli_d_un_magasin_supprime_ne_remet_rien(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    oubli = uuid4()
    await oublie(client, session, "aisle_order", marche, oubli=oubli)
    fabrique.admin.execute("delete from public.store where id = %s", (marche,))
    assert refus(await annule(client, session, oubli)) == (409, "source_disparue")


async def test_lea_partie_n_a_plus_rien_de_retenu(client: httpx.AsyncClient, fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    marche = magasin(fabrique.admin, graine.foyer_id, "Le marché", "Frais")
    with connecte(DSN_API) as depart:
        en_tant_que(depart, graine.b.id)
        depart.execute("select public.quitte_le_foyer()")
        depart.commit()
    session = fabrique.session(graine.b.id)
    for reponse in (
        await client.get(RETENU, headers=cookie(session)),
        await client.get(f"{RETENU}/aisle_order", headers=cookie(session)),
        await oublie(client, session, "aisle_order", marche),
        await annule(client, session, uuid4()),
        await oublie_tout_de_moi(client, session),
    ):
        assert refus(reponse) == (403, "aucun_foyer")


# ── De toi : les faits et les habitudes de la personne (G9b) ────────────────


async def test_le_resume_dit_a_qui_chaque_genre_a_ete_appris(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    fait(fabrique.admin, sam.foyer_id, None, "materiel", valeur="four")
    fait(fabrique.admin, sam.foyer_id, sam.id, "rythme", valeur="cuisine_le_week_end")
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon goûter")
    fait(fabrique.admin, sam.foyer_id, lea.id, "materiel", valeur="mixeur")
    habitude(fabrique.admin, sam.foyer_id, lea.id, "Son goûter")
    assert await lis(client, fabrique.session(sam.id)) == {
        "total": 3,
        "genres": [
            {"genre": "household_fact", "scope": "household", "count": 1, "can_forget_all": False},
            {"genre": "fact", "scope": "person", "count": 1, "can_forget_all": True},
            {"genre": "habit", "scope": "person", "count": 1, "can_forget_all": True},
        ],
    }


async def test_un_fait_et_une_habitude_rendent_ce_que_le_front_affiche(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    session = fabrique.session(sam.id)
    champignon = aliment("<b>Champignon</b> de Paris")
    gout = fait(fabrique.admin, sam.foyer_id, sam.id, "n_aime_pas", aliment=champignon)
    four = fait(fabrique.admin, sam.foyer_id, None, "materiel", valeur="micro_ondes")
    yaourt = produit(fabrique.admin, sam.foyer_id, "Yaourt nature")
    gouter = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon goûter", yaourt, None)
    (item,) = (await lis(client, session, "fact"))["items"]
    assert item == {
        "id": str(gout),
        "genre": "fact",
        "scope": "person",
        "version": 1,
        "category": "n_aime_pas",
        "food_id": str(champignon),
        "value": None,
        "label": "N'aime pas : <b>Champignon</b> de Paris",
        "review_at": item["review_at"],
    }
    (item,) = (await lis(client, session, "household_fact"))["items"]
    assert (item["id"], item["scope"], item["label"]) == (str(four), "household", "Matériel : micro-ondes")
    assert (await lis(client, session, "habit"))["items"] == [
        {
            "id": str(gouter),
            "genre": "habit",
            "scope": "person",
            "version": 1,
            "name": "Mon goûter",
            "foods": ["Produit 1", "Produit 2"],
        }
    ]


async def test_lea_ne_voit_ni_n_oublie_ce_que_popote_sait_de_sam(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    gout = fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="four")
    gouter = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon goûter")
    session = fabrique.session(lea.id)
    for genre, item in (("fact", gout), ("habit", gouter)):
        assert (await lis(client, session, genre))["items"] == []
        assert refus(await oublie(client, session, genre, item)) == (404, "element_introuvable")
    assert (await oublie_tout_de_moi(client, session)).json()["count"] == 0
    assert [g["count"] for g in (await lis(client, fabrique.session(sam.id)))["genres"]] == [1, 1]


async def test_tout_oublier_de_moi_puis_annuler_remet_tout(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    """Critère 47 : « Tout oublier de moi » efface d'un coup les faits de Sam et ses habitudes."""
    session = fabrique.session(sam.id)
    fait(fabrique.admin, sam.foyer_id, None, "materiel", valeur="four")
    fait(fabrique.admin, sam.foyer_id, sam.id, "rythme", valeur="cuisine_le_week_end")
    fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="mixeur")
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon goûter")
    avant = await lis(client, session)
    oubli = uuid4()
    reponse = await oublie_tout_de_moi(client, session, oubli=oubli)
    assert reponse.status_code == 201, reponse.text
    assert reponse.headers["location"] == f"{OUBLIS}/{oubli}"
    assert reponse.json() == {"id": str(oubli), "count": 3, "undo_until": reponse.json()["undo_until"]}
    assert [g["genre"] for g in (await lis(client, session))["genres"]] == ["household_fact"]
    assert (await annule(client, session, oubli)).status_code == 204
    assert await lis(client, session) == avant


async def test_un_double_appui_sur_tout_oublier_de_moi_n_oublie_qu_une_fois(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon goûter")
    oubli, idempotence = uuid4(), cle()
    premier = await oublie_tout_de_moi(client, session, oubli=oubli, idempotence=idempotence)
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dîner")
    second = await oublie_tout_de_moi(client, session, oubli=oubli, idempotence=idempotence)
    assert (premier.status_code, second.status_code) == (201, 201)
    assert second.json() == premier.json() == {**premier.json(), "count": 1}
    assert [i["name"] for i in (await lis(client, session, "habit"))["items"]] == ["Mon dîner"]


async def test_tout_oublier_de_moi_refuse_l_identifiant_d_un_autre_oubli(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne
) -> None:
    session = fabrique.session(sam.id)
    marche = magasin(fabrique.admin, sam.foyer_id, "Le marché", "Frais")
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon goûter")
    oubli = uuid4()
    assert (await oublie(client, session, "aisle_order", marche, oubli=oubli)).status_code == 201
    assert refus(await oublie_tout_de_moi(client, session, oubli=oubli)) == (409, "identifiant_pris")
    assert len((await lis(client, session, "habit"))["items"]) == 1


@pytest.mark.parametrize(
    ("corps", "idempotence"),
    [
        ({"id": str(uuid4()), "genre": "fact"}, True),
        ({}, True),
        ({"id": str(uuid4())}, False),
    ],
    ids=["champ en trop", "sans id", "sans cle"],
)
async def test_tout_oublier_de_moi_exige_un_corps_exact_et_une_cle(
    client: httpx.AsyncClient, fabrique: Fabrique, sam: Personne, corps: dict[str, Any], idempotence: bool
) -> None:
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon goûter")
    reponse = await client.post(
        DE_MOI,
        json=corps,
        headers=cookie(fabrique.session(sam.id)) | ECRITURE | (cle() if idempotence else {}),
    )
    assert reponse.status_code == (422 if idempotence else 400)
    assert (
        nombre(fabrique.admin, "select count(*) from private.retenu_oubli where person_id = %s", sam.id) == 0
    )


def test_l_api_dit_la_portee_que_la_base_declare(fabrique: Fabrique) -> None:
    portees = fabrique.admin.execute("select genre, portee from private.retenu_genre").fetchall()
    assert {genre: {"foyer": "household", "personne": "person"}[portee] for genre, portee in portees} == (
        SCOPE_BY_GENRE
    )
