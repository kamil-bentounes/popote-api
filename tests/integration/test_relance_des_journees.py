"""La relance des journées sans rien de noté (G12b, migration 0298).

Les jours sont fixés loin du présent pour `jours_vides` ; la planification, qui met vraiment en file, prend
demain à l'heure de Paris : `met_en_file_push` refuse un envoi passé ou à plus de 7 jours. Tout ce qui est mis
en file l'est dans une transaction annulée à la fin : la planification parcourt toute la base partagée.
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
from psycopg.types.json import Jsonb

from popote_api.push.types import DEFINITIONS, TypeDePush

pytestmark = pytest.mark.integration

PARIS = ZoneInfo("Europe/Paris")
UTC = ZoneInfo("UTC")
RELANCE = "day_reminder"
LOT = "Z" * 87
AUTH = "A" * 22
JOUR = date(2026, 10, 20)
ARRIVEE_ANCIENNE = date(2026, 9, 1)


@pytest.fixture
def essai() -> Iterator[psycopg.Connection[Any]]:
    """Une connexion d'administration dont tout est annulé à la fin."""
    with connecte(DSN_ADMIN) as cx:
        yield cx
        cx.rollback()


def arrive_le(
    fabrique: Fabrique, personne: Personne, cree_le: datetime, *, entre_le: date = ARRIVEE_ANCIENNE
) -> None:
    """L'arrivée au foyer est la création du profil ; `entre_le` n'est que le premier mois du Budget."""
    fabrique.admin.execute(
        "update public.user_profile set entre_le = %s, created_at = %s where id = %s",
        (entre_le, cree_le, personne.id),
    )


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    """Arrivée bien avant la fenêtre de `JOUR`."""
    personne = fabrique.personne(fabrique.foyer())
    arrive_le(fabrique, personne, datetime(2026, 9, 1, 12, tzinfo=UTC))
    return personne


def case(
    fabrique: Fabrique,
    personne: Personne,
    jour: date,
    etat: str = "mange",
    *,
    away: bool = False,
    catchup_skipped: bool = False,
) -> UUID:
    ligne = fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at, away,"
        " catchup_skipped) values (%s, %s, %s, 'diner', %s, case when %s = 'mange' then now() end, %s, %s)"
        " returning id",
        (personne.foyer_id, personne.id, jour, etat, etat, away, catchup_skipped),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def extra(fabrique: Fabrique, personne: Personne, case_id: UUID, *, planifie: bool) -> None:
    fabrique.admin.execute(
        "insert into public.meal_extra (household_id, meal_slot_id, label, kcal, protein_g, fiber_g, carb_g,"
        " fat_g, planifie) values (%s, %s, 'Pomme', 50, 0, 2, 12, 0, %s)",
        (personne.foyer_id, case_id, planifie),
    )


def jours_vides(fabrique: Fabrique, personne_id: UUID, aujourd_hui: date = JOUR) -> list[date]:
    return [
        ligne[0]
        for ligne in fabrique.admin.execute(
            "select d from private.jours_vides(%s, %s) as d order by d", (personne_id, aujourd_hui)
        ).fetchall()
    ]


def la_semaine_avant(aujourd_hui: date) -> list[date]:
    return [aujourd_hui - timedelta(days=n) for n in range(7, 0, -1)]


# ── Les jours vides ─────────────────────────────────────────────────────────


def test_les_sept_jours_avant_aujourd_hui_sans_rien_sont_vides(fabrique: Fabrique, lea: Personne) -> None:
    assert jours_vides(fabrique, lea.id) == la_semaine_avant(JOUR)


@pytest.mark.parametrize(
    "note",
    [
        pytest.param(lambda f, p, j: case(f, p, j, "mange"), id="repas_mange"),
        pytest.param(lambda f, p, j: case(f, p, j, "saute"), id="repas_saute"),
        pytest.param(
            lambda f, p, j: extra(f, p, case(f, p, j, "prevu"), planifie=False), id="extra_hors_plan"
        ),
        pytest.param(lambda f, p, j: case(f, p, j, "prevu", catchup_skipped=True), id="je_ne_sais_plus"),
        pytest.param(
            lambda f, p, j: f.admin.execute(
                "insert into public.day_not_noted (person_id, day, created_at) values (%s, %s, now())",
                (p.id, j),
            ),
            id="je_ne_note_pas_ce_jour",
        ),
    ],
)
def test_un_jour_ou_quelque_chose_est_note_n_est_pas_vide(
    note: Any, fabrique: Fabrique, lea: Personne
) -> None:
    note(fabrique, lea, JOUR - timedelta(days=3))

    assert JOUR - timedelta(days=3) not in jours_vides(fabrique, lea.id)
    assert len(jours_vides(fabrique, lea.id)) == 6


@pytest.mark.parametrize(
    "prevision",
    [
        pytest.param(lambda f, p, j: case(f, p, j, "prevu"), id="repas_prevu"),
        pytest.param(lambda f, p, j: case(f, p, j, "prevu", away=True), id="pas_la"),
        pytest.param(lambda f, p, j: extra(f, p, case(f, p, j, "prevu"), planifie=True), id="extra_planifie"),
    ],
)
def test_une_prevision_ne_remplit_pas_le_jour(prevision: Any, fabrique: Fabrique, lea: Personne) -> None:
    prevision(fabrique, lea, JOUR - timedelta(days=3))

    assert jours_vides(fabrique, lea.id) == la_semaine_avant(JOUR)


def test_aujourd_hui_et_les_jours_hors_de_la_fenetre_ne_comptent_pas(
    fabrique: Fabrique, lea: Personne
) -> None:
    for jour in la_semaine_avant(JOUR):
        case(fabrique, lea, jour)

    assert jours_vides(fabrique, lea.id) == []


def test_le_repas_d_un_autre_membre_ne_remplit_pas_le_jour(fabrique: Fabrique, lea: Personne) -> None:
    sam = fabrique.personne(lea.foyer_id)
    case(fabrique, sam, JOUR - timedelta(days=1))

    assert jours_vides(fabrique, lea.id) == la_semaine_avant(JOUR)


def test_un_repas_note_dans_un_ancien_foyer_ne_remplit_pas_le_jour(fabrique: Fabrique, lea: Personne) -> None:
    ancien = lea.foyer_id
    case(fabrique, lea, JOUR - timedelta(days=1))
    fabrique.admin.execute(
        "update public.user_profile set household_id = %s where id = %s", (fabrique.foyer(), lea.id)
    )
    restes = fabrique.admin.execute(
        "select count(*) from public.meal_slot where user_profile_id = %s and household_id = %s",
        (lea.id, ancien),
    ).fetchone()
    assert restes == (1,), "le déplacement garde les cases de l'ancien foyer : sinon ce cas ne prouve rien"

    assert jours_vides(fabrique, lea.id) == la_semaine_avant(JOUR)


def test_aucun_jour_avant_l_arrivee_dans_le_foyer_a_l_heure_de_paris(
    fabrique: Fabrique, lea: Personne
) -> None:
    # 23 h 30 UTC le 16 : déjà le 17 à Paris.
    arrive_le(fabrique, lea, datetime(2026, 10, 16, 23, 30, tzinfo=UTC))

    assert jours_vides(fabrique, lea.id) == [date(2026, 10, 17), date(2026, 10, 18), date(2026, 10, 19)]


def test_une_invitee_arrivee_en_cours_de_mois_est_relancee_avant_son_premier_mois_de_budget(
    fabrique: Fabrique, lea: Personne
) -> None:
    # Un invité entre au Budget le 1er du mois suivant ; ses repas, eux, comptent dès son arrivée.
    arrive_le(fabrique, lea, datetime(2026, 10, 17, 9, tzinfo=UTC), entre_le=date(2026, 11, 1))

    assert jours_vides(fabrique, lea.id) == [date(2026, 10, 17), date(2026, 10, 18), date(2026, 10, 19)]


def test_sans_profil_aucun_jour_n_est_vide(fabrique: Fabrique) -> None:
    assert jours_vides(fabrique, uuid4()) == []


# ── L'heure de la relance ───────────────────────────────────────────────────


def utc(*champs: int) -> datetime:
    return datetime(*champs, tzinfo=UTC)


@pytest.mark.parametrize(
    ("instant", "envoi"),
    [
        pytest.param(utc(2026, 12, 14, 9), utc(2026, 12, 14, 9), id="hiver_9h"),
        pytest.param(utc(2026, 12, 14, 8), None, id="hiver_8h"),
        pytest.param(utc(2026, 7, 14, 8), utc(2026, 7, 14, 8), id="ete_8h"),
        pytest.param(utc(2026, 7, 14, 9), None, id="ete_9h"),
        pytest.param(utc(2026, 10, 25, 8), None, id="passage_a_l_hiver_8h"),
        pytest.param(utc(2026, 10, 25, 9), utc(2026, 10, 25, 9), id="passage_a_l_hiver_9h"),
        pytest.param(utc(2027, 3, 28, 8), utc(2027, 3, 28, 8), id="passage_a_l_ete_8h"),
        pytest.param(utc(2027, 3, 28, 9), None, id="passage_a_l_ete_9h"),
        pytest.param(utc(2026, 12, 14, 9, 59, 59), utc(2026, 12, 14, 9), id="fin_de_l_heure"),
        pytest.param(utc(2026, 12, 14, 10), None, id="onze_heures"),
    ],
)
def test_la_relance_ne_part_que_dans_l_heure_de_dix_heures_a_paris(
    instant: datetime, envoi: datetime | None, essai: psycopg.Connection[Any]
) -> None:
    ligne = essai.execute("select private.envoi_de_la_relance(%s)", (instant,)).fetchone()

    assert ligne == (envoi,)


# ── La planification ────────────────────────────────────────────────────────


def abonne(fabrique: Fabrique, personne: Personne) -> None:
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


def demain_a_paris(heure: time) -> datetime:
    return datetime.combine(datetime.now(PARIS).date() + timedelta(days=1), heure, tzinfo=PARIS)


def planifie(essai: psycopg.Connection[Any], instant: datetime) -> None:
    essai.execute("select private.planifie_la_relance_des_journees(%s)", (instant,))


def relances(essai: psycopg.Connection[Any], personne: Personne) -> list[tuple[Any, ...]]:
    return essai.execute(
        "select dedupe_key, state, send_at, deadline_at from public.push_outbox"
        " where person_id = %s and kind = %s",
        (personne.id, RELANCE),
    ).fetchall()


@pytest.fixture
def abonnee(fabrique: Fabrique) -> Personne:
    """Arrivée aujourd'hui et abonnée : demain, aujourd'hui sera son seul jour vide."""
    personne = fabrique.personne(fabrique.foyer())
    abonne(fabrique, personne)
    return personne


@pytest.mark.serie("met en file la relance de toutes les personnes abonnées de la base")
def test_la_relance_est_mise_en_file_pour_dix_heures_et_vit_jusqu_a_vingt_deux_heures(
    fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    instant = demain_a_paris(time(10, 20))

    planifie(essai, instant)

    assert relances(essai, abonnee) == [
        (
            f"jour:{instant.date().isoformat()}",
            "queued",
            demain_a_paris(time(10)),
            demain_a_paris(time(22)),
        )
    ]


@pytest.mark.serie("met en file la relance de toutes les personnes abonnées de la base")
def test_le_type_et_la_duree_de_vie_mis_en_file_sont_ceux_du_registre_de_la_passe(
    fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    planifie(essai, demain_a_paris(time(10, 20)))

    [(_, _, envoi, echeance)] = relances(essai, abonnee)
    definition = DEFINITIONS[TypeDePush(RELANCE)]
    assert (echeance - envoi).total_seconds() == definition.ttl_s


@pytest.mark.serie("met en file la relance de toutes les personnes abonnées de la base")
@pytest.mark.parametrize("heure", [time(9, 59, 59), time(11)], ids=["neuf_heures", "onze_heures"])
def test_hors_de_dix_heures_a_paris_rien_n_est_mis_en_file(
    heure: time, fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    planifie(essai, demain_a_paris(heure))

    assert relances(essai, abonnee) == []


@pytest.mark.serie("met en file la relance de toutes les personnes abonnées de la base")
def test_une_seule_relance_par_jour_et_par_personne(
    fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    planifie(essai, demain_a_paris(time(10, 5)))
    planifie(essai, demain_a_paris(time(10, 55)))

    assert len(relances(essai, abonnee)) == 1


@pytest.mark.serie("met en file la relance de toutes les personnes abonnées de la base")
def test_sans_jour_vide_rien_n_est_mis_en_file(
    fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    case(fabrique, abonnee, datetime.now(PARIS).date())

    planifie(essai, demain_a_paris(time(10, 20)))

    assert relances(essai, abonnee) == []


# ── La condition et les paramètres, à l'envoi ───────────────────────────────


def en_file(essai: psycopg.Connection[Any], personne: Personne, cle: str | None) -> UUID:
    ligne = essai.execute(
        """
        insert into public.push_outbox (subscription_id, person_id, kind, dedupe_key, deadline_at)
        select id, person_id, %s, %s, now() + interval '1 hour'
          from public.push_subscription where person_id = %s
        returning id
        """,
        (RELANCE, cle, personne.id),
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


def test_la_relance_est_inscrite_avec_sa_condition_et_ses_parametres(essai: psycopg.Connection[Any]) -> None:
    ligne = essai.execute(
        "select condition_fn, parametres_fn from private.push_registre_sql where kind = %s", (RELANCE,)
    ).fetchone()

    assert ligne == (
        "private.push_condition_relance_des_journees",
        "private.push_parametres_relance_des_journees",
    )


def test_la_condition_tombe_des_que_le_dernier_jour_vide_est_note(
    fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    arrive_le(fabrique, abonnee, datetime(2026, 10, 19, 8, tzinfo=UTC))
    ligne_id = en_file(essai, abonnee, f"jour:{JOUR.isoformat()}")
    assert condition(essai, ligne_id) is True

    essai.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, eaten_at)"
        " values (%s, %s, %s, 'dejeuner', 'mange', now())",
        (abonnee.foyer_id, abonnee.id, JOUR - timedelta(days=1)),
    )

    assert condition(essai, ligne_id) is False


@pytest.mark.parametrize(
    "cle", [None, "jour:hier", "jour:2026-02-30", "arrivee:2026-10-20", "jour:2026-10-20;"]
)
def test_une_cle_qui_n_est_pas_un_jour_rend_la_condition_fausse(
    cle: str | None, fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    arrive_le(fabrique, abonnee, datetime(2026, 9, 1, 12, tzinfo=UTC))

    assert condition(essai, en_file(essai, abonnee, cle)) is False


@pytest.mark.parametrize(
    ("vides", "attendus"),
    [
        pytest.param([1], {"jours": 1, "forme": "hier"}, id="hier"),
        pytest.param([3], {"jours": 1, "forme": "un_autre_jour"}, id="un_autre_jour"),
        pytest.param([1, 3], {"jours": 2, "forme": "plusieurs"}, id="deux_jours"),
        pytest.param([1, 2, 3, 4, 5, 6, 7], {"jours": 7, "forme": "plusieurs"}, id="sept_jours"),
    ],
)
def test_les_parametres_disent_le_prenom_le_nombre_de_jours_vides_et_la_forme(
    vides: list[int],
    attendus: dict[str, Any],
    fabrique: Fabrique,
    abonnee: Personne,
    essai: psycopg.Connection[Any],
) -> None:
    arrive_le(fabrique, abonnee, datetime(2026, 9, 1, 12, tzinfo=UTC))
    fabrique.admin.execute(
        "update public.user_profile set display_name = 'Léa Martin' where id = %s", (abonnee.id,)
    )
    for n in range(1, 8):
        if n not in vides:
            case(fabrique, abonnee, JOUR - timedelta(days=n))

    ligne_id = en_file(essai, abonnee, f"jour:{JOUR.isoformat()}")

    assert parametres(essai, ligne_id) == {"prenom": "Léa", **attendus}


def test_sans_jour_vide_les_parametres_ne_disent_que_le_prenom(
    fabrique: Fabrique, abonnee: Personne, essai: psycopg.Connection[Any]
) -> None:
    arrive_le(fabrique, abonnee, datetime(2026, 10, 19, 8, tzinfo=UTC))
    case(fabrique, abonnee, JOUR - timedelta(days=1))
    fabrique.admin.execute("update public.user_profile set display_name = 'Sam' where id = %s", (abonnee.id,))

    assert parametres(essai, en_file(essai, abonnee, f"jour:{JOUR.isoformat()}")) == {"prenom": "Sam"}


@pytest.mark.parametrize(
    ("forme", "gardee"),
    [("hier", True), ("plusieurs", True), ("un_autre_jour", True), ("demain", False), (3, False)],
)
def test_la_forme_ne_passe_la_borne_que_si_elle_est_connue(
    forme: Any, gardee: bool, essai: psycopg.Connection[Any]
) -> None:
    ligne = essai.execute(
        "select private.borne_les_parametres_push(%s)", (Jsonb({"forme": forme}),)
    ).fetchone()

    assert ligne == ({"forme": forme} if gardee else {},)


# ── Le planificateur ────────────────────────────────────────────────────────


def test_la_relance_est_planifiee_a_huit_et_neuf_heures_utc_quand_pg_cron_est_la(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    if admin.execute("select 1 from pg_extension where extname = 'pg_cron'").fetchone() is None:
        pytest.skip("pg_cron absent : la migration passe sans planifier, et le dit en avertissement")

    jobs = admin.execute(
        "select jobname, schedule, command, active from cron.job where jobname like 'relance-journees-%%'"
        " order by jobname"
    ).fetchall()

    assert jobs == [
        ("relance-journees-08", "0 8 * * *", "select private.planifie_la_relance_des_journees()", True),
        ("relance-journees-09", "0 9 * * *", "select private.planifie_la_relance_des_journees()", True),
    ]
