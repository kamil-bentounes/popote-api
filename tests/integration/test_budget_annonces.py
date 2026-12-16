"""Dire « C'est fait », revenir en arrière, rappeler l'autre (0178) : à la base, comme l'API l'appelle."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_etat import VENDREDI_13, annonce, commence_en_novembre, etat, recoit
from _budget_foyers import Foyers, appelle_a, comme
from _connexions import DSN_API, connecte
from _fabrique import Fabrique
from psycopg import errors

pytestmark = pytest.mark.integration

ANNONCE = "select public.budget_annonce_le_virement(%s::uuid, %s::int)"
RETIRE = "select public.budget_retire_l_annonce(%s::uuid, %s::int)"
RAPPELLE = "select public.budget_rappelle_le_virement(%s::uuid)"
SAMEDI_14 = "2026-11-14 09:00:00+01"


def virement(duo: Foyers, place: UUID) -> tuple[UUID, int]:
    ligne = duo.admin.execute(
        "select id, version from public.budget_transfer where household_id = %s and seat_id = %s"
        " and month = '2026-11-01'",
        (duo.a, place),
    ).fetchone()
    assert ligne is not None
    return ligne[0], ligne[1]


def annonce_de(duo: Foyers, place: UUID) -> Any:
    ligne = duo.admin.execute(
        "select announced_at from public.budget_transfer where seat_id = %s and month = '2026-11-01'",
        (place,),
    ).fetchone()
    assert ligne is not None
    return ligne[0]


def change_la_place(duo: Foyers, place: UUID, ecriture: str) -> None:
    with comme(duo.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(f"update public.budget_seat set {ecriture} where id = %s", (place,))  # noqa: S608


@pytest.fixture
def novembre(duo: Foyers) -> Foyers:
    commence_en_novembre(duo)
    return duo


def test_annoncer_son_virement_le_range_en_annonce_et_rend_le_virement_lu(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    resultat = appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version)
    assert (resultat["status"], resultat["outcome"]) == ("ok", "done")
    lu = resultat["transfer"]
    assert (lu["id"], lu["state"], lu["person"]["is_me"]) == (str(identifiant), "announced", True)
    assert lu["version"] == version + 1
    assert lu["announced_at"] == "2026-11-13T20:00:00+00:00"
    assert annonce_de(novembre, novembre.place_sam) is not None


def test_annoncer_deux_fois_ne_fait_rien_de_plus(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version)
    pose = annonce_de(novembre, novembre.place_sam)
    rejeu = appelle_a(novembre.sam, SAMEDI_14, ANNONCE, identifiant, version)
    assert (rejeu["status"], rejeu["outcome"]) == ("ok", "already_done")
    assert annonce_de(novembre, novembre.place_sam) == pose
    assert virement(novembre, novembre.place_sam)[1] == version + 1


def test_on_n_annonce_pas_le_virement_de_l_autre_et_l_autre_foyer_ne_le_voit_pas(
    novembre: Foyers, fabrique: Fabrique
) -> None:
    identifiant, version = virement(novembre, novembre.place_lea)
    assert appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version) == {
        "status": "virement_inconnu"
    }
    eve = fabrique.personne(fabrique.foyer()).id
    assert appelle_a(eve, VENDREDI_13, ANNONCE, identifiant, version) == {"status": "virement_inconnu"}
    assert annonce_de(novembre, novembre.place_lea) is None


def test_une_part_a_confirmer_ne_s_annonce_pas(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_lea)
    change_la_place(novembre, novembre.place_lea, "share_accepted_at = null")
    assert appelle_a(novembre.lea, VENDREDI_13, ANNONCE, identifiant, version) == {
        "status": "part_a_confirmer"
    }


def test_une_version_perimee_ne_s_annonce_pas(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    assert appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version + 1) == {
        "status": "virement_perime"
    }
    assert annonce_de(novembre, novembre.place_sam) is None


def test_un_virement_recu_ne_s_annonce_plus(novembre: Foyers) -> None:
    recoit(novembre, 1, "2026-11-02")
    identifiant, version = virement(novembre, novembre.place_sam)
    assert appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version) == {"status": "virement_recu"}


def test_le_reste_d_un_virement_recu_en_partie_s_annonce_puis_se_retire(novembre: Foyers) -> None:
    recoit(novembre, 1, "2026-11-02", cents=65000)
    identifiant, version = virement(novembre, novembre.place_sam)
    rien = appelle_a(novembre.sam, VENDREDI_13, RETIRE, identifiant, version)
    assert (rien["status"], rien["outcome"]) == ("ok", "already_done")
    resultat = appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version)
    assert (resultat["status"], resultat["outcome"]) == ("ok", "done")
    assert resultat["transfer"]["state"] == "partly_received"
    assert annonce_de(novembre, novembre.place_sam) is not None
    retire = appelle_a(novembre.sam, SAMEDI_14, RETIRE, identifiant, version + 1)
    assert (retire["status"], retire["outcome"]) == ("ok", "done")
    assert annonce_de(novembre, novembre.place_sam) is None


def test_un_budget_en_pause_ne_s_annonce_pas(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    novembre.admin.execute(
        "update public.budget_plan set state = 'paused' where household_id = %s", (novembre.a,)
    )
    assert appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version) == {"status": "plan_non_pose"}


def test_pas_encore_fait_revient_en_arriere_tant_que_rien_n_est_recu(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version)
    version += 1
    retire = appelle_a(novembre.sam, SAMEDI_14, RETIRE, identifiant, version)
    assert (retire["status"], retire["outcome"], retire["transfer"]["state"]) == ("ok", "done", "late")
    assert retire["transfer"]["announced_at"] is None
    assert annonce_de(novembre, novembre.place_sam) is None
    rejeu = appelle_a(novembre.sam, SAMEDI_14, RETIRE, identifiant, version + 1)
    assert (rejeu["status"], rejeu["outcome"]) == ("ok", "already_done")


def test_pas_encore_fait_est_refuse_une_fois_le_virement_recu(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version)
    recoit(novembre, 1, "2026-11-02")
    version = virement(novembre, novembre.place_sam)[1]
    assert appelle_a(novembre.sam, SAMEDI_14, RETIRE, identifiant, version) == {"status": "virement_recu"}
    assert annonce_de(novembre, novembre.place_sam) is not None


def test_pas_encore_fait_refuse_une_version_perimee_et_le_virement_de_l_autre(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    annonce(novembre, 1)
    version = virement(novembre, novembre.place_sam)[1]
    assert appelle_a(novembre.sam, SAMEDI_14, RETIRE, identifiant, version - 1) == {
        "status": "virement_perime"
    }
    de_lea, version_de_lea = virement(novembre, novembre.place_lea)
    assert appelle_a(novembre.sam, SAMEDI_14, RETIRE, de_lea, version_de_lea) == {
        "status": "virement_inconnu"
    }


def test_lui_rappeler_marque_le_jour_sans_changer_la_version_de_l_autre(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_lea)
    resultat = appelle_a(novembre.sam, VENDREDI_13, RAPPELLE, identifiant)
    assert resultat == {"status": "ok", "reminded_on": "2026-11-13"}
    assert virement(novembre, novembre.place_lea) == (identifiant, version)
    suite = appelle_a(novembre.lea, SAMEDI_14, ANNONCE, identifiant, version)
    assert (suite["status"], suite["outcome"]) == ("ok", "done")


def test_un_seul_rappel_par_jour_et_par_virement_puis_un_autre_le_lendemain(novembre: Foyers) -> None:
    identifiant, _ = virement(novembre, novembre.place_lea)
    appelle_a(novembre.sam, VENDREDI_13, RAPPELLE, identifiant)
    deuxieme = appelle_a(novembre.sam, "2026-11-13 23:30:00+01", RAPPELLE, identifiant)
    assert deuxieme == {"status": "rappel_deja_envoye", "retry_after_s": 1800}
    assert appelle_a(novembre.sam, SAMEDI_14, RAPPELLE, identifiant)["status"] == "ok"


def test_le_virement_rappele_le_dit_jusqu_a_minuit_de_paris(novembre: Foyers) -> None:
    identifiant, _ = virement(novembre, novembre.place_lea)

    def rappele(instant: str) -> bool:
        (lu,) = [v for v in etat(novembre, novembre.sam, instant)["transfers"] if v["id"] == str(identifiant)]
        return bool(lu["reminded_today"])

    assert rappele(VENDREDI_13) is False
    appelle_a(novembre.sam, VENDREDI_13, RAPPELLE, identifiant)
    assert rappele("2026-11-13 23:30:00+01") is True
    assert rappele("2026-11-14 00:10:00+01") is False


def test_le_jour_d_un_rappel_est_celui_de_paris(novembre: Foyers) -> None:
    identifiant, _ = virement(novembre, novembre.place_lea)
    assert (
        appelle_a(novembre.sam, "2026-11-13 23:30:00+01", RAPPELLE, identifiant)["reminded_on"]
        == "2026-11-13"
    )
    assert appelle_a(novembre.sam, "2026-11-14 00:10:00+01", RAPPELLE, identifiant)["status"] == "ok"


@pytest.mark.parametrize(
    ("cas", "attendu"),
    [
        ("soi", "rappel_de_soi"),
        ("recu", "virement_recu"),
        ("annonce", "virement_deja_annonce"),
        ("a_confirmer", "part_a_confirmer"),
        ("absente", "autre_absent"),
    ],
)
def test_on_ne_rappelle_que_le_virement_attendu_de_l_autre(novembre: Foyers, cas: str, attendu: str) -> None:
    de_lea = virement(novembre, novembre.place_lea)[0]
    de_sam = virement(novembre, novembre.place_sam)[0]
    if cas == "recu":
        recoit(novembre, 2, "2026-11-02")
    if cas == "annonce":
        annonce(novembre, 2)
    if cas == "a_confirmer":
        change_la_place(novembre, novembre.place_lea, "share_accepted_at = null")
    if cas == "absente":
        change_la_place(novembre, novembre.place_lea, "person_id = null")
    cible = de_sam if cas == "soi" else de_lea
    assert appelle_a(novembre.sam, VENDREDI_13, RAPPELLE, cible) == {"status": attendu}
    assert novembre.admin.execute(
        "select count(*) from public.budget_transfer where household_id = %s and nudged_on is not null",
        (novembre.a,),
    ).fetchone() == (0,)


def test_un_rappel_n_efface_pas_le_compte_d_un_autre_changement_du_meme_ordre(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_lea)
    with comme(novembre.admin, None, garde=True) as curseur:
        curseur.execute("select private.budget_autorise('annonce', true)")
        curseur.execute(
            "update public.budget_transfer set nudged_on = '2026-11-13', announced_at = now(),"
            " announced_source = 'declared'"
            " where id = %s",
            (identifiant,),
        )
    assert virement(novembre, novembre.place_lea)[1] == version + 1


def test_la_reponse_dit_nul_un_virement_que_l_etat_ne_lit_plus(novembre: Foyers) -> None:
    identifiant, version = virement(novembre, novembre.place_sam)
    novembre.admin.execute(
        "update public.budget_plan set transfers_from = '2027-01-01' where household_id = %s", (novembre.a,)
    )
    resultat = appelle_a(novembre.sam, VENDREDI_13, ANNONCE, identifiant, version)
    assert (resultat["status"], resultat["transfer"]) == ("ok", None)


def test_un_rappel_pour_un_virement_inconnu_ou_sans_foyer_est_refuse(novembre: Foyers) -> None:
    assert appelle_a(novembre.sam, VENDREDI_13, RAPPELLE, UUID(int=1)) == {"status": "virement_inconnu"}
    assert appelle_a(uuid4(), VENDREDI_13, RAPPELLE, UUID(int=1)) == {"status": "aucun_foyer"}


def test_personne_n_ecrit_l_annonce_ni_le_rappel_a_la_main(novembre: Foyers) -> None:
    identifiant, _ = virement(novembre, novembre.place_sam)
    for ecriture in ("announced_at = now()", "nudged_on = current_date"):
        with pytest.raises(errors.InsufficientPrivilege), connecte(DSN_API) as cx:
            cx.execute("set local role authenticated")
            cx.execute(f"update public.budget_transfer set {ecriture} where id = %s", (identifiant,))  # noqa: S608


@pytest.mark.parametrize(
    "fonction",
    [
        "public.budget_annonce_le_virement(uuid, int)",
        "public.budget_retire_l_annonce(uuid, int)",
        "public.budget_rappelle_le_virement(uuid)",
    ],
)
def test_seule_la_personne_connectee_appelle_ces_fonctions(novembre: Foyers, fonction: str) -> None:
    droits = novembre.admin.execute(
        "select has_function_privilege('authenticated', %s, 'execute'),"
        " has_function_privilege('anon', %s, 'execute'), has_function_privilege('popote_api', %s, 'execute')",
        (fonction, fonction, fonction),
    ).fetchone()
    assert droits == (True, False, False)
