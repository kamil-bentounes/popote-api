"""0.4ter F3b, F5 : partir, être retirée ou supprimer son compte laissent le foyer dans le même état.

Une graine, des transactions annulées : la personne quitte le foyer (`quitte_le_foyer`), le responsable la
retire (`retire_un_membre`, sous l'identité du responsable : C4, C5), elle supprime son compte
(`efface_mes_donnees`). La graine est celle de T14a (charge perso avec et sans histoire, saisies
dans un mois clôturé, versement, comptes perso) plus le scénario de la revue : novembre et décembre ouverts,
le loyer commun de novembre confirmé à 50/50, une charge commune non confirmée. Chaque table de `public` a
les mêmes lignes, sauf celles qui disent la différence entre les deux gestes. Données inventées.
"""

from collections.abc import Callable
from uuid import UUID

import psycopg
import pytest
from _fabrique import Fabrique
from _suppression import FoyerSeme, en_tant_que, seme_foyer
from test_suppression_differentielle import Instantane, instantane, une_seule_photo

pytestmark = [pytest.mark.integration, pytest.mark.serie("compare le contenu de toute la base")]

Ligne = tuple[object, ...]
NOVEMBRE = "2026-11-01"
DECEMBRE = "2026-12-01"
# Les seules tables où le départ et la suppression diffèrent : le départ pose sa ligne, sa copie et le mail à
# la personne restée ; la suppression inscrit le compte Auth à vider. Le journal et les sessions sont hors
# instantané.
DIFFERENCES = {"account_departure", "account_departure_archive", "mail_outbox", "compte_a_supprimer"}


def seme_le_scenario_de_la_revue(fabrique: Fabrique) -> FoyerSeme:
    admin = fabrique.admin
    graine = seme_foyer(fabrique, a_deux=True)
    assert graine.b is not None
    charge = admin.execute(
        "insert into public.charge (household_id, libelle, montant_cents, mode, periodicite, categorie,"
        " commun, debut) values (%s, 'Électricité', 9000, 'fixe', 'mensuel', 'autre', true, '2026-01-01')"
        " returning id",
        (graine.foyer_id,),
    ).fetchone()
    assert charge is not None
    for membre in (graine.a, graine.b):
        admin.execute(
            "insert into public.charge_participant (charge_id, user_profile_id, household_id)"
            " values (%s, %s, %s)",
            (charge[0], membre.id, graine.foyer_id),
        )
    with admin.transaction():
        en_tant_que(admin, graine.a.id)
        admin.execute("select public.ouvre_le_mois(%s)", (NOVEMBRE,))
        admin.execute("select public.ouvre_le_mois(%s)", (DECEMBRE,))
        admin.execute(
            "select public.confirme_la_depense(d.id, d.montant_cents) from public.depense d"
            " join public.charge c on c.id = d.charge_id where d.household_id = %s and d.mois = %s"
            " and c.libelle = 'Loyer'",
            (graine.foyer_id, NOVEMBRE),
        )
    return graine


def parts(admin: psycopg.Connection[Ligne], foyer: UUID, libelle: str, mois: str) -> dict[UUID, int]:
    lignes = admin.execute(
        "select p.user_profile_id, p.part_bps from public.depense_part p"
        " join public.depense d on d.id = p.depense_id join public.charge c on c.id = d.charge_id"
        " where d.household_id = %s and c.libelle = %s and d.mois = %s",
        (foyer, libelle, mois),
    ).fetchall()
    return {UUID(str(personne)): int(str(bps)) for personne, bps in lignes}


def apres(
    admin: psycopg.Connection[Ligne], personne: UUID, geste: str, verifie: Callable[[], None]
) -> Instantane:
    """L'instantané après le geste, pris puis annulé avec lui."""
    with admin.transaction(force_rollback=True):
        with admin.transaction():
            en_tant_que(admin, personne)
            admin.execute(geste)
        admin.execute("reset role")
        verifie()
        return instantane(admin)


def test_quitter_et_supprimer_son_compte_laissent_les_memes_lignes(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    graine = seme_le_scenario_de_la_revue(fabrique)
    a, b = graine.a, graine.b
    assert b is not None
    assert parts(admin, graine.foyer_id, "Loyer", NOVEMBRE) == {a.id: 5000, b.id: 5000}
    assert parts(admin, graine.foyer_id, "Électricité", NOVEMBRE) == {a.id: 5000, b.id: 5000}

    def regle_du_mois_ouvert() -> None:
        # Le loyer confirmé garde son partage, la part de la personne partie à son identifiant ; ce qui n'est
        # pas confirmé et le mois suivant passent à 100 % pour la personne qui reste.
        assert parts(admin, graine.foyer_id, "Loyer", NOVEMBRE) == {a.id: 5000, b.id: 5000}
        assert parts(admin, graine.foyer_id, "Électricité", NOVEMBRE) == {b.id: 10000}
        assert parts(admin, graine.foyer_id, "Loyer", DECEMBRE) == {b.id: 10000}

    with une_seule_photo(admin):
        avant = instantane(admin)
        depart = apres(admin, a.id, "select public.quitte_le_foyer()", regle_du_mois_ouvert)
        suppression = apres(admin, a.id, "select public.efface_mes_donnees()", regle_du_mois_ouvert)

        differentes = {table for table in depart if depart[table] != suppression[table]}
        assert differentes == DIFFERENCES
        # La comparaison n'est pas vide : le départ a changé le foyer, et les lignes qui gardent l'identifiant
        # de la personne partie (C4) sont là dans les deux cas.
        assert depart["depense_part"] != avant["depense_part"]
        for table in ("depense_part", "cloture_choix", "versement_epargne"):
            assert depart[table][0] > 0, table
        assert instantane(admin) == avant, "les transactions annulées ne laissent rien"


def test_etre_retiree_laisse_les_memes_lignes_que_partir_ou_supprimer_son_compte(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    graine = seme_le_scenario_de_la_revue(fabrique)
    responsable, membre = graine.a, graine.b
    assert membre is not None
    cookie = fabrique.session(responsable.id).empreinte.hex()

    def regle_du_mois_ouvert() -> None:
        assert parts(admin, graine.foyer_id, "Loyer", NOVEMBRE) == {responsable.id: 5000, membre.id: 5000}
        assert parts(admin, graine.foyer_id, "Électricité", NOVEMBRE) == {responsable.id: 10000}
        assert parts(admin, graine.foyer_id, "Loyer", DECEMBRE) == {responsable.id: 10000}

    with une_seule_photo(admin):
        avant = instantane(admin)
        retrait = apres(
            admin,
            responsable.id,
            f"select public.retire_un_membre('\\x{cookie}', '{membre.id}')",
            regle_du_mois_ouvert,
        )
        depart = apres(admin, membre.id, "select public.quitte_le_foyer()", regle_du_mois_ouvert)
        suppression = apres(admin, membre.id, "select public.efface_mes_donnees()", regle_du_mois_ouvert)

        # Le retrait et le départ ne diffèrent que par la raison de la ligne de départ et le mail.
        assert {table for table in retrait if retrait[table] != depart[table]} == {
            "account_departure",
            "mail_outbox",
        }
        assert {table for table in retrait if retrait[table] != suppression[table]} == DIFFERENCES
        assert retrait["depense_part"] != avant["depense_part"]
        assert instantane(admin) == avant, "les transactions annulées ne laissent rien"
