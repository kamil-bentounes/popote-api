"""L'effacement et la purge de l'assistant (migration 0318).

Quitter le foyer, en être retirée, supprimer son compte ou voir son compte Auth supprimé efface ses fils,
leurs tours, leurs blocs et leurs points de contrôle (que rien ne relie au profil), et laisse l'assistant
dans le même état ; le journal `ia_effacement` garde les seuls identifiants des fils, 35 jours, pour les
effacer de nouveau après une restauration. `private.ia_purge()` retire les fils échus avec leurs points de
contrôle, les points de contrôle orphelins, les blocs à 7 jours de leur échéance et le message d'un tour à
2 jours.

Tout se joue dans des transactions annulées. Données inventées.
"""

from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from _fabrique import Fabrique, Personne
from _suppression import FoyerSeme, en_tant_que, seme_foyer

pytestmark = pytest.mark.integration

Admin = psycopg.Connection[tuple[object, ...]]
CHECKPOINT_TABLES = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
ASSISTANT_TABLES = ("ia_fil", "ia_tour", "ia_bloc", *CHECKPOINT_TABLES, "ia_effacement")
THREAD_COLUMNS = {"ia_fil": "id", "ia_tour": "fil_id", "ia_bloc": "fil_id", "ia_effacement": "fil_id"}
FINGERPRINT = "0" * 64


@pytest.fixture
def admin(fabrique: Fabrique) -> Iterator[Admin]:
    """La connexion d'administration, dans une transaction annulée à la fin du test."""
    with fabrique.admin.transaction(force_rollback=True):
        yield fabrique.admin


@pytest.fixture
def household(fabrique: Fabrique) -> FoyerSeme:
    graine = seme_foyer(fabrique, a_deux=True, cloture=False)
    assert graine.b is not None
    return graine


def write_checkpoint(admin: Admin, thread_id: str) -> None:
    """Un point de contrôle dans chacune des trois tables, comme le saver l'écrit."""
    checkpoint_id = str(uuid4())
    admin.execute(
        "insert into public.checkpoints (thread_id, checkpoint_id, checkpoint) values (%s, %s, '{}')",
        (thread_id, checkpoint_id),
    )
    admin.execute(
        "insert into public.checkpoint_blobs (thread_id, channel, version, type, blob)"
        " values (%s, 'messages', '1', 'msgpack', '\\x00')",
        (thread_id,),
    )
    admin.execute(
        "insert into public.checkpoint_writes (thread_id, checkpoint_id, task_id, idx, channel, blob)"
        " values (%s, %s, 'tache', 0, 'messages', '\\x00')",
        (thread_id, checkpoint_id),
    )


def seed_thread(admin: Admin, person: Personne) -> UUID:
    """Un fil à sa deuxième génération : un tour coupé puis un tour en cours, un bloc en attente, et des
    points de contrôle dans les deux générations."""
    row = admin.execute("select private.ia_cree_le_fil(%s, %s)", (person.foyer_id, person.id)).fetchone()
    assert row is not None
    thread = UUID(str(row[0]))
    for _ in range(2):
        admin.execute(
            "update public.ia_fil set bail_jusqu_a = public.maintenant() - interval '1 second'"
            " where id = %s and etat = 'en_cours'",
            (thread,),
        )
        admin.execute(
            "select private.ia_ouvre_tour(%s, %s, %s, %s, %s, 'Des pâtes ce soir')",
            (person.foyer_id, person.id, thread, uuid4(), FINGERPRINT),
        )
    token = admin.execute("select jeton from public.ia_fil where id = %s", (thread,)).fetchone()
    assert token is not None
    admin.execute(
        "select private.ia_cree_le_bloc(%s, %s, %s, %s, 'recapitulatif', '{\"lignes\": []}', true)",
        (person.foyer_id, person.id, thread, token[0]),
    )
    for generation in (0, 1):
        write_checkpoint(admin, f"{thread}.{generation}")
    return thread


def remaining(admin: Admin, threads: list[UUID]) -> dict[str, int]:
    """Ce qui reste de ces fils, table par table."""
    prefixes = [f"{thread}.%" for thread in threads]
    counts = {
        table: admin.execute(
            f"select count(*) from public.{table} where fil_id = any(%s)",  # noqa: S608
            (threads,),
        ).fetchone()
        for table in ("ia_tour", "ia_bloc")
    }
    counts["ia_fil"] = admin.execute(
        "select count(*) from public.ia_fil where id = any(%s)", (threads,)
    ).fetchone()
    for table in CHECKPOINT_TABLES:
        counts[table] = admin.execute(
            f"select count(*) from public.{table} where thread_id like any(%s)",  # noqa: S608
            (prefixes,),
        ).fetchone()
    return {table: int(str(row[0])) for table, row in counts.items() if row is not None}


def assistant_state(admin: Admin, threads: list[UUID]) -> dict[str, tuple[int, str]]:
    """Les lignes de ces fils, table par table : leur nombre et une empreinte, sans les horodatages. Rien
    d'autre n'y entre : les tests voisins écrivent leurs propres fils pendant que celui-ci joue."""
    columns = dict(
        admin.execute(
            "select table_name, string_agg(format('%%I', column_name), ', ' order by ordinal_position)"
            " from information_schema.columns"
            " where table_schema = 'public' and table_name = any(%s) and data_type not like 'timestamp%%'"
            " group by table_name",
            (list(ASSISTANT_TABLES),),
        ).fetchall()
    )
    prefixes = [f"{thread}.%" for thread in threads]
    state = {}
    for table in ASSISTANT_TABLES:
        scope, values = (
            ("thread_id like any(%s)", prefixes)
            if table in CHECKPOINT_TABLES
            else (f"{THREAD_COLUMNS[table]} = any(%s)", threads)
        )
        row = admin.execute(
            f"select count(*), coalesce(md5(string_agg(h, '' order by h)), '')"  # noqa: S608
            f" from (select md5(row({columns[table]})::text) as h from public.{table} where {scope}) q",
            (values,),
        ).fetchone()
        assert row is not None
        state[table] = (int(str(row[0])), str(row[1]))
    return state


def journal(admin: Admin) -> set[UUID]:
    return {UUID(str(row[0])) for row in admin.execute("select fil_id from public.ia_effacement").fetchall()}


def checkpoint_threads(admin: Admin) -> set[str]:
    return {
        str(row[0])
        for row in admin.execute(
            "select thread_id from public.checkpoints union select thread_id from public.checkpoint_blobs"
            " union select thread_id from public.checkpoint_writes"
        ).fetchall()
    }


def leave(fabrique: Fabrique, admin: Admin, household: FoyerSeme, gesture: str) -> None:
    """La personne B part du foyer par l'un des quatre chemins."""
    assert household.b is not None
    leaving, staying = household.b.id, household.a.id
    with admin.transaction():
        if gesture == "auth":
            admin.execute("delete from auth.users where id = %s", (leaving,))
            return
        if gesture == "retire":
            cookie = fabrique.session(staying).empreinte.hex()
            en_tant_que(admin, staying)
            admin.execute(f"select public.retire_un_membre('\\x{cookie}', '{leaving}')")
        else:
            en_tant_que(admin, leaving)
            geste = "quitte_le_foyer" if gesture == "quitte" else "efface_mes_donnees"
            admin.execute(f"select public.{geste}()")
        admin.execute("reset role")


GESTURES = ("quitte", "retire", "efface", "auth")


@pytest.mark.parametrize("gesture", GESTURES)
def test_partir_efface_ses_fils_et_leurs_points_de_controle(
    fabrique: Fabrique, household: FoyerSeme, gesture: str
) -> None:
    assert household.b is not None
    with fabrique.admin.transaction(force_rollback=True):
        admin = fabrique.admin
        hers = [seed_thread(admin, household.b), seed_thread(admin, household.b)]
        his = [seed_thread(admin, household.a)]
        before = remaining(admin, his)
        assert all(before.values()), before

        leave(fabrique, admin, household, gesture)

        assert remaining(admin, hers) == dict.fromkeys(before, 0)
        assert remaining(admin, his) == before
        assert journal(admin) >= set(hers)
        assert journal(admin).isdisjoint(his)


def test_les_quatre_departs_laissent_l_assistant_dans_le_meme_etat(
    fabrique: Fabrique, household: FoyerSeme
) -> None:
    assert household.b is not None
    with fabrique.admin.transaction(force_rollback=True):
        admin = fabrique.admin
        threads = [seed_thread(admin, household.a), seed_thread(admin, household.b)]
        states = []
        for gesture in GESTURES:
            with admin.transaction(force_rollback=True):
                leave(fabrique, admin, household, gesture)
                states.append(assistant_state(admin, threads))
        assert all(state == states[0] for state in states[1:]), states


def test_la_purge_efface_les_fils_echus_et_leurs_points_de_controle(
    household: FoyerSeme, admin: Admin
) -> None:
    expired, live = seed_thread(admin, household.a), seed_thread(admin, household.a)
    admin.execute(
        "update public.ia_fil set expire_a = public.maintenant() - interval '1 second' where id = %s",
        (expired,),
    )
    kept = remaining(admin, [live])

    admin.execute("select private.ia_purge()")

    assert remaining(admin, [expired]) == dict.fromkeys(kept, 0)
    assert remaining(admin, [live]) == kept
    # Une échéance n'est pas un effacement demandé : rien à rejouer après une restauration.
    assert expired not in journal(admin)


def test_la_purge_efface_les_points_de_controle_orphelins(household: FoyerSeme, admin: Admin) -> None:
    live = seed_thread(admin, household.a)
    orphans = {f"{uuid4()}.0", f"{uuid4()}.3", "pas-un-fil", "pas-un-fil.0"}
    for thread_id in orphans:
        write_checkpoint(admin, thread_id)

    admin.execute("select private.ia_purge()")

    assert checkpoint_threads(admin).isdisjoint(orphans)
    assert {f"{live}.0", f"{live}.1"} <= checkpoint_threads(admin)


def test_la_purge_efface_les_blocs_sept_jours_apres_leur_echeance(household: FoyerSeme, admin: Admin) -> None:
    thread = seed_thread(admin, household.a)
    admin.execute("update public.ia_bloc set etat = 'expire' where fil_id = %s", (thread,))
    old, recent = uuid4(), uuid4()
    for bloc, age in ((old, "7 days 1 second"), (recent, "6 days 23 hours")):
        admin.execute(
            "insert into public.ia_bloc (id, fil_id, person_id, genre, etat, charge, valide_possible,"
            " jour_bloc, expire_a, cree_le, modifie_le)"
            " select %s, f.id, f.person_id, 'recapitulatif', 'expire', '{}', true, current_date,"
            "        public.maintenant() - %s::interval, now(), now()"
            " from public.ia_fil f where f.id = %s",
            (bloc, age, thread),
        )

    admin.execute("select private.ia_purge()")

    left = {
        UUID(str(row[0]))
        for row in admin.execute("select id from public.ia_bloc where fil_id = %s", (thread,))
    }
    assert recent in left
    assert old not in left


def test_la_purge_oublie_le_message_d_un_tour_a_deux_jours_et_garde_sa_reponse(
    household: FoyerSeme, admin: Admin
) -> None:
    thread = seed_thread(admin, household.a)
    old = admin.execute(
        "select id from public.ia_tour where fil_id = %s and etat = 'interrompu'", (thread,)
    ).fetchone()
    assert old is not None
    admin.execute(
        "update public.ia_tour set cree_le = public.maintenant() - interval '2 days 1 second',"
        " etat = 'fini', issue = 'repondu', reponse = '{\"segments\": []}'"
        " where fil_id = %s and id = %s",
        (thread, old[0]),
    )
    admin.execute(
        "update public.ia_tour set cree_le = public.maintenant() - interval '47 hours'"
        " where fil_id = %s and etat = 'en_cours'",
        (thread,),
    )

    admin.execute("select private.ia_purge()")

    tours = {
        str(etat): (has_text, response)
        for etat, has_text, response in admin.execute(
            "select etat, texte is not null, reponse from public.ia_tour where fil_id = %s", (thread,)
        )
    }
    assert tours == {"fini": (False, {"segments": []}), "en_cours": (True, None)}


def test_la_purge_oublie_le_journal_a_trente_cinq_jours(admin: Admin) -> None:
    old, recent = uuid4(), uuid4()
    admin.execute(
        "insert into public.ia_effacement (fil_id, efface_le) values"
        " (%s, public.maintenant() - interval '35 days 1 second'),"
        " (%s, public.maintenant() - interval '34 days 23 hours')",
        (old, recent),
    )

    admin.execute("select private.ia_purge()")

    assert journal(admin) >= {recent}
    assert old not in journal(admin)


def test_la_purge_avance_par_lots_de_deux_cents_fils(household: FoyerSeme, admin: Admin) -> None:
    admin.execute(
        "insert into public.ia_fil (person_id, household_id, cree_le, derniere_activite, expire_a)"
        " select %s, %s, now(), now(), public.maintenant() - interval '1 day' from generate_series(1, 201)",
        (household.a.id, household.foyer_id),
    )
    expired = "select count(*) from public.ia_fil where household_id = %s and expire_a <= public.maintenant()"

    admin.execute("select private.ia_purge()")
    assert admin.execute(expired, (household.foyer_id,)).fetchone() == (1,)
    admin.execute("select private.ia_purge()")
    assert admin.execute(expired, (household.foyer_id,)).fetchone() == (0,)


def test_le_reeffacement_rejoue_le_journal_apres_une_restauration(
    fabrique: Fabrique, household: FoyerSeme
) -> None:
    assert household.b is not None
    with fabrique.admin.transaction(force_rollback=True):
        admin = fabrique.admin
        hers = seed_thread(admin, household.b)
        leave(fabrique, admin, household, "quitte")
        # La sauvegarde d'avant le départ, restaurée : la personne, son fil et ses points de contrôle
        # reviennent ; le journal, plus récent, reste.
        admin.execute(
            "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Léa')",
            (household.b.id, household.foyer_id),
        )
        admin.execute(
            "insert into public.ia_fil (id, person_id, household_id, generation, cree_le, derniere_activite,"
            " expire_a) values (%s, %s, %s, 1, now(), now(), now() + interval '1 day')",
            (hers, household.b.id, household.foyer_id),
        )
        for generation in (0, 1):
            write_checkpoint(admin, f"{hers}.{generation}")

        admin.execute("select private.ia_reefface()")

        assert set(remaining(admin, [hers]).values()) == {0}


def test_un_second_depart_apres_une_restauration_rafraichit_le_journal(
    fabrique: Fabrique, household: FoyerSeme
) -> None:
    assert household.b is not None
    with fabrique.admin.transaction(force_rollback=True):
        admin = fabrique.admin
        hers = seed_thread(admin, household.b)
        leave(fabrique, admin, household, "quitte")
        admin.execute(
            "update public.ia_effacement set efface_le = now() - interval '30 days' where fil_id = %s",
            (hers,),
        )
        admin.execute(
            "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Léa')",
            (household.b.id, household.foyer_id),
        )
        admin.execute(
            "insert into public.ia_fil (id, person_id, household_id, cree_le, derniere_activite, expire_a)"
            " values (%s, %s, %s, now(), now(), now() + interval '1 day')",
            (hers, household.b.id, household.foyer_id),
        )

        leave(fabrique, admin, household, "auth")

        assert hers in journal(admin)
        row = admin.execute(
            "select efface_le > now() - interval '1 minute' from public.ia_effacement where fil_id = %s",
            (hers,),
        ).fetchone()
        assert row == (True,)


def test_la_purge_est_planifiee_chaque_nuit(admin: Admin) -> None:
    row = admin.execute("select schedule, command from cron.job where jobname = 'ia-purge'").fetchone()
    assert row == ("41 3 * * *", "select private.ia_purge()")


def test_le_journal_n_est_lisible_par_aucun_role(admin: Admin) -> None:
    row = admin.execute(
        "select c.relrowsecurity, c.relforcerowsecurity, c.relacl is null or not exists ("
        "   select from aclexplode(c.relacl) a join pg_roles r on r.oid = a.grantee"
        "   where r.rolname in ('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal'))"
        " from pg_class c where c.oid = 'public.ia_effacement'::regclass"
    ).fetchone()
    assert row == (True, True, True)
