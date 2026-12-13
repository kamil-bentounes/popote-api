"""L'état des réglages en une lecture (0307, G23a ; R1) : la ligne d'état de chaque carte et ses points."""

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, DSN_API, connecte
from _fabrique import Fabrique
from _ia import DAY_CAP, Settings
from _objectifs import JOUR, LENDEMAIN, Foyer, a_paris, comme, deux_membres, identite, quitte_le_foyer, regle
from psycopg import errors

pytestmark = pytest.mark.integration

INSTANT = a_paris(JOUR, 12)
CLE_PUSH = "Z" * 87
SECRET_PUSH = "A" * 22
AUCUN_SIGNALEMENT = {"open_reports": 0, "fixed_unseen": 0}
COUPEES = {"state": "off", "devices_activated": 0}
INTACTE = {"state": "ok", "remaining_pct": 100, "blocking": None}
PIRE_CAS_MICROUSD = 1_000


class Chaine:
    """La chaîne de `repondre_directe` que le test pose, les réglages de l'instance, et ce que le foyer a
    dépensé dans les fenêtres d'`INSTANT`, le jour et le mois où l'état se lit."""

    def __init__(self, admin: psycopg.Connection[tuple[Any, ...]], settings: Settings) -> None:
        self.admin = admin
        self.settings = settings

    def maillon(self, *, payant: bool) -> None:
        """Un maillon payant à son niveau, ou gratuit et plus léger : celui qui répond encore en `reduced`."""
        self.admin.execute(
            "insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, pire_cas_microusd,"
            " selectionnable, reduit, pire_cas_unites, lignes_requises, lignes_sante)"
            " values ('repondre_directe', %s, %s, 'equivalent', %s, true, %s,"
            " '{\"requests\": 1}', '{}', '{}')",
            (
                1 if payant else 2,
                f"groq/essai-{uuid4().hex[:12]}",
                PIRE_CAS_MICROUSD if payant else 0,
                not payant,
            ),
        )

    def depense(self, foyer_id: UUID, portee: str, microusd: int) -> None:
        self.admin.execute(
            "insert into public.ia_quota (portee, household_id, debut, consomme_microusd)"
            " select %(portee)s, %(foyer)s,"
            " case %(portee)s when 'foyer_jour' then f.debut_jour else f.debut_mois end, %(microusd)s"
            " from private.ia_fenetres(%(instant)s) f"
            " on conflict (portee, household_id, person_id, debut)"
            " do update set consomme_microusd = excluded.consomme_microusd",
            {"portee": portee, "foyer": foyer_id, "microusd": microusd, "instant": INSTANT},
        )

    def plafond_du_mois(self, foyer_id: UUID) -> int:
        """Le plafond du mois du foyer, en micro-dollars, lu comme `ia_reserve` le lit."""
        ligne = self.admin.execute(
            "select floor(least(h.llm_monthly_cap_eur, %s) * t.usd_par_eur * 1000000)::bigint"
            " from public.household h cross join private.ia_taux_courant(%s) t where h.id = %s",
            (self.settings.amount("ia_plafond_foyer_max_eur"), INSTANT, foyer_id),
        ).fetchone()
        assert ligne is not None
        return int(ligne[0])


@pytest.fixture
def chaine(mirror: psycopg.Connection[tuple[Any, ...]], settings: Settings) -> Chaine:
    """Popote payante seule dans la chaîne, l'assistant allumé, des plafonds connus et aucun seuil jaune."""
    settings.set("ia_seuil_jaune_pct", {"percent": None})
    resultat = Chaine(mirror, settings)
    resultat.maillon(payant=True)
    return resultat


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
    fabrique: Fabrique, foyer: Foyer, session: UUID, chaine: Chaine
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
            "popote": INTACTE,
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


# ── Popote et moi ───────────────────────────────────────────────────────────────────────────────────────────


def test_la_carte_popote_dit_ce_qui_reste_au_foyer_le_meme_pour_ses_deux_membres(
    fabrique: Fabrique, foyer: Foyer, session: UUID, chaine: Chaine
) -> None:
    chaine.depense(foyer_de(fabrique, foyer.sam), "foyer_jour", DAY_CAP * 3 // 10)

    de_sam = cartes(foyer.sam, session)["popote"]
    de_lea = cartes(foyer.lea, fabrique.session(foyer.lea).id)["popote"]

    assert de_sam == de_lea == {"state": "ok", "remaining_pct": 70, "blocking": None}


def test_le_reste_de_la_carte_est_le_plus_bas_des_deux_fenetres(
    fabrique: Fabrique, foyer: Foyer, session: UUID, chaine: Chaine
) -> None:
    foyer_id = foyer_de(fabrique, foyer.sam)
    chaine.depense(foyer_id, "foyer_jour", DAY_CAP // 10)
    chaine.depense(foyer_id, "foyer_mois", chaine.plafond_du_mois(foyer_id) * 6 // 10)

    assert cartes(foyer.sam, session)["popote"] == {"state": "ok", "remaining_pct": 40, "blocking": None}


def test_sans_seuil_pose_la_carte_n_est_jamais_jaune(
    fabrique: Fabrique, foyer: Foyer, session: UUID, chaine: Chaine
) -> None:
    chaine.depense(foyer_de(fabrique, foyer.sam), "foyer_jour", DAY_CAP * 99 // 100)

    assert cartes(foyer.sam, session)["popote"] == {"state": "ok", "remaining_pct": 1, "blocking": None}


def test_la_carte_passe_au_jaune_sous_le_seuil_et_pas_a_sa_borne(
    fabrique: Fabrique, foyer: Foyer, session: UUID, chaine: Chaine
) -> None:
    foyer_id = foyer_de(fabrique, foyer.sam)
    chaine.settings.set("ia_seuil_jaune_pct", {"percent": 20})

    chaine.depense(foyer_id, "foyer_jour", DAY_CAP * 80 // 100)
    a_la_borne = cartes(foyer.sam, session)["popote"]
    chaine.depense(foyer_id, "foyer_jour", DAY_CAP * 81 // 100)
    dessous = cartes(foyer.sam, session)["popote"]

    assert a_la_borne == {"state": "ok", "remaining_pct": 20, "blocking": None}
    assert dessous == {"state": "warn", "remaining_pct": 19, "blocking": None}


def _jour_atteint(chaine: Chaine, foyer_id: UUID) -> None:
    chaine.depense(foyer_id, "foyer_jour", DAY_CAP)


def _mois_atteint(chaine: Chaine, foyer_id: UUID) -> None:
    chaine.depense(foyer_id, "foyer_mois", chaine.plafond_du_mois(foyer_id))


def _global_atteint(chaine: Chaine, foyer_id: UUID) -> None:
    del foyer_id  # le plafond de l'instance, que le foyer n'a pas entamé
    chaine.settings.set("llm_global_monthly_cap_eur", {"amount": 0})


def _assistant_coupe(chaine: Chaine, foyer_id: UUID) -> None:
    del foyer_id
    chaine.settings.set("assistant_actif", {"enabled": False})


def _solde_epuise(chaine: Chaine, foyer_id: UUID) -> None:
    del foyer_id
    chaine.settings.set("ia_solde_prepaye_microusd", {"amount": 0})


@pytest.mark.parametrize(
    ("atteint", "carte"),
    [
        (_jour_atteint, {"state": "full", "remaining_pct": 0, "blocking": "day"}),
        (_mois_atteint, {"state": "full", "remaining_pct": 0, "blocking": "month"}),
        (_global_atteint, {"state": "full", "remaining_pct": 100, "blocking": "global"}),
        (_assistant_coupe, {"state": "full", "remaining_pct": 100, "blocking": "off"}),
        # Le solde prépayé n'est pas une limite du foyer : la carte ne nomme rien.
        (_solde_epuise, {"state": "full", "remaining_pct": 100, "blocking": None}),
    ],
    ids=["jour", "mois", "global", "coupe", "solde"],
)
def test_quand_popote_se_tait_la_carte_est_pleine_et_dit_ce_qui_bloque(
    fabrique: Fabrique,
    foyer: Foyer,
    session: UUID,
    chaine: Chaine,
    atteint: Callable[[Chaine, UUID], None],
    carte: dict[str, Any],
) -> None:
    atteint(chaine, foyer_de(fabrique, foyer.sam))

    assert cartes(foyer.sam, session)["popote"] == carte


def test_un_maillon_plus_leger_qui_repond_encore_ne_remplit_pas_la_carte(
    fabrique: Fabrique, foyer: Foyer, session: UUID, chaine: Chaine
) -> None:
    chaine.maillon(payant=False)
    chaine.depense(foyer_de(fabrique, foyer.sam), "foyer_jour", DAY_CAP)

    assert cartes(foyer.sam, session)["popote"] == {"state": "ok", "remaining_pct": 0, "blocking": None}


def test_un_compte_impossible_laisse_la_carte_vide_et_le_reste_de_l_etat(
    foyer: Foyer, session: UUID, chaine: Chaine
) -> None:
    chaine.admin.execute("delete from public.instance_setting where key = 'ia_plafond_jour_microusd'")

    reponse = cartes(foyer.sam, session)

    assert reponse["popote"] is None
    assert reponse["goals"]["state"] == "to_set"


def test_la_carte_popote_se_cadre_elle_meme_sur_le_foyer_de_la_session(
    fabrique: Fabrique, foyer: Foyer, chaine: Chaine
) -> None:
    del chaine
    orpheline = fabrique.compte()
    with connecte(DSN_ADMIN) as cx:
        identite(cx, orpheline, INSTANT)
        ligne = cx.execute("select private.carte_popote(%s)", (INSTANT,)).fetchone()
        identite(cx, foyer.sam, INSTANT)
        de_sam = cx.execute("select private.carte_popote(%s)", (INSTANT,)).fetchone()
        cx.rollback()

    assert ligne == (None,)
    assert de_sam == (INTACTE,)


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
