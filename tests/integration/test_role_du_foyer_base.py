"""0.4ter F2 (base) : le rôle du foyer, la migration 0182, contre la base locale. Données inventées."""

import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que
from psycopg import errors

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]
MIGRATION = Path(__file__).parents[2] / "supabase" / "migrations" / "0182_role_du_foyer.sql"


@pytest.fixture
def duo(fabrique: Fabrique) -> Iterator[tuple[UUID, Personne, Personne]]:
    """Un foyer de deux : la première personne en est le responsable."""
    foyer = fabrique.foyer()
    premiere = fabrique.personne(foyer)
    seconde = fabrique.personne(foyer)
    yield foyer, premiere, seconde


def roles(fabrique: Fabrique, foyer: UUID) -> dict[UUID, str]:
    lignes = fabrique.admin.execute(
        "select id, role from public.user_profile where household_id = %s", (foyer,)
    ).fetchall()
    return {UUID(str(i)): str(r) for i, r in lignes}


def un_seul_owner(fabrique: Fabrique, foyer: UUID) -> None:
    """Le contrôle : tout foyer non vide a exactement un responsable."""
    attendus = roles(fabrique, foyer)
    if attendus:
        assert list(attendus.values()).count("owner") == 1


def evenements(fabrique: Fabrique, personne: UUID) -> int:
    ligne = fabrique.admin.execute(
        "select count(*) from public.security_event where kind = 'role_transfere' and person_id = %s",
        (personne,),
    ).fetchone()
    assert ligne is not None
    return int(ligne[0])  # type: ignore[call-overload]


class TestLeRoleALInsertion:
    def test_le_premier_profil_est_owner_le_second_member(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        assert roles(fabrique, foyer) == {premiere.id: "owner", seconde.id: "member"}

    def test_le_role_ecrit_a_la_main_est_ignore(self, fabrique: Fabrique) -> None:
        autre = fabrique.foyer()
        a = fabrique.personne(autre)
        # Un `role = 'owner'` écrit pour le second profil d'un foyer.
        b = fabrique.compte()
        fabrique.admin.execute(
            "insert into public.user_profile (id, household_id, display_name, role)"
            " values (%s, %s, 'Bo', 'owner')",
            (b, autre),
        )
        assert roles(fabrique, autre) == {a.id: "owner", b: "member"}

    def test_le_premier_profil_d_un_foyer_vide_ecrit_member_devient_owner(self, fabrique: Fabrique) -> None:
        foyer = fabrique.foyer()
        a = fabrique.compte()
        fabrique.admin.execute(
            "insert into public.user_profile (id, household_id, display_name, role)"
            " values (%s, %s, 'Al', 'member')",
            (a, foyer),
        )
        assert roles(fabrique, foyer) == {a: "owner"}

    def test_deux_owners_sont_refuses_par_l_index(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        _, _, seconde = duo
        with pytest.raises(errors.UniqueViolation):
            fabrique.admin.execute(
                "update public.user_profile set role = 'owner' where id = %s", (seconde.id,)
            )

    def test_une_personne_inscrite_pour_suppression_n_a_pas_de_profil(self, fabrique: Fabrique) -> None:
        foyer = fabrique.foyer()
        a = fabrique.compte()
        fabrique.admin.execute("insert into public.compte_a_supprimer (person_id) values (%s)", (a,))
        with pytest.raises(errors.ObjectNotInPrerequisiteState):
            fabrique.admin.execute(
                "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Al')",
                (a, foyer),
            )
        assert roles(fabrique, foyer) == {}


class TestLaGardeDuRole:
    def sous(self, role: str, personne: UUID) -> psycopg.Connection[Ligne]:
        connexion = connecte(DSN_ADMIN)
        en_tant_que(connexion, personne)
        if role != "authenticated":
            connexion.execute(f"set local role {role}")
        return connexion

    def test_un_membre_ne_se_promeut_pas_et_l_erreur_est_42501(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        with self.sous("authenticated", seconde.id) as connexion:
            with pytest.raises(errors.InsufficientPrivilege) as erreur:
                connexion.execute(
                    "update public.user_profile set role = 'owner' where id = %s", (seconde.id,)
                )
            assert erreur.value.sqlstate == "42501"
            connexion.rollback()
        assert roles(fabrique, foyer) == {premiere.id: "owner", seconde.id: "member"}

    def test_le_responsable_ne_se_retrograde_pas(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        with self.sous("authenticated", premiere.id) as connexion:
            with pytest.raises(errors.InsufficientPrivilege):
                connexion.execute(
                    "update public.user_profile set role = 'member' where id = %s", (premiere.id,)
                )
            connexion.rollback()
        assert roles(fabrique, foyer) == {premiere.id: "owner", seconde.id: "member"}

    def test_une_ecriture_du_meme_role_et_les_autres_colonnes_passent(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        _, _, seconde = duo
        with self.sous("authenticated", seconde.id) as connexion:
            connexion.execute(
                "update public.user_profile set display_name = 'Nouveau', role = 'member' where id = %s",
                (seconde.id,),
            )
            connexion.commit()
        ligne = fabrique.admin.execute(
            "select display_name from public.user_profile where id = %s", (seconde.id,)
        ).fetchone()
        assert ligne == ("Nouveau",)

    def test_l_anciennete_ne_se_change_pas_a_la_main(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        _, _, seconde = duo
        with self.sous("authenticated", seconde.id) as connexion:
            with pytest.raises(errors.InsufficientPrivilege):
                connexion.execute(
                    "update public.user_profile set created_at = '1990-01-01' where id = %s", (seconde.id,)
                )
            connexion.rollback()

    def test_un_membre_ne_cree_pas_son_propre_declencheur(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        _, _, seconde = duo
        with self.sous("authenticated", seconde.id) as connexion:
            connexion.execute(
                "create function pg_temp.zz() returns trigger language plpgsql as"
                " $$ begin new.role := 'owner'; return new; end $$"
            )
            with pytest.raises(errors.InsufficientPrivilege):
                connexion.execute(
                    "create trigger zz before update on public.user_profile"
                    " for each row execute function pg_temp.zz()"
                )
            connexion.rollback()
        for droit in ("trigger", "truncate", "references"):
            ligne = fabrique.admin.execute(
                "select has_table_privilege('authenticated', 'public.user_profile', %s)", (droit,)
            ).fetchone()
            assert ligne == (False,)

    @pytest.mark.serie("pose un déclencheur sur user_profile")
    def test_la_garde_voit_le_role_qu_un_autre_declencheur_change(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        _, _, seconde = duo
        with connecte(DSN_ADMIN) as connexion:
            connexion.execute(
                "create function public.zz_ecrit_le_role() returns trigger language plpgsql as"
                " $$ begin new.role := 'owner'; return new; end $$"
            )
            connexion.execute(
                "create trigger a_zz before update on public.user_profile"
                " for each row execute function public.zz_ecrit_le_role()"
            )
            en_tant_que(connexion, seconde.id)
            with pytest.raises(errors.InsufficientPrivilege):
                connexion.execute(
                    "update public.user_profile set display_name = 'Autre' where id = %s", (seconde.id,)
                )
            connexion.rollback()

    def test_la_promotion_par_la_suppression_passe_malgre_la_garde(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        with self.sous("authenticated", premiere.id) as connexion:
            connexion.execute("select public.delete_my_account()")
            connexion.commit()
        assert roles(fabrique, foyer) == {seconde.id: "owner"}


class TestLeControleDuResponsable:
    def test_un_foyer_ne_reste_pas_sans_responsable_meme_sous_service_role(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        with connecte(DSN_ADMIN) as connexion:
            connexion.execute("set local role service_role")
            connexion.execute("update public.user_profile set role = 'member' where id = %s", (premiere.id,))
            with pytest.raises(errors.CheckViolation):
                connexion.commit()
        assert roles(fabrique, foyer) == {premiere.id: "owner", seconde.id: "member"}

    def test_un_echange_de_responsables_dans_une_transaction_passe_le_controle(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        with connecte(DSN_ADMIN) as connexion:
            connexion.execute("update public.user_profile set role = 'member' where id = %s", (premiere.id,))
            connexion.execute("update public.user_profile set role = 'owner' where id = %s", (seconde.id,))
            connexion.commit()
        assert roles(fabrique, foyer) == {premiere.id: "member", seconde.id: "owner"}


class TestLaPromotion:
    def test_supprimer_le_profil_du_responsable_promeut_le_membre_et_ecrit_l_evenement(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        fabrique.admin.execute("delete from public.user_profile where id = %s", (premiere.id,))
        assert roles(fabrique, foyer) == {seconde.id: "owner"}
        assert evenements(fabrique, seconde.id) == 1
        un_seul_owner(fabrique, foyer)

    def test_supprimer_le_membre_ne_change_rien(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        fabrique.admin.execute("delete from public.user_profile where id = %s", (seconde.id,))
        assert roles(fabrique, foyer) == {premiere.id: "owner"}
        assert evenements(fabrique, premiere.id) == 0

    def test_supprimer_le_compte_auth_du_responsable_promeut_le_membre(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        fabrique.admin.execute("delete from auth.users where id = %s", (premiere.id,))
        assert roles(fabrique, foyer) == {seconde.id: "owner"}
        assert evenements(fabrique, seconde.id) == 1

    def test_efface_mes_donnees_du_responsable_promeut_le_membre(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        with connecte(DSN_ADMIN) as connexion:
            en_tant_que(connexion, premiere.id)
            connexion.execute("select public.efface_mes_donnees()")
            connexion.commit()
        assert roles(fabrique, foyer) == {seconde.id: "owner"}
        assert evenements(fabrique, seconde.id) == 1

    def test_le_foyer_garde_un_responsable_apres_chaque_chemin_et_la_plus_ancienne_arrivee_gagne(
        self, fabrique: Fabrique
    ) -> None:
        foyer = fabrique.foyer()
        a, b, c = (fabrique.personne(foyer) for _ in range(3))
        fabrique.admin.execute(
            "update public.user_profile set created_at = now() - interval '1 day' where id = %s", (c.id,)
        )
        fabrique.admin.execute("delete from public.user_profile where id = %s", (a.id,))
        assert roles(fabrique, foyer) == {b.id: "member", c.id: "owner"}
        un_seul_owner(fabrique, foyer)

    def test_le_dernier_profil_emporte_le_foyer_sans_erreur(self, fabrique: Fabrique) -> None:
        foyer = fabrique.foyer()
        seule = fabrique.personne(foyer)
        with connecte(DSN_ADMIN) as connexion:
            en_tant_que(connexion, seule.id)
            connexion.execute("select public.efface_mes_donnees()")
            connexion.commit()
        ligne = fabrique.admin.execute(
            "select count(*) from public.household where id = %s", (foyer,)
        ).fetchone()
        assert ligne == (0,)

    def test_supprimer_un_foyer_ne_promeut_personne_et_n_ecrit_aucun_evenement(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        fabrique.admin.execute("delete from public.household where id = %s", (foyer,))
        assert roles(fabrique, foyer) == {}
        assert evenements(fabrique, premiere.id) == evenements(fabrique, seconde.id) == 0

    def test_vider_un_foyer_d_une_instruction_ne_promeut_personne(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, _, seconde = duo
        fabrique.admin.execute("delete from public.user_profile where household_id = %s", (foyer,))
        assert roles(fabrique, foyer) == {}
        assert evenements(fabrique, seconde.id) == 0


class TestLeDeplacement:
    def test_un_profil_deplace_vers_un_foyer_qui_a_un_responsable_devient_member(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        autre = fabrique.foyer()
        arrivant = fabrique.personne(autre)
        fabrique.admin.execute(
            "update public.user_profile set household_id = %s where id = %s", (foyer, arrivant.id)
        )
        assert roles(fabrique, foyer) == {premiere.id: "owner", seconde.id: "member", arrivant.id: "member"}
        assert roles(fabrique, autre) == {}

    def test_un_profil_deplace_vers_un_foyer_vide_devient_owner_et_le_foyer_quitte_promeut_son_suivant(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        vide = fabrique.foyer()
        fabrique.admin.execute(
            "update public.user_profile set household_id = %s where id = %s", (vide, premiere.id)
        )
        assert roles(fabrique, vide) == {premiere.id: "owner"}
        assert roles(fabrique, foyer) == {seconde.id: "owner"}
        assert evenements(fabrique, seconde.id) == 1

    def test_changer_une_autre_colonne_ne_touche_pas_au_role(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        fabrique.admin.execute(
            "update public.user_profile set display_name = 'Autre' where id = %s", (premiere.id,)
        )
        assert roles(fabrique, foyer) == {premiere.id: "owner", seconde.id: "member"}


class TestLeRemplissage:
    def test_le_plus_ancien_profil_devient_owner_et_a_egalite_le_plus_petit_id(
        self, fabrique: Fabrique
    ) -> None:
        corps = MIGRATION.read_text(encoding="utf-8")
        instruction = re.search(r"(update public\.user_profile p\s+set role = 'owner'.*?;)", corps, re.S)
        assert instruction is not None
        foyer = fabrique.foyer()
        a, b, c = (fabrique.personne(foyer) for _ in range(3))
        # Un foyer voisin dont le responsable n'est pas le plus ancien, comme après une passation : la base
        # partagée en porte à tout moment, et le remplissage rejoué sur toute la table s'y heurterait.
        voisin = fabrique.foyer()
        ancien, responsable = fabrique.personne(voisin), fabrique.personne(voisin)
        with connecte(DSN_ADMIN) as connexion:
            connexion.execute(
                "update public.user_profile set created_at = '2020-01-01', role = 'member'"
                " where household_id = any(%s)",
                ([foyer, voisin],),
            )
            connexion.execute(
                "update public.user_profile set created_at = '2019-01-01' where id = %s", (ancien.id,)
            )
            connexion.execute(
                "update public.user_profile set role = 'owner' where id = %s", (responsable.id,)
            )
            connexion.execute(f"{instruction.group(1).removesuffix(';')} and p.household_id = %s", (foyer,))
            connexion.commit()
        attendu = min(a.id, b.id, c.id, key=str)
        assert roles(fabrique, foyer) == {p.id: ("owner" if p.id == attendu else "member") for p in (a, b, c)}
        assert roles(fabrique, voisin) == {ancien.id: "member", responsable.id: "owner"}


class TestLesPlaces:
    def test_le_nombre_de_places_est_la_source_unique(self, fabrique: Fabrique) -> None:
        personne = fabrique.personne(fabrique.foyer())
        with connecte(DSN_ADMIN) as connexion:
            en_tant_que(connexion, personne.id)
            assert connexion.execute("select public.places_du_foyer()").fetchone() == (2,)
            connexion.rollback()
        assert fabrique.admin.execute("select private.places_du_foyer()").fetchone() == (2,)


def attend_un_verrou(pid_de_a: int, motif: str) -> None:
    """Rend la main quand une autre connexion, dont la requête contient `motif`, attend `pid_de_a`."""
    with connecte(DSN_ADMIN) as observateur:
        observateur.autocommit = True
        fin = time.monotonic() + 10
        while time.monotonic() < fin:
            ligne = observateur.execute(
                "select 1 from pg_stat_activity where %s = any(pg_blocking_pids(pid)) and query like %s",
                (pid_de_a, f"%{motif}%"),
            ).fetchone()
            if ligne is not None:
                return
            time.sleep(0.01)
    raise AssertionError("aucune connexion n'attend le verrou")


class TestLesCourses:
    def ajoute_un_profil(self, fabrique: Fabrique, foyer: UUID) -> UUID:
        nouveau = fabrique.compte()
        return nouveau

    def insere(self, foyer: UUID, nouveau: UUID) -> None:
        with connecte(DSN_ADMIN) as b:
            b.execute(
                "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Nouveau')",
                (nouveau, foyer),
            )
            b.commit()

    def test_la_suppression_du_seul_responsable_et_une_insertion_directe_s_enchainent_par_le_verrou_du_foyer(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        fabrique.admin.execute(
            "delete from public.user_profile where id = %s", (seconde.id,)
        )  # le foyer n'a plus que lui
        nouveau = self.ajoute_un_profil(fabrique, foyer)
        with connecte(DSN_ADMIN) as a, ThreadPoolExecutor(max_workers=1) as pool:
            a.execute(
                "delete from public.user_profile where id = %s", (premiere.id,)
            )  # A tient le verrou du foyer
            futur = pool.submit(self.insere, foyer, nouveau)
            attend_un_verrou(a.info.backend_pid, "insert into public.user_profile")
            a.commit()
            futur.result(timeout=10)
        # A a vidé le foyer, B l'a repeuplé : B est le premier profil, donc le responsable.
        assert roles(fabrique, foyer) == {nouveau: "owner"}

    def test_l_insertion_directe_puis_la_suppression_du_responsable_s_enchainent_aussi(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        foyer, premiere, seconde = duo
        fabrique.admin.execute("delete from public.user_profile where id = %s", (seconde.id,))
        nouveau = self.ajoute_un_profil(fabrique, foyer)
        with connecte(DSN_ADMIN) as b, ThreadPoolExecutor(max_workers=1) as pool:
            b.execute(
                "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Nouveau')",
                (nouveau, foyer),
            )  # B tient le verrou du foyer

            def supprime() -> None:
                with connecte(DSN_ADMIN) as a:
                    a.execute("delete from public.user_profile where id = %s", (premiere.id,))
                    a.commit()

            futur = pool.submit(supprime)
            attend_un_verrou(b.info.backend_pid, "delete from public.user_profile")
            b.commit()
            futur.result(timeout=10)
        assert roles(fabrique, foyer) == {nouveau: "owner"}
        assert evenements(fabrique, nouveau) == 1


class TestEffacerLeCompteEtLePush:
    def test_efface_le_compte_appelle_l_effacement_du_push_quand_il_existe(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        _, premiere, _ = duo
        with connecte(DSN_ADMIN) as connexion:
            connexion.execute(
                "create or replace function private.efface_les_donnees_push(p_person uuid) returns void"
                " language plpgsql as $$ begin raise exception 'push efface' using errcode = 'P0777'; end $$"
            )
            with pytest.raises(psycopg.Error, match="push efface"):
                connexion.execute("select private.efface_le_compte(%s, true)", (premiere.id,))
            connexion.rollback()

    def test_sans_fonction_du_push_efface_le_compte_n_echoue_pas(
        self, fabrique: Fabrique, duo: tuple[UUID, Personne, Personne]
    ) -> None:
        _, premiere, _ = duo
        existe = fabrique.admin.execute(
            "select to_regprocedure('private.efface_les_donnees_push(uuid)') is not null"
        ).fetchone()
        if existe == (True,):
            pytest.skip("la migration du push est appliquée sur cette base")
        fabrique.admin.execute("select private.efface_le_compte(%s, false)", (premiere.id,))
        ligne = fabrique.admin.execute(
            "select count(*) from public.compte_a_supprimer where person_id = %s", (premiere.id,)
        ).fetchone()
        assert ligne == (1,)
