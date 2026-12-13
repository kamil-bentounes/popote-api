"""Les rappels « À sortir », « Dernier jour » et « Semaine vide » (Semaine et Frigo W20, migration 0461).

Chaque rappel naît d'une planification `pg_cron` à l'heure pile de Paris, si son état est vrai à cet
instant, et cet état est relu juste avant l'envoi (`push_condition_vraie`). `met_en_file_push` refuse un envoi
passé ou à plus de 7 jours : la planification se joue donc demain (ou dimanche prochain) à l'heure de Paris ;
l'état relu à l'envoi lit l'heure de `public.maintenant()`, réglée ici. Tout ce qui est mis en file l'est dans
une transaction annulée à la fin : la planification parcourt toute la base partagée.
"""

import json
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from _connexions import DSN_ADMIN, DSN_API, connecte
from _fabrique import Fabrique, Personne
from psycopg import sql

from popote_api.push.types import DEFINITIONS, TypeDePush

pytestmark = pytest.mark.integration

PARIS = ZoneInfo("Europe/Paris")
UTC = ZoneInfo("UTC")
A_SORTIR = "fridge_take_out"
DERNIER_JOUR = "fridge_last_day"
SEMAINE_VIDE = "week_empty"
LOT = "Z" * 87
AUTH = "A" * 22


@pytest.fixture
def essai() -> Iterator[psycopg.Connection[Any]]:
    """Une connexion d'administration dont tout est annulé à la fin."""
    with connecte(DSN_ADMIN) as cx:
        yield cx
        cx.rollback()


def a_paris(jour: date, heure: time) -> datetime:
    return datetime.combine(jour, heure, tzinfo=PARIS)


def demain() -> date:
    return datetime.now(PARIS).date() + timedelta(days=1)


def dimanche_a_venir() -> date:
    """Le prochain dimanche dont 18 h à 22 h n'est pas encore passé, à moins de 7 jours."""
    maintenant = datetime.now(PARIS)
    dimanche = maintenant.date() + timedelta(days=(6 - maintenant.weekday()) % 7)
    return dimanche if maintenant < a_paris(dimanche, time(21)) else dimanche + timedelta(days=7)


def abonne(fabrique: Fabrique, personne: Personne, prenom: str) -> None:
    fabrique.admin.execute(
        "update public.user_profile set display_name = %s where id = %s", (prenom, personne.id)
    )
    session = fabrique.session(personne.id)
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne.id), "role": "authenticated"}),),
        )
        cx.execute(
            "select public.enregistre_mon_abonnement_push(%s, %s, %s, %s)",
            (f"https://push.example.test/send/{uuid4().hex}", LOT, AUTH, session.id),
        )
        cx.commit()


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    personne = fabrique.personne(fabrique.foyer())
    abonne(fabrique, personne, "Léa Martin")
    return personne


@pytest.fixture
def sam(fabrique: Fabrique, lea: Personne) -> Personne:
    """Le second membre du foyer de Léa, abonné lui aussi."""
    personne = fabrique.personne(lea.foyer_id)
    abonne(fabrique, personne, "Sam")
    return personne


def part(fabrique: Fabrique, foyer: UUID, label: str, *, jusqu_au: date, lieu: str = "frigo") -> UUID:
    """Une part bonne, au frigo ou au congélateur, dont `due_on` est le premier jour où elle ne l'est plus."""
    ligne = fabrique.admin.execute(
        "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
        " due_on, location, frozen_at) values (%s, %s, 340, 480, 31, 5, 40, 15, %s, %s,"
        " case when %s = 'congelateur' then now() end) returning id",
        (foyer, label, jusqu_au, lieu, lieu),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def prevoit(
    cx: psycopg.Connection[Any],
    personne: Personne,
    jour: date,
    repas: str = "diner",
    *,
    portion: UUID | None = None,
    away: bool = False,
) -> UUID:
    ligne = cx.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, away)"
        " values (%s, %s, %s, %s, 'prevu', %s, %s) returning id",
        (personne.foyer_id, personne.id, jour, repas, portion, away),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def resto(cx: psycopg.Connection[Any], personne: Personne, jour: date, repas: str) -> None:
    """« Prévu : autre chose » : un extra planifié sur une case prévue sans part."""
    cx.execute(
        "insert into public.meal_extra (household_id, meal_slot_id, label, planifie)"
        " values (%s, %s, 'Resto', true)",
        (personne.foyer_id, prevoit(cx, personne, jour, repas)),
    )


def planifie(essai: psycopg.Connection[Any], planificateur: str, instant: datetime) -> int:
    requete = sql.SQL("select {}(%s)").format(sql.Identifier("private", planificateur))
    ligne = essai.execute(requete, (instant,)).fetchone()
    assert ligne is not None
    return int(ligne[0])


def rappels(essai: psycopg.Connection[Any], personne: Personne, kind: str) -> list[tuple[Any, ...]]:
    return essai.execute(
        "select dedupe_key, state, send_at, deadline_at from public.push_outbox"
        " where person_id = %s and kind = %s",
        (personne.id, kind),
    ).fetchall()


def assert_vit_ce_que_dit_le_registre(lignes: list[tuple[Any, ...]], kind: str) -> None:
    """La durée de vie mise en file par la base est celle que la passe connaît."""
    for _, _, envoi, echeance in lignes:
        assert (echeance - envoi).total_seconds() == DEFINITIONS[TypeDePush(kind)].ttl_s


def regle_l_heure(essai: psycopg.Connection[Any], instant: datetime) -> None:
    essai.execute("select set_config('popote.maintenant', %s, true)", (instant.isoformat(),))


def ligne_de(essai: psycopg.Connection[Any], personne: Personne, kind: str) -> UUID:
    ligne = essai.execute(
        "select id from public.push_outbox where person_id = %s and kind = %s", (personne.id, kind)
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def condition(essai: psycopg.Connection[Any], ligne_id: UUID) -> Any:
    ligne = essai.execute("select public.push_condition_vraie(%s)", (ligne_id,)).fetchone()
    assert ligne is not None
    return ligne[0]


def parametres(essai: psycopg.Connection[Any], ligne_id: UUID) -> Any:
    ligne = essai.execute("select public.push_parametres(%s)", (ligne_id,)).fetchone()
    assert ligne is not None
    return ligne[0]


# ── L'heure pile à Paris ────────────────────────────────────────────────────


def utc(*champs: int) -> datetime:
    return datetime(*champs, tzinfo=UTC)


@pytest.mark.parametrize(
    ("instant", "envoi"),
    [
        pytest.param(utc(2026, 12, 14, 18), utc(2026, 12, 14, 18), id="hiver_19h"),
        pytest.param(utc(2026, 12, 14, 17, 59, 59), None, id="hiver_18h59m59s"),
        pytest.param(utc(2026, 12, 14, 18, 59, 59), utc(2026, 12, 14, 18), id="hiver_19h59m59s"),
        pytest.param(utc(2026, 12, 14, 19), None, id="hiver_20h"),
        pytest.param(utc(2026, 7, 14, 17), utc(2026, 7, 14, 17), id="ete_19h"),
        pytest.param(utc(2026, 7, 14, 18), None, id="ete_20h"),
        pytest.param(utc(2026, 10, 25, 17, 59, 59), None, id="passage_a_l_hiver_18h59m59s"),
        pytest.param(utc(2026, 10, 25, 18), utc(2026, 10, 25, 18), id="passage_a_l_hiver_19h"),
        pytest.param(utc(2027, 3, 28, 16, 59, 59), None, id="passage_a_l_ete_18h59m59s"),
        pytest.param(utc(2027, 3, 28, 17), utc(2027, 3, 28, 17), id="passage_a_l_ete_19h"),
    ],
)
def test_l_heure_pile_n_est_rendue_que_dans_l_heure_demandee_a_paris(
    instant: datetime, envoi: datetime | None, essai: psycopg.Connection[Any]
) -> None:
    ligne = essai.execute("select private.heure_pile_a_paris(%s, 19)", (instant,)).fetchone()

    assert ligne == (envoi,)


# ── « À sortir » : la veille à 19 h ─────────────────────────────────────────


@pytest.fixture
def curry(fabrique: Fabrique, lea: Personne) -> UUID:
    """Une part congelée, prévue après-demain soir pour Léa : demain, elle est à sortir dès 17 h."""
    portion = part(
        fabrique, lea.foyer_id, "Curry", jusqu_au=demain() + timedelta(days=60), lieu="congelateur"
    )
    prevoit(fabrique.admin, lea, demain() + timedelta(days=1), portion=portion)
    return portion


def test_a_19_h_chaque_membre_abonne_a_son_rappel_qui_vit_jusqu_a_22_h(
    fabrique: Fabrique, sam: Personne, lea: Personne, curry: UUID, essai: psycopg.Connection[Any]
) -> None:
    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 20)))

    attendu = [
        (f"jour:{demain().isoformat()}", "queued", a_paris(demain(), time(19)), a_paris(demain(), time(22)))
    ]
    assert rappels(essai, lea, A_SORTIR) == attendu
    assert rappels(essai, sam, A_SORTIR) == attendu
    assert_vit_ce_que_dit_le_registre(attendu, A_SORTIR)


@pytest.mark.parametrize("heure", [time(18, 59, 59), time(20)], ids=["18h59m59s", "20h"])
def test_hors_de_19_h_a_paris_rien_n_est_mis_en_file(
    heure: time, lea: Personne, curry: UUID, essai: psycopg.Connection[Any]
) -> None:
    assert planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), heure)) == 0
    assert rappels(essai, lea, A_SORTIR) == []


def test_un_seul_rappel_par_jour_meme_quand_la_planification_tourne_deux_fois(
    lea: Personne, curry: UUID, essai: psycopg.Connection[Any]
) -> None:
    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 0)))
    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 59, 59)))

    assert len(rappels(essai, lea, A_SORTIR)) == 1


def sort(essai: psycopg.Connection[Any], personne: Personne, portion: UUID, instant: datetime) -> None:
    ligne = essai.execute(
        "select private.sort_les_parts(%s, %s, %s, p.dish_id,"
        " jsonb_build_array(jsonb_build_object('portion_id', p.id, 'version', p.version)), %s) ->> 'status'"
        " from public.portion p where p.id = %s",
        (personne.id, personne.foyer_id, uuid4(), instant, portion),
    ).fetchone()
    assert ligne == ("ok",)


def test_critere_35_la_part_sortie_a_18_h_ne_laisse_aucun_rappel_a_19_h(
    sam: Personne, lea: Personne, curry: UUID, essai: psycopg.Connection[Any]
) -> None:
    sort(essai, sam, curry, a_paris(demain(), time(18)))

    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 20)))

    assert rappels(essai, lea, A_SORTIR) == []
    assert rappels(essai, sam, A_SORTIR) == []


def test_la_part_sortie_apres_la_mise_en_file_rend_la_condition_fausse_a_l_envoi(
    sam: Personne, lea: Personne, curry: UUID, essai: psycopg.Connection[Any]
) -> None:
    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 5)))
    ligne_id = ligne_de(essai, lea, A_SORTIR)
    regle_l_heure(essai, a_paris(demain(), time(19, 30)))
    assert condition(essai, ligne_id) is True

    sort(essai, sam, curry, a_paris(demain(), time(19, 20)))

    assert condition(essai, ligne_id) is False


def test_un_repas_pose_apres_19_h_n_a_pas_de_rappel(
    fabrique: Fabrique, lea: Personne, essai: psycopg.Connection[Any]
) -> None:
    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 20)))
    portion = part(
        fabrique, lea.foyer_id, "Curry", jusqu_au=demain() + timedelta(days=60), lieu="congelateur"
    )
    prevoit(essai, lea, demain() + timedelta(days=1), portion=portion)

    # La seconde planification du soir tombe à 20 h de Paris, été comme hiver.
    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(20)))

    assert rappels(essai, lea, A_SORTIR) == []


def test_le_rappel_nomme_le_destinataire_et_le_plat_du_premier_repas(
    fabrique: Fabrique, sam: Personne, lea: Personne, curry: UUID, essai: psycopg.Connection[Any]
) -> None:
    gratin = part(
        fabrique, lea.foyer_id, "Gratin", jusqu_au=demain() + timedelta(days=60), lieu="congelateur"
    )
    prevoit(essai, sam, demain() + timedelta(days=1), "dejeuner", portion=gratin)
    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 5)))
    regle_l_heure(essai, a_paris(demain(), time(19, 30)))

    assert parametres(essai, ligne_de(essai, lea, A_SORTIR)) == {"prenom": "Léa", "plat": "Gratin"}
    assert parametres(essai, ligne_de(essai, sam, A_SORTIR)) == {"prenom": "Sam", "plat": "Gratin"}


def test_ni_un_autre_foyer_ni_une_personne_sans_abonnement_n_ont_de_rappel(
    fabrique: Fabrique, lea: Personne, curry: UUID, essai: psycopg.Connection[Any]
) -> None:
    sans_abonnement = fabrique.personne(lea.foyer_id)
    ailleurs = fabrique.personne(fabrique.foyer())
    abonne(fabrique, ailleurs, "Sam")

    planifie(essai, "planifie_le_rappel_a_sortir", a_paris(demain(), time(19, 20)))

    assert rappels(essai, sans_abonnement, A_SORTIR) == []
    assert rappels(essai, ailleurs, A_SORTIR) == []
    assert len(rappels(essai, lea, A_SORTIR)) == 1


# ── « Dernier jour » : à 9 h ────────────────────────────────────────────────


def test_a_9_h_la_part_a_son_dernier_jour_a_son_rappel_jusqu_a_21_h(
    fabrique: Fabrique, lea: Personne, essai: psycopg.Connection[Any]
) -> None:
    part(fabrique, lea.foyer_id, "Lasagnes", jusqu_au=demain() + timedelta(days=1))

    planifie(essai, "planifie_le_rappel_du_dernier_jour", a_paris(demain(), time(9, 20)))

    attendu = [
        (f"jour:{demain().isoformat()}", "queued", a_paris(demain(), time(9)), a_paris(demain(), time(21)))
    ]
    assert rappels(essai, lea, DERNIER_JOUR) == attendu
    assert_vit_ce_que_dit_le_registre(attendu, DERNIER_JOUR)


@pytest.mark.parametrize("heure", [time(8, 59, 59), time(10)], ids=["8h59m59s", "10h"])
def test_hors_de_9_h_a_paris_aucun_dernier_jour(
    heure: time, fabrique: Fabrique, lea: Personne, essai: psycopg.Connection[Any]
) -> None:
    part(fabrique, lea.foyer_id, "Lasagnes", jusqu_au=demain() + timedelta(days=1))

    assert planifie(essai, "planifie_le_rappel_du_dernier_jour", a_paris(demain(), heure)) == 0


def test_une_part_prevue_le_jour_meme_ou_bonne_encore_demain_n_a_pas_de_dernier_jour(
    fabrique: Fabrique, lea: Personne, essai: psycopg.Connection[Any]
) -> None:
    prevue = part(fabrique, lea.foyer_id, "Lasagnes", jusqu_au=demain() + timedelta(days=1))
    prevoit(essai, lea, demain(), portion=prevue)
    part(fabrique, lea.foyer_id, "Gratin", jusqu_au=demain() + timedelta(days=2))

    planifie(essai, "planifie_le_rappel_du_dernier_jour", a_paris(demain(), time(9, 20)))

    assert rappels(essai, lea, DERNIER_JOUR) == []


def test_la_part_prevue_apres_la_mise_en_file_rend_le_dernier_jour_faux_a_l_envoi(
    fabrique: Fabrique, lea: Personne, essai: psycopg.Connection[Any]
) -> None:
    portion = part(fabrique, lea.foyer_id, "Lasagnes", jusqu_au=demain() + timedelta(days=1))
    planifie(essai, "planifie_le_rappel_du_dernier_jour", a_paris(demain(), time(9, 5)))
    ligne_id = ligne_de(essai, lea, DERNIER_JOUR)
    regle_l_heure(essai, a_paris(demain(), time(10)))
    assert condition(essai, ligne_id) is True
    assert parametres(essai, ligne_id) == {"prenom": "Léa", "plat": "Lasagnes"}

    prevoit(essai, lea, demain(), portion=portion)

    assert condition(essai, ligne_id) is False


# ── « Semaine vide » : le dimanche à 18 h ───────────────────────────────────


@pytest.fixture
def parts_libres(fabrique: Fabrique, lea: Personne) -> UUID:
    return part(fabrique, lea.foyer_id, "Chili", jusqu_au=dimanche_a_venir() + timedelta(days=5))


def test_le_dimanche_a_18_h_une_semaine_blanche_avec_des_parts_a_placer_a_son_rappel_jusqu_a_22_h(
    lea: Personne, parts_libres: UUID, essai: psycopg.Connection[Any]
) -> None:
    dimanche = dimanche_a_venir()

    planifie(essai, "planifie_le_rappel_de_la_semaine_vide", a_paris(dimanche, time(18, 20)))

    attendu = [
        (f"jour:{dimanche.isoformat()}", "queued", a_paris(dimanche, time(18)), a_paris(dimanche, time(22)))
    ]
    assert rappels(essai, lea, SEMAINE_VIDE) == attendu
    assert_vit_ce_que_dit_le_registre(attendu, SEMAINE_VIDE)
    regle_l_heure(essai, a_paris(dimanche, time(18, 30)))
    assert parametres(essai, ligne_de(essai, lea, SEMAINE_VIDE)) == {"prenom": "Léa"}


@pytest.mark.parametrize(
    ("decalage", "heure"),
    [(timedelta(days=-1), time(18, 20)), (timedelta(0), time(17, 59, 59)), (timedelta(0), time(19))],
    ids=["samedi", "dimanche_17h59m59s", "dimanche_19h"],
)
def test_la_semaine_vide_ne_se_dit_que_le_dimanche_a_18_h(
    decalage: timedelta, heure: time, lea: Personne, parts_libres: UUID, essai: psycopg.Connection[Any]
) -> None:
    instant = a_paris(dimanche_a_venir() + decalage, heure)

    assert planifie(essai, "planifie_le_rappel_de_la_semaine_vide", instant) == 0


@pytest.mark.parametrize("prevision", ["resto", "pas_la"])
def test_critere_51_resto_ou_pas_la_sur_les_trois_jours_n_est_pas_une_semaine_vide(
    prevision: str, lea: Personne, parts_libres: UUID, essai: psycopg.Connection[Any]
) -> None:
    dimanche = dimanche_a_venir()
    for jour in (dimanche + timedelta(days=n) for n in (1, 2, 3)):
        for repas in ("dejeuner", "diner"):
            if prevision == "resto":
                resto(essai, lea, jour, repas)
            else:
                prevoit(essai, lea, jour, repas, away=True)

    planifie(essai, "planifie_le_rappel_de_la_semaine_vide", a_paris(dimanche, time(18, 20)))

    assert rappels(essai, lea, SEMAINE_VIDE) == []


def test_un_seul_repas_prevu_dans_les_trois_jours_suffit_a_ne_rien_dire(
    fabrique: Fabrique, lea: Personne, parts_libres: UUID, essai: psycopg.Connection[Any]
) -> None:
    dimanche = dimanche_a_venir()
    prevue = part(fabrique, lea.foyer_id, "Curry", jusqu_au=dimanche + timedelta(days=5))
    prevoit(essai, lea, dimanche + timedelta(days=3), "dejeuner", portion=prevue)

    planifie(essai, "planifie_le_rappel_de_la_semaine_vide", a_paris(dimanche, time(18, 20)))

    assert rappels(essai, lea, SEMAINE_VIDE) == []


def test_chacun_sa_semaine_et_un_repas_apres_les_trois_jours_ne_la_remplit_pas(
    fabrique: Fabrique, sam: Personne, lea: Personne, parts_libres: UUID, essai: psycopg.Connection[Any]
) -> None:
    dimanche = dimanche_a_venir()
    resto(essai, sam, dimanche + timedelta(days=1), "diner")
    resto(essai, lea, dimanche + timedelta(days=4), "diner")
    resto(essai, lea, dimanche, "diner")

    planifie(essai, "planifie_le_rappel_de_la_semaine_vide", a_paris(dimanche, time(18, 20)))

    assert len(rappels(essai, lea, SEMAINE_VIDE)) == 1
    assert rappels(essai, sam, SEMAINE_VIDE) == []


def test_sans_part_a_placer_la_semaine_blanche_n_a_pas_de_rappel(
    fabrique: Fabrique, sam: Personne, lea: Personne, essai: psycopg.Connection[Any]
) -> None:
    dimanche = dimanche_a_venir()
    reservee = part(fabrique, lea.foyer_id, "Chili", jusqu_au=dimanche + timedelta(days=5))
    prevoit(essai, sam, dimanche + timedelta(days=2), portion=reservee)
    part(fabrique, lea.foyer_id, "Gratin", jusqu_au=dimanche)

    planifie(essai, "planifie_le_rappel_de_la_semaine_vide", a_paris(dimanche, time(18, 20)))

    assert rappels(essai, lea, SEMAINE_VIDE) == []


def test_un_repas_prevu_apres_la_mise_en_file_rend_la_semaine_vide_fausse_a_l_envoi(
    lea: Personne, parts_libres: UUID, essai: psycopg.Connection[Any]
) -> None:
    dimanche = dimanche_a_venir()
    planifie(essai, "planifie_le_rappel_de_la_semaine_vide", a_paris(dimanche, time(18, 5)))
    ligne_id = ligne_de(essai, lea, SEMAINE_VIDE)
    regle_l_heure(essai, a_paris(dimanche, time(18, 30)))
    assert condition(essai, ligne_id) is True

    resto(essai, lea, dimanche + timedelta(days=1), "dejeuner")

    assert condition(essai, ligne_id) is False


# ── Ce qui ne déclenche rien ────────────────────────────────────────────────


def test_critere_38_ma_part_mangee_par_l_autre_ne_laisse_aucun_rappel(
    fabrique: Fabrique, sam: Personne, lea: Personne, essai: psycopg.Connection[Any]
) -> None:
    """La prise de part (W13c) n'écrit que sa notice : elle est rejouée ici par ses effets sur les cases."""
    gratin = part(fabrique, lea.foyer_id, "Gratin", jusqu_au=demain() + timedelta(days=1))
    case_de_lea = prevoit(fabrique.admin, lea, demain(), portion=gratin)
    avant = essai.execute("select count(*) from public.push_outbox").fetchone()

    essai.execute("update public.meal_slot set portion_id = null where id = %s", (case_de_lea,))
    essai.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, portion_id)"
        " values (%s, %s, %s, 'diner', 'mange', least(private.moment_du_repas(%s, 'diner'), now()), %s)",
        (sam.foyer_id, sam.id, demain() - timedelta(days=1), demain() - timedelta(days=1), gratin),
    )
    assert essai.execute("select state from public.portion where id = %s", (gratin,)).fetchone() == (
        "mangee",
    )
    assert essai.execute("select count(*) from public.push_outbox").fetchone() == avant

    planifie(essai, "planifie_le_rappel_du_dernier_jour", a_paris(demain(), time(9)))

    assert rappels(essai, lea, DERNIER_JOUR) == []
    assert rappels(essai, sam, DERNIER_JOUR) == []


# ── Le registre et la planification ─────────────────────────────────────────


def test_les_rappels_sont_inscrits_avec_leur_condition_et_leurs_parametres(
    essai: psycopg.Connection[Any],
) -> None:
    lignes = essai.execute(
        "select kind, condition_fn, parametres_fn from private.push_registre_sql"
        " where kind = any(%s) order by kind",
        ([A_SORTIR, DERNIER_JOUR, SEMAINE_VIDE],),
    ).fetchall()

    assert lignes == [
        (
            DERNIER_JOUR,
            "private.push_condition_rappel_du_dernier_jour",
            "private.push_parametres_rappel_du_dernier_jour",
        ),
        (A_SORTIR, "private.push_condition_rappel_a_sortir", "private.push_parametres_rappel_a_sortir"),
        (
            SEMAINE_VIDE,
            "private.push_condition_rappel_de_la_semaine_vide",
            "private.push_parametres_rappel_de_la_semaine_vide",
        ),
    ]


def test_les_rappels_sont_planifies_aux_deux_heures_utc_quand_pg_cron_est_la(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    if admin.execute("select 1 from pg_extension where extname = 'pg_cron'").fetchone() is None:
        pytest.skip("pg_cron absent : la migration passe sans planifier, et le dit en avertissement")

    jobs = admin.execute(
        "select jobname, schedule, command, active from cron.job"
        " where jobname like 'rappel-%%' order by jobname"
    ).fetchall()

    assert jobs == [
        ("rappel-a-sortir-17", "0 17 * * *", "select private.planifie_le_rappel_a_sortir()", True),
        ("rappel-a-sortir-18", "0 18 * * *", "select private.planifie_le_rappel_a_sortir()", True),
        ("rappel-dernier-jour-07", "0 7 * * *", "select private.planifie_le_rappel_du_dernier_jour()", True),
        ("rappel-dernier-jour-08", "0 8 * * *", "select private.planifie_le_rappel_du_dernier_jour()", True),
        (
            "rappel-semaine-vide-16",
            "0 16 * * 0",
            "select private.planifie_le_rappel_de_la_semaine_vide()",
            True,
        ),
        (
            "rappel-semaine-vide-17",
            "0 17 * * 0",
            "select private.planifie_le_rappel_de_la_semaine_vide()",
            True,
        ),
    ]
