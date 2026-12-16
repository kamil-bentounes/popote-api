"""Le consentement bancaire (0173) : demande d'accord, retour de la banque, choix des comptes, droits."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from _budget_banque import (
    AUTRE_SECRET,
    FONCTIONS,
    MAINTENANT,
    ROLES,
    SECRET,
    SESSION,
    Scene,
    compte,
)
from _budget_foyers import CHANGE_L_ETAT, Foyers
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.integration


# ── Les droits ────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("signature", FONCTIONS)
def test_chaque_fonction_n_a_qu_un_seul_role(foyers: Foyers, signature: str) -> None:
    for role in ROLES:
        ligne = foyers.admin.execute(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')", (role, f"public.{signature}")
        ).fetchone()
        assert ligne is not None
        assert ligne[0] is (role in FONCTIONS[signature]), (signature, role)
    public = foyers.admin.execute(
        "select count(*) from pg_proc p, aclexplode(p.proacl) a"
        " where p.oid = %s::regprocedure and a.grantee = 0",
        (f"public.{signature}",),
    ).fetchone()
    assert public == (0,)


@pytest.mark.parametrize(
    "signature",
    ["budget_egaux_en_temps_constant(bytea, bytea)", "budget_ferme_la_session(uuid)",
     "budget_expire_les_demandes(uuid, timestamptz)"],
)  # fmt: skip
def test_les_aides_privees_ne_sont_a_personne(foyers: Foyers, signature: str) -> None:
    for role in ROLES:
        ligne = foyers.admin.execute(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')", (role, f"private.{signature}")
        ).fetchone()
        assert ligne is not None and ligne[0] is False, (signature, role)


def test_les_fonctions_se_gardent_en_security_definer_sans_chemin(foyers: Foyers) -> None:
    lignes = foyers.admin.execute(
        "select proname, prosecdef, proconfig from pg_proc p join pg_namespace n on n.oid = p.pronamespace"
        " where proname like 'budget\\_%%' and proname in ("
        "'budget_demarre_un_accord','budget_prend_la_demande','budget_termine_la_demande',"
        "'budget_secret_du_candidat','budget_secret_de_fermeture','budget_choisit_les_comptes',"
        "'budget_identites_branchees','budget_ecarte_la_demande')"
    ).fetchall()
    assert len(lignes) == 8
    for nom, definer, config in lignes:
        assert definer is True and config == ['search_path=""'], nom


def test_la_comparaison_en_temps_constant(scene: Scene) -> None:
    egaux = scene.un("select private.budget_egaux_en_temps_constant(%s, %s)", SECRET, SECRET)
    assert egaux == (True,)
    for a, b in ((SECRET, AUTRE_SECRET), (SECRET, SECRET[:-1]), (SECRET, None), (None, None)):
        assert scene.un("select private.budget_egaux_en_temps_constant(%s, %s)", a, b) == (False,)


# ── Ouvrir une demande ────────────────────────────────────────────────────────────────────────────────
def test_une_demande_s_ouvre_pour_quinze_minutes(scene: Scene) -> None:
    resultat = scene.demarre(scene.f.sam)
    assert resultat["status"] == "ok" and resultat["replay"] is False
    ligne = scene.un(
        "select state, expires_at, account_use, household_id, person_id from public.budget_bank_authorization"
        " where id = %s",
        resultat["id"],
    )
    assert ligne == ("pending", MAINTENANT + timedelta(minutes=15), "joint", scene.f.a, scene.f.sam)


def test_rejouer_la_meme_demande_rend_la_meme_ligne(scene: Scene) -> None:
    demande = uuid4()
    premier = scene.demarre(scene.f.sam, id=demande)
    second = scene.demarre(scene.f.sam, id=demande)
    assert second["status"] == "ok" and second["replay"] is True and second["id"] == premier["id"]
    assert scene.demarre(scene.f.sam, id=demande, secret=AUTRE_SECRET)["status"] == "identifiant_pris"
    assert scene.demarre(scene.f.lea, id=demande)["status"] == "identifiant_pris"
    assert scene.demarre(scene.f.eve, id=demande)["status"] == "identifiant_pris"


@pytest.mark.parametrize(
    "options",
    [
        {"but": "autre"}, {"usage": "autre"}, {"banque": ""}, {"banque": "x" * 121}, {"secret": b"court"},
        {"but": "renew"}, {"but": "change_bank"}, {"but": "new", "remplace": uuid4()},
    ],
)  # fmt: skip
def test_des_parametres_invalides_sont_refuses(scene: Scene, options: dict[str, Any]) -> None:
    assert scene.demarre(scene.f.sam, **options)["status"] == "parametre_invalide"


def test_un_pays_invalide_est_refuse(scene: Scene) -> None:
    scene.moi(scene.f.sam)
    resultat = scene.appel(
        "select public.budget_demarre_un_accord(%s, 'new', 'joint', 'Caisse', 'fr', null, %s)",
        uuid4(),
        SECRET,
    )
    assert resultat["status"] == "parametre_invalide"


def test_sans_foyer_ni_session_rien_ne_s_ouvre(scene: Scene) -> None:
    scene.cx.execute("reset role")
    scene.cx.execute("select set_config('request.jwt.claims', '', true)")
    scene.cx.execute("set local role authenticated")
    resultat = scene.appel(
        "select public.budget_demarre_un_accord(%s, 'new', 'joint', 'Caisse', 'FR', null, %s)",
        uuid4(),
        SECRET,
    )
    assert resultat["status"] == "aucun_foyer"


def test_une_reprise_perso_est_impossible(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam, usage="personal")
    resultat = scene.demarre(scene.f.lea, but="take_over", usage="personal", remplace=connexion)
    assert resultat["status"] == "reprise_impossible"


def test_un_plan_en_pause_ne_s_ouvre_a_rien(scene: Scene) -> None:
    scene.cx.execute("reset role")
    for etat in ("posed", "paused"):
        scene.cx.execute(CHANGE_L_ETAT, (etat, scene.f.a))
    assert scene.demarre(scene.f.sam)["status"] == "plan_en_pause"


def test_un_foyer_sans_plan_est_refuse(scene: Scene) -> None:
    scene.cx.execute("reset role")
    scene.cx.execute("delete from public.budget_plan where household_id = %s", (scene.f.a,))
    assert scene.demarre(scene.f.sam)["status"] == "sans_plan"


def test_le_joint_ne_se_double_pas(scene: Scene) -> None:
    scene.branche(scene.f.sam)
    assert scene.demarre(scene.f.lea)["status"] == "connexion_existante"
    assert scene.demarre(scene.f.lea, usage="personal")["status"] == "ok"


def test_la_demande_d_un_autre_n_est_pas_ecrasee(scene: Scene) -> None:
    premiere = scene.demarre(scene.f.sam)
    assert scene.demarre(scene.f.lea)["status"] == "demande_en_cours"
    ligne = scene.un("select state from public.budget_bank_authorization where id = %s", premiere["id"])
    assert ligne == ("pending",)


def test_sa_propre_demande_est_remplacee_par_la_suivante(scene: Scene) -> None:
    premiere = scene.demarre(scene.f.sam)
    seconde = scene.demarre(scene.f.sam)
    assert seconde["status"] == "ok"
    etats = scene.un("select state from public.budget_bank_authorization where id = %s", premiere["id"])
    assert etats == ("expired",)


def test_une_demande_perimee_laisse_la_place(scene: Scene) -> None:
    premiere = scene.demarre(scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)", ((MAINTENANT + timedelta(hours=1)).isoformat(),)
    )
    assert scene.demarre(scene.f.lea)["status"] == "ok"
    ligne = scene.un("select state from public.budget_bank_authorization where id = %s", premiere["id"])
    assert ligne == ("expired",)


def test_le_perso_est_par_personne(scene: Scene) -> None:
    assert scene.demarre(scene.f.sam, usage="personal")["status"] == "ok"
    assert scene.demarre(scene.f.lea, usage="personal")["status"] == "ok"
    sam = scene.un(
        "select count(*) from public.budget_bank_authorization where person_id = %s and state = 'pending'",
        scene.f.sam,
    )
    assert sam == (1,)


def test_une_candidate_abandonnee_part_en_fermeture(scene: Scene) -> None:
    _, abandonnee, _ = scene.accorde(scene.f.sam)
    scene.demarre(scene.f.sam)
    assert scene.un("select count(*) from public.budget_bank_connection where id = %s", abandonnee) == (0,)
    assert scene.un(
        "select count(*) from public.budget_bank_secret where connection_id = %s", abandonnee
    ) == (0,)
    ligne = scene.un(
        "select aad, session_enc from public.budget_bank_closure where aad like %s", f"%{abandonnee}"
    )
    assert ligne == (f"budget_bank_secret|session|{abandonnee}", SESSION)


def test_la_candidate_d_un_autre_reste(scene: Scene) -> None:
    _, candidate, _ = scene.accorde(scene.f.sam)
    assert scene.demarre(scene.f.lea, usage="personal")["status"] == "ok"
    assert scene.etat(candidate)[0] == "choosing_account"


def test_renouveler_est_pour_le_donneur(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    assert scene.demarre(scene.f.lea, but="renew", remplace=connexion)["status"] == "acces_d_un_autre"
    assert scene.demarre(scene.f.sam, but="renew", remplace=connexion)["status"] == "ok"


def test_changer_de_banque_est_pour_le_donneur(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    autre_banque = {"but": "change_bank", "remplace": connexion, "banque": "Caisse d'exemple 02"}
    assert scene.demarre(scene.f.lea, **autre_banque)["status"] == "acces_d_un_autre"
    assert scene.demarre(scene.f.sam, **autre_banque)["status"] == "ok"


def test_reprendre_n_est_pas_pour_le_donneur(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    assert scene.demarre(scene.f.sam, but="take_over", remplace=connexion)["status"] == "reprise_de_soi"
    assert scene.demarre(scene.f.lea, but="take_over", remplace=connexion)["status"] == "ok"


def test_remplacer_une_connexion_d_un_autre_foyer_ou_d_un_autre_usage_est_introuvable(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    assert scene.demarre(scene.f.eve, but="renew", remplace=connexion)["status"] == "introuvable"
    resultat = scene.demarre(scene.f.sam, but="renew", usage="personal", remplace=connexion)
    assert resultat["status"] == "introuvable"
    assert scene.demarre(scene.f.sam, but="renew", remplace=uuid4())["status"] == "introuvable"


def test_une_connexion_revoquee_ne_se_renouvelle_pas(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "update public.budget_bank_connection set state = 'revoked', revoked_at = now() where id = %s",
        (connexion,),
    )
    assert scene.demarre(scene.f.sam, but="renew", remplace=connexion)["status"] == "introuvable"


# ── Le retour de la banque ────────────────────────────────────────────────────────────────────────────
def test_le_retour_rend_la_demande_une_seule_fois(scene: Scene) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande, banque="Caisse d'exemple 02")
    premier = scene.prend(demande, personne=scene.f.sam)
    assert premier["status"] == "ok" and premier["replay"] is False
    assert premier["request"]["aspsp_name"] == "Caisse d'exemple 02"
    assert premier["request"]["person_id"] == str(scene.f.sam)
    assert scene.prend(demande, personne=scene.f.sam) == {"status": "introuvable"}
    ligne = scene.un("select state, lease_until from public.budget_bank_authorization where id = %s", demande)
    assert ligne == ("exchanging", MAINTENANT + timedelta(seconds=70))


def test_tout_refus_du_retour_se_ressemble(scene: Scene) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande)
    attendu = {"status": "introuvable"}
    assert scene.prend(uuid4()) == attendu
    assert scene.prend(demande, AUTRE_SECRET) == attendu
    assert scene.prend(demande, personne=scene.f.lea) == attendu
    assert scene.prend(demande, apres=901) == attendu
    ligne = scene.un("select state from public.budget_bank_authorization where id = %s", demande)
    assert ligne == ("pending",)
    assert scene.prend(demande)["status"] == "ok"


def test_une_autre_adhesion_refuse_le_retour(scene: Scene) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande)
    scene.cx.execute("reset role")
    scene.cx.execute(
        "update public.user_profile set created_at = created_at + interval '1 day' where id = %s",
        (scene.f.sam,),
    )
    assert scene.prend(demande) == {"status": "introuvable"}


def test_le_retour_sans_session_marche_avec_le_bon_secret(scene: Scene) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande)
    assert scene.prend(demande)["status"] == "ok"


def test_recharger_la_page_rend_la_meme_issue(scene: Scene) -> None:
    demande, connexion = uuid4(), uuid4()
    scene.demarre(scene.f.sam, id=demande)
    requete = scene.prend(demande)["request"]
    scene.termine(demande, connexion=connexion)
    # La demande revient avec l'issue : l'écran rechargé relance ou annonce le même parcours.
    assert scene.prend(demande) == {"status": "ok", "replay": True, "outcome": "consumed", "request": requete}
    assert scene.prend(demande, AUTRE_SECRET) == {"status": "introuvable"}
    assert scene.prend(demande, personne=scene.f.lea) == {"status": "introuvable"}
    assert scene.prend(demande, apres=901) == {"status": "introuvable"}


@pytest.mark.parametrize("issue", ["refused", "no_accounts"])
def test_un_refus_ou_aucun_compte_n_ecrit_aucune_connexion(scene: Scene, issue: str) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande)
    requete = scene.prend(demande)["request"]
    assert scene.termine(demande, resultat=issue) == {"status": "ok", "outcome": issue}
    assert scene.un(
        "select count(*) from public.budget_bank_connection where household_id = %s", scene.f.a
    ) == (0,)
    assert scene.prend(demande) == {"status": "ok", "replay": True, "outcome": issue, "request": requete}


# ── L'issue du retour ─────────────────────────────────────────────────────────────────────────────────
def test_l_issue_ecrit_la_candidate_ses_comptes_et_sa_session(scene: Scene) -> None:
    demande, connexion, comptes = scene.accorde(
        scene.f.sam, comptes=[compte(0), compte(1, kind="SVGS"), compte(2)]
    )
    assert len(comptes) == 3
    ligne = scene.un(
        "select state, granted_by, account_use, household_id, required_psu_headers, valid_until"
        " from public.budget_bank_connection where id = %s",
        connexion,
    )
    assert ligne == (
        "choosing_account",
        scene.f.sam,
        "joint",
        scene.f.a,
        ["PSU-IP-ADDRESS"],
        MAINTENANT + timedelta(days=90),
    )
    assert scene.un("select state from public.budget_bank_authorization where id = %s", demande) == (
        "consumed",
    )
    assert scene.un(
        "select session_enc from public.budget_bank_secret where connection_id = %s", connexion
    ) == (SESSION,)
    ligne = scene.un(
        "select count(*), count(owner_person_id), count(uid_enc), bool_or(chosen)"
        " from public.budget_bank_account where connection_id = %s",
        connexion,
    )
    assert ligne == (3, 0, 0, False)


def test_les_comptes_perso_ont_leur_titulaire(scene: Scene) -> None:
    _, connexion, _ = scene.accorde(scene.f.lea, usage="personal", comptes=[compte(0), compte(1)])
    ligne = scene.un(
        "select count(*) from public.budget_bank_account where connection_id = %s and owner_person_id = %s",
        connexion,
        scene.f.lea,
    )
    assert ligne == (2,)


def test_terminer_sans_prendre_est_introuvable(scene: Scene) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande)
    assert scene.termine(demande, connexion=uuid4()) == {"status": "introuvable"}
    assert scene.termine(uuid4(), connexion=uuid4()) == {"status": "introuvable"}


def test_terminer_apres_le_bail_est_perime(scene: Scene) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande)
    scene.prend(demande)
    assert scene.termine(demande, connexion=uuid4(), apres=61 + 10) == {"status": "demande_perimee"}
    assert scene.un(
        "select count(*) from public.budget_bank_connection where household_id = %s", scene.f.a
    ) == (0,)


def test_terminer_deux_fois_n_ecrit_qu_une_connexion(scene: Scene) -> None:
    demande, _, _ = scene.accorde(scene.f.sam)
    assert scene.termine(demande, connexion=uuid4()) == {"status": "introuvable"}
    assert scene.un(
        "select count(*) from public.budget_bank_connection where household_id = %s", scene.f.a
    ) == (1,)


@pytest.mark.parametrize(
    "comptes", [[], Jsonb({"a": 1}), [compte(i) for i in range(51)]]
)  # fmt: skip
def test_terminer_refuse_des_comptes_mal_formes(scene: Scene, comptes: Any) -> None:
    demande = uuid4()
    scene.demarre(scene.f.sam, id=demande)
    scene.prend(demande)
    scene.en_tant_que("popote_api")
    resultat = scene.appel(
        "select public.budget_termine_la_demande("
        "%s, %s, %s, 1::smallint, %s, 'consumed', null, null::text[], %s)",
        demande, uuid4(), SESSION, comptes if isinstance(comptes, Jsonb) else Jsonb(comptes),
        MAINTENANT + timedelta(seconds=5),
    )  # fmt: skip
    assert resultat["status"] == "parametre_invalide"


def test_la_session_de_la_candidate_n_est_rendue_qu_a_son_donneur(scene: Scene) -> None:
    _, connexion, _ = scene.accorde(scene.f.sam)
    scene.en_tant_que("popote_api")
    lignes = scene.cx.execute(
        "select * from public.budget_secret_du_candidat(%s, %s)", (scene.f.sam, connexion)
    )
    assert lignes.fetchall() == [(1, SESSION)]
    for autre in (scene.f.lea, scene.f.eve, uuid4()):
        lignes = scene.cx.execute(
            "select * from public.budget_secret_du_candidat(%s, %s)", (autre, connexion)
        )
        assert lignes.fetchall() == []
    lignes = scene.cx.execute(
        "select * from public.budget_secret_du_candidat(%s, %s)", (scene.f.sam, uuid4())
    )
    assert lignes.fetchall() == []


def test_une_fois_choisie_la_session_n_est_plus_une_candidate(scene: Scene) -> None:
    connexion, _ = scene.branche(scene.f.sam)
    scene.en_tant_que("popote_api")
    lignes = scene.cx.execute(
        "select * from public.budget_secret_du_candidat(%s, %s)", (scene.f.sam, connexion)
    )
    assert lignes.fetchall() == []


# ── Choisir les comptes ───────────────────────────────────────────────────────────────────────────────
def test_le_donneur_choisit_son_compte_joint(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam, comptes=[compte(0), compte(1), compte(2, kind="SVGS")])
    resultat = scene.choisit(scene.f.sam, connexion, [comptes[1]])
    assert resultat["status"] == "ok" and resultat["state"] == "reading" and resultat["version"] == 2
    assert [c["last4"] for c in resultat["accounts"]] == ["0002"]
    assert scene.etat(connexion) == ("reading", 2)
    assert scene.comptes_de(connexion) == [(comptes[1], 1, True, True)]


def test_seul_le_donneur_choisit(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam)
    for autre in (scene.f.lea, scene.f.eve):
        assert scene.choisit(autre, connexion, comptes[:1]) == {"status": "introuvable"}
    assert scene.etat(connexion) == ("choosing_account", 1)


def test_le_choix_exige_la_bonne_confirmation_et_la_bonne_version(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam)
    resultat = scene.choisit(scene.f.sam, connexion, comptes, confirmation="confirm_personal")
    assert resultat == {"status": "confirmation_requise", "expected": "confirm_joint"}
    resultat = scene.choisit(scene.f.sam, connexion, comptes, version=3)
    assert resultat == {"status": "version_perimee", "version": 1}


def test_le_joint_prend_un_seul_compte_courant(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam, comptes=[compte(0), compte(1), compte(2, kind="SVGS")])
    assert scene.choisit(scene.f.sam, connexion, comptes[:2])["status"] == "un_seul_compte"
    assert scene.choisit(scene.f.sam, connexion, comptes[2:])["status"] == "compte_non_courant"
    assert scene.choisit(scene.f.sam, connexion, [uuid4()])["status"] == "compte_inconnu"
    assert scene.choisit(scene.f.sam, connexion, [comptes[0], comptes[0]])["status"] == "parametre_invalide"
    assert scene.choisit(scene.f.sam, connexion, [])["status"] == "parametre_invalide"
    assert scene.etat(connexion) == ("choosing_account", 1)


def test_un_compte_d_une_autre_connexion_est_inconnu(scene: Scene) -> None:
    _, connexion, _ = scene.accorde(scene.f.sam)
    _, _, ceux_de_lea = scene.accorde(scene.f.lea, usage="personal", comptes=[compte(5)])
    assert scene.choisit(scene.f.sam, connexion, ceux_de_lea[:1])["status"] == "compte_inconnu"


def test_le_perso_prend_un_ou_plusieurs_comptes_et_laisse_les_autres(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(
        scene.f.lea, usage="personal", comptes=[compte(0), compte(1, kind="SVGS"), compte(2)]
    )
    resultat = scene.choisit(scene.f.lea, connexion, comptes[:2], confirmation="confirm_personal")
    assert resultat["status"] == "ok"
    assert [c[0] for c in scene.comptes_de(connexion)] == comptes[:2]


def test_le_perso_de_l_un_n_est_pas_au_choix_de_l_autre(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam, usage="personal")
    resultat = scene.choisit(scene.f.lea, connexion, comptes, confirmation="confirm_personal")
    assert resultat == {"status": "introuvable"}


def test_un_choix_sans_uid_pour_un_compte_est_refuse(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam)
    scene.moi(scene.f.sam)
    resultat = scene.appel(
        "select public.budget_choisit_les_comptes("
        "%s, %s::uuid[], 'confirm_joint', 1, '{}'::jsonb, 1::smallint)",
        connexion, comptes[:1],
    )  # fmt: skip
    assert resultat["status"] == "parametre_invalide"


def test_un_deuxieme_joint_n_est_pas_choisi(scene: Scene) -> None:
    _, premiere, comptes_sam = scene.accorde(scene.f.sam)
    _, seconde, comptes_lea = scene.accorde(scene.f.lea, comptes=[compte(7)])
    assert scene.choisit(scene.f.sam, premiere, comptes_sam)["status"] == "ok"
    assert scene.choisit(scene.f.lea, seconde, comptes_lea)["status"] == "connexion_existante"
    assert scene.un("select count(*) from public.budget_bank_connection where id = %s", seconde) == (0,)
    ligne = scene.un("select count(*) from public.budget_bank_closure where aad like %s", f"%{seconde}")
    assert ligne == (1,)


def test_une_identite_deja_branchee_est_refusee(scene: Scene) -> None:
    empreinte = "ab" * 32
    scene.branche(scene.f.sam, usage="personal", comptes=[compte(0, empreinte=empreinte)])
    _, connexion, comptes = scene.accorde(
        scene.f.lea, usage="personal", comptes=[compte(0, empreinte=empreinte)]
    )
    resultat = scene.choisit(scene.f.lea, connexion, comptes, confirmation="confirm_personal")
    assert resultat["status"] == "compte_deja_branche"
    assert scene.etat(connexion) == ("choosing_account", 1)


def test_une_identite_se_rebranche_une_fois_l_ancienne_revoquee(scene: Scene) -> None:
    empreinte = "cd" * 32
    ancienne, _ = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0, empreinte=empreinte)])
    scene.cx.execute("reset role")
    scene.cx.execute(
        "update public.budget_bank_connection set state = 'revoked', revoked_at = now() where id = %s",
        (ancienne,),
    )
    _, connexion, comptes = scene.accorde(
        scene.f.lea, usage="personal", comptes=[compte(0, empreinte=empreinte)]
    )
    resultat = scene.choisit(scene.f.lea, connexion, comptes, confirmation="confirm_personal")
    assert resultat["status"] == "ok"


# ── Renouveler et reprendre ───────────────────────────────────────────────────────────────────────────
def test_renouveler_garde_le_compte_et_ferme_l_ancienne_session(scene: Scene) -> None:
    empreinte = "ee" * 32
    ancienne, anciens = scene.branche(scene.f.sam, comptes=[compte(0, empreinte=empreinte)])
    _, nouvelle, candidats = scene.accorde(
        scene.f.sam, but="renew", remplace=ancienne, comptes=[compte(4, empreinte=empreinte), compte(5)]
    )
    resultat = scene.choisit(scene.f.sam, nouvelle, candidats[:1])
    assert resultat["status"] == "ok", resultat
    ligne = scene.un(
        "select state, revoked_at, version from public.budget_bank_connection where id = %s", ancienne
    )
    assert ligne == ("revoked", MAINTENANT, 3)
    assert scene.etat(nouvelle) == ("reading", 2)
    # le compte d'avant (même identité) est resté la même ligne, rattachée à la nouvelle connexion
    assert [(c[0], c[1], c[2]) for c in scene.comptes_de(nouvelle)] == [(anciens[0], 4, True)]
    assert scene.comptes_de(ancienne) == []
    assert scene.un("select count(*) from public.budget_bank_account where id = %s", candidats[0]) == (0,)
    assert scene.un("select count(*) from public.budget_bank_secret where connection_id = %s", ancienne) == (
        0,
    )
    assert scene.un("select count(*) from public.budget_bank_secret where connection_id = %s", nouvelle) == (
        1,
    )
    fermeture = scene.un("select aad from public.budget_bank_closure where aad like %s", f"%{ancienne}")
    assert fermeture == (f"budget_bank_secret|session|{ancienne}",)


def test_renouveler_avec_un_autre_compte_efface_l_ancien_uid(scene: Scene) -> None:
    ancienne, _ = scene.branche(scene.f.sam, comptes=[compte(0, empreinte="11" * 32)])
    _, nouvelle, candidats = scene.accorde(
        scene.f.sam, but="renew", remplace=ancienne, comptes=[compte(1, empreinte="22" * 32)]
    )
    assert scene.choisit(scene.f.sam, nouvelle, candidats)["status"] == "ok"
    ligne = scene.un(
        "select count(uid_enc) from public.budget_bank_account where connection_id = %s", ancienne
    )
    assert ligne == (0,)


def test_changer_de_banque_remplace_la_connexion_par_celle_de_l_autre_banque(scene: Scene) -> None:
    ancienne, _ = scene.branche(scene.f.sam, comptes=[compte(0, empreinte="11" * 32)])
    _, nouvelle, candidats = scene.accorde(
        scene.f.sam, but="change_bank", remplace=ancienne, banque="Caisse d'exemple 02",
        comptes=[compte(0, empreinte="22" * 32)],
    )  # fmt: skip
    assert scene.choisit(scene.f.sam, nouvelle, candidats)["status"] == "ok"
    assert scene.etat(ancienne)[0] == "revoked"
    assert scene.comptes_de(ancienne) == []
    ligne = scene.un("select state, aspsp_name from public.budget_bank_connection where id = %s", nouvelle)
    assert ligne == ("reading", "Caisse d'exemple 02")


def test_reprendre_le_joint_d_un_autre_le_revoque(scene: Scene) -> None:
    ancienne, _ = scene.branche(scene.f.sam)
    _, nouvelle, candidats = scene.accorde(scene.f.lea, but="take_over", remplace=ancienne)
    assert scene.choisit(scene.f.lea, nouvelle, candidats)["status"] == "ok"
    assert scene.etat(ancienne)[0] == "revoked"
    assert scene.etat(nouvelle)[0] == "reading"
    assert scene.un("select granted_by from public.budget_bank_connection where id = %s", nouvelle) == (
        scene.f.lea,
    )


# ── La file de fermeture ──────────────────────────────────────────────────────────────────────────────
def test_la_session_d_une_fermeture_se_lit_jusqu_a_la_purge(scene: Scene) -> None:
    ancienne, _ = scene.branche(scene.f.sam)
    _, nouvelle, comptes = scene.accorde(scene.f.sam, but="renew", remplace=ancienne)
    assert scene.choisit(scene.f.sam, nouvelle, comptes[:1])["status"] == "ok"
    ligne = scene.un("select id from public.budget_bank_closure where aad like %s", f"%{ancienne}")
    assert ligne is not None
    fermeture = ligne[0]
    scene.en_tant_que("service_role")
    rendu = scene.cx.execute("select * from public.budget_secret_de_fermeture(%s)", (fermeture,)).fetchall()
    assert rendu == [(1, SESSION, f"budget_bank_secret|session|{ancienne}")]
    scene.cx.execute("reset role")
    scene.cx.execute(
        "select set_config('popote.maintenant', %s, true)", ((MAINTENANT + timedelta(days=8)).isoformat(),)
    )
    scene.en_tant_que("service_role")
    assert (
        scene.cx.execute("select * from public.budget_secret_de_fermeture(%s)", (fermeture,)).fetchall() == []
    )
    assert (
        scene.cx.execute("select * from public.budget_secret_de_fermeture(%s)", (uuid4(),)).fetchall() == []
    )


def test_un_uid_mal_encode_est_refuse(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam)
    scene.moi(scene.f.sam)
    resultat = scene.appel(
        "select public.budget_choisit_les_comptes("
        "%s, %s::uuid[], 'confirm_joint', 1, %s, 1::smallint)",
        connexion, comptes[:1], Jsonb({str(comptes[0]): "pas du base64 !"}),
    )  # fmt: skip
    assert resultat["status"] == "parametre_invalide"


def test_un_joint_vivant_autre_que_celui_remplace_bloque_le_choix(scene: Scene) -> None:
    ancienne, _ = scene.branche(scene.f.sam)
    scene.cx.execute("reset role")
    scene.cx.execute("update public.budget_bank_connection set state = 'expired' where id = %s", (ancienne,))
    autre, _ = scene.branche(scene.f.lea, comptes=[compte(9)])
    _, nouvelle, candidats = scene.accorde(scene.f.sam, but="renew", remplace=ancienne, comptes=[compte(8)])
    assert scene.choisit(scene.f.sam, nouvelle, candidats)["status"] == "connexion_existante"
    assert scene.etat(autre)[0] == "reading"


def test_rejouer_une_demande_consommee_n_est_pas_un_rejeu(scene: Scene) -> None:
    demande, _, _ = scene.accorde(scene.f.sam)
    resultat = scene.demarre(scene.f.sam, id=demande)
    assert resultat["status"] == "identifiant_pris"


def test_un_uid_trop_court_est_refuse(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam)
    scene.moi(scene.f.sam)
    resultat = scene.appel(
        "select public.budget_choisit_les_comptes(%s, %s::uuid[], 'confirm_joint', 1, %s, 1::smallint)",
        connexion, comptes[:1], Jsonb({str(comptes[0]): "YWJj"}),
    )  # fmt: skip
    assert resultat["status"] == "parametre_invalide"


def test_rejouer_le_choix_rend_le_meme_resultat(scene: Scene) -> None:
    _, connexion, comptes = scene.accorde(scene.f.sam)
    premier = scene.choisit(scene.f.sam, connexion, comptes[:1])
    second = scene.choisit(scene.f.sam, connexion, comptes[:1])
    assert second == {**premier, "replay": True}
    assert scene.choisit(scene.f.lea, connexion, comptes[:1]) == {"status": "introuvable"}
    assert scene.choisit(scene.f.sam, connexion, comptes[:1], version=2) == {"status": "introuvable"}


def test_le_compte_retenu_est_celui_de_l_ancienne_connexion_quand_l_identite_est_la_meme(
    scene: Scene,
) -> None:
    empreinte = "ab" * 32
    ancienne, anciens = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0, empreinte=empreinte)])
    _, nouvelle, candidats = scene.accorde(
        scene.f.sam, usage="personal", but="renew", remplace=ancienne,
        comptes=[compte(3, empreinte=empreinte), compte(4)],
    )  # fmt: skip
    scene.en_tant_que("popote_api")
    lignes = scene.cx.execute(
        "select proposed_id, retained_id, identity_hex"
        " from public.budget_comptes_retenus(%s, %s, %s::uuid[])",
        (scene.f.sam, nouvelle, candidats),
    ).fetchall()
    assert {propose: retenu for propose, retenu, _ in lignes} == {
        candidats[0]: anciens[0],
        candidats[1]: candidats[1],
    }
    # L'identité, pour retrouver chaque compte proposé dans la session de la banque (0202).
    assert {propose: identite for propose, _, identite in lignes}[candidats[0]] == empreinte
    for autre in (scene.f.lea, uuid4()):
        lignes = scene.cx.execute(
            "select * from public.budget_comptes_retenus(%s, %s, %s::uuid[])", (autre, nouvelle, candidats)
        ).fetchall()
        assert lignes == []
    resultat = scene.choisit(scene.f.sam, nouvelle, candidats[:1], confirmation="confirm_personal")
    assert [c["id"] for c in resultat["accounts"]] == [str(anciens[0])]


def test_un_compte_retenu_perdu_pendant_l_appel_a_la_banque_refuse_le_choix(scene: Scene) -> None:
    empreinte = "cd" * 32
    ancienne, anciens = scene.branche(scene.f.sam, usage="personal", comptes=[compte(0, empreinte=empreinte)])
    _, nouvelle, candidats = scene.accorde(
        scene.f.sam,
        usage="personal",
        but="renew",
        remplace=ancienne,
        comptes=[compte(3, empreinte=empreinte)],
    )
    porteurs = scene.porteurs(scene.f.sam, nouvelle, candidats)
    assert porteurs == {candidats[0]: anciens[0]}
    # Pendant que l'API lit la session chez la banque, Sam débranche l'ancien accès depuis un autre onglet :
    # l'`uid` a été chiffré pour un compte qui n'existe plus.
    version = scene.etat(ancienne)[1]
    scene.moi(scene.f.sam)
    assert scene.appel("select public.budget_debranche_un_perso(%s, %s)", ancienne, version)["status"] == "ok"

    resultat = scene.choisit(
        scene.f.sam, nouvelle, candidats, confirmation="confirm_personal", porteurs=porteurs
    )
    assert resultat == {"status": "comptes_changes"}
    assert scene.etat(nouvelle)[0] == "choosing_account"
    assert [ligne[2] for ligne in scene.comptes_de(nouvelle)] == [False]
    # Relu, le choix porte l'`uid` sur le compte proposé.
    resultat = scene.choisit(scene.f.sam, nouvelle, candidats, confirmation="confirm_personal")
    assert [c["id"] for c in resultat["accounts"]] == [str(candidats[0])]


def test_une_session_recue_sans_demande_vivante_part_en_fermeture(scene: Scene) -> None:
    demande, connexion = uuid4(), uuid4()
    scene.demarre(scene.f.sam, id=demande)
    scene.prend(demande)
    scene.demarre(scene.f.sam)
    assert scene.termine(demande, connexion=connexion) == {"status": "introuvable"}
    ligne = scene.un("select aad from public.budget_bank_closure where aad like %s", f"%{connexion}")
    assert ligne == (f"budget_bank_secret|session|{connexion}",)
    assert scene.un("select count(*) from public.budget_bank_connection where id = %s", connexion) == (0,)


def test_une_issue_mal_formee_ferme_la_session_et_expire_la_demande(scene: Scene) -> None:
    mauvais = [
        [{**compte(0), "identity_hmac": "zz"}],
        [{**compte(0), "kind": "AUTRE"}],
        [compte(0), compte(0, empreinte="cc" * 32)],
        [{"ordinal": 0}],
        [{**compte(0), "ordinal": "x"}],
        [{**compte(0), "last4": "12"}],
    ]
    for comptes in mauvais:
        demande, connexion = uuid4(), uuid4()
        scene.moi(scene.f.sam)
        scene.cx.execute("reset role")
        scene.cx.execute(
            "update public.budget_bank_authorization set state = 'expired' where household_id = %s",
            (scene.f.a,),
        )
        scene.demarre(scene.f.sam, id=demande)
        scene.prend(demande)
        assert scene.termine(demande, connexion=connexion, comptes=comptes) == {
            "status": "parametre_invalide"
        }, comptes
        assert scene.un("select state from public.budget_bank_authorization where id = %s", demande) == (
            "expired",
        )
        assert scene.un(
            "select count(*) from public.budget_bank_closure where aad like %s", f"%{connexion}"
        ) == (1,)
        assert scene.un("select count(*) from public.budget_bank_connection where id = %s", connexion) == (0,)
