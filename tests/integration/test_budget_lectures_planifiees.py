"""Les lectures planifiées et la file de fermeture (0204) : ce qui est dû, le réveil et l'état qu'il laisse.

Tout se joue dans la transaction annulée de la scène : les connexions, le coffre et les requêtes de `pg_net`
n'en sortent jamais (le processus de `pg_net` ne lit que des requêtes validées). Les heures sont celles de
Paris, où vivent les créneaux ; les lectures passées se posent en direct, comme la base les aurait gardées.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from _budget_banque import Scene, compte
from psycopg.types.json import Jsonb

from popote_api.security import signature

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("vide les connexions bancaires et lance les passes globales"),
]

PARIS = ZoneInfo("Europe/Paris")
CHEMIN = "/internal/budget/readings"
SECRET = "s" * 40
ADRESSE = "https://api.essai.test"


def paris(quand: str) -> datetime:
    return datetime.fromisoformat(quand).replace(tzinfo=PARIS)


def connectee(
    scene: Scene, personne: UUID, *, usage: str = "joint", comptes: int = 1, premier: int = 10
) -> UUID:
    """Une connexion qui a déjà lu une fois (`connected`), sans lecture gardée."""
    # Les empreintes du joint (ordinal 0) et des perso (`premier` et suivants) ne se croisent jamais.
    proposes = [compte(0)] if usage == "joint" else [compte(premier + n) for n in range(comptes)]
    connexion, _ = scene.branche(personne, usage=usage, comptes=proposes)
    scene.un(
        "update public.budget_bank_connection set state = 'connected', version = version + 1"
        " where id = %s returning id",
        connexion,
    )
    return connexion


def tentative(
    scene: Scene, connexion: UUID, genre: str, debut: datetime, issue: str = "failed", *, requetes: int = 1
) -> None:
    """Une lecture que la base a gardée ; `running` : pas encore finie."""
    scene.un(
        "insert into public.budget_bank_read"
        " (id, connection_id, kind, with_psu, started_at, finished_at, outcome, request_count)"
        " values (%s, %s, %s, false, %s, %s, %s, %s) returning id",
        uuid4(), connexion, genre, debut, None if issue == "running" else debut + timedelta(seconds=5), issue,
        requetes,
    )  # fmt: skip


def dues(scene: Scene, instant: datetime, limite: int = 100) -> list[tuple[UUID, str]]:
    scene.en_tant_que("service_role")
    lignes = scene.cx.execute(
        "select connection_id, kind from public.budget_lectures_du_jour(%s, %s)", (instant, limite)
    ).fetchall()
    return [(connexion, genre) for connexion, genre in lignes]


def due(scene: Scene, connexion: UUID, instant: datetime) -> str | None:
    """Le genre de lecture dû pour cette connexion, `None` sinon (la pile locale est partagée)."""
    return next((genre for c, genre in dues(scene, instant) if c == connexion), None)


def lit_par_le_service(
    scene: Scene, connexion: UUID, genre: str, instant: datetime, issue: str
) -> dict[str, Any]:
    """Le tour du service, de bout en bout dans la base : réserver, puis ranger l'issue sans opération."""
    scene.en_tant_que("service_role")
    reservation = scene.appel(
        "select public.budget_reserve_une_lecture_de_service(%s, %s, %s)", connexion, genre, instant
    )
    assert reservation["status"] == "ok", reservation
    return scene.appel(
        "select public.budget_range_une_lecture(null, %s, %s, 1, 1, 1, %s, %s, false)",
        reservation["read_id"], Jsonb([]), issue, instant + timedelta(seconds=5),
    )  # fmt: skip


# ── Les créneaux ──────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("heure", "attendu"),
    [
        ("2026-12-02T06:59", None),
        ("2026-12-02T07:00", "morning"),
        ("2026-12-02T11:59", "morning"),
        ("2026-12-02T12:00", None),
        ("2026-12-02T14:00", None),
        ("2026-12-02T20:59", None),
        ("2026-12-02T21:00", "evening"),
        ("2026-12-02T23:30", "evening"),
        ("2026-12-03T02:59", "evening"),
        ("2026-12-03T03:00", None),
    ],
)
def test_une_connexion_n_est_due_que_dans_ses_creneaux(scene: Scene, heure: str, attendu: str | None) -> None:
    connexion = connectee(scene, scene.f.sam)

    assert due(scene, connexion, paris(heure)) == attendu


@pytest.mark.parametrize(
    ("utc", "attendu"),
    [
        # Samedi 24/10/2026, heure d'été : 21 h à Paris = 19 h UTC.
        ("2026-10-24T18:59:00+00:00", None),
        ("2026-10-24T19:00:00+00:00", "evening"),
        # Dimanche 25/10/2026, heure d'hiver : 19 h UTC = 20 h à Paris, 21 h à Paris = 20 h UTC.
        ("2026-10-25T19:00:00+00:00", None),
        ("2026-10-25T20:00:00+00:00", "evening"),
        # La nuit du changement : 2 h 30 (heure d'hiver) est encore dans le soir de 21 h (heure d'été).
        ("2026-10-25T01:30:00+00:00", "evening"),
        ("2026-10-25T02:00:00+00:00", None),
    ],
)
def test_le_changement_d_heure_suit_paris(scene: Scene, utc: str, attendu: str | None) -> None:
    connexion = connectee(scene, scene.f.sam)

    assert due(scene, connexion, datetime.fromisoformat(utc)) == attendu


def test_la_tentative_du_soir_d_avant_le_changement_d_heure_compte_dans_son_creneau(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "evening", datetime.fromisoformat("2026-10-24T19:05:00+00:00"), "ok")

    assert due(scene, connexion, datetime.fromisoformat("2026-10-25T01:30:00+00:00")) is None


# ── Une fois par créneau, une reprise ─────────────────────────────────────────────────────────────────
def test_une_lecture_du_matin_reussie_n_est_plus_due_ce_matin_mais_le_soir(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    lit_par_le_service(scene, connexion, "morning", paris("2026-12-02T07:05"), "ok")

    assert due(scene, connexion, paris("2026-12-02T08:05")) is None
    assert due(scene, connexion, paris("2026-12-02T11:59")) is None
    assert due(scene, connexion, paris("2026-12-02T21:05")) == "evening"
    assert due(scene, connexion, paris("2026-12-03T07:05")) == "morning"


def test_une_lecture_partielle_vaut_le_tour(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "evening", paris("2026-12-02T21:05"), "partial")

    assert due(scene, connexion, paris("2026-12-02T23:05")) is None


def test_un_echec_a_21_h_se_reprend_une_fois_60_minutes_plus_tard(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    lit_par_le_service(scene, connexion, "evening", paris("2026-12-02T21:00"), "unreachable")

    assert due(scene, connexion, paris("2026-12-02T21:59")) is None
    assert due(scene, connexion, paris("2026-12-02T22:00:05")) == "retry"

    lit_par_le_service(scene, connexion, "retry", paris("2026-12-02T22:05"), "unreachable")

    assert due(scene, connexion, paris("2026-12-02T23:05")) is None
    assert due(scene, connexion, paris("2026-12-03T02:59")) is None
    assert due(scene, connexion, paris("2026-12-03T07:00")) == "morning"


def test_une_reprise_reussie_ferme_le_creneau(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "morning", paris("2026-12-02T07:05"))
    tentative(scene, connexion, "retry", paris("2026-12-02T08:05"), "ok")

    assert due(scene, connexion, paris("2026-12-02T10:05")) is None


def test_une_reprise_ne_depasse_pas_le_plafond_de_quatre_requetes(scene: Scene) -> None:
    """Deux tours joints de 2 requêtes (un compte et son solde) en 24 h : le plafond de 4 est atteint."""
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "evening", paris("2026-12-01T21:05"), "ok", requetes=2)
    tentative(scene, connexion, "morning", paris("2026-12-02T07:05"), "unreachable", requetes=2)

    assert due(scene, connexion, paris("2026-12-02T09:05")) is None


def test_le_plafond_n_arrete_pas_le_tour_du_creneau(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "user", paris("2026-12-02T18:00"), "ok", requetes=4)

    assert due(scene, connexion, paris("2026-12-02T21:05")) == "evening"


def test_une_reprise_devient_inutile_apres_un_actualiser_reussi(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "evening", paris("2026-12-02T21:05"))
    tentative(scene, connexion, "user", paris("2026-12-02T21:30"), "ok")

    assert due(scene, connexion, paris("2026-12-02T22:10")) is None


def test_une_lecture_en_cours_n_est_pas_due(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "user", paris("2026-12-02T07:04:30"), "running")

    assert due(scene, connexion, paris("2026-12-02T07:05")) is None
    # Oubliée (plus de 120 s, le bail de la réservation, qui la fermera) : elle ne retient plus le tour.
    assert due(scene, connexion, paris("2026-12-02T07:06:31")) == "morning"


def test_un_tour_oublie_en_cours_compte_comme_un_echec(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    tentative(scene, connexion, "morning", paris("2026-12-02T07:10"), "running")

    assert due(scene, connexion, paris("2026-12-02T08:09")) is None
    assert due(scene, connexion, paris("2026-12-02T08:10")) == "retry"


def test_une_banque_qui_a_limite_le_debit_n_est_plus_lue_pendant_six_heures(scene: Scene) -> None:
    connexion = connectee(scene, scene.f.sam)
    lit_par_le_service(scene, connexion, "evening", paris("2026-12-02T21:05"), "rate_limited")

    assert due(scene, connexion, paris("2026-12-03T02:59")) is None
    assert due(scene, connexion, paris("2026-12-03T07:05")) == "morning"


@pytest.mark.parametrize("etat", ["reading", "unreachable", "expired"])
def test_seules_les_connexions_qui_lisent_sont_dues(scene: Scene, etat: str) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    if etat != "reading":
        scene.un(
            "update public.budget_bank_connection set state = %s, version = version + 1"
            " where id = %s returning id",
            etat,
            connexion,
        )

    assert due(scene, connexion, paris("2026-12-02T07:05")) == ("morning" if etat == "unreachable" else None)


# ── Le joint et les perso ─────────────────────────────────────────────────────────────────────────────
def test_le_joint_passe_avant_les_perso_et_la_limite_garde_le_reste(scene: Scene) -> None:
    perso = connectee(scene, scene.f.lea, usage="personal")
    joint = connectee(scene, scene.f.sam)
    a_moi = {perso, joint}

    tous = [c for c, _ in dues(scene, paris("2026-12-02T07:05")) if c in a_moi]

    assert tous == [joint, perso]
    assert dues(scene, paris("2026-12-02T07:05"), 0) == []


def test_une_lecture_perso_manquee_ne_retarde_jamais_le_joint_ni_l_inverse(scene: Scene) -> None:
    joint = connectee(scene, scene.f.sam)
    perso = connectee(scene, scene.f.lea, usage="personal", comptes=2)
    tentative(scene, perso, "evening", paris("2026-12-02T21:05"))
    tentative(scene, perso, "retry", paris("2026-12-02T22:05"))
    tentative(scene, joint, "evening", paris("2026-12-02T21:05"), "ok", requetes=2)

    assert due(scene, joint, paris("2026-12-03T07:05")) == "morning"
    assert due(scene, perso, paris("2026-12-02T23:05")) is None

    tentative(scene, joint, "morning", paris("2026-12-03T07:05"))
    assert due(scene, perso, paris("2026-12-03T07:05")) == "morning"


def test_un_perso_qui_perd_l_acces_expire_sans_toucher_le_joint(scene: Scene) -> None:
    joint = connectee(scene, scene.f.sam)
    perso = connectee(scene, scene.f.lea, usage="personal")

    lit_par_le_service(scene, perso, "morning", paris("2026-12-02T07:05"), "lost_access")

    assert scene.etat(perso)[0] == "expired"
    assert scene.un("select count(*) from public.budget_bank_secret where connection_id = %s", perso) == (0,)
    assert scene.etat(joint)[0] == "connected"
    assert due(scene, joint, paris("2026-12-02T08:05")) == "morning"
    assert due(scene, perso, paris("2026-12-02T08:05")) is None


# ── La file de fermeture ──────────────────────────────────────────────────────────────────────────────
def fermeture(scene: Scene, *, attendue: datetime, purge: datetime) -> UUID:
    ligne = scene.un(
        "insert into public.budget_bank_closure (key_id, session_enc, aad, next_attempt_at, purge_at)"
        " values (1, '\\x01', %s, %s, %s) returning id",
        f"budget_bank_secret|session|{uuid4()}", attendue, purge,
    )  # fmt: skip
    assert ligne is not None
    identifiant: UUID = ligne[0]
    return identifiant


def prises(scene: Scene, instant: datetime, limite: int = 100) -> list[UUID]:
    scene.en_tant_que("service_role")
    return [ligne[0] for ligne in scene.cx.execute(
        "select * from public.budget_prend_les_fermetures(%s, %s)", (instant, limite)
    ).fetchall()]  # fmt: skip


def note(scene: Scene, fermeture_id: UUID, ok: bool, instant: datetime) -> None:
    scene.en_tant_que("service_role")
    scene.cx.execute("select public.budget_note_la_fermeture(%s, %s, %s)", (fermeture_id, ok, instant))


def test_une_fermeture_prise_ne_l_est_pas_deux_fois_avant_deux_minutes(scene: Scene) -> None:
    t = paris("2026-12-02T14:00")
    echue = fermeture(scene, attendue=t - timedelta(minutes=1), purge=t + timedelta(days=7))
    a_venir = fermeture(scene, attendue=t + timedelta(minutes=1), purge=t + timedelta(days=7))

    assert echue in prises(scene, t)
    assert a_venir not in prises(scene, t)
    assert echue not in prises(scene, t + timedelta(seconds=119))
    # Une passe coupée avant de noter : la suivante la reprend, sans compter d'essai.
    assert echue in prises(scene, t + timedelta(minutes=2))
    assert scene.un("select attempts from public.budget_bank_closure where id = %s", echue) == (0,)


def test_une_fermeture_en_echec_se_reprend_a_une_six_et_vingt_quatre_heures_puis_attend_l_effacement(
    scene: Scene,
) -> None:
    t = paris("2026-12-02T14:00")
    f = fermeture(scene, attendue=t, purge=t + timedelta(days=7))

    for attente in (timedelta(hours=1), timedelta(hours=6), timedelta(hours=24)):
        assert f in prises(scene, t)
        note(scene, f, False, t)
        assert f not in prises(scene, t + attente - timedelta(seconds=1))
        t += attente
    assert f in prises(scene, t)
    note(scene, f, False, t)

    assert f not in prises(scene, t + timedelta(days=5))
    assert scene.un("select attempts, done_at from public.budget_bank_closure where id = %s", f) == (4, None)


def test_une_fermeture_reussie_n_est_plus_reprise(scene: Scene) -> None:
    t = paris("2026-12-02T14:00")
    f = fermeture(scene, attendue=t, purge=t + timedelta(days=7))
    assert f in prises(scene, t)

    note(scene, f, True, t)
    note(scene, f, False, t)

    assert scene.un("select attempts, done_at from public.budget_bank_closure where id = %s", f) == (1, t)
    assert f not in prises(scene, t + timedelta(days=2))


def test_a_purge_at_la_session_s_efface_fermee_ou_non(scene: Scene) -> None:
    t = paris("2026-12-09T14:00")
    echouee = fermeture(scene, attendue=t - timedelta(days=1), purge=t)
    reussie = fermeture(scene, attendue=t - timedelta(days=7), purge=t - timedelta(minutes=1))
    gardee = fermeture(scene, attendue=t + timedelta(hours=1), purge=t + timedelta(seconds=1))
    scene.un("update public.budget_bank_closure set done_at = %s where id = %s returning id", t, reussie)
    scene.un("select set_config('popote.maintenant', %s, true)", t.isoformat())

    assert echouee not in prises(scene, t)
    scene.en_tant_que("service_role")
    assert (
        scene.cx.execute("select * from public.budget_secret_de_fermeture(%s)", (echouee,)).fetchall() == []
    )
    scene.un("select private.budget_purge_la_banque()")

    restantes = scene.un(
        "select array_agg(id) from public.budget_bank_closure where id in (%s, %s, %s)",
        echouee,
        reussie,
        gardee,
    )
    assert restantes == ([gardee],)


# ── Le réveil ─────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def seule(scene: Scene) -> Scene:
    """Sur la pile partagée, ce que d'autres ont laissé ne compte pas (la transaction est annulée)."""
    scene.un("delete from public.budget_bank_connection returning 1")
    scene.un("delete from public.budget_bank_closure returning 1")
    scene.un("delete from private.budget_reveil_passe returning 1")
    return scene


def a_l_heure(scene: Scene, instant: datetime) -> None:
    scene.un("select set_config('popote.maintenant', %s, true)", instant.isoformat())


def pose_les_secrets(scene: Scene) -> None:
    scene.un("select vault.create_secret(%s, 'popote_internal_base_url')", ADRESSE)
    scene.un("select vault.create_secret(%s, 'popote_internal_secret')", SECRET)


def reveille(scene: Scene) -> None:
    scene.un("select private.budget_reveille_la_lecture()")


def passes(scene: Scene) -> list[str]:
    scene.cx.execute("reset role")
    return [ligne[0] for ligne in scene.cx.execute(
        "select statut from private.budget_reveil_passe order by id"
    ).fetchall()]  # fmt: skip


def appels(scene: Scene) -> list[dict[str, Any]]:
    scene.cx.execute("reset role")
    curseur = scene.cx.execute(
        "select q.url, q.headers, q.body from net.http_request_queue q"
        " join private.budget_reveil_passe p on p.requete_id = q.id order by q.id"
    )
    noms = [colonne.name for colonne in curseur.description or []]
    return [dict(zip(noms, ligne, strict=True)) for ligne in curseur.fetchall()]


def repond(scene: Scene, statut: int) -> None:
    """`pg_net` a noté la réponse du dernier appel."""
    scene.un(
        "insert into net._http_response (id, status_code, timed_out)"
        " select requete_id, %s, false from private.budget_reveil_passe"
        " order by id desc limit 1 returning id",
        statut,
    )


def etat_du_reveil(scene: Scene) -> str:
    scene.en_tant_que("service_role")
    ligne = scene.cx.execute("select public.budget_etat_du_reveil(public.maintenant())").fetchone()
    assert ligne is not None
    etat: str = ligne[0]
    return etat


def test_rien_de_du_aucun_appel_et_aucune_trace(seule: Scene) -> None:
    pose_les_secrets(seule)
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T14:05"))

    reveille(seule)

    assert passes(seule) == []
    assert etat_du_reveil(seule) == "inactif_sans_travail"


def test_une_lecture_due_un_appel_signe_vers_la_route(seule: Scene) -> None:
    pose_les_secrets(seule)
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T07:05"))

    reveille(seule)

    assert passes(seule) == ["appelee"]
    (appel,) = appels(seule)
    assert appel["url"] == ADRESSE + CHEMIN
    maintenant = seule.un("select extract(epoch from now())")
    assert maintenant is not None
    en_tete = signature.lit_l_en_tete(appel["headers"][signature.EN_TETE], float(maintenant[0]))
    signature.verifie((SECRET.encode(),), en_tete, "POST", CHEMIN.encode(), bytes(appel["body"]))
    assert etat_du_reveil(seule) == "ok"


def test_une_fermeture_echue_reveille_meme_hors_creneau(seule: Scene) -> None:
    pose_les_secrets(seule)
    t = paris("2026-12-02T14:05")
    fermeture(seule, attendue=t - timedelta(minutes=10), purge=t + timedelta(days=7))
    a_l_heure(seule, t)

    reveille(seule)

    assert passes(seule) == ["appelee"]


def test_deux_passes_a_trente_secondes_un_seul_appel(seule: Scene) -> None:
    pose_les_secrets(seule)
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T07:05"))
    reveille(seule)
    a_l_heure(seule, paris("2026-12-02T07:05:30"))

    reveille(seule)

    assert len(appels(seule)) == 1


def test_apres_un_refus_pas_de_nouvel_appel_avant_cinq_minutes(seule: Scene) -> None:
    pose_les_secrets(seule)
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T07:05"))
    reveille(seule)
    repond(seule, 404)

    a_l_heure(seule, paris("2026-12-02T07:09:59"))
    reveille(seule)
    assert len(appels(seule)) == 1
    assert etat_du_reveil(seule) == "appel_echoue"

    a_l_heure(seule, paris("2026-12-02T07:10:01"))
    reveille(seule)
    assert len(appels(seule)) == 2


def test_sans_secret_une_ligne_le_dit_et_rien_ne_part(seule: Scene) -> None:
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T07:05"))

    reveille(seule)

    assert passes(seule) == ["sans_secret"]
    assert appels(seule) == []
    assert etat_du_reveil(seule) == "secret_absent"


def test_un_appel_qui_a_abouti_laisse_le_reveil_sain(seule: Scene) -> None:
    pose_les_secrets(seule)
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T07:05"))
    reveille(seule)
    repond(seule, 200)
    a_l_heure(seule, paris("2026-12-02T07:40"))

    assert etat_du_reveil(seule) == "ok"


def test_un_appel_sans_reponse_apres_deux_minutes_a_echoue(seule: Scene) -> None:
    pose_les_secrets(seule)
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T07:05"))
    reveille(seule)
    a_l_heure(seule, paris("2026-12-02T07:08"))

    assert etat_du_reveil(seule) == "appel_echoue"


def test_du_travail_trop_neuf_pour_le_job_n_est_pas_une_panne(seule: Scene) -> None:
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T07:50"))

    assert etat_du_reveil(seule) == "ok"


def test_du_travail_qui_attend_plus_d_une_heure_sans_passe_dit_que_le_job_s_est_arrete(seule: Scene) -> None:
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T08:06"))

    assert etat_du_reveil(seule) == "jamais_appele"


def test_l_etat_ne_voit_pas_une_passe_posterieure_a_son_instant(seule: Scene) -> None:
    connectee(seule, seule.f.sam)
    a_l_heure(seule, paris("2026-12-02T08:30"))
    reveille(seule)

    a_l_heure(seule, paris("2026-12-02T08:06"))
    assert etat_du_reveil(seule) == "jamais_appele"


def test_les_jobs_sont_planifies(scene: Scene) -> None:
    jobs = scene.cx.execute(
        "select jobname, schedule, command from cron.job"
        " where jobname in ('budget-lecture', 'budget-banque-purge') order by jobname"
    ).fetchall()

    assert jobs == [
        ("budget-banque-purge", "35 * * * *", "select private.budget_purge_la_banque()"),
        ("budget-lecture", "5 * * * *", "select private.budget_reveille_la_lecture()"),
    ]


# ── Le bilan de la passe ──────────────────────────────────────────────────────────────────────────────
def bilan(scene: Scene, instant: datetime) -> tuple[int, int]:
    scene.en_tant_que("service_role")
    ligne = scene.cx.execute("select * from public.budget_bilan_des_lectures(%s)", (instant,)).fetchone()
    assert ligne is not None
    return ligne[0], ligne[1]


def test_le_bilan_compte_le_travail_du_qui_n_est_pas_pris(seule: Scene) -> None:
    t = paris("2026-12-02T07:05")
    connectee(seule, seule.f.sam)
    connectee(seule, seule.f.lea, usage="personal")
    prise = fermeture(seule, attendue=t - timedelta(minutes=6), purge=t + timedelta(days=7))
    fermeture(seule, attendue=t - timedelta(minutes=5), purge=t + timedelta(days=7))
    fermeture(seule, attendue=t + timedelta(minutes=5), purge=t + timedelta(days=7))
    assert prises(seule, t, 1) == [prise]

    assert bilan(seule, t)[0] == 3


def test_le_bilan_compte_les_consentements_sans_lecture_reussie_depuis_48_heures(seule: Scene) -> None:
    t = paris("2026-12-02T14:00")
    muette = connectee(seule, seule.f.sam)
    lue_a_temps = connectee(seule, seule.f.lea, usage="personal")
    arretee = connectee(seule, seule.f.sam, usage="personal", premier=20)
    seule.un(
        "update public.budget_bank_connection set last_ok_read_at = %s where id = %s returning id",
        t - timedelta(hours=48),
        muette,
    )
    seule.un(
        "update public.budget_bank_connection set last_ok_read_at = %s where id = %s returning id",
        t - timedelta(hours=47),
        lue_a_temps,
    )
    seule.un(
        "update public.budget_bank_connection set state = 'expired', version = version + 1,"
        " last_ok_read_at = %s where id = %s returning id",
        t - timedelta(days=5),
        arretee,
    )

    assert bilan(seule, t)[1] == 1


def test_un_consentement_jamais_lu_compte_depuis_son_branchement(seule: Scene) -> None:
    connexion = connectee(seule, seule.f.sam)
    ligne = seule.un("select created_at from public.budget_bank_connection where id = %s", connexion)
    assert ligne is not None
    branche_le: datetime = ligne[0]

    assert bilan(seule, branche_le + timedelta(hours=47))[1] == 0
    assert bilan(seule, branche_le + timedelta(hours=48))[1] == 1
