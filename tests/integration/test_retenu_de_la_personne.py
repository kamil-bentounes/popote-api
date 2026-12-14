"""« Ce que j'ai retenu », en base (0540, G9b) : les faits de l'assistant et les habitudes, et « Tout oublier
de moi ».

Un fait `moi` et une habitude sont à la personne : l'autre membre ne les lit ni ne les oublie. Un fait du
foyer se lit et s'oublie par les deux. « Tout oublier de moi » oublie d'un coup tous les genres de la
personne, et s'annule d'un coup, tout ou rien. Données inventées.
"""

import asyncio
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _course import course
from _fabrique import Fabrique, Personne
from _retenu import (
    FENETRE,
    Admin,
    Aliments,
    annule,
    fait,
    habitude,
    lignes,
    maintenant,
    oublie,
    oublie_tout_de_moi,
    page,
    produit,
    resume,
)
from _suppression import en_tant_que, nombre
from psycopg import errors

pytestmark = pytest.mark.integration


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


def faits_de(admin: Admin, personne: UUID) -> list[Any]:
    return lignes(admin, "ia_fait", personne, colonne="person_id")


def habitudes_de(admin: Admin, personne: UUID) -> list[Any]:
    """Les habitudes de la personne, chacune avec ses lignes, pour les comparer avant et après."""
    return [
        ligne[0]
        for ligne in admin.execute(
            "select to_jsonb(h) || jsonb_build_object('items', (select jsonb_agg(to_jsonb(i)"
            " order by i.position) from public.habit_item i where i.habit_id = h.id))"
            " from public.habit h where h.person_id = %s order by h.id",
            (personne,),
        ).fetchall()
    ]


def ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["id"] for item in items]


# ── Lire ────────────────────────────────────────────────────────────────────


def test_le_resume_range_les_faits_du_foyer_puis_ce_qui_est_a_chacun(
    fabrique: Fabrique, sam: Personne, lea: Personne, aliment: Callable[[str], UUID]
) -> None:
    fait(fabrique.admin, sam.foyer_id, None, "materiel", valeur="four")
    fait(fabrique.admin, sam.foyer_id, sam.id, "n_aime_pas", aliment=aliment("Champignon de Paris"))
    fait(fabrique.admin, sam.foyer_id, sam.id, "rythme", valeur="cuisine_le_week_end")
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert", None)
    fait(fabrique.admin, sam.foyer_id, lea.id, "aime", aliment=aliment("Fraise"))
    assert resume(sam.id) == {
        "total": 4,
        "genres": [
            {"genre": "household_fact", "count": 1, "can_forget_all": False},
            {"genre": "fact", "count": 2, "can_forget_all": True},
            {"genre": "habit", "count": 1, "can_forget_all": True},
        ],
    }
    assert resume(lea.id) == {
        "total": 2,
        "genres": [
            {"genre": "household_fact", "count": 1, "can_forget_all": False},
            {"genre": "fact", "count": 1, "can_forget_all": True},
        ],
    }


def test_un_fait_se_lit_avec_sa_version_et_le_nom_de_son_aliment_tel_quel(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    champignon = aliment("<b>Champignon</b> de Paris")
    gout = fait(fabrique.admin, sam.foyer_id, sam.id, "n_aime_pas", aliment=champignon)
    rythme = fait(fabrique.admin, sam.foyer_id, sam.id, "rythme", valeur="cuisine_le_week_end")
    fabrique.admin.execute("update public.ia_fait set version = 3 where id = %s", (gout,))
    revue = fabrique.admin.execute(
        "select to_jsonb(revoir_le) from public.ia_fait where id = %s", (gout,)
    ).fetchone()
    assert revue is not None
    etat, items, suivant = page(sam.id, "fact")
    assert (etat, suivant) == ("ok", None)
    # Triés par catégorie : « n_aime_pas » avant « rythme ».
    assert items == [
        {
            "id": str(gout),
            "category": "n_aime_pas",
            "food_id": str(champignon),
            "food_name": "<b>Champignon</b> de Paris",
            "value": None,
            "version": 3,
            "review_at": revue[0],
        },
        {
            "id": str(rythme),
            "category": "rythme",
            "food_id": None,
            "food_name": None,
            "value": "cuisine_le_week_end",
            "version": 1,
            "review_at": items[1]["review_at"],
        },
    ]


def test_une_habitude_se_lit_avec_sa_version_et_ses_produits(fabrique: Fabrique, sam: Personne) -> None:
    dessert = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert", None, None)
    fabrique.admin.execute("update public.habit set name = 'Mon <i>dessert</i>' where id = %s", (dessert,))
    assert page(sam.id, "habit") == (
        "ok",
        [
            {
                "id": str(dessert),
                "name": "Mon <i>dessert</i>",
                "version": 2,
                "foods": ["Produit 1", "Produit 2"],
            }
        ],
        None,
    )


def test_les_faits_et_les_habitudes_suivent_leur_curseur(fabrique: Fabrique, sam: Personne) -> None:
    for valeur in ("four", "mixeur", "barbecue"):
        fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur=valeur)
    for nom in ("Goûter", "Dessert", "Apéritif"):
        habitude(fabrique.admin, sam.foyer_id, sam.id, nom)
    for genre, cle, attendu in (
        ("fact", "value", ["barbecue", "four", "mixeur"]),
        ("habit", "name", ["Apéritif", "Dessert", "Goûter"]),
    ):
        vus: list[str] = []
        apres: str | None = None
        while True:
            etat, items, apres = page(sam.id, genre, apres, 2)
            assert etat == "ok"
            vus += [item[cle] for item in items]
            if apres is None:
                break
            assert len(apres) <= 200
        assert vus == attendu


# ── Ce qui est à la personne, ce qui est au foyer ───────────────────────────


def test_l_autre_membre_ne_lit_ni_n_oublie_ce_qui_est_a_moi(
    fabrique: Fabrique, sam: Personne, lea: Personne, aliment: Callable[[str], UUID]
) -> None:
    gout = fait(fabrique.admin, sam.foyer_id, sam.id, "n_aime_pas", aliment=aliment("Champignon de Paris"))
    dessert = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert", None)
    faits_avant, habitudes_avant = faits_de(fabrique.admin, sam.id), habitudes_de(fabrique.admin, sam.id)
    assert page(lea.id, "fact") == ("ok", [], None)
    assert page(lea.id, "habit") == ("ok", [], None)
    assert oublie(lea.id, uuid4(), "fact", gout) == ("element_introuvable", None, None)
    assert oublie(lea.id, uuid4(), "habit", dessert) == ("element_introuvable", None, None)
    # « Tout oublier » d'un genre de la personne n'oublie que ce qui est à elle.
    assert oublie(lea.id, uuid4(), "fact", None, tout=True)[:2] == ("ok", 0)
    assert oublie(lea.id, uuid4(), "habit", None, tout=True)[:2] == ("ok", 0)
    assert faits_de(fabrique.admin, sam.id) == faits_avant
    assert habitudes_de(fabrique.admin, sam.id) == habitudes_avant


def test_un_fait_du_foyer_se_lit_et_s_oublie_par_les_deux_mais_pas_d_un_coup(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    four = fait(fabrique.admin, sam.foyer_id, None, "materiel", valeur="four")
    fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="mixeur")
    assert ids(page(lea.id, "household_fact")[1]) == [str(four)]
    assert ids(page(sam.id, "household_fact")[1]) == [str(four)]
    assert oublie(lea.id, uuid4(), "household_fact", None, tout=True) == (
        "oubli_total_impossible",
        None,
        None,
    )
    assert oublie(lea.id, uuid4(), "household_fact", four)[:2] == ("ok", 1)
    assert page(sam.id, "household_fact") == ("ok", [], None)
    assert len(faits_de(fabrique.admin, sam.id)) == 1


def test_ce_qu_a_appris_un_autre_foyer_est_introuvable(fabrique: Fabrique, sam: Personne) -> None:
    autre = fabrique.personne(fabrique.foyer())
    chez_lui = fait(fabrique.admin, autre.foyer_id, None, "materiel", valeur="four")
    a_lui = fait(fabrique.admin, autre.foyer_id, autre.id, "materiel", valeur="four")
    son_habitude = habitude(fabrique.admin, autre.foyer_id, autre.id, "Goûter")
    for genre, chose in (("household_fact", chez_lui), ("fact", a_lui), ("habit", son_habitude)):
        assert page(sam.id, genre) == ("ok", [], None)
        assert oublie(sam.id, uuid4(), genre, chose) == ("element_introuvable", None, None)
    assert len(lignes(fabrique.admin, "ia_fait", autre.foyer_id)) == 2
    assert len(habitudes_de(fabrique.admin, autre.id)) == 1


# ── Oublier une chose, puis annuler ─────────────────────────────────────────


@pytest.mark.parametrize("portee", ["moi", "foyer"])
def test_une_croix_oublie_un_fait_et_annuler_le_rend_tel_quel(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID], portee: str
) -> None:
    personne, genre = (sam.id, "fact") if portee == "moi" else (None, "household_fact")
    gout = fait(fabrique.admin, sam.foyer_id, personne, "aime", aliment=aliment("Fraise"))
    fabrique.admin.execute("update public.ia_fait set version = 4 where id = %s", (gout,))
    avant = lignes(fabrique.admin, "ia_fait", sam.foyer_id)
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, genre, gout, a=t0) == ("ok", 1, t0 + FENETRE)
    assert lignes(fabrique.admin, "ia_fait", sam.foyer_id) == []
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=9)) == "ok"
    assert lignes(fabrique.admin, "ia_fait", sam.foyer_id) == avant


def test_une_croix_oublie_une_habitude_et_ses_lignes_et_annuler_les_rend_a_la_meme_version(
    fabrique: Fabrique, sam: Personne
) -> None:
    """La version revient telle quelle : l'écran garde son `If-Match`, une version périmée le reste."""
    yaourt = produit(fabrique.admin, sam.foyer_id, "Yaourt nature")
    dessert = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert", yaourt, None)
    fabrique.admin.execute(
        "update public.habit set name = 'Mon dessert du soir', times_used = 7, last_used_at = now()"
        " where id = %s",
        (dessert,),
    )
    fabrique.admin.execute("update public.habit set name = 'Dessert' where id = %s", (dessert,))
    avant = habitudes_de(fabrique.admin, sam.id)
    assert avant[0]["version"] == 3
    t0 = maintenant()
    oubli = uuid4()
    assert oublie(sam.id, oubli, "habit", dessert, a=t0) == ("ok", 1, t0 + FENETRE)
    assert habitudes_de(fabrique.admin, sam.id) == []
    assert nombre(fabrique.admin, "select count(*) from public.habit_item where habit_id = %s", dessert) == 0
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=9)) == "ok"
    assert habitudes_de(fabrique.admin, sam.id) == avant


def test_une_habitude_revient_sans_le_produit_retire_entre_temps(fabrique: Fabrique, sam: Personne) -> None:
    yaourt = produit(fabrique.admin, sam.foyer_id, "Yaourt nature")
    dessert = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert", yaourt)
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "habit", dessert, a=t0)
    fabrique.admin.execute("delete from public.aliment where id = %s", (yaourt,))
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "ok"
    ((ligne,),) = [h["items"] for h in habitudes_de(fabrique.admin, sam.id)]
    assert (ligne["food_id"], ligne["name"]) == (None, "Produit 1")


def test_un_fait_dont_l_aliment_a_disparu_ne_revient_pas(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    fraise = aliment("Fraise")
    gout = fait(fabrique.admin, sam.foyer_id, sam.id, "aime", aliment=fraise)
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "fact", gout, a=t0)
    fabrique.admin.execute("delete from public.food where id = %s", (fraise,))
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "source_disparue"
    assert faits_de(fabrique.admin, sam.id) == []


def test_annuler_un_fait_ou_une_habitude_reappris_entre_temps_ne_l_ecrase_pas(
    fabrique: Fabrique, sam: Personne
) -> None:
    four = fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="four")
    dessert = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert")
    t0 = maintenant()
    oubli_du_fait, oubli_de_l_habitude = uuid4(), uuid4()
    oublie(sam.id, oubli_du_fait, "fact", four, a=t0)
    oublie(sam.id, oubli_de_l_habitude, "habit", dessert, a=t0)
    fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="four")
    habitude(fabrique.admin, sam.foyer_id, sam.id, "mon DESSERT")
    faits, habitudes = faits_de(fabrique.admin, sam.id), habitudes_de(fabrique.admin, sam.id)
    assert annule(sam.id, oubli_du_fait, a=t0 + timedelta(seconds=1)) == "deja_reappris"
    assert annule(sam.id, oubli_de_l_habitude, a=t0 + timedelta(seconds=1)) == "deja_reappris"
    assert faits_de(fabrique.admin, sam.id) == faits
    assert habitudes_de(fabrique.admin, sam.id) == habitudes


def test_un_fait_qui_depasserait_le_plafond_ne_revient_pas(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    four = fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="four")
    t0 = maintenant()
    oubli = uuid4()
    oublie(sam.id, oubli, "fact", four, a=t0)
    # 60 faits appris pendant les 10 s : la place est reprise (le plafond de 0324).
    for numero in range(60):
        fait(fabrique.admin, sam.foyer_id, sam.id, "aime", aliment=aliment(f"Fruit {numero}"))
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "deja_reappris"
    assert len(faits_de(fabrique.admin, sam.id)) == 60


# ── Tout oublier de moi ─────────────────────────────────────────────────────


def test_tout_oublier_de_moi_oublie_mes_faits_et_mes_habitudes_et_rien_d_autre(
    fabrique: Fabrique, sam: Personne, lea: Personne, aliment: Callable[[str], UUID]
) -> None:
    fait(fabrique.admin, sam.foyer_id, None, "materiel", valeur="four")
    fait(fabrique.admin, sam.foyer_id, sam.id, "n_aime_pas", aliment=aliment("Champignon de Paris"))
    fait(fabrique.admin, sam.foyer_id, sam.id, "rythme", valeur="cuisine_le_week_end")
    habitude(
        fabrique.admin, sam.foyer_id, sam.id, "Mon dessert", produit(fabrique.admin, sam.foyer_id, "Yaourt")
    )
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Goûter")
    fait(fabrique.admin, sam.foyer_id, lea.id, "aime", aliment=aliment("Fraise"))
    habitude(fabrique.admin, sam.foyer_id, lea.id, "Goûter")
    du_foyer = [f for f in lignes(fabrique.admin, "ia_fait", sam.foyer_id) if f["person_id"] is None]
    a_lea = faits_de(fabrique.admin, lea.id), habitudes_de(fabrique.admin, lea.id)
    t0 = maintenant()
    assert oublie_tout_de_moi(sam.id, uuid4(), a=t0) == ("ok", 4, t0 + FENETRE)
    assert faits_de(fabrique.admin, sam.id) == []
    assert habitudes_de(fabrique.admin, sam.id) == []
    assert [f for f in lignes(fabrique.admin, "ia_fait", sam.foyer_id) if f["person_id"] is None] == du_foyer
    assert (faits_de(fabrique.admin, lea.id), habitudes_de(fabrique.admin, lea.id)) == a_lea
    assert resume(sam.id)["genres"] == [{"genre": "household_fact", "count": 1, "can_forget_all": False}]


def test_annuler_tout_oublier_de_moi_rend_tout_tel_quel(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    fait(fabrique.admin, sam.foyer_id, sam.id, "n_aime_pas", aliment=aliment("Champignon de Paris"))
    fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="mixeur")
    dessert = habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert", None)
    fabrique.admin.execute("update public.habit set name = 'Dessert' where id = %s", (dessert,))
    faits, habitudes = faits_de(fabrique.admin, sam.id), habitudes_de(fabrique.admin, sam.id)
    t0 = maintenant()
    oubli = uuid4()
    oublie_tout_de_moi(sam.id, oubli, a=t0)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=9)) == "ok"
    assert faits_de(fabrique.admin, sam.id) == faits
    assert habitudes_de(fabrique.admin, sam.id) == habitudes
    # Rejouée, l'annulation ne remet rien deux fois.
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=9)) == "ok"
    assert len(faits_de(fabrique.admin, sam.id)) == 2


def test_annuler_tout_oublier_de_moi_est_tout_ou_rien(
    fabrique: Fabrique, sam: Personne, aliment: Callable[[str], UUID]
) -> None:
    """Une habitude réapprise entre-temps : ni elle, ni les faits oubliés avec elle ne reviennent."""
    fait(fabrique.admin, sam.foyer_id, sam.id, "n_aime_pas", aliment=aliment("Champignon de Paris"))
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert")
    t0 = maintenant()
    oubli = uuid4()
    oublie_tout_de_moi(sam.id, oubli, a=t0)
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert")
    habitudes = habitudes_de(fabrique.admin, sam.id)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "deja_reappris"
    assert faits_de(fabrique.admin, sam.id) == []
    assert habitudes_de(fabrique.admin, sam.id) == habitudes
    # Rien n'est remis : l'oubli reste ouvert, et le dit de même.
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=2)) == "deja_reappris"


def test_annuler_tout_oublier_de_moi_apres_dix_secondes_est_trop_tard(
    fabrique: Fabrique, sam: Personne
) -> None:
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert")
    t0 = maintenant()
    oubli = uuid4()
    oublie_tout_de_moi(sam.id, oubli, a=t0)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=11)) == "annulation_expiree"
    assert habitudes_de(fabrique.admin, sam.id) == []


def test_tout_oublier_de_moi_quand_rien_n_est_retenu_ne_compte_rien(sam: Personne) -> None:
    t0 = maintenant()
    oubli = uuid4()
    assert oublie_tout_de_moi(sam.id, oubli, a=t0) == ("ok", 0, t0 + FENETRE)
    assert annule(sam.id, oubli, a=t0 + timedelta(seconds=1)) == "ok"


def test_rejouer_tout_oublier_de_moi_rend_la_meme_reponse_sans_rien_oublier_de_plus(
    fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert")
    t0 = maintenant()
    oubli = uuid4()
    premiere = oublie_tout_de_moi(sam.id, oubli, a=t0)
    gouter = habitude(fabrique.admin, sam.foyer_id, sam.id, "Goûter")
    assert oublie_tout_de_moi(sam.id, oubli, a=t0 + timedelta(seconds=2)) == premiere
    assert [h["id"] for h in habitudes_de(fabrique.admin, sam.id)] == [str(gouter)]
    # L'identifiant ne sert qu'à un oubli : ni à un autre genre, ni à un autre membre.
    assert oublie(sam.id, oubli, "habit", None, tout=True) == ("identifiant_pris", None, None)
    assert oublie_tout_de_moi(lea.id, oubli) == ("identifiant_pris", None, None)
    autre = uuid4()
    oublie(sam.id, autre, "habit", None, tout=True)
    assert oublie_tout_de_moi(sam.id, autre) == ("identifiant_pris", None, None)
    assert annule(lea.id, oubli, a=t0 + timedelta(seconds=3)) == "oubli_introuvable"


def test_tout_oublier_de_moi_sans_foyer_rend_aucun_foyer(fabrique: Fabrique) -> None:
    sans_foyer = fabrique.compte()
    assert oublie_tout_de_moi(sans_foyer, uuid4()) == ("aucun_foyer", None, None)


async def test_deux_tout_oublier_de_moi_en_meme_temps_n_oublient_qu_une_fois(
    fabrique: Fabrique, sam: Personne
) -> None:
    habitude(fabrique.admin, sam.foyer_id, sam.id, "Mon dessert")
    fait(fabrique.admin, sam.foyer_id, sam.id, "materiel", valeur="four")

    def a(cx: Admin) -> None:
        en_tant_que(cx, sam.id)
        cx.execute("select * from public.retenu_oublie_tout_de_moi(%s)", (uuid4(),))

    async def b() -> Any:
        return await asyncio.to_thread(oublie_tout_de_moi, sam.id, uuid4())

    assert (await course(fabrique.admin, a, b, "retenu_oublie_tout_de_moi"))[:2] == ("ok", 0)


# ── Le registre ─────────────────────────────────────────────────────────────


def test_un_genre_de_la_personne_s_oublie_toujours_d_un_coup(fabrique: Fabrique) -> None:
    """« Tout oublier de moi » passe par le « tout oublier » de chaque genre de la personne."""
    with pytest.raises(errors.CheckViolation), fabrique.admin.transaction(force_rollback=True):
        fabrique.admin.execute("update private.retenu_genre set can_forget_all = false where genre = 'habit'")
