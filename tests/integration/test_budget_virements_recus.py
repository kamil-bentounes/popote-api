"""Les virements reçus (0211, C7b ; spec Budget § 7 ; D21, D46, I-8, A-6) : un crédit du joint reconnu.

Le budget du vecteur (Sam 691 €, Léa 372 €) commence en novembre ; on joue le vendredi 13 novembre. Un
crédit lu sur le joint va au plus ancien virement de la place, pas encore reçu, dont le reste attendu a son
montant ; deux places possibles : le prénom du libellé, puis l'annonce, sinon la question « C'est le
tien ? », qui n'attribue que si les réponses s'accordent.
"""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_etat import VENDREDI_13, annonce, commence_en_novembre, etat, recoit, sans_virement_en_retard
from _budget_foyers import Foyers, appelle, appelle_a, comme
from _budget_mois import LE_29_A_ZERO_HEURE, prepare
from _fabrique import Fabrique
from psycopg import errors

pytestmark = pytest.mark.integration

ATTRIBUE = "select public.budget_attribue_un_virement(%s, %s)"
ETIQUETTE = "select public.budget_etiquette_une_operation(%s, %s, %s, %s, %s)"
NOVEMBRE, DECEMBRE = "2026-11-01", "2026-12-01"
LE_14_NOVEMBRE = "2026-11-14 09:00:00+01"


@pytest.fixture
def sam_et_lea(duo: Foyers) -> Foyers:
    """Le budget commencé en novembre ; un virement se reconnaît au prénom de sa place."""
    commence_en_novembre(duo)
    for personne, prenom in ((duo.sam, "Sam"), (duo.lea, "Léa")):
        duo.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (prenom, personne)
        )
    return duo


@pytest.fixture
def deux_de_372(sam_et_lea: Foyers) -> Foyers:
    """Sam a déjà versé 319 € : il attend 372 €, comme Léa. Deux virements du même montant."""
    recoit(sam_et_lea, 1, "2026-11-02", cents=69100 - 37200)
    return sam_et_lea


def arrive(duo: Foyers, centimes: int, libelle: str, le: str = "2026-11-02") -> UUID:
    """Un crédit du joint lu par la banque, rangé comme après une lecture."""
    ligne = duo.admin.execute(
        "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key, state)"
        " values (%s, %s, %s, %s, %s, 'to_tell') returning id",
        (duo.a, le, centimes, libelle, uuid4().bytes * 2),
    ).fetchone()
    assert ligne is not None
    duo.admin.execute("select private.budget_apres_une_lecture(%s, null, %s::uuid[])", (duo.a, [ligne[0]]))
    return UUID(str(ligne[0]))


def rangee(duo: Foyers, op: UUID) -> tuple[Any, ...]:
    """État, étiquette, place, question, version."""
    ligne = duo.admin.execute(
        "select state, label_kind, transfer_seat_id, household_question, version from public.budget_operation"
        " where id = %s",
        (op,),
    ).fetchone()
    assert ligne is not None
    return tuple(ligne)


def virement(duo: Foyers, slot: int, mois: str = NOVEMBRE) -> tuple[Any, ...]:
    """Le reçu d'un virement : centimes reçus, reçu le."""
    ligne = duo.admin.execute(
        "select t.received_cents, t.received_on::text from public.budget_transfer t"
        " join public.budget_seat s on s.id = t.seat_id"
        " where t.household_id = %s and t.month = %s and s.slot = %s",
        (duo.a, mois, slot),
    ).fetchone()
    assert ligne is not None
    return tuple(ligne)


def etats(duo: Foyers) -> list[str]:
    """Les états des virements de novembre, Sam d'abord (B1 lu par Sam)."""
    return [t["state"] for t in etat(duo, duo.sam, VENDREDI_13)["transfers"]]


def attribue(duo: Foyers, qui: UUID, op: UUID, place: UUID | None) -> dict[str, Any]:
    return appelle_a(qui, VENDREDI_13, ATTRIBUE, op, place)


def etiquette(duo: Foyers, qui: UUID, op: UUID, genre: str, ref: UUID | None) -> dict[str, Any]:
    return appelle_a(qui, VENDREDI_13, ETIQUETTE, op, genre, ref, False, rangee(duo, op)[4])


def reponses(duo: Foyers, op: UUID) -> list[tuple[Any, ...]]:
    """Les réponses à « C'est le tien ? », Sam d'abord : place de l'auteur, place nommée."""
    return duo.admin.execute(
        "select author_seat_id, seat_id from public.budget_transfer_claim where operation_id = %s"
        " order by (select s.slot from public.budget_seat s where s.id = author_seat_id)",
        (op,),
    ).fetchall()


# ── reconnaître ─────────────────────────────────────────────────────────────────────────────────────


def test_un_credit_du_montant_attendu_rend_le_virement_recu_le_jour_lu(sam_et_lea: Foyers) -> None:
    op = arrive(sam_et_lea, 69100, "VIREMENT RECU")
    assert rangee(sam_et_lea, op)[:4] == ("proposed", "transfer", sam_et_lea.place_sam, None)
    assert virement(sam_et_lea, 1) == (69100, "2026-11-02")
    assert etats(sam_et_lea) == ["received", "late"]
    assert etat(sam_et_lea, sam_et_lea.sam, VENDREDI_13)["transfers"][0]["received_on"] == "2026-11-02"


def test_un_autre_montant_attend_que_la_personne_le_dise(sam_et_lea: Foyers) -> None:
    op = arrive(sam_et_lea, 69000, "VIREMENT RECU")
    assert rangee(sam_et_lea, op)[:4] == ("to_tell", None, None, None)
    assert virement(sam_et_lea, 1) == (0, None)


def test_650_euros_dits_puis_41_reconnus_font_un_virement_recu(sam_et_lea: Foyers) -> None:
    f = sam_et_lea
    acompte = arrive(f, 65000, "VIREMENT RECU")
    assert etiquette(f, f.sam, acompte, "transfer", f.place_sam)["status"] == "ok"
    assert virement(f, 1) == (65000, None)
    assert etats(f) == ["partly_received", "late"]

    solde = arrive(f, 4100, "VIREMENT RECU", "2026-11-04")
    assert rangee(f, solde)[:3] == ("proposed", "transfer", f.place_sam)
    assert virement(f, 1) == (69100, "2026-11-04")
    assert etats(f) == ["received", "late"]

    # Retiré puis rendu, l'acompte du 2 ne rajeunit pas la réception : le virement est complet depuis le 4.
    assert etiquette(f, f.sam, acompte, "other", None)["status"] == "ok"
    assert virement(f, 1) == (4100, None)
    assert etiquette(f, f.sam, acompte, "transfer", f.place_sam)["status"] == "ok"
    assert virement(f, 1) == (69100, "2026-11-04")


def test_un_virement_recu_le_30_va_au_virement_prepare_du_mois_suivant(sam_et_lea: Foyers) -> None:
    sans_virement_en_retard(sam_et_lea)
    prepare(sam_et_lea, DECEMBRE, LE_29_A_ZERO_HEURE)
    op = arrive(sam_et_lea, 69100, "VIREMENT RECU", "2026-11-30")
    assert rangee(sam_et_lea, op)[:3] == ("proposed", "transfer", sam_et_lea.place_sam)
    assert virement(sam_et_lea, 1, DECEMBRE) == (69100, "2026-11-30")
    assert virement(sam_et_lea, 1) == (69100, "2026-11-02")


def test_un_retard_de_novembre_passe_avant_le_virement_de_decembre(sam_et_lea: Foyers) -> None:
    prepare(sam_et_lea, DECEMBRE, LE_29_A_ZERO_HEURE)
    arrive(sam_et_lea, 69100, "VIREMENT RECU", "2026-11-30")
    assert virement(sam_et_lea, 1) == (69100, "2026-11-30")
    assert virement(sam_et_lea, 1, DECEMBRE) == (0, None)


def test_un_credit_d_avant_la_preparation_ne_va_pas_au_mois_suivant(sam_et_lea: Foyers) -> None:
    sans_virement_en_retard(sam_et_lea)
    prepare(sam_et_lea, DECEMBRE, LE_29_A_ZERO_HEURE)
    op = arrive(sam_et_lea, 69100, "VIREMENT RECU", "2026-11-28")
    assert rangee(sam_et_lea, op)[:2] == ("to_tell", None)
    assert virement(sam_et_lea, 1, DECEMBRE) == (0, None)


def test_changer_l_etiquette_d_un_virement_le_rend_et_le_redonne(sam_et_lea: Foyers) -> None:
    f = sam_et_lea
    op = arrive(f, 69100, "VIREMENT RECU")
    assert etiquette(f, f.lea, op, "other", None)["status"] == "ok"
    assert virement(f, 1) == (0, None)
    assert etats(f) == ["late", "late"]
    assert etiquette(f, f.lea, op, "transfer", f.place_lea)["status"] == "ok"
    assert (virement(f, 1), virement(f, 2)) == ((0, None), (69100, "2026-11-02"))
    assert etats(f) == ["late", "received"]


# ── deux virements du même montant ──────────────────────────────────────────────────────────────────


def test_le_prenom_du_libelle_departage_deux_virements_du_meme_montant(deux_de_372: Foyers) -> None:
    op = arrive(deux_de_372, 37200, "VIR M LEA")
    assert rangee(deux_de_372, op)[:3] == ("proposed", "transfer", deux_de_372.place_lea)
    assert virement(deux_de_372, 2) == (37200, "2026-11-02")


def test_sinon_celui_qui_a_annonce_le_sien(deux_de_372: Foyers) -> None:
    annonce(deux_de_372, 2)
    op = arrive(deux_de_372, 37200, "VIREMENT RECU")
    assert rangee(deux_de_372, op)[:3] == ("proposed", "transfer", deux_de_372.place_lea)


def test_un_libelle_qui_nomme_l_autre_ne_va_jamais_chez_celle_qui_a_annonce(deux_de_372: Foyers) -> None:
    """A-6 : Sam verse sans annoncer, Léa annonce : le crédit « Sam » n'est pas celui de Léa."""
    annonce(deux_de_372, 2)
    sam = arrive(deux_de_372, 37200, "VIR SAM")
    assert rangee(deux_de_372, sam)[:3] == ("proposed", "transfer", deux_de_372.place_sam)


def test_un_libelle_qui_nomme_les_deux_pose_la_question_malgre_l_annonce(deux_de_372: Foyers) -> None:
    annonce(deux_de_372, 2)
    op = arrive(deux_de_372, 37200, "VIR SAM ET LEA")
    assert rangee(deux_de_372, op)[:4] == ("to_tell", None, None, "whose_transfer")
    assert etats(deux_de_372) == ["tied", "tied"]


def test_sans_prenom_ni_annonce_les_deux_virements_sont_a_departager(deux_de_372: Foyers) -> None:
    op = arrive(deux_de_372, 37200, "VIREMENT RECU")
    assert rangee(deux_de_372, op)[:4] == ("to_tell", None, None, "whose_transfer")
    assert (virement(deux_de_372, 1), virement(deux_de_372, 2)) == ((31900, None), (0, None))
    assert etats(deux_de_372) == ["tied", "tied"]


# ── « C'est le tien ? » ─────────────────────────────────────────────────────────────────────────────


def test_un_non_et_un_oui_attribuent_le_virement(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    premiere = attribue(f, f.sam, op, None)
    assert (premiere["status"], premiere["outcome"]) == ("ok", "waiting")
    assert rangee(f, op) == ("to_tell", None, None, "whose_transfer", 2)

    seconde = attribue(f, f.lea, op, f.place_lea)
    assert (seconde["status"], seconde["outcome"]) == ("ok", "attributed")
    assert rangee(f, op) == ("proposed", "transfer", f.place_lea, None, 3)
    assert virement(f, 2) == (37200, "2026-11-02")
    assert etats(f) == ["partly_received", "received"]
    assert reponses(f, op) == [(f.place_sam, None), (f.place_lea, f.place_lea)]


def test_deux_le_mien_contestent_et_n_attribuent_rien(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    attribue(f, f.sam, op, f.place_sam)
    assert attribue(f, f.lea, op, f.place_lea)["outcome"] == "contested"
    assert rangee(f, op)[:4] == ("to_tell", None, None, "whose_transfer")
    assert (virement(f, 1), virement(f, 2)) == ((31900, None), (0, None))
    assert etats(f) == ["tied", "tied"]


def a_departager(duo: Foyers, qui: UUID) -> list[tuple[str, Any, list[dict[str, Any]]]]:
    """Les virements de novembre lus par `qui` (B1), le sien d'abord : état, place, crédits à départager."""
    return [(t["state"], t["seat_id"], t["tied_credits"]) for t in etat(duo, qui, VENDREDI_13)["transfers"]]


def credit(op: UUID, jour: str, ma_reponse: str | None) -> dict[str, Any]:
    return {"operation_id": str(op), "date": jour, "my_answer": ma_reponse}


def test_b1_donne_a_chacun_le_credit_a_departager_et_sa_place_pour_repondre(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    sam, lea = str(f.place_sam), str(f.place_lea)
    assert a_departager(f, f.sam) == [
        ("tied", sam, [credit(op, "2026-11-02", None)]),
        ("tied", lea, [credit(op, "2026-11-02", None)]),
    ]

    attribue(f, f.sam, op, None)
    assert a_departager(f, f.sam) == [
        ("tied", sam, [credit(op, "2026-11-02", "not_mine")]),
        ("tied", lea, [credit(op, "2026-11-02", "not_mine")]),
    ]
    assert a_departager(f, f.lea) == [
        ("tied", lea, [credit(op, "2026-11-02", None)]),
        ("tied", sam, [credit(op, "2026-11-02", None)]),
    ]

    attribue(f, f.lea, op, f.place_lea)
    assert a_departager(f, f.lea) == [("received", lea, []), ("partly_received", sam, [])]


def test_deux_le_mien_se_lisent_chacun_chez_soi(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    attribue(f, f.sam, op, f.place_sam)
    attribue(f, f.lea, op, f.place_lea)
    assert [c for *_, c in a_departager(f, f.sam)] == [[credit(op, "2026-11-02", "mine")]] * 2
    assert [c for *_, c in a_departager(f, f.lea)] == [[credit(op, "2026-11-02", "mine")]] * 2


def test_deux_credits_a_departager_se_lisent_du_plus_ancien_au_plus_recent(deux_de_372: Foyers) -> None:
    f = deux_de_372
    second = arrive(f, 37200, "VIREMENT RECU", le="2026-11-04")
    premier = arrive(f, 37200, "VIREMENT RECU", le="2026-11-03")
    attendus = [credit(premier, "2026-11-03", None), credit(second, "2026-11-04", None)]
    assert [c for *_, c in a_departager(f, f.sam)] == [attendus, attendus]


def test_un_virement_sans_question_n_a_rien_a_departager(sam_et_lea: Foyers) -> None:
    f = sam_et_lea
    arrive(f, 37200, "VIREMENT RECU")
    assert [(place, credits) for _, place, credits in a_departager(f, f.sam)] == [
        (str(f.place_sam), []),
        (str(f.place_lea), []),
    ]
    prevision = etat(f, f.sam, VENDREDI_13)["next_transfers"]
    assert [(t["forecast"], t["seat_id"], t["tied_credits"]) for t in prevision] == [
        (True, str(f.place_sam), []),
        (True, str(f.place_lea), []),
    ]


def test_une_reponse_se_change_et_reste_une_seule_ligne(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    attribue(f, f.sam, op, f.place_sam)
    attribue(f, f.lea, op, f.place_lea)
    assert attribue(f, f.sam, op, None)["outcome"] == "attributed"
    assert rangee(f, op)[:3] == ("proposed", "transfer", f.place_lea)
    assert reponses(f, op) == [(f.place_sam, None), (f.place_lea, f.place_lea)]


def test_l_annonce_de_l_autre_leve_le_doute(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    annonce(f, 2)
    assert attribue(f, f.sam, op, None)["outcome"] == "attributed"
    assert rangee(f, op)[:3] == ("proposed", "transfer", f.place_lea)


def test_une_attribution_se_corrige_depuis_l_operation_avec_son_auteur(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    attribue(f, f.sam, op, None)
    attribue(f, f.lea, op, f.place_lea)
    corrige = appelle_a(f.sam, LE_14_NOVEMBRE, ETIQUETTE, op, "transfer", f.place_sam, False, 3)
    assert corrige["status"] == "ok"
    assert (virement(f, 1), virement(f, 2)) == ((69100, "2026-11-02"), (0, None))
    correction = f.admin.execute(
        "select seat_id, claimed_at from public.budget_transfer_claim"
        " where operation_id = %s and author_seat_id = %s",
        (op, f.place_sam),
    ).fetchone()
    assert correction is not None
    assert correction[0] == f.place_sam
    assert correction[1].isoformat() == "2026-11-14T08:00:00+00:00"


def test_la_question_ouverte_ne_se_tranche_pas_par_une_etiquette(deux_de_372: Foyers) -> None:
    f = deux_de_372
    op = arrive(f, 37200, "VIREMENT RECU")
    assert etiquette(f, f.lea, op, "transfer", f.place_lea)["status"] == "virement_a_departager"
    assert virement(f, 2) == (0, None)
    assert etiquette(f, f.lea, op, "other", None)["status"] == "ok"


def test_une_reponse_hors_question_ou_hors_foyer_est_refusee(deux_de_372: Foyers, fabrique: Fabrique) -> None:
    f = deux_de_372
    eve = fabrique.personne(fabrique.foyer()).id
    appelle(eve, "select public.budget_demarre()")
    place_d_eve = f.admin.execute(
        "select s.id from public.budget_seat s join public.user_profile u on u.household_id = s.household_id"
        " where u.id = %s order by s.slot limit 1",
        (eve,),
    ).fetchone()
    assert place_d_eve is not None
    question = arrive(f, 37200, "VIREMENT RECU")
    reconnu = arrive(f, 37200, "VIR LEA")
    debit = arrive(f, -37200, "VIR LEA")
    assert attribue(f, f.sam, reconnu, f.place_sam)["status"] == "question_close"
    assert attribue(f, f.sam, debit, f.place_sam)["status"] == "introuvable"
    assert attribue(f, eve, question, None)["status"] == "introuvable"
    assert attribue(f, f.sam, question, place_d_eve[0])["status"] == "place_inconnue"
    # « C'est le tien ? » : chacun répond pour lui, jamais pour l'autre.
    assert attribue(f, f.sam, question, f.place_lea)["status"] == "pas_ta_place"
    assert attribue(f, f.sam, uuid4(), None)["status"] == "introuvable"
    assert reponses(f, question) == []


def test_les_reponses_se_lisent_dans_le_foyer_seul_ne_s_ecrivent_pas_et_s_exportent(
    deux_de_372: Foyers, fabrique: Fabrique
) -> None:
    f = deux_de_372
    question = arrive(f, 37200, "VIREMENT RECU")
    reconnu = arrive(f, 37200, "VIR LEA")
    attribue(f, f.sam, question, None)
    eve = fabrique.personne(fabrique.foyer()).id
    with comme(f.admin, f.lea, role="authenticated") as curseur:
        assert curseur.execute("select seat_id from public.budget_transfer_claim").fetchall() == [(None,)]
        ligne = curseur.execute("select public.export_my_data()").fetchone()
    with comme(f.admin, eve, role="authenticated") as curseur:
        assert curseur.execute("select 1 from public.budget_transfer_claim").fetchall() == []
    with pytest.raises(errors.InsufficientPrivilege), comme(f.admin, f.sam, role="authenticated") as curseur:
        curseur.execute("update public.budget_transfer_claim set seat_id = author_seat_id")
    assert ligne is not None
    export = ligne[0]
    assert [c["operation_id"] for c in export["budget_transfer_claims"]] == [str(question)]
    virements = {o["id"]: o["transfer_id"] for o in export["budget_operations"]}
    assert virements[str(question)] is None
    assert virements[str(reconnu)] is not None
