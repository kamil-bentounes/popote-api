"""Le retour de la banque (0201) : les identités déjà branchées du foyer, la demande écartée."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_banque import SESSION, Scene, compte

pytestmark = pytest.mark.integration

JOINT = "aa" * 32
PERSO_DE_SAM = "bb" * 32


def identites(scene: Scene, demande: UUID) -> set[str]:
    scene.en_tant_que("popote_api")
    lignes = scene.cx.execute("select identity_hex from public.budget_identites_branchees(%s)", (demande,))
    return {ligne[0] for ligne in lignes.fetchall()}


def en_echange(scene: Scene, personne: UUID, **options: Any) -> UUID:
    demande = uuid4()
    assert scene.demarre(personne, id=demande, **options)["status"] == "ok"
    assert scene.prend(demande)["status"] == "ok"
    return demande


def test_les_comptes_choisis_du_foyer_sont_rendus_pour_tout_passage(scene: Scene) -> None:
    scene.branche(scene.f.sam, comptes=[compte(0, empreinte=JOINT)])
    scene.branche(scene.f.sam, usage="personal", comptes=[compte(0, empreinte=PERSO_DE_SAM)])
    assert identites(scene, en_echange(scene, scene.f.lea, usage="personal")) == {JOINT, PERSO_DE_SAM}


def test_un_compte_non_choisi_une_candidate_ou_une_connexion_finie_ne_comptent_pas(scene: Scene) -> None:
    finie, _ = scene.branche(scene.f.sam, comptes=[compte(0, empreinte=JOINT), compte(1)])
    scene.cx.execute("reset role")
    scene.cx.execute(
        "update public.budget_bank_connection set state = 'revoked', revoked_at = now() where id = %s",
        (finie,),
    )
    scene.accorde(scene.f.sam, usage="personal", comptes=[compte(0, empreinte=PERSO_DE_SAM)])
    assert identites(scene, en_echange(scene, scene.f.lea, usage="personal")) == set()


@pytest.mark.parametrize(
    ("qui", "but", "usage", "reste"),
    [("sam", "renew", "joint", PERSO_DE_SAM), ("lea", "take_over", "joint", PERSO_DE_SAM),
     ("sam", "renew", "personal", JOINT)],
)  # fmt: skip
def test_la_connexion_remplacee_ne_compte_pas(
    scene: Scene, qui: str, but: str, usage: str, reste: str
) -> None:
    joint, _ = scene.branche(scene.f.sam, comptes=[compte(0, empreinte=JOINT)])
    perso, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0, empreinte=PERSO_DE_SAM)])
    remplacee = joint if usage == "joint" else perso
    demande = en_echange(scene, getattr(scene.f, qui), but=but, usage=usage, remplace=remplacee)
    assert identites(scene, demande) == {reste}


def test_seul_le_foyer_de_la_demande_compte(scene: Scene) -> None:
    scene.branche(scene.f.sam, comptes=[compte(0, empreinte=JOINT)])
    assert identites(scene, en_echange(scene, scene.f.eve, usage="personal")) == set()


def test_une_demande_qui_n_est_pas_en_echange_ne_rend_rien(scene: Scene) -> None:
    scene.branche(scene.f.sam, comptes=[compte(0, empreinte=JOINT)])
    en_attente = uuid4()
    assert scene.demarre(scene.f.lea, id=en_attente, usage="personal")["status"] == "ok"
    assert identites(scene, en_attente) == set()
    assert identites(scene, uuid4()) == set()


def ecarte(scene: Scene, demande: UUID, connexion: UUID) -> None:
    scene.en_tant_que("popote_api")
    scene.cx.execute(
        "select public.budget_ecarte_la_demande(%s, %s, %s, 1::smallint)", (demande, connexion, SESSION)
    )


def fermetures(scene: Scene, connexion: UUID) -> list[tuple[object, ...]]:
    scene.cx.execute("reset role")
    return scene.cx.execute(
        "select key_id, session_enc, aad from public.budget_bank_closure where aad = %s",
        (f"budget_bank_secret|session|{connexion}",),
    ).fetchall()


def test_une_demande_ecartee_ferme_la_session_recue_et_ne_se_rejoue_plus(scene: Scene) -> None:
    demande, connexion = en_echange(scene, scene.f.sam), uuid4()
    ecarte(scene, demande, connexion)
    assert scene.un(
        "select state, lease_until from public.budget_bank_authorization where id = %s", demande
    ) == (
        "expired",
        None,
    )
    assert fermetures(scene, connexion) == [(1, SESSION, f"budget_bank_secret|session|{connexion}")]
    assert scene.un("select count(*) from public.budget_bank_connection where id = %s", connexion) == (0,)
    assert scene.prend(demande, apres=30) == {"status": "introuvable"}


def test_ecarter_une_demande_qui_n_est_pas_en_echange_ne_la_change_pas_mais_ferme_la_session(
    scene: Scene,
) -> None:
    en_attente, consommee, connexion = uuid4(), uuid4(), uuid4()
    assert scene.demarre(scene.f.sam, id=en_attente)["status"] == "ok"
    ecarte(scene, en_attente, connexion)
    assert scene.un("select state from public.budget_bank_authorization where id = %s", en_attente) == (
        "pending",
    )
    assert len(fermetures(scene, connexion)) == 1
    demande, _, _ = scene.accorde(scene.f.lea, usage="personal")
    ecarte(scene, demande, consommee)
    assert scene.un("select state from public.budget_bank_authorization where id = %s", demande) == (
        "consumed",
    )
    assert len(fermetures(scene, consommee)) == 1


def test_ecarter_apres_un_rangement_valide_ne_ferme_pas_la_session_rangee(scene: Scene) -> None:
    # Le rangement a été validé mais sa réponse perdue : la session rangée sert encore à la connexion.
    demande, connexion, _ = scene.accorde(scene.f.sam)
    ecarte(scene, demande, connexion)
    assert fermetures(scene, connexion) == []
    assert scene.un("select state from public.budget_bank_authorization where id = %s", demande) == (
        "consumed",
    )
    assert scene.un("select state from public.budget_bank_connection where id = %s", connexion) == (
        "choosing_account",
    )
