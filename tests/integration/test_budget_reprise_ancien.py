"""C13 : la reprise de l'ancien budget en brouillon (migration 0224), jouée comme l'API. Données inventées.

L'ancien foyer de Sam et Léa : deux revenus datés chacun, une règle de partage, huit charges en cours (une
trimestrielle, une annuelle, une « à moi » de Sam), et ce qui ne se reprend pas (une archivée, une finie, une
à 0 €, une sans participant).
"""

import json
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _budget_foyers import appelle, comme
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from psycopg import errors

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
import reprend_l_ancien_budget as script

pytestmark = pytest.mark.integration

Ligne = tuple[Any, ...]
REPREND = "select public.budget_reprend_l_ancien()"
VALIDE = "select public.budget_valide_le_budget(%s)"
CORRIGE = "select public.budget_corrige_une_charge(%s, %s, %s::jsonb, null)"
POSE_UNE_CHARGE = (
    "select public.budget_pose_une_charge(%s::uuid, 'shared', null::uuid, %s, %s, 1::smallint,"
    " %s::bigint, 'month', null::smallint, 'fixed')"
)
CHAMPS = "scope, owner_seat_id, label, code, theme, amount_cents, period, due_month, nature"
ANCIENNES_TABLES = ("charge", "charge_participant", "revenu", "regle_partage")
DEBUT = date(date.today().year, 1, 1)
AN_DERNIER = date(DEBUT.year - 1, 1, 1)


@dataclass
class Ancien:
    admin: psycopg.Connection[Ligne]
    foyer: UUID
    sam: UUID
    lea: UUID


def ancienne_charge(
    ancien: Ancien, libelle: str, cents: int, periodicite: str, categorie: str, participants: list[UUID],
    *, mode: str = "fixe", **colonnes: Any,
) -> UUID:  # fmt: skip
    ligne = ancien.admin.execute(
        "insert into public.charge (household_id, libelle, montant_cents, periodicite, mode, categorie,"
        " commun, debut, fin, archive_le)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (ancien.foyer, libelle, cents, periodicite, mode, categorie, len(participants) > 1,
         colonnes.get("debut", DEBUT), colonnes.get("fin"), colonnes.get("archive_le")),
    ).fetchone()  # fmt: skip
    assert ligne is not None
    for participant in participants:
        ancien.admin.execute(
            "insert into public.charge_participant (charge_id, user_profile_id, household_id)"
            " values (%s, %s, %s)",
            (ligne[0], participant, ancien.foyer),
        )
    return UUID(str(ligne[0]))


def revenu(ancien: Ancien, personne: UUID, cents: int, depuis: date) -> None:
    ancien.admin.execute(
        "insert into public.revenu (household_id, user_profile_id, net_mensuel_cents, valid_from)"
        " values (%s, %s, %s, %s)",
        (ancien.foyer, personne, cents, depuis),
    )


@pytest.fixture
def ancien(fabrique: Fabrique) -> Ancien:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    ancien = Ancien(fabrique.admin, foyer, sam, lea)
    revenu(ancien, sam, 250000, AN_DERNIER)
    revenu(ancien, sam, 280000, AN_DERNIER + timedelta(days=180))
    revenu(ancien, sam, 990000, date.today() + timedelta(days=30))
    revenu(ancien, lea, 150000, AN_DERNIER)
    fabrique.admin.execute(
        "insert into public.regle_partage (household_id, cle, valid_from)"
        " values (%s, 'moitie', %s), (%s, 'prorata', %s)",
        (foyer, AN_DERNIER, foyer, AN_DERNIER + timedelta(days=180)),
    )
    a_deux = [sam, lea]
    ancienne_charge(ancien, "Loyer", 80000, "mensuel", "maison", a_deux)
    ancienne_charge(ancien, "Courses", 40000, "mensuel", "vie_courante", a_deux, mode="au_fil")
    ancienne_charge(ancien, "Eau", 9000, "trimestriel", "maison", a_deux)
    ancienne_charge(ancien, "Assurance auto", 48000, "annuel", "auto", a_deux)
    ancienne_charge(ancien, "Forfait de Sam", 1500, "mensuel", "abonnements", [sam])
    ancienne_charge(ancien, "Mutuelle", 4000, "mensuel", "sante", a_deux)
    ancienne_charge(ancien, "Crédit", 20000, "mensuel", "credits", a_deux)
    ancienne_charge(ancien, "Impôt", 10000, "mensuel", "impots", a_deux, mode="facture")
    ancienne_charge(ancien, "Cadeaux", 3000, "mensuel", "autre", a_deux, archive_le=DEBUT)
    ancienne_charge(ancien, "Salle de sport", 3000, "mensuel", "abonnements", [lea],
                    debut=AN_DERNIER, fin=AN_DERNIER + timedelta(days=30))  # fmt: skip
    ancienne_charge(ancien, "Dons", 0, "mensuel", "autre", a_deux)
    ancienne_charge(ancien, "Sans personne", 2000, "mensuel", "autre", [])
    return ancien


def charges(ancien: Ancien) -> dict[str, tuple[Any, ...]]:
    lignes = ancien.admin.execute(
        f"select {CHAMPS} from public.budget_charge where household_id = %s",  # noqa: S608  # constante
        (ancien.foyer,),
    ).fetchall()
    return {ligne[2]: ligne for ligne in lignes}


def place(ancien: Ancien, personne: UUID) -> UUID:
    ligne = ancien.admin.execute(
        "select id from public.budget_seat where person_id = %s", (personne,)
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def plan(ancien: Ancien) -> tuple[Any, ...]:
    ligne = ancien.admin.execute(
        "select state, share_rule, version, author_id from public.budget_plan where household_id = %s",
        (ancien.foyer,),
    ).fetchone()
    assert ligne is not None
    return ligne


def photo_de_l_ancien(ancien: Ancien) -> dict[str, list[Any]]:
    return {
        table: ancien.admin.execute(
            f"select to_jsonb(t) from public.{table} t where household_id = %s order by to_jsonb(t)::text",  # noqa: S608  # liste fermée
            (ancien.foyer,),
        ).fetchall()
        for table in ANCIENNES_TABLES
    }


# ── ce qui est repris ─────────────────────────────────────────────────────────────────────────────


def test_la_reprise_pose_un_brouillon_complet_sans_echeance(ancien: Ancien) -> None:
    resultat = appelle(ancien.sam, REPREND)

    assert resultat == {
        "status": "ok", "plan_version": plan(ancien)[2], "incomes": 2, "share_rule": True,
        "shared_charges": 7, "seat_charges": 1, "already_there": 0, "skipped": 2, "missing_due_months": 2,
    }  # fmt: skip
    assert plan(ancien)[:2] == ("drafting", "income")
    assert plan(ancien)[3] == ancien.sam
    revenus = ancien.admin.execute(
        "select person_id, income_cents, income_confirmed_at from public.budget_seat where household_id = %s",
        (ancien.foyer,),
    ).fetchall()
    assert sorted(revenus) == sorted([(ancien.sam, 280000, None), (ancien.lea, 150000, None)])
    sam = place(ancien, ancien.sam)
    assert charges(ancien) == {
        "Loyer": ("shared", None, "Loyer", None, 1, 80000, "month", None, "fixed"),
        "Courses": ("shared", None, "Courses", None, 4, 40000, "month", None, "post"),
        "Eau": ("shared", None, "Eau", None, 1, 9000, "quarter", None, "fixed"),
        "Assurance auto": ("shared", None, "Assurance auto", None, 3, 48000, "year", None, "fixed"),
        "Forfait de Sam": ("seat", sam, "Forfait de Sam", None, 5, 1500, "month", None, "fixed"),
        "Mutuelle": ("shared", None, "Mutuelle", None, 6, 4000, "month", None, "fixed"),
        "Crédit": ("shared", None, "Crédit", None, 2, 20000, "month", None, "fixed"),
        "Impôt": ("shared", None, "Impôt", None, 1, 10000, "month", None, "fixed"),
    }


def test_la_regle_moitie_devient_half(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    ancien = Ancien(fabrique.admin, foyer, sam, lea)
    fabrique.admin.execute(
        "insert into public.regle_partage (household_id, cle, valid_from) values (%s, 'moitie', %s)",
        (foyer, DEBUT),
    )

    resultat = appelle(sam, REPREND)

    assert (resultat["incomes"], resultat["share_rule"]) == (0, True)
    assert plan(ancien)[1] == "half"


def test_la_regle_selon_les_revenus_attend_des_revenus_non_nuls(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer).id, fabrique.personne(foyer).id
    ancien = Ancien(fabrique.admin, foyer, sam, lea)
    revenu(ancien, sam, 0, DEBUT)
    revenu(ancien, lea, 0, DEBUT)
    fabrique.admin.execute(
        "insert into public.regle_partage (household_id, cle, valid_from) values (%s, 'prorata', %s)",
        (foyer, DEBUT),
    )

    resultat = appelle(sam, REPREND)

    assert (resultat["incomes"], resultat["share_rule"]) == (2, False)
    assert plan(ancien)[1] is None


def test_un_membre_seul_reprend_ses_revenus_et_ses_charges_sans_regle(fabrique: Fabrique) -> None:
    foyer = fabrique.foyer()
    sam = fabrique.personne(foyer).id
    ancien = Ancien(fabrique.admin, foyer, sam, sam)
    revenu(ancien, sam, 200000, DEBUT)
    fabrique.admin.execute(
        "insert into public.regle_partage (household_id, cle, valid_from) values (%s, 'prorata', %s)",
        (foyer, DEBUT),
    )
    ancienne_charge(ancien, "Forfait", 1500, "mensuel", "abonnements", [sam])

    resultat = appelle(sam, REPREND)

    assert (resultat["incomes"], resultat["share_rule"], resultat["seat_charges"]) == (1, False, 1)
    assert plan(ancien)[1] is None


def test_un_revenu_hors_des_bornes_du_budget_n_est_pas_repris(ancien: Ancien) -> None:
    revenu(ancien, ancien.lea, 10_000_000, AN_DERNIER + timedelta(days=200))

    resultat = appelle(ancien.sam, REPREND)

    assert resultat["incomes"] == 1
    ligne = ancien.admin.execute(
        "select income_cents from public.budget_seat where person_id = %s", (ancien.lea,)
    ).fetchone()
    assert ligne == (None,)


# ── la validation attend les échéances ─────────────────────────────────────────────────────────────


def test_le_brouillon_repris_n_est_pas_validable_tant_qu_une_echeance_manque(ancien: Ancien) -> None:
    appelle(ancien.sam, REPREND)

    refus = appelle(ancien.sam, VALIDE, plan(ancien)[2])
    assert refus == {"status": "plan_incomplet", "reasons": ["echeance_manquante"]}

    a_dater = ancien.admin.execute(
        "select id, version from public.budget_charge"
        " where household_id = %s and period <> 'month' order by label",
        (ancien.foyer,),
    ).fetchall()
    sans_echeance = appelle(
        ancien.sam, CORRIGE, a_dater[0][0], a_dater[0][1], json.dumps({"amount_cents": 49000})
    )
    assert sans_echeance["status"] == "echeance_manquante"
    for mois, (charge, version) in enumerate(a_dater, start=3):
        corrigee = appelle(ancien.sam, CORRIGE, charge, version, json.dumps({"due_month": mois}))
        assert corrigee["status"] == "ok"
    assert appelle(ancien.sam, VALIDE, plan(ancien)[2])["status"] == "ok"


def test_une_echeance_vide_ne_survit_pas_au_brouillon(ancien: Ancien) -> None:
    appelle(ancien.sam, REPREND)
    with pytest.raises(errors.CheckViolation, match="echeance_manquante"):
        ancien.admin.execute(
            "update public.budget_plan set state = 'posed', posed_at = now() where household_id = %s",
            (ancien.foyer,),
        )


def test_une_charge_sans_echeance_ne_s_ecrit_pas_dans_un_plan_pose(ancien: Ancien) -> None:
    appelle(ancien.sam, REPREND)
    ancien.admin.execute(
        "update public.budget_charge set due_month = 1 where household_id = %s and period <> 'month'",
        (ancien.foyer,),
    )
    ancien.admin.execute(
        "update public.budget_plan set state = 'posed', posed_at = now() where household_id = %s",
        (ancien.foyer,),
    )
    with pytest.raises(errors.CheckViolation, match="echeance_manquante"):
        ancien.admin.execute(
            "update public.budget_charge set due_month = null where household_id = %s and period = 'year'",
            (ancien.foyer,),
        )
    with pytest.raises(errors.CheckViolation, match="echeance_manquante"):
        ancien.admin.execute(
            "insert into public.budget_charge"
            " (id, household_id, scope, label, theme, amount_cents, period, nature, natural_key)"
            " values (%s, %s, 'shared', 'Taxe', 1, 50000, 'year', 'fixed', 'l:taxe')",
            (uuid4(), ancien.foyer),
        )


def test_une_charge_mensuelle_n_a_toujours_pas_d_echeance(ancien: Ancien) -> None:
    appelle(ancien.sam, REPREND)
    with pytest.raises(errors.CheckViolation, match="budget_charge_echeance"):
        ancien.admin.execute(
            "update public.budget_charge set due_month = 1 where household_id = %s and label = 'Loyer'",
            (ancien.foyer,),
        )


# ── rejouée, déjà posée, isolée ────────────────────────────────────────────────────────────────────


def test_la_reprise_rejouee_ne_double_rien_et_garde_ce_que_la_personne_a_change(ancien: Ancien) -> None:
    appelle(ancien.sam, REPREND)
    avant = charges(ancien)
    version = plan(ancien)[2]
    corrige = appelle(
        ancien.sam, "select public.budget_pose_un_revenu(%s, 300000, %s)", place(ancien, ancien.sam), version
    )
    assert corrige["status"] == "ok"

    resultat = appelle(ancien.sam, REPREND)

    assert resultat | {"plan_version": 0} == {
        "status": "ok", "plan_version": 0, "incomes": 0, "share_rule": False,
        "shared_charges": 0, "seat_charges": 0, "already_there": 8, "skipped": 2, "missing_due_months": 2,
    }  # fmt: skip
    assert charges(ancien) == avant
    ligne = ancien.admin.execute(
        "select income_cents from public.budget_seat where person_id = %s", (ancien.sam,)
    ).fetchone()
    assert ligne == (300000,)


def test_une_charge_deja_posee_a_la_main_n_est_pas_reprise_une_seconde_fois(ancien: Ancien) -> None:
    appelle(ancien.sam, "select public.budget_demarre()")
    posee = appelle(ancien.sam, POSE_UNE_CHARGE, uuid4(), "LOYER", "rent", 90000)
    assert posee["status"] == "ok"

    resultat = appelle(ancien.sam, REPREND)

    assert (resultat["shared_charges"], resultat["already_there"]) == (6, 1)
    assert charges(ancien)["LOYER"][5] == 90000
    assert "Loyer" not in charges(ancien)


def test_le_meme_nom_a_chaque_place_fait_deux_charges(ancien: Ancien) -> None:
    ancienne_charge(ancien, "Téléphone", 1000, "mensuel", "abonnements", [ancien.sam])
    ancienne_charge(ancien, "Telephone", 2000, "mensuel", "abonnements", [ancien.lea])

    resultat = appelle(ancien.sam, REPREND)

    assert (resultat["seat_charges"], resultat["already_there"]) == (3, 0)
    telephones = ancien.admin.execute(
        "select owner_seat_id, amount_cents from public.budget_charge"
        " where household_id = %s and natural_key = 'l:telephone'",
        (ancien.foyer,),
    ).fetchall()
    attendus = [(place(ancien, ancien.sam), 1000), (place(ancien, ancien.lea), 2000)]
    assert sorted(telephones) == sorted(attendus)


def test_un_plan_pose_ne_reprend_rien(ancien: Ancien) -> None:
    appelle(ancien.sam, "select public.budget_demarre()")
    ancien.admin.execute(
        "update public.budget_plan set state = 'posed', posed_at = now() where household_id = %s",
        (ancien.foyer,),
    )
    version = plan(ancien)[2]

    assert appelle(ancien.sam, REPREND) == {"status": "plan_non_modifiable", "state": "posed"}
    assert charges(ancien) == {}
    assert plan(ancien)[2] == version


def test_les_anciennes_tables_ne_changent_pas(ancien: Ancien) -> None:
    avant = photo_de_l_ancien(ancien)
    appelle(ancien.sam, REPREND)
    assert photo_de_l_ancien(ancien) == avant


def test_les_charges_reprises_se_lisent_du_foyer_et_pas_d_un_autre(
    ancien: Ancien, fabrique: Fabrique
) -> None:
    autre = fabrique.foyer()
    eve = fabrique.personne(autre).id
    appelle(ancien.sam, REPREND)

    with comme(ancien.admin, ancien.lea, role="authenticated") as curseur:
        lues = curseur.execute("select label, owner_seat_id from public.budget_charge").fetchall()
    assert ("Forfait de Sam", place(ancien, ancien.sam)) in lues
    assert len(lues) == 8
    with comme(ancien.admin, eve, role="authenticated") as curseur:
        assert curseur.execute("select count(*) from public.budget_charge").fetchone() == (0,)

    resultat = appelle(eve, REPREND)
    assert (resultat["incomes"], resultat["shared_charges"], resultat["seat_charges"]) == (0, 0, 0)
    assert ancien.admin.execute(
        "select count(*) from public.budget_charge where household_id = %s", (autre,)
    ).fetchone() == (0,)


def test_sans_foyer_rien_ne_se_reprend(fabrique: Fabrique) -> None:
    assert appelle(uuid4(), REPREND) == {"status": "aucun_foyer"}


def test_seule_une_personne_connectee_peut_reprendre(ancien: Ancien) -> None:
    with comme(ancien.admin, ancien.sam, role="anon") as curseur, pytest.raises(errors.InsufficientPrivilege):
        curseur.execute(REPREND)


# ── le script de la bascule ────────────────────────────────────────────────────────────────────────


def test_le_script_a_blanc_ne_dit_que_des_nombres_et_n_ecrit_rien(
    ancien: Ancien, capsys: pytest.CaptureFixture[str]
) -> None:
    code = script.main(["--a-blanc", "--foyer", str(ancien.foyer)], {script.VARIABLE: DSN_ADMIN})

    assert code == 0
    assert capsys.readouterr().out.splitlines() == [
        "À blanc : rien n'est écrit.",
        "Foyers repris : 1 ; écartés (budget déjà posé) : 0 ; en échec : 0.",
        "Revenus : 2 ; règles de partage : 1 ; charges à deux : 7 ; charges à soi : 1 ;"
        " échéances à demander : 2 ; déjà là : 0 ; écartées : 2.",
    ]
    assert ancien.admin.execute(
        "select count(*) from public.budget_plan where household_id = %s", (ancien.foyer,)
    ).fetchone() == (0,)


def test_le_script_reprend_le_foyer_puis_ne_double_rien(
    ancien: Ancien, capsys: pytest.CaptureFixture[str]
) -> None:
    assert script.main(["--foyer", str(ancien.foyer)], {script.VARIABLE: DSN_ADMIN}) == 0
    assert len(charges(ancien)) == 8
    assert plan(ancien)[3] in (ancien.sam, ancien.lea)
    capsys.readouterr()

    assert script.main(["--foyer", str(ancien.foyer)], {script.VARIABLE: DSN_ADMIN}) == 0
    assert (
        "charges à deux : 0 ; charges à soi : 0 ; échéances à demander : 2 ; déjà là : 8"
        in capsys.readouterr().out
    )
    assert len(charges(ancien)) == 8


def test_le_script_ecarte_un_budget_deja_pose(ancien: Ancien, capsys: pytest.CaptureFixture[str]) -> None:
    appelle(ancien.sam, "select public.budget_demarre()")
    ancien.admin.execute(
        "update public.budget_plan set state = 'posed', posed_at = now() where household_id = %s",
        (ancien.foyer,),
    )

    assert script.main(["--foyer", str(ancien.foyer)], {script.VARIABLE: DSN_ADMIN}) == 0
    assert "Foyers repris : 0 ; écartés (budget déjà posé) : 1 ; en échec : 0." in capsys.readouterr().out
    assert charges(ancien) == {}


def test_un_foyer_verrouille_est_en_echec_sans_rien_ecrire(
    ancien: Ancien, capsys: pytest.CaptureFixture[str]
) -> None:
    with connecte(DSN_ADMIN) as autre:
        autre.execute("select public.verrou_du_foyer(%s)", (ancien.foyer,))
        code = script.main(["--foyer", str(ancien.foyer)], {script.VARIABLE: DSN_ADMIN})
        autre.rollback()

    assert code == 1
    assert "Foyers repris : 0 ; écartés (budget déjà posé) : 0 ; en échec : 1." in capsys.readouterr().out
    assert charges(ancien) == {}


@pytest.mark.parametrize(
    ("arguments", "environnement"),
    [
        ([], {}),
        (["--foyer", "pas-un-uuid"], {script.VARIABLE: DSN_ADMIN}),
        (["--inconnu"], {script.VARIABLE: DSN_ADMIN}),
    ],
)
def test_le_script_refuse_un_usage_invalide(
    arguments: list[str], environnement: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert script.main(arguments, environnement) == 2
    assert DSN_ADMIN not in capsys.readouterr().err
