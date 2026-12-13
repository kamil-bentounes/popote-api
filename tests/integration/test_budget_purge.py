"""La garde d'un an et la purge (K8, D50, B-C3) : agréger, puis supprimer, par lots ; le point ne bouge pas.

La purge vise toute la base : chaque passe joue dans une transaction annulée (la base locale est partagée),
à une date où seules les lignes de ce test sont échues ; le point de novembre 2026 ne compare que son foyer.
"""

import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_foyers import Foyers, comme, pose
from _budget_point import (
    LE_1ER_DECEMBRE_A_12_H,
    LIT,
    NOVEMBRE,
    banque,
    lit,
    novembre_a_48_euros_de_plus,
    operation,
    valide,
)
from _connexions import DSN_ADMIN
from _course import course

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import efface_la_preuve_banque as script

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("la purge supprime les opérations échues de toute la base"),
]

Curseur = psycopg.Cursor[tuple[Any, ...]]
PURGE = "select public.budget_purge_les_operations(%s, %s)"
# Le 15 décembre 2025 à Paris : la garde va jusqu'au 15 décembre 2024 inclus. Rien d'autre n'est si vieux.
MAINTENANT = datetime.fromisoformat("2025-12-15 04:00:00+01:00")
ONZE_MOIS, DOUZE_MOIS, TREIZE_MOIS = "2025-01-15", "2024-12-15", "2024-11-15"
TROIS_CENT_SOIXANTE_SIX_JOURS = "2024-12-14"


@contextmanager
def transaction_annulee(foyers: Foyers) -> Iterator[Curseur]:
    with comme(foyers.admin, None) as curseur:
        yield curseur


def purge(curseur: Curseur, lot: int = 500, maintenant: datetime = MAINTENANT) -> dict[str, Any]:
    ligne = curseur.execute(PURGE, (maintenant, lot)).fetchone()
    assert ligne is not None
    resultat: dict[str, Any] = ligne[0]
    return resultat


def dates_restantes(curseur: Curseur, foyer: UUID) -> list[str]:
    lignes = curseur.execute(
        "select op_date::text from public.budget_operation where household_id = %s order by op_date", (foyer,)
    ).fetchall()
    return [ligne[0] for ligne in lignes]


def totaux(curseur: Curseur, foyer: UUID) -> set[tuple[Any, ...]]:
    lignes = curseur.execute(
        "select month::text, kind, charge_id, spent_cents from public.budget_month_total"
        " where household_id = %s",
        (foyer,),
    ).fetchall()
    return set(lignes)


def courses(foyers: Foyers, foyer: UUID | None = None) -> UUID:
    return pose(foyers, household_id=foyer or foyers.a, label="Courses", code="groceries", amount_cents=40000,
                natural_key="courses", nature="post", theme=4)  # fmt: skip


def connexion(
    foyers: Foyers, *, etat: str, cree_le: datetime, par: UUID | None = None, usage: str = "joint"
) -> UUID:
    identifiant = uuid4()
    foyers.admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, valid_until, created_at, revoked_at)"
        " values (%s, %s, %s, %s, 'Banque d''exemple', 'FR', %s, %s + interval '90 days', %s,"
        " case when %s = 'revoked' then %s end)",
        (identifiant, foyers.a, par or foyers.sam, usage, etat, cree_le, cree_le, etat, cree_le),
    )
    return identifiant


def compte_et_secret(foyers: Foyers, connexion_id: UUID) -> None:
    foyers.admin.execute(
        "insert into public.budget_bank_account (id, connection_id, account_use, ordinal, last4,"
        " identity_hmac, kind) values (%s, %s, 'joint', 0, '0001', %s, 'CACC')",
        (uuid4(), connexion_id, uuid4().bytes * 2),
    )
    foyers.admin.execute(
        "insert into public.budget_bank_secret (connection_id, key_id, session_enc)"
        " values (%s, 1, 'chiffre')",
        (connexion_id,),
    )


def lecture_finie(foyers: Foyers, connexion_id: UUID, finie_le: datetime, issue: str = "ok") -> UUID:
    identifiant = uuid4()
    foyers.admin.execute(
        "insert into public.budget_bank_read (id, connection_id, kind, with_psu, outcome, started_at,"
        " finished_at) values (%s, %s, 'morning', false, %s, %s, %s)",
        (identifiant, connexion_id, issue, finie_le - timedelta(minutes=5), finie_le),
    )
    return identifiant


def nombre(curseur: Curseur, texte: str, *parametres: Any) -> int:
    ligne = curseur.execute(texte, parametres).fetchone()
    assert ligne is not None
    return int(ligne[0])


class TestLaGardeDUnAn:
    def test_onze_et_douze_mois_restent_treize_partent_joint_et_perso(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            for le in (ONZE_MOIS, DOUZE_MOIS, TREIZE_MOIS):
                operation(duo, -1000, le, genre="other")
            operation(duo, -1000, TREIZE_MOIS, titulaire=duo.sam)
            operation(duo, -1000, DOUZE_MOIS, titulaire=duo.sam)

            assert purge(curseur) == {
                "operations": 2, "reads": 0, "closures": 0,
                "candidates": 0, "authorizations": 0, "more": False,
            }  # fmt: skip
            assert dates_restantes(curseur, duo.a) == [DOUZE_MOIS, DOUZE_MOIS, ONZE_MOIS]

    def test_le_total_du_foyer_est_garde_et_juste_et_aucun_pour_un_perso(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            courses_ = courses(duo)
            internet = pose(duo)
            le = TROIS_CENT_SOIXANTE_SIX_JOURS
            operation(duo, -3000, le, genre="post", charge_id=courses_)
            operation(duo, -1500, le, genre="post", charge_id=courses_)
            operation(duo, -3000, le, genre="fixed", charge_id=internet)
            operation(duo, -2000, le, genre="other")
            operation(duo, 500, le, genre="other")
            operation(duo, -900, le, genre="post")
            operation(duo, 10000, le, genre="not_shared")
            operation(duo, -700, le, genre="post", charge_id=courses_, etat="proposed")
            operation(duo, -4000, le, genre="other", titulaire=duo.sam)

            assert purge(curseur)["operations"] == 9
            assert dates_restantes(curseur, duo.a) == []
            assert totaux(curseur, duo.a) == {
                ("2024-12-01", "post", courses_, 4500),
                ("2024-12-01", "fixed", internet, 3000),
                ("2024-12-01", "other", None, 1500),
                ("2024-12-01", "post", None, 900),
            }

    def test_deux_passes_laissent_le_meme_etat(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            operation(duo, -1000, TREIZE_MOIS, genre="other")
            purge(curseur)
            avant = totaux(curseur, duo.a)

            assert purge(curseur)["operations"] == 0
            assert totaux(curseur, duo.a) == avant == {("2024-11-01", "other", None, 1000)}

    def test_un_lot_plein_laisse_la_suite_a_la_passe_suivante(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            for centimes in (-1000, -2000, -4000):
                operation(duo, centimes, TREIZE_MOIS, genre="other")

            premiere = purge(curseur, lot=2)
            assert (premiere["operations"], premiere["more"]) == (2, True)
            assert len(dates_restantes(curseur, duo.a)) == 1
            seconde = purge(curseur, lot=2)
            assert (seconde["operations"], seconde["more"]) == (1, False)
            assert totaux(curseur, duo.a) == {("2024-11-01", "other", None, 7000)}

    @pytest.mark.parametrize("lot", [0, -1, None])
    def test_un_lot_qui_n_est_pas_positif_est_refuse(self, duo: Foyers, lot: int | None) -> None:
        with pytest.raises(psycopg.errors.InvalidParameterValue), transaction_annulee(duo) as curseur:
            curseur.execute(PURGE, (MAINTENANT, lot))

    def test_la_purge_d_un_mois_valide_ne_change_pas_son_point(self, duo: Foyers) -> None:
        novembre_a_48_euros_de_plus(duo)
        valide(duo)
        avant = lit(duo, NOVEMBRE, LE_1ER_DECEMBRE_A_12_H)
        assert avant["status"] == "ok"
        assert avant["shortfall"] == {"amount_cents": 4800, "currency": "EUR"}

        with comme(duo.admin, duo.sam) as curseur:
            purge(curseur, maintenant=datetime.fromisoformat("2027-12-15 04:00:00+01:00"))
            assert dates_restantes(curseur, duo.a) == []
            curseur.execute("select set_config('popote.maintenant', %s, true)", (LE_1ER_DECEMBRE_A_12_H,))
            curseur.execute("set local role authenticated")
            ligne = curseur.execute(LIT, (NOVEMBRE,)).fetchone()

        assert ligne is not None
        assert ligne[0] == avant

    def test_une_charge_retiree_apres_la_purge_compte_dans_les_autres_depenses(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            courses_ = courses(duo)
            operation(duo, -3000, TREIZE_MOIS, genre="post", charge_id=courses_)
            purge(curseur)
            curseur.execute("delete from public.budget_charge where id = %s", (courses_,))

            lignes = curseur.execute(
                "select label_kind, charge_id, spent_cents from private.budget_depenses_du_mois(%s, %s)",
                (duo.a, "2024-11-01"),
            ).fetchall()
            assert lignes == [("post", None, 3000)]

    def test_un_autre_foyer_n_est_jamais_touche_et_chacun_ne_lit_que_ses_totaux(self, foyers: Foyers) -> None:
        with transaction_annulee(foyers) as curseur:
            operation(foyers, -1000, TREIZE_MOIS, genre="other")
            foyers.admin.execute(
                "insert into public.budget_operation (household_id, op_date, amount_cents, label, dedupe_key,"
                " state, label_kind, counted_month)"
                " values (%s, %s, -2000, 'CB', %s, 'validated', 'other', %s),"
                " (%s, %s, -4000, 'CB', %s, 'validated', 'other', %s)",
                (foyers.b, TREIZE_MOIS, uuid4().bytes * 2, "2024-11-01",
                 foyers.b, ONZE_MOIS, uuid4().bytes * 2, "2025-01-01"),
            )  # fmt: skip
            purge(curseur)

            assert totaux(curseur, foyers.a) == {("2024-11-01", "other", None, 1000)}
            assert totaux(curseur, foyers.b) == {("2024-11-01", "other", None, 2000)}
            assert dates_restantes(curseur, foyers.b) == [ONZE_MOIS]
            for personne, attendu in ((foyers.sam, 1000), (foyers.eve, 2000)):
                curseur.execute(
                    "select set_config('request.jwt.claims', %s, true)",
                    (f'{{"sub": "{personne}", "role": "authenticated"}}',),
                )
                curseur.execute("set local role authenticated")
                lus = curseur.execute("select spent_cents from public.budget_month_total").fetchall()
                assert lus == [(attendu,)]
                assert curseur.execute("select household_id from public.budget_setting").fetchall() == []
                curseur.execute("reset role")

    def test_le_journal_ne_dit_que_des_nombres(self, duo: Foyers) -> None:
        notes: list[str] = []
        duo.admin.add_notice_handler(lambda note: notes.append(note.message_primary or ""))
        with transaction_annulee(duo) as curseur:
            courses_ = courses(duo)
            operation(duo, -3000, TREIZE_MOIS, genre="post", charge_id=courses_)
            purge(curseur)

        assert len(notes) == 1
        assert re.fullmatch(
            r"purge du budget : \d+ opération\(s\), \d+ lecture\(s\), \d+ fermeture\(s\), \d+ candidate\(s\),"
            r" \d+ demande\(s\)",
            notes[0],
        )

    async def test_la_purge_attend_le_verrou_du_foyer_sans_avoir_rien_supprime(self, duo: Foyers) -> None:
        operation(duo, -1000, TREIZE_MOIS, genre="other")

        def tient_le_foyer(a: psycopg.Connection[tuple[object, ...]]) -> None:
            a.execute("select pg_advisory_xact_lock(hashtext('budget'), hashtext(%s))", (str(duo.a),))

        async def purge_annulee() -> dict[str, Any]:
            async with await psycopg.AsyncConnection.connect(DSN_ADMIN) as cx:
                curseur = await cx.execute(PURGE, (MAINTENANT, 500))
                ligne = await curseur.fetchone()
                await cx.rollback()
            assert ligne is not None
            resultat: dict[str, Any] = ligne[0]
            return resultat

        resultat = await course(duo.admin, tient_le_foyer, purge_annulee, "budget_purge_les_operations")
        assert resultat["operations"] == 1


class TestLeResteDeLaBanque:
    def test_les_lectures_de_plus_de_30_jours_partent_sauf_la_derniere_reussie_d_un_acces_vivant(
        self, duo: Foyers
    ) -> None:
        with transaction_annulee(duo) as curseur:
            joint = banque(duo)
            perso = connexion(duo, etat="connected", cree_le=MAINTENANT, par=duo.lea, usage="personal")
            coupee = connexion(duo, etat="expired", cree_le=MAINTENANT - timedelta(days=200))
            vieille = lecture_finie(duo, joint, MAINTENANT - timedelta(days=40))
            ratee = lecture_finie(duo, joint, MAINTENANT - timedelta(days=35), issue="failed")
            recente = lecture_finie(duo, joint, MAINTENANT - timedelta(days=10))
            avant_derniere = lecture_finie(duo, perso, MAINTENANT - timedelta(days=120))
            derniere = lecture_finie(duo, perso, MAINTENANT - timedelta(days=100))
            morte = lecture_finie(duo, coupee, MAINTENANT - timedelta(days=100))
            liee = operation(duo, -1000, ONZE_MOIS, genre="other")
            curseur.execute("update public.budget_operation set read_id = %s where id = %s", (vieille, liee))

            assert purge(curseur)["reads"] == 4
            restantes = curseur.execute(
                "select id from public.budget_bank_read where id = any(%s)",
                ([vieille, ratee, recente, avant_derniere, derniere, morte],),
            ).fetchall()
            assert {ligne[0] for ligne in restantes} == {recente, derniere}
            assert curseur.execute(
                "select read_id from public.budget_operation where id = %s", (liee,)
            ).fetchall() == [(None,)]

    def test_les_fermetures_echues_partent(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            echue, a_venir = uuid4(), uuid4()
            for identifiant, purge_le in ((echue, MAINTENANT), (a_venir, MAINTENANT + timedelta(seconds=1))):
                curseur.execute(
                    "insert into public.budget_bank_closure (id, key_id, session_enc, aad, purge_at)"
                    " values (%s, 1, 'chiffre', 'budget_bank_secret|session|essai', %s)",
                    (identifiant, purge_le),
                )

            assert purge(curseur)["closures"] == 1
            restantes = curseur.execute(
                "select id from public.budget_bank_closure where id = any(%s)", ([echue, a_venir],)
            ).fetchall()
            assert restantes == [(a_venir,)]

    def test_une_candidate_abandonnee_depuis_24_heures_part_et_sa_session_va_en_fermeture(
        self, duo: Foyers
    ) -> None:
        with transaction_annulee(duo) as curseur:
            curseur.execute("select set_config('popote.maintenant', %s, true)", (MAINTENANT.isoformat(),))
            abandonnee = connexion(
                duo, etat="choosing_account", cree_le=MAINTENANT - timedelta(hours=24, seconds=1)
            )
            compte_et_secret(duo, abandonnee)
            en_cours = connexion(
                duo, etat="choosing_account", cree_le=MAINTENANT - timedelta(hours=23), par=duo.lea
            )

            assert purge(curseur)["candidates"] == 1
            assert (
                nombre(
                    curseur, "select count(*) from public.budget_bank_connection where id = %s", abandonnee
                )
                == 0
            )
            assert (
                nombre(
                    curseur,
                    "select count(*) from public.budget_bank_account where connection_id = %s",
                    abandonnee,
                )
                == 0
            )
            assert (
                nombre(
                    curseur,
                    "select count(*) from public.budget_bank_secret where connection_id = %s",
                    abandonnee,
                )
                == 0
            )
            assert (
                nombre(
                    curseur,
                    "select count(*) from public.budget_bank_closure"
                    " where aad = %s and session_enc = 'chiffre'",
                    f"budget_bank_secret|session|{abandonnee}",
                )
                == 1
            )
            assert (
                nombre(curseur, "select count(*) from public.budget_bank_connection where id = %s", en_cours)
                == 1
            )

    def test_toutes_les_demandes_partent_un_jour_apres_leur_echeance(self, duo: Foyers) -> None:
        echue = MAINTENANT - timedelta(hours=24)
        demandes = [
            ("pending", "joint", duo.sam, echue),
            ("exchanging", "personal", duo.sam, echue),
            ("consumed", "joint", duo.sam, echue),
            ("refused", "joint", duo.lea, echue),
            ("no_accounts", "personal", duo.lea, echue),
            ("expired", "joint", duo.lea, echue),
            ("pending", "personal", duo.lea, echue + timedelta(seconds=1)),
        ]
        with transaction_annulee(duo) as curseur:
            identifiants = []
            for etat, usage, personne, expire_le in demandes:
                identifiant = uuid4()
                identifiants.append(identifiant)
                curseur.execute(
                    "insert into public.budget_bank_authorization (id, household_id, person_id, account_use,"
                    " purpose, aspsp_name, aspsp_country, secret_hash, membership_at, state, lease_until,"
                    " expires_at, created_at, consumed_at)"
                    " select %s, household_id, id, %s, 'new', 'Banque d''exemple', 'FR', %s, created_at, %s,"
                    " case when %s = 'exchanging' then %s::timestamptz end, %s,"
                    " %s::timestamptz - interval '15 minutes',"
                    " case when %s in ('refused', 'no_accounts', 'consumed') then %s::timestamptz end"
                    " from public.user_profile where id = %s",
                    (identifiant, usage, uuid4().bytes * 2, etat, etat, expire_le, expire_le, expire_le,
                     etat, expire_le, personne),
                )  # fmt: skip

            assert purge(curseur)["authorizations"] == 6
            restantes = curseur.execute(
                "select id from public.budget_bank_authorization where id = any(%s)", (identifiants,)
            ).fetchall()
            assert restantes == [(identifiants[-1],)]


class TestLEffacementDuFoyerDEssai:
    EFFACE = "select public.budget_efface_le_foyer_d_essai(%s)"

    def test_refuse_tant_qu_un_acces_est_ouvert(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            banque(duo)
            operation(duo, -1000, ONZE_MOIS, genre="other")

            assert curseur.execute(self.EFFACE, (duo.a,)).fetchone() == ({"status": "acces_ouvert"},)
            assert dates_restantes(curseur, duo.a) == [ONZE_MOIS]

    def test_refuse_tant_qu_une_session_n_est_pas_fermee_chez_la_banque(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            coupee = connexion(duo, etat="revoked", cree_le=MAINTENANT)
            curseur.execute(
                "insert into public.budget_bank_closure (key_id, session_enc, aad) values (1, 'chiffre', %s)",
                (f"budget_bank_secret|session|{coupee}",),
            )

            assert curseur.execute(self.EFFACE, (duo.a,)).fetchone() == ({"status": "fermeture_en_cours"},)
            curseur.execute(
                "update public.budget_bank_closure set done_at = now() where aad like %s", (f"%{coupee}",)
            )
            assert curseur.execute(self.EFFACE, (duo.a,)).fetchone()[0]["status"] == "ok"  # type: ignore[index]

    def test_efface_l_historique_et_garde_les_residus_permis(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            coupee = connexion(duo, etat="revoked", cree_le=MAINTENANT)
            compte_et_secret(duo, coupee)
            curseur.execute("delete from public.budget_bank_secret where connection_id = %s", (coupee,))
            compte = curseur.execute(
                "select id from public.budget_bank_account where connection_id = %s", (coupee,)
            ).fetchone()
            assert compte is not None
            curseur.execute(
                "insert into public.budget_balance (account_id, balance_cents, balance_kind, read_at)"
                " values (%s, 100000, 'CLBD', now())",
                (compte[0],),
            )
            lecture_finie(duo, coupee, MAINTENANT)
            operation(duo, -1000, TREIZE_MOIS, genre="other")
            operation(duo, -1000, ONZE_MOIS, genre="other")
            operation(duo, -1000, ONZE_MOIS, genre="other", titulaire=duo.sam)
            purge(curseur)

            assert curseur.execute(self.EFFACE, (duo.a,)).fetchone() == (
                {"status": "ok", "operations": 2, "balances": 1, "accounts": 1, "authorizations": 0},
            )
            assert (
                nombre(curseur, "select count(*) from public.budget_operation where household_id = %s", duo.a)
                == 0
            )
            assert (
                nombre(
                    curseur,
                    "select count(*) from public.budget_bank_authorization where household_id = %s",
                    duo.a,
                )
                == 0
            )
            assert (
                nombre(
                    curseur,
                    "select count(*) from public.budget_bank_account where connection_id = %s",
                    coupee,
                )
                == 0
            )
            assert (
                nombre(
                    curseur, "select count(*) from public.budget_bank_read where connection_id = %s", coupee
                )
                == 1
            )
            assert (
                nombre(curseur, "select count(*) from public.budget_bank_connection where id = %s", coupee)
                == 1
            )
            assert totaux(curseur, duo.a) == {("2024-11-01", "other", None, 1000)}

    def test_un_foyer_inconnu_est_introuvable(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            assert curseur.execute(self.EFFACE, (uuid4(),)).fetchone() == ({"status": "introuvable"},)


class TestLesRequetesDuScriptDEffacement:
    """Le SQL de `ops/efface_la_preuve_banque.py` sur la vraie base ; la base partagée garde des fermetures
    d'autres bancs : les listes se vérifient par appartenance."""

    def fermeture(self, curseur: Curseur, connexion_id: UUID, *, faite: bool, purgee: bool = False) -> UUID:
        ligne = curseur.execute(
            "insert into public.budget_bank_closure (key_id, session_enc, aad, done_at, purge_at)"
            " values (1, 'chiffre', %s, case when %s then now() end,"
            " now() + case when %s then interval '-1 day' else interval '7 days' end) returning id",
            (f"budget_bank_secret|session|{connexion_id}", faite, purgee),
        ).fetchone()
        assert ligne is not None
        identifiant: UUID = ligne[0]
        return identifiant

    def test_un_acces_ouvert_est_un_etat_vivant_ou_un_secret_qui_reste(self, foyers: Foyers) -> None:
        with transaction_annulee(foyers) as curseur:
            base = script.BasePsycopg(foyers.admin)
            coupee = connexion(foyers, etat="revoked", cree_le=MAINTENANT)
            assert base.acces_ouverts(foyers.a) == 0

            compte_et_secret(foyers, coupee)
            assert base.acces_ouverts(foyers.a) == 1
            curseur.execute("delete from public.budget_bank_secret where connection_id = %s", (coupee,))
            connexion(foyers, etat="unreachable", cree_le=MAINTENANT, usage="personal")
            assert base.acces_ouverts(foyers.a) == 1
            assert base.acces_ouverts(foyers.b) == 0

    def test_les_fermetures_du_foyer_et_les_orphelines_jamais_celles_d_un_autre(self, foyers: Foyers) -> None:
        with transaction_annulee(foyers) as curseur:
            base = script.BasePsycopg(foyers.admin)
            faite = self.fermeture(curseur, connexion(foyers, etat="revoked", cree_le=MAINTENANT), faite=True)
            en_cours = self.fermeture(
                curseur, connexion(foyers, etat="expired", cree_le=MAINTENANT), faite=False
            )
            purgee = self.fermeture(
                curseur, connexion(foyers, etat="revoked", cree_le=MAINTENANT), faite=True, purgee=True
            )
            orpheline = self.fermeture(curseur, uuid4(), faite=False)
            ailleurs = uuid4()
            curseur.execute(
                "insert into public.budget_bank_connection (id, household_id, granted_by, account_use,"
                " aspsp_name, aspsp_country, state, valid_until, revoked_at)"
                " values (%s, %s, %s, 'joint', 'Banque d''exemple', 'FR', 'revoked', now(), now())",
                (ailleurs, foyers.b, foyers.eve),
            )
            d_un_autre = self.fermeture(curseur, ailleurs, faite=False)

            lues = dict(base.fermetures(foyers.a))

            assert lues[faite] is True and lues[en_cours] is False and lues[orpheline] is False
            assert purgee not in lues and d_un_autre not in lues
            assert orpheline in dict(base.fermetures(foyers.b))

    def test_l_effacement_par_le_role_de_service_puis_le_compte_de_ce_qui_reste(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            base = script.BasePsycopg(duo.admin)
            coupee = connexion(duo, etat="revoked", cree_le=MAINTENANT)
            compte_et_secret(duo, coupee)
            curseur.execute("delete from public.budget_bank_secret where connection_id = %s", (coupee,))
            self.fermeture(curseur, coupee, faite=True)
            lecture_finie(duo, coupee, MAINTENANT)
            operation(duo, -1000, ONZE_MOIS, genre="other")

            assert base.efface(duo.a) == {
                "status": "ok",
                "operations": 1,
                "balances": 0,
                "accounts": 1,
                "authorizations": 0,
            }
            assert curseur.execute("select current_user").fetchone() == ("service_role",)
            # Dans le script, la transaction de l'effacement finit là ; ici, c'est un point de reprise.
            curseur.execute("reset role")
            restes = base.restes(duo.a)

            assert {table: restes[table] for table in script.DOIVENT_ETRE_VIDES} == dict.fromkeys(
                script.DOIVENT_ETRE_VIDES, 0
            )
            assert restes["budget_bank_connection"] == 1 and restes["budget_bank_closure"] == 1
            assert restes["budget_bank_read"] == 1

    def test_un_curseur_de_lecture_qui_reste_est_compte(self, duo: Foyers) -> None:
        with transaction_annulee(duo) as curseur:
            coupee = connexion(duo, etat="revoked", cree_le=MAINTENANT)
            lecture = lecture_finie(duo, coupee, MAINTENANT)
            curseur.execute(
                "update public.budget_bank_read set cursor_enc = 'chiffre',"
                " cursor_expires_at = now() + interval '1 hour' where id = %s",
                (lecture,),
            )

            assert script.BasePsycopg(duo.admin).restes(duo.a)["budget_bank_read.cursor_enc"] == 1


def test_la_purge_est_planifiee_chaque_nuit(duo: Foyers) -> None:
    ligne = duo.admin.execute(
        "select schedule, command from cron.job where jobname = 'budget-purge'"
    ).fetchone()
    assert ligne == ("41 3 * * *", "select public.budget_purge_les_operations(now(), 500)")
