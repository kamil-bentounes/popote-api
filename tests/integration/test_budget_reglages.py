"""Les réglages du budget et le départ du foyer (C10, 0225 ; spec Budget § 11.5, § 12, D44, D50).

Le budget du vecteur commence en novembre ; Léa part le 10 décembre. Avant : les deux virements de novembre
sont reçus, décembre est préparé, le point de novembre est validé avec un reste dont Léa a proposé la
réponse. Léa a avancé de l'argent trois fois : en novembre, à rembourser, chaque mois ; en novembre, à
déduire de son virement de décembre ; en décembre, à rembourser. Elle a une charge « à moi », a validé une
opération du joint, et Popote reconnaît son virement à son libellé. Données inventées.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_etat import VENDREDI_13, etat, sans_virement_en_retard
from _budget_foyers import Foyers, appelle, appelle_a, comme, pose
from _budget_mois import admin_a, pose_et_accepte
from _budget_point import (
    DECEMBRE,
    LE_1ER_DECEMBRE_A_12_H,
    NOVEMBRE,
    banque,
    charge,
    commence_avec_les_courses,
    euros,
    novembre_a_48_euros_de_plus,
    operation,
    un_mois_avec_un_reste,
)
from _fabrique import Fabrique
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.integration

Curseur = psycopg.Cursor[tuple[Any, ...]]

NOTE = "select public.budget_note_une_avance(%s, %s, %s, %s, %s)"
REGLE = "select public.budget_regle_une_avance(%s, %s, %s)"
VALIDE_LE_POINT = "select public.budget_valide_le_point(%s, 1)"
DECIDE_LE_MANQUE = "select public.budget_decide_le_manque(%s, %s, %s)"
PROPOSE_UN_RESTE = "select public.budget_propose_un_reste(%s, %s, %s, %s)"
CORRIGE = "select public.budget_corrige_une_charge(%s, %s, %s::jsonb)"
REGLAGES = "select public.budget_reglages()"
PROPOSITION_COURANTE = "select public.budget_proposition_courante()"
OPTIONS_DE_PARTAGE = "select public.budget_options_de_partage(null)"
LE_2_DECEMBRE = "2026-12-02 10:00:00+01"
LE_5_DECEMBRE = "2026-12-05 10:00:00+01"
LE_10_DECEMBRE = "2026-12-10 10:00:00+01"
LE_25_NOVEMBRE = "2026-11-25 10:00:00+01"
CHEMINS = ("quitte_le_foyer", "efface_mes_donnees")


@dataclass
class AvantLeDepart:
    duo: Foyers
    rembourse_en_novembre: UUID
    deduite_de_decembre: UUID
    rembourse_en_decembre: UUID
    charge_a_moi: UUID
    operation_du_joint: UUID
    proposition: UUID
    reste: UUID


def avance(duo: Foyers, centimes: int, *, mode: str, le: str, instant: str) -> UUID:
    """Léa avance `centimes` de courses ; elle l'a dit elle-même : l'avance est confirmée."""
    lignes = [{"kind": "post", "charge_id": str(charge(duo, "courses")), "amount_cents": centimes}]
    resultat = appelle_a(duo.lea, instant, NOTE, uuid4(), duo.place_lea, le, Jsonb(lignes), mode)
    assert resultat["status"] == "ok", resultat
    return UUID(resultat["id"])


def version_de(duo: Foyers, table: str, identifiant: UUID) -> int:
    ligne = duo.admin.execute(f"select version from public.{table} where id = %s", (identifiant,)).fetchone()  # noqa: S608
    assert ligne is not None
    return int(ligne[0])


@pytest.fixture
def avant(duo: Foyers) -> AvantLeDepart:
    commence_avec_les_courses(duo)
    sans_virement_en_retard(duo)
    en_novembre = avance(duo, 1500, mode="reimburse", le="2026-11-13", instant=VENDREDI_13)
    repetee = appelle_a(
        duo.lea, VENDREDI_13, REGLE, en_novembre, True, version_de(duo, "budget_advance", en_novembre)
    )
    assert repetee["status"] == "ok", repetee
    deduite = avance(duo, 2000, mode="deduct", le="2026-11-13", instant=VENDREDI_13)
    un_mois_avec_un_reste(duo, 20000)
    assert appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, VALIDE_LE_POINT, NOVEMBRE)["status"] == "ok"
    reste = appelle_a(duo.lea, LE_2_DECEMBRE, "select public.budget_reste_courant()")["leftover"]
    proposee = appelle_a(
        duo.lea, LE_2_DECEMBRE, PROPOSE_UN_RESTE, reste["id"], "take", False, reste["version"]
    )
    assert proposee["status"] == "ok", proposee
    en_decembre = avance(duo, 700, mode="reimburse", le="2026-12-05", instant=LE_5_DECEMBRE)
    a_moi = pose(
        duo,
        scope="seat",
        owner_seat_id=duo.place_lea,
        label="Abonnement",
        natural_key="abonnement",
        amount_cents=1500,
    )
    du_joint = operation(duo, -2500, "2026-12-03", genre="post", charge_id=charge(duo, "courses"))
    duo.admin.execute(
        "update public.budget_operation set validated_by = %s where id = %s", (duo.lea, du_joint)
    )
    duo.admin.execute(
        "insert into public.budget_label_rule (household_id, pattern, target_kind, seat_id, source)"
        " values (%s, 'vir lea martin', 'transfer', %s, 'history'),"
        " (%s, 'vir sam durand', 'transfer', %s, 'history')",
        (duo.a, duo.place_lea, duo.a, duo.place_sam),
    )
    return AvantLeDepart(
        duo,
        en_novembre,
        deduite,
        en_decembre,
        a_moi,
        du_joint,
        UUID(proposee["proposal_id"]),
        UUID(reste["id"]),
    )


def quitte(cx: Curseur, geste: str, instant: str) -> None:
    cx.execute("select set_config('popote.maintenant', %s, true)", (instant,))
    cx.execute("set local role authenticated")
    cx.execute(geste)
    cx.execute("reset role")


@contextmanager
def apres_le_depart(
    duo: Foyers, chemin: str = "quitte_le_foyer", instant: str = LE_10_DECEMBRE
) -> Iterator[Curseur]:
    """Léa part à l'heure dite, dans une transaction annulée ; on lit ensuite en administrateur."""
    with comme(duo.admin, duo.lea) as cx:
        quitte(cx, f"select public.{chemin}()", instant)
        yield cx


def lignes(cx: Curseur, requete: str, *parametres: Any) -> list[tuple[Any, ...]]:
    return cx.execute(requete, parametres).fetchall()


# ── Le départ ─────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("chemin", CHEMINS)
def test_ses_virements_a_venir_et_ses_avances_non_figees_partent(avant: AvantLeDepart, chemin: str) -> None:
    duo = avant.duo
    with apres_le_depart(duo, chemin) as cx:
        # Novembre est reçu des deux côtés : il reste. Le virement de décembre de Léa, pas reçu, part.
        assert lignes(
            cx,
            "select s.slot, t.month::text from public.budget_transfer t"
            " join public.budget_seat s on s.id = t.seat_id"
            " where t.household_id = %s order by t.month, s.slot",
            duo.a,
        ) == [(1, NOVEMBRE), (2, NOVEMBRE), (1, DECEMBRE)]
        # L'avance de novembre est dans un point validé : elle reste, sans plus se répéter. Celle déduite du
        # virement parti, sa recopie de décembre et celle de décembre partent, avec leurs lignes.
        assert lignes(
            cx, "select id, recurring from public.budget_advance where payer_seat_id = %s", duo.place_lea
        ) == [(avant.rembourse_en_novembre, False)]
        assert lignes(
            cx,
            "select count(*) from public.budget_advance_line where advance_id = any(%s)",
            [avant.deduite_de_decembre, avant.rembourse_en_decembre],
        ) == [(0,)]
        assert lignes(
            cx, "select count(*) from public.budget_transfer_deduction where seat_id = %s", duo.place_lea
        ) == [(0,)]


@pytest.mark.parametrize("chemin", CHEMINS)
def test_sa_place_se_libere_sans_rien_d_elle_et_le_budget_passe_en_pause(
    avant: AvantLeDepart, chemin: str
) -> None:
    duo = avant.duo
    with apres_le_depart(duo, chemin) as cx:
        assert lignes(
            cx,
            "select person_id, display_name, income_cents, income_confirmed_at, share_accepted_at"
            " from public.budget_seat where id = %s",
            duo.place_lea,
        ) == [(None, None, None, None, None)]
        assert lignes(cx, "select state from public.budget_plan where household_id = %s", duo.a) == [
            ("paused",)
        ]
        assert lignes(cx, "select count(*) from public.budget_charge where id = %s", avant.charge_a_moi) == [
            (0,)
        ]
        # Les charges à deux et les opérations du joint restent, sans son nom : le budget reprendra avec.
        assert lignes(
            cx,
            "select count(*) from public.budget_charge where household_id = %s and scope = 'shared'",
            duo.a,
        ) == [(9,)]
        assert lignes(
            cx, "select validated_by from public.budget_operation where id = %s", avant.operation_du_joint
        ) == [(None,)]
        # Le libellé de son virement porte son nom : la règle qui le reconnaissait part avec elle.
        assert lignes(
            cx,
            "select pattern from public.budget_label_rule"
            " where household_id = %s and target_kind = 'transfer'",
            duo.a,
        ) == [("vir sam durand",)]


@pytest.mark.parametrize("chemin", CHEMINS)
def test_sa_proposition_sur_le_reste_est_retiree_et_la_question_revient(
    avant: AvantLeDepart, chemin: str
) -> None:
    duo = avant.duo
    with apres_le_depart(duo, chemin) as cx:
        assert lignes(
            cx,
            "select state, answered_at is not null from public.budget_proposal where id = %s",
            avant.proposition,
        ) == [("withdrawn", True)]
        assert lignes(
            cx, "select status, proposal_id from public.budget_leftover where id = %s", avant.reste
        ) == [("to_decide", None)]


def test_la_proposition_de_sam_qui_l_attendait_est_refusee_et_le_plan_revient_a_la_baseline(
    duo: Foyers,
) -> None:
    pose_et_accepte(duo)
    electricite = charge(duo, "charge-2")
    version = version_de(duo, "budget_charge", electricite)
    proposee = appelle(duo.sam, CORRIGE, electricite, version, '{"amount_cents": 6500}')["proposal_id"]
    assert proposee is not None
    with apres_le_depart(duo, instant=LE_25_NOVEMBRE) as cx:
        assert lignes(cx, "select state from public.budget_proposal where id = %s", proposee) == [
            ("refused",)
        ]
        assert lignes(cx, "select amount_cents from public.budget_charge where id = %s", electricite) == [
            (6000,)
        ]


def test_la_hausse_que_sam_lui_proposait_est_refusee_et_le_point_redemande_sa_decision(duo: Foyers) -> None:
    novembre_a_48_euros_de_plus(duo)
    decision = appelle_a(duo.sam, LE_1ER_DECEMBRE_A_12_H, DECIDE_LE_MANQUE, NOVEMBRE, "pay_more", 1)
    assert decision["status"] == "ok", decision
    with apres_le_depart(duo, instant=LE_2_DECEMBRE) as cx:
        assert lignes(
            cx, "select state from public.budget_proposal where id = %s", decision["proposal_id"]
        ) == [("refused",)]
        assert lignes(
            cx,
            "select decision, proposal_id from public.budget_review where household_id = %s and month = %s",
            duo.a,
            NOVEMBRE,
        ) == [(None, None)]


def test_un_virement_recu_en_partie_reste_avec_l_avance_qu_il_deduit(avant: AvantLeDepart) -> None:
    duo = avant.duo
    with admin_a(duo, LE_5_DECEMBRE) as curseur:
        curseur.execute("select private.budget_autorise('reception', true)")
        curseur.execute(
            "update public.budget_transfer set received_cents = 1000 where seat_id = %s and month = %s",
            (duo.place_lea, DECEMBRE),
        )
    with apres_le_depart(duo) as cx:
        assert lignes(
            cx,
            "select received_cents from public.budget_transfer where seat_id = %s and month = %s",
            duo.place_lea,
            DECEMBRE,
        ) == [(1000,)]
        assert lignes(
            cx,
            "select id from public.budget_advance where payer_seat_id = %s order by created_at",
            duo.place_lea,
        ) == [(avant.rembourse_en_novembre,), (avant.deduite_de_decembre,)]


def test_un_brouillon_reste_un_brouillon(duo: Foyers) -> None:
    pose(duo, scope="seat", owner_seat_id=duo.place_lea, label="Abonnement", natural_key="abonnement")
    with apres_le_depart(duo, instant=LE_25_NOVEMBRE) as cx:
        assert lignes(cx, "select state from public.budget_plan where household_id = %s", duo.a) == [
            ("drafting",)
        ]
        assert lignes(cx, "select person_id from public.budget_seat where id = %s", duo.place_lea) == [
            (None,)
        ]
        assert lignes(
            cx, "select count(*) from public.budget_charge where owner_seat_id = %s", duo.place_lea
        ) == [(0,)]


def test_le_nouvel_arrivant_repose_les_revenus_sans_rien_heriter(
    avant: AvantLeDepart, fabrique: Fabrique
) -> None:
    duo = avant.duo
    with comme(duo.admin, duo.lea, garde=True) as cx:
        quitte(cx, "select public.quitte_le_foyer()", LE_10_DECEMBRE)
    alex = fabrique.personne(duo.a).id
    assert appelle_a(alex, "2026-12-12 10:00:00+01", "select public.budget_lie_mon_siege()")["status"] == "ok"
    assert duo.admin.execute(
        "select state from public.budget_plan where household_id = %s", (duo.a,)
    ).fetchone() == ("drafting",)
    assert duo.admin.execute(
        "select person_id, income_cents, income_confirmed_at, share_accepted_at"
        " from public.budget_seat where id = %s",
        (duo.place_lea,),
    ).fetchone() == (alex, None, None, None)
    # Rien de Léa ne passe à Alex : aucune avance qui se répète, aucune proposition qui l'attend.
    assert duo.admin.execute(
        "select count(*) filter (where recurring), count(*)"
        " from public.budget_advance where payer_seat_id = %s",
        (duo.place_lea,),
    ).fetchone() == (0, 1)
    assert duo.admin.execute(
        "select count(*) from public.budget_proposal where household_id = %s and state = 'open'", (duo.a,)
    ).fetchone() == (0,)


def instantane_du_budget(cx: Curseur, foyer: UUID) -> dict[str, tuple[int, str]]:
    """Par table `budget_*` du foyer : son nombre de lignes et une empreinte, sans les horodatages."""
    tables = cx.execute(
        "select c.table_name, string_agg(format('%I', c.column_name), ', ' order by c.ordinal_position)"
        "  from information_schema.columns c"
        "  join information_schema.tables t"
        "    on t.table_schema = c.table_schema and t.table_name = c.table_name"
        " where c.table_schema = 'public' and t.table_type = 'BASE TABLE' and c.table_name like 'budget\\_%'"
        "   and c.data_type not like 'timestamp%'"
        "   and exists (select 1 from information_schema.columns h where h.table_schema = 'public'"
        "                  and h.table_name = c.table_name and h.column_name = 'household_id')"
        " group by c.table_name"
    ).fetchall()
    resultat: dict[str, tuple[int, str]] = {}
    for table, colonnes in tables:
        ligne = cx.execute(
            f"select count(*), coalesce(md5(string_agg(h, '' order by h)), '')"  # noqa: S608
            f"  from (select md5(row({colonnes})::text) as h from public.{table} where household_id = %s) q",
            (foyer,),
        ).fetchone()
        assert ligne is not None
        resultat[str(table)] = (int(ligne[0]), str(ligne[1]))
    return resultat


def test_partir_etre_retiree_ou_supprimer_son_compte_laissent_le_meme_budget(
    avant: AvantLeDepart, fabrique: Fabrique
) -> None:
    duo = avant.duo
    cookie = fabrique.session(duo.sam).empreinte.hex()
    gestes = (
        (duo.lea, "select public.quitte_le_foyer()"),
        (duo.lea, "select public.efface_mes_donnees()"),
        (duo.sam, f"select public.retire_un_membre('\\x{cookie}', '{duo.lea}')"),
    )
    instantanes = []
    for qui, geste in gestes:
        with comme(duo.admin, qui) as cx:
            quitte(cx, geste, LE_10_DECEMBRE)
            instantanes.append(instantane_du_budget(cx, duo.a))
    assert instantanes[0] == instantanes[1] == instantanes[2]
    with comme(duo.admin, None) as cx:
        assert instantane_du_budget(cx, duo.a) != instantanes[0], "le départ a changé le budget"


# ── L'export ──────────────────────────────────────────────────────────────────────────────────────────


def test_sa_copie_porte_ses_avances_et_rien_de_la_banque(avant: AvantLeDepart) -> None:
    duo = avant.duo
    sections = duo.admin.execute(
        "select section, payload from private.export_de_la_personne(%s) where section like 'budget%%'",
        (duo.lea,),
    ).fetchall()
    avances = sorted(
        (p["counted_month"], p["mode"], p["total_cents"]) for s, p in sections if s == "budget_advance"
    )
    assert avances == [
        (NOVEMBRE, "deduct", 2000),
        (NOVEMBRE, "reimburse", 1500),
        (DECEMBRE, "reimburse", 700),
        (DECEMBRE, "reimburse", 1500),
    ]
    lignes_de_l_avance = next(
        p["lines"] for s, p in sections if s == "budget_advance" and p["total_cents"] == 700
    )
    assert lignes_de_l_avance == [{"label": "Courses", "amount_cents": 700}]
    texte = str(sections)
    for interdit in ("aspsp", "last4", "identity", "uid", "session"):
        assert interdit not in texte


# ── Les réglages ──────────────────────────────────────────────────────────────────────────────────────


def reglages(qui: UUID, instant: str = LE_10_DECEMBRE) -> dict[str, Any]:
    resultat = appelle_a(qui, instant, REGLAGES)
    assert resultat["status"] == "ok", resultat
    return resultat


def par_place(lu: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {place["slot"]: place for place in lu["seats"]}


def test_les_reglages_disent_ce_qu_on_a_pose_ensemble(avant: AvantLeDepart) -> None:
    duo = avant.duo
    de_sam, de_lea = reglages(duo.sam), reglages(duo.lea)
    assert de_sam["plan"]["state"] == "posed"
    assert (de_sam["leftover_rule"], de_sam["share_rule"], de_sam["memory"]) == ("ask", "income", "one_year")
    # Décembre est préparé : un changement vaudrait à partir de janvier.
    assert de_sam["changes_from"] == "2027-01"
    # Le vecteur (1 062,40 €) et les courses (400 €) : neuf charges à deux.
    assert de_sam["shared_charges"] == {"count": 9, "monthly": euros(146240)}
    sam, lea = par_place(de_sam)[1], par_place(de_sam)[2]
    assert (sam["person"]["is_me"], lea["person"]["is_me"]) == (True, False)
    assert (sam["income"], lea["income"]) == (euros(260000), euros(140000))
    assert (sam["share_bps"], lea["share_bps"]) == (6500, 3500)
    assert (sam["personal_charges"], lea["personal_charges"]) == (
        {"count": 0, "monthly": euros(0)},
        {"count": 1, "monthly": euros(1500)},
    )
    # L'avance de courses que Léa répète chaque mois : une charge payée par elle.
    assert (sam["recurring_advance_charges"], lea["recurring_advance_charges"]) == (0, 1)
    # Chacun lit la même chose, vue de sa place.
    assert de_lea | {"seats": de_sam["seats"]} == de_sam
    assert [p["person"]["is_me"] for p in de_lea["seats"]] == [False, True]


def test_chacun_ne_change_que_son_revenu_une_fois_qu_il_l_a_confirme(avant: AvantLeDepart) -> None:
    duo = avant.duo
    assert [p["income_editable"] for p in reglages(duo.sam)["seats"]] == [True, False]
    assert [p["income_editable"] for p in reglages(duo.lea)["seats"]] == [False, True]


def test_la_banque_dit_qui_l_a_branchee_et_les_perso_de_l_autre_ne_disent_que_leur_existence(
    avant: AvantLeDepart,
) -> None:
    duo = avant.duo
    joint = banque(duo)
    mien, sien = uuid4(), uuid4()
    for connexion, qui, nom in ((mien, duo.sam, "Banque de Sam"), (sien, duo.lea, "Banque de Léa")):
        duo.admin.execute(
            "insert into public.budget_bank_connection"
            " (id, household_id, granted_by, account_use, aspsp_name, aspsp_country, state, valid_until)"
            " values (%s, %s, %s, 'personal', %s, 'FR', 'connected', '2027-03-03 12:00:00+01')",
            (connexion, duo.a, qui, nom),
        )
        for rang, (last4, choisi) in enumerate((("4821", True), ("9900", False))):
            duo.admin.execute(
                "insert into public.budget_bank_account (id, connection_id, account_use, owner_person_id,"
                " ordinal, last4, identity_hmac, kind, chosen)"
                " values (%s, %s, 'personal', %s, %s, %s, %s, 'CACC', %s)",
                (uuid4(), connexion, qui, rang, last4, uuid4().bytes * 2, choisi),
            )
    de_sam, de_lea = reglages(duo.sam), reglages(duo.lea)
    for lu, a_moi in ((de_sam, True), (de_lea, False)):
        assert lu["bank"]["id"] == str(joint)
        assert (lu["bank"]["bank_name"], lu["bank"]["state"]) == ("Banque d'exemple", "connected")
        assert (lu["bank"]["owner"]["is_me"], lu["bank"]["can_manage"]) == (a_moi, a_moi)
        assert lu["bank"]["valid_until"] is not None
    comptes = de_sam["personal_accounts"]
    assert [(c["id"], c["owner"]["is_me"], c["can_manage"]) for c in comptes] == [
        (str(mien), True, True),
        (str(sien), False, False),
    ]
    # Le sien : la banque, les comptes choisis et la fin de l'accès. Celui de Léa : qu'il existe, sans plus.
    assert (comptes[0]["bank_name"], comptes[0]["last4"], comptes[0]["state"]) == (
        "Banque de Sam",
        ["4821"],
        "connected",
    )
    assert comptes[0]["valid_until"] is not None
    assert (comptes[1]["bank_name"], comptes[1]["last4"], comptes[1]["state"], comptes[1]["valid_until"]) == (
        None,
        [],
        None,
        None,
    )


def test_sans_banque_branchee_les_lignes_de_banque_sont_vides(avant: AvantLeDepart) -> None:
    lu = reglages(avant.duo.sam)
    assert (lu["bank"], lu["personal_accounts"]) == (None, [])


def test_les_regles_retenues_comptent_celles_du_foyer_et_les_siennes(avant: AvantLeDepart) -> None:
    duo = avant.duo
    courses = charge(duo, "courses")
    for proprietaire, motif in ((None, "carrefour"), (duo.sam, "boulangerie"), (duo.lea, "marche")):
        duo.admin.execute(
            "insert into public.budget_label_rule (household_id, pattern, target_kind, charge_id,"
            " owner_person_id) values (%s, %s, 'post', %s, %s)",
            (duo.a, motif, courses, proprietaire),
        )
    # Les deux règles de virement de la graine et « carrefour » sont du foyer ; chacun a la sienne en plus.
    assert (reglages(duo.sam)["remembered_rules"], reglages(duo.lea)["remembered_rules"]) == (4, 4)


def test_apres_le_depart_les_reglages_disent_la_pause_et_la_place_libre(avant: AvantLeDepart) -> None:
    duo = avant.duo
    with comme(duo.admin, duo.lea, garde=True) as cx:
        quitte(cx, "select public.quitte_le_foyer()", LE_10_DECEMBRE)
    lu = reglages(duo.sam)
    assert lu["plan"]["state"] == "paused"
    # Partagé au prorata des revenus, sans le sien : aucune part ne se dit.
    assert [place["share_bps"] for place in lu["seats"]] == [None, None]
    libre = par_place(lu)[2]
    assert (
        libre["person"],
        libre["income"],
        libre["income_editable"],
        libre["personal_charges"]["count"],
    ) == (
        None,
        None,
        False,
        0,
    )


def test_en_pause_l_avance_de_sam_ne_nomme_plus_aucun_virement(avant: AvantLeDepart) -> None:
    """Spec § 11.5 et C21 : en pause, aucun virement n'est calculé ; ce qu'il a avancé reste lisible."""
    duo = avant.duo
    lignes_d_avance = [{"kind": "post", "charge_id": str(charge(duo, "courses")), "amount_cents": 1349}]
    notee = appelle_a(
        duo.sam, LE_5_DECEMBRE, NOTE, uuid4(), duo.place_sam, "2026-12-05", Jsonb(lignes_d_avance), "deduct"
    )
    assert notee["status"] == "ok", notee
    [carte] = [c for c in etat(duo, duo.sam, LE_10_DECEMBRE)["advances"] if c["person"]["is_me"]]
    assert (carte["next_month"], carte["next_transfer"] is not None) == ("2026-12", True)

    with comme(duo.admin, duo.lea, garde=True) as cx:
        quitte(cx, "select public.quitte_le_foyer()", LE_10_DECEMBRE)

    [carte] = etat(duo, duo.sam, LE_10_DECEMBRE)["advances"]
    assert (carte["advanced"]["amount_cents"], carte["next_month"], carte["next_transfer"]) == (
        1349,
        None,
        None,
    )


def test_en_pause_le_refus_que_son_depart_a_donne_ne_se_dit_pas(duo: Foyers) -> None:
    """La proposition de Sam qui attendait Léa est refusée par son départ : personne n'a dit non."""
    pose_et_accepte(duo)
    electricite = charge(duo, "charge-2")
    proposee = appelle(
        duo.sam, CORRIGE, electricite, version_de(duo, "budget_charge", electricite), '{"amount_cents": 6500}'
    )
    assert proposee["proposal_id"] is not None, proposee

    with comme(duo.admin, duo.lea, garde=True) as cx:
        quitte(cx, "select public.quitte_le_foyer()", LE_25_NOVEMBRE)

    assert appelle_a(duo.sam, LE_25_NOVEMBRE, PROPOSITION_COURANTE) == {
        "status": "ok",
        "proposal": None,
        "last_answered": None,
    }


def test_en_pause_aucun_partage_ne_se_choisit(avant: AvantLeDepart) -> None:
    """Rien n'est à poser à un seul (§ 11.5) : son revenu effacé ne vaut pas 0 (100 % / 0 %)."""
    duo = avant.duo
    with comme(duo.admin, duo.lea, garde=True) as cx:
        quitte(cx, "select public.quitte_le_foyer()", LE_10_DECEMBRE)

    options = appelle_a(duo.sam, LE_10_DECEMBRE, OPTIONS_DE_PARTAGE)

    assert options["status"] == "ok", options
    assert [(regle["rule"], regle["available"], regle["parts"]) for regle in options["rules"]] == [
        ("income", False, []),
        ("half", False, []),
    ]


def test_sans_foyer_ou_sans_place_les_reglages_se_refusent(fabrique: Fabrique) -> None:
    assert appelle(fabrique.compte(), REGLAGES) == {"status": "aucun_foyer"}
    assert appelle(fabrique.personne(fabrique.foyer()).id, REGLAGES) == {"status": "aucune_place"}
