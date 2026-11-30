"""Les fonctions du plan, des places, des revenus et de l'accord (migration 0158), jouées comme l'API."""

import asyncio
from uuid import uuid4

import psycopg
import pytest
from _budget_foyers import Foyers, appelle, comme, reglage_apres, version_du_plan
from _connexions import DSN_ADMIN
from _course import course
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

DEMARRE = "select public.budget_demarre()"
UNE_PLACE = "select public.budget_pose_une_place(%s, %s)"
LIE = "select public.budget_lie_mon_siege()"
REVENU = "select public.budget_pose_un_revenu(%s, %s, %s)"
BROUILLON = "select public.budget_avance_le_brouillon(%s, %s::jsonb)"
ACCEPTE = "select public.budget_accepte(%s)"


def places(admin: psycopg.Connection[tuple[object, ...]], foyer: object) -> list[tuple[object, ...]]:
    return admin.execute(
        "select slot, person_id, display_name from public.budget_seat where household_id = %s order by slot",
        (foyer,),
    ).fetchall()


# ── démarrer, nommer l'autre, lier ────────────────────────────────────────────────────────────────


def test_demarrer_cree_le_plan_et_lie_les_deux_membres_une_seule_fois(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    premier = appelle(sam, DEMARRE)
    assert premier == {"status": "ok", "state": "drafting", "plan_version": 1}
    assert appelle(lea, DEMARRE) == premier
    assert [ligne[1] for ligne in places(fabrique.admin, foyer)] == [sam, lea]
    auteur = fabrique.admin.execute(
        "select author_id from public.budget_plan where household_id = %s", (foyer,)
    )
    assert auteur.fetchone() == (sam,)


def test_demarrer_seul_ne_cree_que_sa_place(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    assert [ligne[:2] for ligne in places(fabrique.admin, foyer)] == [(1, sam)]


def test_une_personne_sans_foyer_n_a_pas_de_budget(fabrique: Fabrique) -> None:
    assert appelle(uuid4(), DEMARRE) == {"status": "aucun_foyer"}
    for requete, parametres in ((LIE, ()), (ACCEPTE, (1,)), (UNE_PLACE, (uuid4(), "Léa"))):
        assert appelle(uuid4(), requete, *parametres) == {"status": "aucun_foyer"}


def test_nommer_la_place_de_l_autre_est_idempotent_et_se_lie_a_son_arrivee(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    place = uuid4()
    reponse = appelle(sam, UNE_PLACE, place, "  Léa ")
    assert reponse == {"status": "ok", "seat_id": str(place), "slot": 2, "linked": False}
    assert appelle(sam, UNE_PLACE, place, "Léa") == reponse
    autre = appelle(sam, UNE_PLACE, uuid4(), "Louise")
    assert autre["seat_id"] == str(place)
    assert places(fabrique.admin, foyer)[1][2] == "Louise"
    lea = fabrique.personne(foyer).id
    lie = appelle(sam, LIE)
    assert (lie["status"] == "ok" and lie["seat_id"] != str(place)) or lie["seat_id"] is not None
    assert [ligne[1] for ligne in places(fabrique.admin, foyer)] == [sam, lea]
    assert places(fabrique.admin, foyer)[1][2] == "Louise"
    assert appelle(lea, LIE)["seat_id"] == str(place)
    assert appelle(lea, LIE)["status"] == "ok"


@pytest.mark.parametrize("nom", ["", "   ", "x" * 31, "Lé\x07a"])
def test_un_prenom_de_place_invalide_est_refuse(fabrique: Fabrique, nom: str) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    assert appelle(sam, UNE_PLACE, uuid4(), nom) == {"status": "prenom_invalide"}


def test_nommer_une_place_est_refuse_quand_le_foyer_a_deux_membres_ou_pas_de_plan(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, _ = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    assert appelle(sam, UNE_PLACE, uuid4(), "Léa") == {"status": "sans_plan"}
    appelle(sam, DEMARRE)
    assert appelle(sam, UNE_PLACE, uuid4(), "Léa") == {"status": "foyer_complet"}


def test_nommer_une_place_est_refuse_si_le_second_membre_est_arrive_sans_etre_lie(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    fabrique.personne(foyer)
    assert appelle(sam, UNE_PLACE, uuid4(), "Léa") == {"status": "foyer_complet"}


def test_le_reglage_d_accord_est_remis_a_vide_apres_chaque_ecriture_d_accord(duo: Foyers) -> None:
    assert reglage_apres(duo.sam, LIE) in {None, ""}
    assert reglage_apres(duo.sam, DEMARRE) in {None, ""}
    version = pose_le_plan(duo)
    assert reglage_apres(duo.lea, ACCEPTE, version) in {None, ""}


def test_un_troisieme_membre_n_obtient_aucune_place(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    max_ = fabrique.personne(foyer).id
    assert appelle(max_, LIE)["status"] == "aucune_place"
    assert [ligne[1] for ligne in places(fabrique.admin, foyer)] == [sam, lea]


def test_le_second_membre_qui_arrive_apres_la_pause_rouvre_revenus_et_partage(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    admin = fabrique.admin
    with comme(admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_cents = 150000, income_confirmed_at = now(),"
            " share_accepted_at = now(), share_bps = 5000 where household_id = %s",
            (foyer,),
        )
        curseur.execute(
            "update public.budget_plan set share_rule = 'half', state = 'posed', posed_at = now()"
            " where household_id = %s",
            (foyer,),
        )
        curseur.execute("update public.budget_plan set state = 'paused' where household_id = %s", (foyer,))
    admin.execute("delete from public.user_profile where id = %s", (lea,))
    assert appelle(sam, LIE)["state"] == "paused"
    max_ = fabrique.personne(foyer).id
    avant = admin.execute(
        "select version from public.budget_plan where household_id = %s", (foyer,)
    ).fetchone()
    assert avant is not None
    reponse = appelle(max_, LIE)
    assert reponse["state"] == "drafting" and reponse["plan_version"] > avant[0]
    assert appelle(sam, LIE)["plan_version"] == reponse["plan_version"]
    lignes = admin.execute(
        "select person_id, income_cents, income_confirmed_at, share_accepted_at, share_bps"
        " from public.budget_seat where household_id = %s order by slot",
        (foyer,),
    ).fetchall()
    assert lignes == [(sam, 150000, None, None, None), (max_, None, None, None, None)]
    plan = admin.execute(
        "select share_rule, draft_step, author_id from public.budget_plan where household_id = %s", (foyer,)
    ).fetchone()
    assert plan == (None, "incomes", sam)
    assert admin.execute("select current_setting('popote.budget_accord', true)").fetchone() in {
        (None,),
        ("",),
    }


# ── le revenu, le brouillon ───────────────────────────────────────────────────────────────────────


@pytest.fixture
def duo(fabrique: Fabrique) -> Foyers:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    ligne = fabrique.admin.execute(
        "select id from public.budget_seat where household_id = %s order by slot", (foyer,)
    ).fetchall()
    return Foyers(fabrique.admin, foyer, sam, lea, foyer, sam, ligne[0][0], ligne[1][0], ligne[0][0])


def test_le_revenu_se_pose_par_sa_personne_ou_par_l_auteur_tant_que_l_autre_n_a_rien_confirme(
    duo: Foyers,
) -> None:
    version = version_du_plan(duo)
    ok = appelle(duo.sam, REVENU, duo.place_lea, 140000, version)
    assert ok == {"status": "ok", "plan_version": version + 1}
    assert appelle(duo.lea, REVENU, duo.place_lea, 150000, version + 1) == {
        "status": "ok",
        "plan_version": version + 2,
    }
    refus = appelle(duo.lea, REVENU, duo.place_sam, 1, version + 2)
    assert refus == {"status": "revenu_de_l_autre"}
    with comme(duo.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_confirmed_at = now() where id = %s", (duo.place_lea,)
        )
    assert appelle(duo.sam, REVENU, duo.place_lea, 1, version + 2) == {"status": "revenu_de_l_autre"}


def test_poser_le_meme_revenu_n_avance_pas_la_version(duo: Foyers) -> None:
    version = version_du_plan(duo)
    appelle(duo.sam, REVENU, duo.place_sam, 260000, version)
    apres = version_du_plan(duo)
    assert appelle(duo.sam, REVENU, duo.place_sam, 260000, apres) == {"status": "ok", "plan_version": apres}


def test_un_revenu_hors_bornes_une_version_perimee_ou_une_place_etrangere_sont_refuses(
    duo: Foyers, fabrique: Fabrique
) -> None:
    version = version_du_plan(duo)
    for montant in (-1, 9_999_901, None):
        assert appelle(duo.sam, REVENU, duo.place_sam, montant, version) == {"status": "revenu_invalide"}
    appelle(duo.sam, REVENU, duo.place_sam, 0, version)
    perime = appelle(duo.sam, REVENU, duo.place_sam, 100, version)
    assert perime == {"status": "plan_perime", "plan_version": version + 1}
    autre = fabrique.foyer()
    eve = fabrique.personne(autre).id
    appelle(eve, DEMARRE)
    assert appelle(eve, REVENU, duo.place_sam, 100, 1) == {"status": "place_inconnue"}


def test_un_plan_pose_ou_en_pause_ne_s_ecrit_pas_directement(duo: Foyers) -> None:
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute(
            "update public.budget_plan set state = 'posed', posed_at = now() where household_id = %s",
            (duo.a,),
        )
    version = version_du_plan(duo)
    attendu = {"status": "plan_non_modifiable", "state": "posed"}
    assert appelle(duo.sam, REVENU, duo.place_sam, 100, version) == attendu
    assert appelle(duo.sam, BROUILLON, version, '{"draft_step": "charges"}') == attendu


def test_le_reglage_d_accord_pose_par_l_appelant_ne_donne_aucun_droit(duo: Foyers) -> None:
    with psycopg.connect(DSN_ADMIN, autocommit=True) as admin:
        with comme(admin, duo.lea) as curseur:
            curseur.execute("select set_config('popote.budget_accord', 'on', true)")
            curseur.execute("set local role authenticated")
            ligne = curseur.execute(REVENU, (duo.place_sam, 1, version_du_plan(duo))).fetchone()
            assert ligne == ({"status": "revenu_de_l_autre"},)


def test_le_brouillon_garde_son_etape_et_son_theme(duo: Foyers) -> None:
    version = version_du_plan(duo)
    ok = appelle(duo.sam, BROUILLON, version, '{"draft_step": "charges", "draft_theme": 3}')
    assert ok == {"status": "ok", "plan_version": version}
    ligne = duo.admin.execute(
        "select draft_step, draft_theme from public.budget_plan where household_id = %s", (duo.a,)
    )
    assert ligne.fetchone() == ("charges", 3)
    appelle(duo.lea, BROUILLON, version, '{"draft_theme": null}')
    ligne = duo.admin.execute(
        "select draft_step, draft_theme from public.budget_plan where household_id = %s", (duo.a,)
    )
    assert ligne.fetchone() == ("charges", None)
    for corps, etat in (
        ('{"draft_step": "x"}', "etape_invalide"),
        ('{"draft_theme": 0}', "theme_invalide"),
        ('{"draft_theme": "3"}', "theme_invalide"),
        ('{"version": 9}', "champ_inconnu"),
        ("[]", "champ_inconnu"),
    ):
        assert appelle(duo.sam, BROUILLON, version, corps) == {"status": etat}
    assert appelle(duo.sam, BROUILLON, version + 5, "{}") == {
        "status": "plan_perime",
        "plan_version": version,
    }


# ── l'accord de l'autre ───────────────────────────────────────────────────────────────────────────


def pose_le_plan(duo: Foyers) -> int:
    with comme(duo.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_plan set state = 'posed', posed_at = now(), share_rule = 'half'"
            " where household_id = %s",
            (duo.a,),
        )
        curseur.execute(
            "update public.budget_seat set income_cents = 150000 where household_id = %s", (duo.a,)
        )
        curseur.execute(
            "update public.budget_seat set income_confirmed_at = now(), share_accepted_at = now()"
            " where id = %s",
            (duo.place_sam,),
        )
    return version_du_plan(duo)


def test_l_accord_se_pose_la_premiere_fois_seulement_et_fixe_le_debut_des_virements(duo: Foyers) -> None:
    version = pose_le_plan(duo)
    premier = appelle(duo.lea, ACCEPTE, version)
    attendu = duo.admin.execute(
        "select (date_trunc('month', public.maintenant() at time zone 'Europe/Paris')"
        " + interval '1 month')::date"
    ).fetchone()
    assert attendu is not None
    assert premier == {"status": "ok", "already_accepted": False, "transfers_from": attendu[0].isoformat()}
    assert appelle(duo.lea, ACCEPTE, version) == {**premier, "already_accepted": True}
    ligne = duo.admin.execute(
        "select income_confirmed_at is not null, share_accepted_at is not null"
        " from public.budget_seat where id = %s",
        (duo.place_lea,),
    ).fetchone()
    assert ligne == (True, True)
    assert duo.admin.execute(
        "select accepted_version from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == (version,)


def test_l_accord_refuse_une_version_perimee_un_plan_non_pose_ou_une_personne_sans_place(
    duo: Foyers, fabrique: Fabrique
) -> None:
    assert appelle(duo.lea, ACCEPTE, 1)["status"] == "plan_non_pose"
    version = pose_le_plan(duo)
    assert appelle(duo.lea, ACCEPTE, version - 1) == {"status": "plan_perime", "plan_version": version}
    troisieme = fabrique.personne(duo.a).id
    assert appelle(troisieme, ACCEPTE, version) == {"status": "sans_place"}


# ── les verrous ───────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("requete", "arguments"),
    [
        (DEMARRE, ()),
        (LIE, ()),
        (ACCEPTE, (1,)),
        (REVENU, (uuid4(), 1, 1)),
        (BROUILLON, (1, "{}")),
        (UNE_PLACE, (uuid4(), "Léa")),
    ],
)
async def test_chaque_fonction_prend_le_verrou_du_foyer_avant_d_ecrire(
    duo: Foyers, requete: str, arguments: tuple[object, ...]
) -> None:
    def verrouille(a: psycopg.Connection[tuple[object, ...]]) -> None:
        a.execute("select pg_advisory_xact_lock(hashtext('budget'), hashtext(%s))", (str(duo.a),))

    async def b() -> dict[str, object]:
        return await asyncio.to_thread(appelle, duo.sam, requete, *arguments)

    await course(duo.admin, verrouille, b, "budget_")


# ── les cas limites de la revue ───────────────────────────────────────────────────────────────────


def test_une_version_nulle_est_une_version_perimee(duo: Foyers) -> None:
    version = pose_le_plan(duo)
    assert appelle(duo.lea, ACCEPTE, None) == {"status": "plan_perime", "plan_version": version}


def test_une_version_nulle_ne_passe_pas_non_plus_dans_un_brouillon(duo: Foyers) -> None:
    attendu = {"status": "plan_perime", "plan_version": version_du_plan(duo)}
    assert appelle(duo.sam, REVENU, duo.place_sam, 1000, None) == attendu
    assert appelle(duo.sam, BROUILLON, None, '{"draft_step": "charges"}') == attendu


def test_l_accord_deja_donne_se_rejoue_meme_apres_un_changement_du_plan(duo: Foyers) -> None:
    version = pose_le_plan(duo)
    premier = appelle(duo.lea, ACCEPTE, version)
    with comme(duo.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_plan set version = version + 1 where household_id = %s", (duo.a,)
        )
    assert appelle(duo.lea, ACCEPTE, version) == {**premier, "already_accepted": True}


def test_l_accord_refuse_un_plan_sans_regle_ni_revenus(duo: Foyers) -> None:
    with comme(duo.admin, None, garde=True) as curseur:
        curseur.execute(
            "update public.budget_plan set state = 'posed', posed_at = now() where household_id = %s",
            (duo.a,),
        )
    assert appelle(duo.lea, ACCEPTE, version_du_plan(duo)) == {"status": "plan_incomplet"}


def test_nommer_une_place_sans_identifiant_rend_un_statut(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    assert appelle(sam, UNE_PLACE, None, "Léa") == {"status": "id_invalide"}


def test_la_place_d_un_autre_foyer_n_est_jamais_rendue_par_lie_mon_siege(
    duo: Foyers, fabrique: Fabrique
) -> None:
    autre = fabrique.foyer()
    eve = fabrique.personne(autre).id
    appelle(eve, DEMARRE)
    duo.admin.execute("update public.user_profile set household_id = %s where id = %s", (autre, duo.lea))
    assert appelle(duo.lea, LIE)["status"] == "aucune_place"


def test_l_auteur_parti_laisse_le_membre_qui_reste_auteur(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    appelle(sam, DEMARRE)
    fabrique.admin.execute("delete from public.user_profile where id = %s", (sam,))
    appelle(lea, LIE)
    auteur = fabrique.admin.execute(
        "select author_id from public.budget_plan where household_id = %s", (foyer,)
    )
    assert auteur.fetchone() == (lea,)


def test_le_membre_le_plus_ancien_a_la_premiere_place_meme_si_un_autre_demarre(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    fabrique.personne(foyer)
    appelle(lea, DEMARRE)
    assert [ligne[1] for ligne in places(fabrique.admin, foyer)] == [sam, lea]
