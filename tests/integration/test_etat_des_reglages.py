"""L'état des réglages en une lecture (0307, G23a ; R1) : la ligne d'état de chaque carte et ses points."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, DSN_API, connecte
from _fabrique import Fabrique
from _objectifs import JOUR, LENDEMAIN, Foyer, a_paris, comme, deux_membres, identite, quitte_le_foyer, regle
from psycopg import errors

pytestmark = pytest.mark.integration

INSTANT = a_paris(JOUR, 12)
CLE_PUSH = "Z" * 87
SECRET_PUSH = "A" * 22
AUCUN_SIGNALEMENT = {"open_reports": 0, "fixed_unseen": 0}
COUPEES = {"state": "off", "devices_activated": 0}


def etat(personne: UUID, session: UUID, instant: datetime = INSTANT) -> dict[str, Any]:
    with comme(personne, instant) as cx:
        ligne = cx.execute("select public.etat_des_reglages(%s)", (session,)).fetchone()
    assert ligne is not None
    valeur: dict[str, Any] = ligne[0]
    return valeur


def cartes(personne: UUID, session: UUID, instant: datetime = INSTANT) -> dict[str, Any]:
    valeur: dict[str, Any] = etat(personne, session, instant)["cards"]
    return valeur


def abonne(personne: UUID, session: UUID) -> None:
    with comme(personne, INSTANT) as cx:
        cx.execute(
            "select public.enregistre_mon_abonnement_push(%s, %s, %s, %s)",
            (f"https://push.example.test/send/{uuid4().hex}", CLE_PUSH, SECRET_PUSH, session),
        )


def signale(personne: UUID, session: UUID) -> UUID:
    identifiant = uuid4()
    with comme(personne, INSTANT) as cx:
        ligne = cx.execute(
            "select o_status from public.cree_un_signalement(%s, %s, 'cuisine', '1.0.0', '{}', %s)",
            (identifiant, "Le minuteur n'a pas sonné.", session),
        ).fetchone()
    assert ligne == ("done",)
    return identifiant


def membres(fabrique: Fabrique, foyer_id: UUID, moi: UUID) -> list[dict[str, Any]]:
    """Les membres dans l'ordre de `GET /household` : le responsable, puis l'ancienneté."""
    lignes = fabrique.admin.execute(
        "select display_name, color_slot, id = %s from public.user_profile where household_id = %s"
        " order by (role = 'owner') desc, created_at, id",
        (moi, foyer_id),
    ).fetchall()
    return [{"first_name": nom, "color_slot": couleur, "is_me": moi_} for nom, couleur, moi_ in lignes]


def foyer_de(fabrique: Fabrique, personne: UUID) -> UUID:
    ligne = fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", (personne,)
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


@pytest.fixture
def foyer(fabrique: Fabrique) -> Foyer:
    return deux_membres(fabrique)


@pytest.fixture
def session(fabrique: Fabrique, foyer: Foyer) -> UUID:
    return fabrique.session(foyer.sam).id


# ── L'assemblage ────────────────────────────────────────────────────────────────────────────────────────────


def test_un_foyer_neuf_a_ses_objectifs_et_sa_cuisine_a_regler(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    foyer_id = foyer_de(fabrique, foyer.sam)
    les_membres = membres(fabrique, foyer_id, foyer.sam)
    (moi,) = [m for m in les_membres if m["is_me"]]

    assert etat(foyer.sam, session) == {
        "person": {"first_name": moi["first_name"], "color_slot": moi["color_slot"]},
        "household": {"members": les_membres, "custom_name": None, "seats_free": 0},
        "cards": {
            "goals": {"state": "to_set", "energy_kcal": None, "protein_g": None, "pending": None},
            "notifications": COUPEES,
            "kitchen": {"state": "to_set", "appliances": [], "supplement": None},
            "household": {"state": "two"},
            "popote": None,
            "help": AUCUN_SIGNALEMENT,
        },
        "dots": {"to_set": ["goals", "kitchen"], "green": []},
    }


def test_chaque_carte_vient_d_un_fournisseur_remplacable_seul(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    carte = {"state": "warn", "remaining_pct": 12, "blocking": None}
    with connecte(DSN_ADMIN) as cx:
        cx.execute(
            "create or replace function private.carte_popote(p_now timestamptz)"
            " returns jsonb language sql stable set search_path = '' as"
            ' $$ select \'{"state": "warn", "remaining_pct": 12, "blocking": null}\'::jsonb $$'
        )
        identite(cx, foyer.sam, INSTANT)
        ligne = cx.execute("select public.etat_des_reglages(%s) -> 'cards'", (session,)).fetchone()
        cx.rollback()

    assert ligne is not None
    assert ligne[0]["popote"] == carte
    assert ligne[0]["goals"]["state"] == "to_set"


# ── Les objectifs ───────────────────────────────────────────────────────────────────────────────────────────


def test_les_objectifs_disent_la_derniere_valeur_et_son_jour_d_effet(foyer: Foyer, session: UUID) -> None:
    regle(foyer.sam, INSTANT, 2400, 160, JOUR)
    assert cartes(foyer.sam, session)["goals"] == {
        "state": "set",
        "energy_kcal": 2400,
        "protein_g": 160,
        "pending": None,
    }

    regle(foyer.sam, a_paris(JOUR, 13), 2200, 150, LENDEMAIN)
    attend = cartes(foyer.sam, session, a_paris(JOUR, 14))
    assert attend["goals"] == {
        "state": "set",
        "energy_kcal": 2200,
        "protein_g": 150,
        "pending": {"effective_from": LENDEMAIN.isoformat()},
    }

    # L'horloge de Popote, au jour de Paris : 23 h 59 attend encore, minuit a pris effet.
    assert cartes(foyer.sam, session, a_paris(JOUR, 23, 59))["goals"]["pending"] is not None
    assert cartes(foyer.sam, session, a_paris(LENDEMAIN, 0))["goals"]["pending"] is None
    assert "goals" not in etat(foyer.sam, session, a_paris(JOUR, 14))["dots"]["to_set"]


def test_lea_ne_lit_ni_les_objectifs_ni_les_signalements_de_sam(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    regle(foyer.sam, INSTANT, 2400, 160, JOUR)
    signale(foyer.sam, session)

    lea = cartes(foyer.lea, fabrique.session(foyer.lea).id)

    assert lea["goals"]["state"] == "to_set"
    assert lea["help"] == AUCUN_SIGNALEMENT


# ── Les notifications ───────────────────────────────────────────────────────────────────────────────────────


def test_sans_abonnement_les_notifications_sont_coupees(foyer: Foyer, session: UUID) -> None:
    assert cartes(foyer.sam, session)["notifications"] == COUPEES


def test_un_abonnement_de_cette_session_est_cet_appareil(foyer: Foyer, session: UUID) -> None:
    abonne(foyer.sam, session)
    assert cartes(foyer.sam, session)["notifications"] == {"state": "this_device", "devices_activated": 1}


def test_un_abonnement_d_une_autre_session_est_un_autre_appareil(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    abonne(foyer.sam, fabrique.session(foyer.sam).id)
    abonne(foyer.sam, fabrique.session(foyer.sam).id)
    assert cartes(foyer.sam, session)["notifications"] == {"state": "other_device", "devices_activated": 2}


def test_l_abonnement_d_une_session_echue_ne_compte_plus(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    echue = fabrique.session(foyer.sam).id
    abonne(foyer.sam, echue)
    fabrique.admin.execute(
        "update public.login_session set expires_at = now() - interval '1 second' where id = %s", (echue,)
    )
    assert cartes(foyer.sam, session)["notifications"] == COUPEES


def test_la_session_d_une_autre_personne_n_est_jamais_cet_appareil(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    session_de_lea = fabrique.session(foyer.lea).id
    abonne(foyer.lea, session_de_lea)
    assert cartes(foyer.sam, session_de_lea)["notifications"] == COUPEES


# ── La cuisine ──────────────────────────────────────────────────────────────────────────────────────────────


def test_une_cuisine_reglee_dit_ses_appareils_et_son_complement(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    foyer_id = foyer_de(fabrique, foyer.sam)
    skyr = fabrique.admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
        " values (%s, 'Skyr', 60, 11, 'g', 1) returning id",
        (foyer_id,),
    ).fetchone()
    assert skyr is not None
    with comme(foyer.sam, INSTANT) as cx:
        assert cx.execute("select etat from public.regle_un_appareil('four', false, null, 0)").fetchone() == (
            "ok",
        )
        assert cx.execute("select etat from public.regle_le_complement(%s, 1)", (skyr[0],)).fetchone() == (
            "ok",
        )
    allumes = fabrique.admin.execute(
        "select array_agg(code order by code) from public.appliance_catalog where code <> 'four'"
    ).fetchone()
    assert allumes is not None

    reglee = etat(foyer.sam, session)

    assert reglee["cards"]["kitchen"] == {
        "state": "set",
        "appliances": allumes[0],
        "supplement": {"name": "Skyr"},
    }
    assert reglee["dots"]["to_set"] == ["goals"]


# ── Le foyer ────────────────────────────────────────────────────────────────────────────────────────────────


def test_seul_dans_son_foyer_il_reste_une_place(fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer()).id
    fabrique.admin.execute(
        "update public.household set custom_name = 'Les Popotiers' where id = %s", (foyer_de(fabrique, sam),)
    )

    reponse = etat(sam, fabrique.session(sam).id)

    assert reponse["cards"]["household"] == {"state": "alone"}
    assert reponse["household"]["custom_name"] == "Les Popotiers"
    assert reponse["household"]["seats_free"] == 1
    assert [m["is_me"] for m in reponse["household"]["members"]] == [True]


# ── Aide et bugs ────────────────────────────────────────────────────────────────────────────────────────────


def test_un_signalement_ouvert_et_un_bug_repare_non_vu_coexistent(
    fabrique: Fabrique, foyer: Foyer, session: UUID
) -> None:
    signale(foyer.sam, session)
    repare = signale(foyer.sam, session)
    ferme = signale(foyer.sam, session)
    fabrique.admin.execute("update public.bug_report set state = 'fixed' where id = %s", (repare,))
    fabrique.admin.execute("update public.bug_report set state = 'closed' where id = %s", (ferme,))

    avant = etat(foyer.sam, session)
    assert avant["cards"]["help"] == {"open_reports": 1, "fixed_unseen": 1}
    assert avant["dots"]["green"] == ["help"]

    with comme(foyer.sam, INSTANT) as cx:
        cx.execute("select public.marque_les_signalements_vus()")

    apres = etat(foyer.sam, session)
    assert apres["cards"]["help"] == {"open_reports": 1, "fixed_unseen": 0}
    assert apres["dots"]["green"] == []


# ── Sans foyer ──────────────────────────────────────────────────────────────────────────────────────────────


def test_sans_foyer_seules_les_notifications_et_l_aide_restent(fabrique: Fabrique, foyer: Foyer) -> None:
    signale(foyer.lea, fabrique.session(foyer.lea).id)
    quitte_le_foyer(foyer.lea)
    session_de_lea = fabrique.session(foyer.lea).id
    abonne(foyer.lea, session_de_lea)

    assert etat(foyer.lea, session_de_lea) == {
        "person": {"first_name": None, "color_slot": None},
        "household": None,
        "cards": {
            "goals": None,
            "notifications": {"state": "this_device", "devices_activated": 1},
            "kitchen": None,
            "household": None,
            "popote": None,
            "help": {"open_reports": 1, "fixed_unseen": 0},
        },
        "dots": {"to_set": [], "green": []},
    }


# ── Les refus ───────────────────────────────────────────────────────────────────────────────────────────────


def test_sans_personne_la_lecture_est_refusee(session: UUID) -> None:
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        with pytest.raises(errors.InvalidAuthorizationSpecification):
            cx.execute("select public.etat_des_reglages(%s)", (session,))


def test_sans_session_la_lecture_est_refusee(foyer: Foyer) -> None:
    with comme(foyer.sam, INSTANT) as cx, pytest.raises(errors.InvalidParameterValue):
        cx.execute("select public.etat_des_reglages(null)")
