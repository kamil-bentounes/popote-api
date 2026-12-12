"""Le rapprochement du virement perso → joint et « Annoncé » à un seul écrivain (0219, C15c ; D47, N15, A-6).

Le budget du vecteur (Sam 691 €, Léa 372 €) commence en novembre : le virement de novembre est préparé le
29 octobre, et un débit du perso de Sam entre le 29 octobre et le 5 novembre peut être ce virement. Chaque
lecture se joue à son heure (`public.maintenant()`), comme la banque la rendrait.
"""

import re
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_etat import VENDREDI_13, commence_en_novembre, etat, recoit
from _budget_foyers import Foyers, appelle_a, comme
from _budget_mois import admin_a
from _fabrique import Fabrique

pytestmark = pytest.mark.integration

LECTURE = "select private.budget_apres_une_lecture(%s, null, %s::uuid[])"
ANNONCE = "select public.budget_annonce_le_virement(%s::uuid, %s::int)"
RETIRE = "select public.budget_retire_l_annonce(%s::uuid, %s::int)"
REPOND = "select public.budget_repond_au_lien(%s::uuid, %s::text)"
CORRIGE = "select public.budget_corrige_une_operation_perso(%s::uuid, %s, %s::uuid, %s, %s::int)"
ETIQUETTE = "select public.budget_etiquette_une_operation(%s::uuid, %s, %s::uuid, %s, %s::int)"
LE_30_OCTOBRE = "2026-10-30 20:00:00+01"
LE_1ER = "2026-11-01 09:00:00+01"
LE_2 = "2026-11-02 09:00:00+01"
LE_3 = "2026-11-03 09:00:00+01"
LE_6 = "2026-11-06 09:00:00+01"
LE_7 = "2026-11-07 09:00:00+01"
LIBELLE = "VIREMENT PERMANENT 0423"
OUVRE_LE_LIBELLE = (
    "create or replace function private.budget_rapprochement_par_libelle() returns boolean"
    " language sql immutable set search_path = '' as $$ select true $$"
)


@pytest.fixture
def novembre(duo: Foyers) -> Foyers:
    """Le budget commencé en novembre ; un virement se reconnaît au prénom de sa place."""
    commence_en_novembre(duo)
    for personne, prenom in ((duo.sam, "Sam"), (duo.lea, "Léa")):
        duo.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (prenom, personne)
        )
    return duo


def lit(curseur: psycopg.Cursor[Any], f: Foyers, *ops: tuple[str, int, str, UUID | None]) -> list[UUID]:
    """Une lecture : `(jour, centimes, libellé, titulaire)` ; sans titulaire, le joint."""
    lues = []
    for jour, centimes, libelle, titulaire in ops:
        ligne = curseur.execute(
            "insert into public.budget_operation (household_id, scope, owner_person_id, op_date,"
            " amount_cents, label, dedupe_key, state)"
            " values (%s, %s, %s, %s, %s, %s, %s, 'to_tell') returning id",
            (
                f.a,
                "personal" if titulaire else "household",
                titulaire,
                jour,
                centimes,
                libelle,
                uuid4().bytes * 2,
            ),
        ).fetchone()
        assert ligne is not None
        lues.append(ligne[0])
    curseur.execute(LECTURE, (f.a, lues))
    return lues


def lu_a(f: Foyers, instant: str, *ops: tuple[str, int, str, UUID | None]) -> list[UUID]:
    """Une lecture à l'heure jouée, validée."""
    with admin_a(f, instant) as curseur:
        return lit(curseur, f, *ops)


def debit(f: Foyers, op: UUID) -> tuple[Any, ...]:
    """État, étiquette, estimée, question, attente, virement lié, lien écarté."""
    ligne = f.admin.execute(
        "select state, label_kind, estimated, household_question, link_state, linked_transfer_id,"
        " transfer_link_dismissed from public.budget_operation where id = %s",
        (op,),
    ).fetchone()
    assert ligne is not None
    return tuple(ligne)


def virement(f: Foyers, place: UUID, mois: str = "2026-11-01") -> dict[str, Any]:
    ligne = f.admin.execute(
        "select id, version, announced_at, announced_source, auto_announce_closed, received_on"
        " from public.budget_transfer where household_id = %s and seat_id = %s and month = %s",
        (f.a, place, mois),
    ).fetchone()
    assert ligne is not None
    return dict(zip(("id", "version", "announced_at", "source", "closed", "received_on"), ligne, strict=True))


def a_ranger(f: Foyers, instant: str) -> int:
    """Le compteur « à ranger » du perso de Sam (D48)."""
    with comme(f.admin, None) as curseur:
        curseur.execute("select set_config('popote.maintenant', %s, true)", (instant,))
        ligne = curseur.execute(
            "select private.budget_etat_operations(%s, %s, date '2026-11-01')", (f.a, f.sam)
        ).fetchone()
    assert ligne is not None
    return int(ligne[0]["personal_mine"])


def etats(f: Foyers, instant: str = VENDREDI_13) -> list[str]:
    """Les états des virements de novembre, Sam d'abord."""
    return [t["state"] for t in etat(f, f.sam, instant)["transfers"]]


def annonce(f: Foyers, instant: str) -> dict[str, Any]:
    t = virement(f, f.place_sam)
    return appelle_a(f.sam, instant, ANNONCE, t["id"], t["version"])


def retire(f: Foyers, instant: str) -> dict[str, Any]:
    t = virement(f, f.place_sam)
    return appelle_a(f.sam, instant, RETIRE, t["id"], t["version"])


def version(f: Foyers, op: UUID) -> int:
    ligne = f.admin.execute("select version from public.budget_operation where id = %s", (op,)).fetchone()
    assert ligne is not None
    return int(ligne[0])


def corrige(f: Foyers, instant: str, op: UUID, genre: str) -> dict[str, Any]:
    return appelle_a(f.sam, instant, CORRIGE, op, genre, None, False, version(f, op))


def moitie_moitie(f: Foyers) -> None:
    """Les deux virements de novembre valent 532 € : un ajustement rend le partage moitié-moitié."""
    with admin_a(f, LE_30_OCTOBRE) as curseur:
        curseur.execute("select private.budget_autorise('virement', true)")
        curseur.execute(
            "update public.budget_transfer set adjustment_cents = adjustment_cents + 53200 - amount_cents,"
            " amount_cents = 53200 where household_id = %s and month = '2026-11-01'",
            (f.a,),
        )


@pytest.fixture
def libelle_ouvert(novembre: Foyers) -> Iterator[psycopg.Cursor[Any]]:
    """Une transaction jamais validée où le critère du libellé est vrai."""
    with comme(novembre.admin, None) as curseur:
        curseur.execute(OUVRE_LE_LIBELLE)
        yield curseur


# ── les huit cas du plan ─────────────────────────────────────────────────────────────────────────────


def test_rapprochement_perso_sur_annonce_puis_recoit_dans_la_meme_passe(novembre: Foyers) -> None:
    f = novembre
    (sortie,) = lu_a(f, LE_30_OCTOBRE, ("2026-10-30", -69100, LIBELLE, f.sam))
    t = virement(f, f.place_sam)
    assert debit(f, sortie) == ("to_tell", None, False, "transfer_to_joint", "waiting_credit", t["id"], False)
    assert (t["source"], t["received_on"]) == (None, None)

    lu_a(f, LE_1ER, ("2026-11-01", 69100, "VIREMENT RECU", None))

    t = virement(f, f.place_sam)
    assert (t["source"], t["received_on"], t["closed"]) == ("personal_auto", date(2026, 11, 1), False)
    assert t["announced_at"] == datetime.fromisoformat(LE_1ER)
    assert debit(f, sortie) == ("proposed", "transfer_to_joint", True, None, None, t["id"], False)
    lu = etat(f, f.sam, LE_2)["transfers"][0]
    assert (lu["state"], lu["announced_source"]) == ("received", "personal_auto")


def test_rapprochement_perso_credit_lu_avant_le_debit_propose_sans_cocher(novembre: Foyers) -> None:
    f = novembre
    lu_a(f, LE_1ER, ("2026-11-01", 69100, "VIREMENT RECU", None))
    assert virement(f, f.place_sam)["received_on"] == date(2026, 11, 1)

    (sortie,) = lu_a(f, LE_2, ("2026-10-30", -69100, LIBELLE, f.sam))

    t = virement(f, f.place_sam)
    assert (t["source"], t["announced_at"]) == (None, None)
    assert debit(f, sortie)[:5] == ("proposed", "transfer_to_joint", True, None, None)


def test_rapprochement_perso_sans_credit_attend_hors_du_compteur(novembre: Foyers) -> None:
    f = novembre
    (sortie,) = lu_a(f, LE_1ER, ("2026-11-01", -69100, LIBELLE, f.sam))

    assert debit(f, sortie)[3:5] == ("transfer_to_joint", "waiting_credit")
    assert virement(f, f.place_sam)["source"] is None
    assert a_ranger(f, LE_2) == 0
    # Une autre lecture, sans le crédit : toujours en attente, toujours sans coche.
    lu_a(f, LE_3, ("2026-11-03", -1800, "PHARMACIE DU CENTRE", f.sam))
    assert debit(f, sortie)[3:5] == ("transfer_to_joint", "waiting_credit")
    assert virement(f, f.place_sam)["source"] is None


def test_rapprochement_perso_trois_jours_sans_credit_posent_la_question(novembre: Foyers) -> None:
    f = novembre
    (sortie,) = lu_a(f, LE_30_OCTOBRE, ("2026-10-30", -69100, LIBELLE, f.sam))

    # Sans aucune lecture : l'horloge seule fait entrer la question dans le rangement de Sam.
    assert a_ranger(f, "2026-11-01 23:59:00+01") == 0
    assert a_ranger(f, "2026-11-02 00:00:00+01") == 1

    assert appelle_a(f.sam, LE_2, REPOND, sortie, "yes") == {"status": "ok", "version": 2}
    t = virement(f, f.place_sam)
    assert (t["source"], t["received_on"]) == ("personal_validation", None)
    assert debit(f, sortie) == ("proposed", "transfer_to_joint", False, None, None, t["id"], False)
    # Annoncé n'est jamais « en retard » : Léa, qui n'a rien dit, l'est.
    assert etats(f) == ["announced", "late"]


def test_rapprochement_perso_non_range_ailleurs_et_ne_revient_pas(novembre: Foyers) -> None:
    f = novembre
    (sortie,) = lu_a(f, LE_30_OCTOBRE, ("2026-10-30", -69100, LIBELLE, f.sam))

    assert appelle_a(f.sam, LE_2, REPOND, sortie, "no") == {"status": "ok", "version": 2}
    assert debit(f, sortie) == ("proposed", "unplanned", False, None, None, None, True)

    # Le crédit qui aurait rendu le débit sûr arrive : l'opération écartée n'est plus candidate.
    lu_a(f, LE_2, ("2026-11-02", 69100, "VIREMENT RECU", None))
    assert virement(f, f.place_sam)["source"] is None
    assert debit(f, sortie) == ("proposed", "unplanned", False, None, None, None, True)


def test_rapprochement_perso_deux_debits_du_meme_montant_posent_la_question(novembre: Foyers) -> None:
    f = novembre
    premier, second, _ = lu_a(
        f, LE_2,
        ("2026-10-30", -69100, LIBELLE, f.sam), ("2026-11-02", -69100, LIBELLE, f.sam),
        ("2026-11-02", 69100, "VIREMENT RECU", None),
    )  # fmt: skip

    t = virement(f, f.place_sam)
    assert (t["source"], t["received_on"]) == (None, date(2026, 11, 2))
    for op in (premier, second):
        assert debit(f, op) == ("to_tell", None, False, "transfer_to_joint", None, t["id"], False)
    assert a_ranger(f, LE_2) == 2
    # Le virement reçu ne fait pas de l'un d'eux une proposition à la lecture suivante.
    lu_a(f, LE_3, ("2026-11-03", -1800, "PHARMACIE DU CENTRE", f.sam))
    for op in (premier, second):
        assert debit(f, op)[:5] == ("to_tell", None, False, "transfer_to_joint", None)


def test_rapprochement_perso_hors_fenetre_jamais_candidat(novembre: Foyers) -> None:
    f = novembre
    (sortie, _) = lu_a(
        f, LE_7, ("2026-11-07", -69100, LIBELLE, f.sam), ("2026-11-07", 69100, "VIREMENT RECU", None)
    )

    assert debit(f, sortie) == ("to_tell", None, False, None, None, None, False)
    assert virement(f, f.place_sam)["source"] is None


def test_rapprochement_perso_le_libelle_ne_suffit_pas_tant_que_le_critere_est_ferme(novembre: Foyers) -> None:
    f = novembre
    (sortie,) = lu_a(f, LE_30_OCTOBRE, ("2026-10-30", -69100, "VIR SEPA VERS COMPTE JOINT", f.sam))

    assert debit(f, sortie)[3:5] == ("transfer_to_joint", "waiting_credit")
    assert virement(f, f.place_sam)["source"] is None


def test_rapprochement_perso_le_libelle_coche_quand_le_critere_est_ouvert(
    novembre: Foyers, libelle_ouvert: psycopg.Cursor[Any]
) -> None:
    f, curseur = novembre, libelle_ouvert
    curseur.execute("select set_config('popote.maintenant', %s, true)", (LE_30_OCTOBRE,))
    commun, autre = lit(
        curseur, f,
        ("2026-10-30", -69100, "VIR SEPA VERS COMPTE COMMUN", f.sam), ("2026-10-30", -37200, LIBELLE, f.lea),
    )  # fmt: skip

    sources = curseur.execute(
        "select s.slot, t.announced_source from public.budget_transfer t"
        " join public.budget_seat s on s.id = t.seat_id"
        " where t.household_id = %s and t.month = '2026-11-01' order by s.slot",
        (f.a,),
    ).fetchall()
    assert sources == [(1, "personal_auto"), (2, None)]
    etiquettes = curseur.execute(
        "select id, label_kind, link_state from public.budget_operation where id in (%s, %s)", (commun, autre)
    ).fetchall()
    assert {op: (genre, attente) for op, genre, attente in etiquettes} == {
        commun: ("transfer_to_joint", None), autre: (None, "waiting_credit"),
    }  # fmt: skip


def _coche_automatique(f: Foyers) -> UUID:
    """Une coche `personal_auto`, puis le crédit rendu à « Autre » : le virement n'est plus reçu."""
    sortie, credit = lu_a(
        f, LE_1ER, ("2026-10-30", -69100, LIBELLE, f.sam), ("2026-11-01", 69100, "VIREMENT RECU", None)
    )
    assert virement(f, f.place_sam)["source"] == "personal_auto"
    ligne = f.admin.execute("select version from public.budget_operation where id = %s", (credit,)).fetchone()
    assert ligne is not None
    assert appelle_a(f.sam, LE_2, ETIQUETTE, credit, "other", None, False, ligne[0])["status"] == "ok"
    assert virement(f, f.place_sam)["received_on"] is None
    return sortie


def _coche_declaree(f: Foyers) -> UUID:
    assert annonce(f, LE_30_OCTOBRE)["outcome"] == "done"
    (sortie,) = lu_a(f, LE_1ER, ("2026-10-30", -69100, LIBELLE, f.sam))
    assert virement(f, f.place_sam)["source"] == "declared"
    return sortie


def _coche_validee(f: Foyers) -> UUID:
    (sortie,) = lu_a(f, LE_30_OCTOBRE, ("2026-10-30", -69100, LIBELLE, f.sam))
    assert appelle_a(f.sam, LE_2, REPOND, sortie, "yes")["status"] == "ok"
    assert virement(f, f.place_sam)["source"] == "personal_validation"
    return sortie


@pytest.mark.parametrize("coche", [_coche_automatique, _coche_declaree, _coche_validee])
def test_rapprochement_perso_pas_encore_fait_ferme_la_coche_pour_toujours(
    novembre: Foyers, coche: Any
) -> None:
    f = novembre
    sortie = coche(f)

    assert retire(f, LE_3)["outcome"] == "done"

    t = virement(f, f.place_sam)
    assert (t["announced_at"], t["source"], t["closed"]) == (None, None, True)
    assert debit(f, sortie)[6] is True
    # Un autre débit candidat et le crédit qui le rendrait sûr : la coche ne revient pas.
    nouveau, _ = lu_a(
        f, LE_3, ("2026-11-03", -69100, LIBELLE, f.sam), ("2026-11-03", 69100, "VIREMENT DE SAM", None)
    )
    t = virement(f, f.place_sam)
    assert (t["announced_at"], t["source"], t["closed"]) == (None, None, True)
    assert debit(f, nouveau)[3:5] == (None, None)


@pytest.mark.parametrize("libelle", ["VIREMENT DE LEA", "VIREMENT RECU"])
def test_rapprochement_perso_moitie_moitie_un_credit_qui_n_est_pas_le_sien_ne_corrobore_pas(
    novembre: Foyers, libelle: str
) -> None:
    f = novembre
    moitie_moitie(f)

    sortie, _ = lu_a(f, LE_2, ("2026-11-02", -53200, LIBELLE, f.sam), ("2026-11-02", 53200, libelle, None))

    assert debit(f, sortie)[3:5] == ("transfer_to_joint", "waiting_credit")
    assert virement(f, f.place_sam)["source"] is None
    assert virement(f, f.place_sam)["received_on"] is None


# ── un seul écrivain ─────────────────────────────────────────────────────────────────────────────────


def test_annonce_idempotente_trois_chemins(novembre: Foyers) -> None:
    f = novembre
    assert annonce(f, LE_30_OCTOBRE)["outcome"] == "done"
    declaree = virement(f, f.place_sam)["announced_at"]

    # Le rapprochement : un débit sûr ne réécrit rien.
    sortie, _ = lu_a(
        f, LE_1ER, ("2026-10-30", -69100, LIBELLE, f.sam), ("2026-11-01", 69100, "VIREMENT RECU", None)
    )
    assert debit(f, sortie)[:2] == ("proposed", "transfer_to_joint")
    # La validation par l'étiquette (`PATCH`).
    assert corrige(f, LE_2, sortie, "transfer_to_joint")["status"] == "ok"
    # La réponse à la question : un second débit du même montant la pose.
    (second,) = lu_a(f, LE_3, ("2026-11-03", -69100, LIBELLE, f.sam))
    assert debit(f, second)[3] == "transfer_to_joint"
    assert appelle_a(f.sam, LE_3, REPOND, second, "yes")["status"] == "ok"

    t = virement(f, f.place_sam)
    assert (t["source"], t["announced_at"]) == ("declared", declaree)


def test_le_rapprochement_d_abord_puis_c_est_fait_ne_change_rien(novembre: Foyers) -> None:
    f = novembre
    (sortie,) = lu_a(f, LE_30_OCTOBRE, ("2026-10-30", -69100, LIBELLE, f.sam))
    assert appelle_a(f.sam, LE_2, REPOND, sortie, "yes")["status"] == "ok"
    avant = virement(f, f.place_sam)

    assert annonce(f, LE_3)["outcome"] == "already_done"
    with comme(f.admin, None) as curseur:
        ligne = curseur.execute(
            "select private.budget_marque_annonce(%s, 'declared')", (avant["id"],)
        ).fetchone()
    assert ligne == ("already_announced",)
    assert virement(f, f.place_sam) == avant


def test_deux_credits_du_meme_montant_le_virement_annonce_par_le_lien_vaut_c_est_fait(
    novembre: Foyers,
) -> None:
    f = novembre
    recoit(f, 1, "2026-11-02", cents=69100 - 37200)  # Sam attend 372 €, comme Léa.
    (sortie,) = lu_a(f, LE_3, ("2026-11-03", -37200, LIBELLE, f.sam))
    assert debit(f, sortie)[3:5] == ("transfer_to_joint", "waiting_credit")
    assert appelle_a(f.sam, LE_6, REPOND, sortie, "yes")["status"] == "ok"

    (credit,) = lu_a(f, LE_6, ("2026-11-06", 37200, "VIREMENT RECU", None))

    ligne = f.admin.execute(
        "select label_kind, transfer_seat_id, household_question from public.budget_operation where id = %s",
        (credit,),
    ).fetchone()
    assert ligne == ("transfer", f.place_sam, None)
    assert virement(f, f.place_sam)["received_on"] == date(2026, 11, 6)
    assert virement(f, f.place_lea)["received_on"] is None


def test_seuls_la_marque_et_le_retrait_ecrivent_l_annonce(novembre: Foyers) -> None:
    sources = novembre.admin.execute(
        "select format('%s.%s(%s)', n.nspname, p.proname, replace(oidvectortypes(p.proargtypes), ' ', '')),"
        " p.prosrc from pg_proc p"
        " join pg_namespace n on n.oid = p.pronamespace where n.nspname in ('public', 'private')"
    ).fetchall()
    ecrivains = {nom for nom, source in sources if re.search(r"\bannounced_(at|source)\s*=[^=]", source)}
    assert ecrivains == {
        "private.budget_marque_annonce(uuid,text)", "public.budget_retire_l_annonce(uuid,integer)",
    }  # fmt: skip


def test_personne_n_execute_la_marque_ni_le_rapprochement(novembre: Foyers) -> None:
    for fonction in (
        "private.budget_marque_annonce(uuid, text)",
        "private.budget_rapproche_un_virement_perso(uuid, uuid, uuid[])",
    ):
        for role in ("anon", "authenticated", "service_role", "popote_api"):
            assert novembre.admin.execute(
                "select has_function_privilege(%s, %s, 'execute')", (role, fonction)
            ).fetchone() == (False,)


# ── l'autre membre, les refus, les pannes ─────────────────────────────────────────────────────────────


def test_lea_ne_repond_ni_n_annonce_pour_sam(novembre: Foyers) -> None:
    f = novembre
    (sortie,) = lu_a(f, LE_30_OCTOBRE, ("2026-10-30", -69100, LIBELLE, f.sam))
    t = virement(f, f.place_sam)

    assert appelle_a(f.lea, LE_2, REPOND, sortie, "yes") == {"status": "compte_d_un_autre"}
    assert appelle_a(f.lea, LE_2, ANNONCE, t["id"], t["version"]) == {"status": "virement_inconnu"}
    assert appelle_a(f.lea, LE_2, RETIRE, t["id"], t["version"]) == {"status": "virement_inconnu"}
    assert virement(f, f.place_sam) == t
    assert debit(f, sortie)[3:5] == ("transfer_to_joint", "waiting_credit")


def test_la_reponse_refuse_ce_qui_n_est_pas_la_question(novembre: Foyers, fabrique: Fabrique) -> None:
    f = novembre
    sortie, pharmacie, credit = lu_a(
        f, LE_30_OCTOBRE,
        ("2026-10-30", -69100, LIBELLE, f.sam), ("2026-10-30", -1800, "PHARMACIE DU CENTRE", f.sam),
        ("2026-10-30", 2000, "AVOIR ZARA", f.sam),
    )  # fmt: skip
    for op, reponse, attendu in (
        (sortie, "maybe", "parametre_invalide"),
        (uuid4(), "yes", "introuvable"),
        (pharmacie, "yes", "question_close"),
        (credit, "yes", "etiquette_hors_liste"),
    ):
        assert appelle_a(f.sam, LE_2, REPOND, op, reponse) == {"status": attendu}
    assert appelle_a(uuid4(), LE_2, REPOND, sortie, "yes") == {"status": "aucun_foyer"}
    eve = fabrique.personne(fabrique.foyer()).id
    assert appelle_a(eve, LE_2, REPOND, sortie, "yes") == {"status": "introuvable"}


def test_une_panne_du_rapprochement_garde_la_lecture_et_ne_dit_que_son_code(novembre: Foyers) -> None:
    f = novembre
    avis: list[str] = []
    f.admin.add_notice_handler(lambda d: avis.append(d.message_primary or ""))
    with comme(f.admin, None) as curseur:
        curseur.execute(
            "create or replace function private.budget_marque_annonce(p_transfer uuid, p_source text)"
            " returns text language plpgsql set search_path = ''"
            " as $$ begin raise exception 'VIREMENT 691'; end $$"
        )
        curseur.execute("select set_config('popote.maintenant', %s, true)", (LE_1ER,))
        sortie, credit = lit(
            curseur, f, ("2026-10-30", -69100, LIBELLE, f.sam), ("2026-11-01", 69100, "VIREMENT RECU", None)
        )
        lignes = curseur.execute(
            "select o.id, o.label_kind, t.announced_source, t.received_on from public.budget_operation o"
            " left join public.budget_transfer t on t.id = o.transfer_id where o.id in (%s, %s)",
            (sortie, credit),
        ).fetchall()
    assert sorted(lignes, key=lambda ligne: ligne[0] == credit) == [
        (sortie, None, None, None), (credit, "transfer", None, date(2026, 11, 1)),
    ]  # fmt: skip
    assert avis == ["rapprochement perso en panne (P0001)"]
