"""G20b (GM8) : les sections du foyer de l'export, une par table rangée au foyer (amendement E-A2).

La personne reçoit tout ce qu'elle lit du foyer dans l'appli, l'autre membre compris (ses repas, ses objectifs
et leur date d'effet), et rien de ce qui n'est qu'à l'autre (son adresse, ses réglages, ses sessions).
Chaque section se lit sous la RLS et les droits de colonne de la personne : la base de référence est donc ce
que la personne lit elle-même, moins ce qu'un foyer étranger ou ami lit aussi (les recettes publiques ou
partagées, la session rejointe). Données inventées.
"""

import itertools
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que, seme_foyer
from psycopg import sql
from test_export_de_la_personne import Marques, seme_les_donnees_de
from test_export_http import ROUTE, page, section_entiere
from test_quitter_le_foyer_sql import quitte

from popote_api.domain.export_registry import HOUSEHOLD_TABLES
from popote_api.infra.db import Base
from popote_api.security.debit import Debit

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]

SECTIONS_DU_FOYER = [f"foyer.{table}" for table in HOUSEHOLD_TABLES]
# Ce que la section d'une table ajoute ou retire aux colonnes que la personne lit dans l'appli.
AJOUTS = {"nutrition_target": {"effective_on"}, "household": {"members"}}
OPERATION_CACHEE = "Historique de Sam"
# `hands_free_device` : une session de connexion, peut-être celle de l'autre membre.
MASQUEES = {"foyer_ami": {"jeton"}, "cook_session": {"hands_free_device"}}
# Les liens entre deux foyers : l'ami les lit aussi, ils sont à chacun des deux.
ENTRE_FOYERS = {"foyer_ami", "session_convive"}

MARQUES_SAM = Marques(
    412_301, 1_877, "Question de Sam", "Tarte de Sam", "Livret de Sam", "Club de Sam", "Sam",
    "Noix de Sam", "Salle de Sam", 71_301, "Goûter de Sam", "L'écran de Sam se fige",
)  # fmt: skip
MARQUES_LEA = Marques(
    398_702, 2_111, "Question de Léa", "Soupe de Léa", "Livret de Léa", "Club de Léa", "Léa",
    "Datte de Léa", "Piscine de Léa", 69_702, "Goûter de Léa", "L'écran de Léa se fige",
)  # fmt: skip
MARQUES_DEHORS = Marques(
    301_903, 1_733, "Question d'ailleurs", "Gratin d'ailleurs", "Livret d'ailleurs", "Club d'ailleurs",
    "Ailleurs", "Figue d'ailleurs", "Gymnase d'ailleurs", 55_903, "Goûter d'ailleurs",
    "L'écran d'ailleurs se fige",
)  # fmt: skip


@dataclass(frozen=True)
class Monde:
    sam: Personne
    lea: Personne
    dehors: Personne
    ami: Personne


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    app = application_de_test(base, monkeypatch)
    # Lire chaque section d'un foyer rempli partout passe les 120 lectures par minute d'une personne : son
    # horloge avance d'une seconde à chaque lecture, comme pour un client qui attend le `Retry-After`.
    app.state.debit = Debit(itertools.count().__next__)
    return client_de(app)


@pytest.fixture
def monde(fabrique: Fabrique) -> Iterator[Monde]:
    """Sam et Léa dans un foyer, chacun avec une ligne au moins dans chaque table de ses données ; un foyer
    étranger semé de même, qui publie une recette ; un foyer ami de celui de Sam et Léa."""
    admin = fabrique.admin
    seme = seme_foyer(fabrique, a_deux=True)
    assert seme.b is not None
    sam, lea = seme.a, seme.b
    seme_les_donnees_de(fabrique, sam.foyer_id, sam, MARQUES_SAM, 1)
    seme_les_donnees_de(fabrique, sam.foyer_id, lea, MARQUES_LEA, 2)
    # À deux : le semis d'une personne note une part prise par l'autre membre (0271).
    dehors = seme_foyer(fabrique, a_deux=True).a
    seme_les_donnees_de(fabrique, dehors.foyer_id, dehors, MARQUES_DEHORS, 1)
    with admin.transaction():
        en_tant_que(admin, dehors.id)
        publiees = admin.execute(
            "update public.recipe set visibility = 'publique' where owner_household_id = %s",
            (dehors.foyer_id,),
        ).rowcount
    assert publiees > 0
    ami = fabrique.personne(fabrique.foyer())
    with admin.transaction():
        # Hors `service_role`, le trigger de pose efface l'acceptation : le lien ne serait qu'une invitation.
        admin.execute("set local role service_role")
        admin.execute(
            "insert into public.foyer_ami (invite_par, accepte_par, accepte_le) values (%s, %s, now())",
            (sam.foyer_id, ami.foyer_id),
        )
    seme_les_recettes(fabrique, sam, dehors, ami)
    seme_les_sessions(admin, sam, ami)
    seme_la_cuisine(admin, sam.foyer_id, dehors.foyer_id, ami.foyer_id)
    seme_la_banque(admin, sam)
    # L'historique bancaire d'avant la mise en place : dans le foyer, mais que la RLS cache à ses membres.
    for etat, libelle in [("history", OPERATION_CACHEE), ("proposed", "Carte de Sam")]:
        admin.execute(
            "insert into public.budget_operation"
            " (household_id, op_date, amount_cents, label, dedupe_key, state)"
            " values (%s, '2026-11-02', -1250, %s, %s, %s)",
            (sam.foyer_id, libelle, uuid4().bytes * 2, etat),
        )
    for personne in (sam, lea):
        admin.execute(
            "insert into public.person_setting (person_id, speak_replies) values (%s, true)", (personne.id,)
        )
        admin.execute(
            "insert into public.push_setting (person_id, world, enabled) values (%s, 'cuisine', false)",
            (personne.id,),
        )
        admin.execute(
            "insert into public.person_food_preference (person_id, vegetarian, more_protein)"
            " values (%s, %s, %s)",
            (personne.id, personne is sam, personne is lea),
        )
        admin.execute(
            "insert into public.person_allergy (person_id, allergens) values (%s, %s)",
            (personne.id, ["egg", "milk"] if personne is sam else ["fish"]),
        )
        fabrique.session(personne.id, vue_il_y_a=timedelta(days=2))
    yield Monde(sam, lea, dehors, ami)


def seme_les_recettes(fabrique: Fabrique, sam: Personne, dehors: Personne, ami: Personne) -> None:
    """Ingrédients, étapes, dépendance et nutrition sous les recettes du foyer, sous celle que publie le foyer
    étranger et sous celle que l'ami partage : Sam lit les trois, seules les premières sont au foyer."""
    admin = fabrique.admin
    partagee = fabrique.recette(ami.foyer_id, titre="Tajine de l'ami")
    with admin.transaction():
        en_tant_que(admin, ami.id)
        admin.execute("update public.recipe set visibility = 'partagee' where id = %s", (partagee,))
    for foyer in (sam.foyer_id, dehors.foyer_id, ami.foyer_id):
        for (recette,) in admin.execute(
            "select id from public.recipe where owner_household_id = %s", (foyer,)
        ).fetchall():
            ingredient = admin.execute(
                "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text)"
                " values (%s, 1, '2 oignons') returning id",
                (recette,),
            ).fetchall()[0][0]
            etapes = [
                admin.execute(
                    "insert into public.recipe_step (recipe_id, ordinal, text)"
                    " values (%s, %s, %s) returning id",
                    (recette, rang, f"Étape {rang}"),
                ).fetchall()[0][0]
                for rang in (1, 2)
            ]
            admin.execute(
                "insert into public.recipe_step_dependency (before_id, after_id) values (%s, %s)", etapes
            )
            admin.execute(
                "insert into public.recipe_step_ingredient (step_id, ingredient_id) values (%s, %s)",
                (etapes[0], ingredient),
            )
            admin.execute(
                "insert into public.recipe_nutrition"
                " (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g, coverage)"
                " values (%s, 400, 520, 21, 6, 48, 19, 1)",
                (recette,),
            )


def seme_les_sessions(admin: psycopg.Connection[Ligne], sam: Personne, ami: Personne) -> None:
    """Une session du foyer, et une de l'ami que le foyer a rejointe : Sam lit ses tâches, l'ami aussi."""
    for foyer, etat in [(sam.foyer_id, "selection"), (ami.foyer_id, "pret")]:
        cycle = admin.execute(
            "insert into public.cycle (household_id, week_of, state)"
            " values (%s, '2026-11-02', %s) returning id",
            (foyer, etat),
        ).fetchone()
        assert cycle is not None
        admin.execute(
            "insert into public.session_task (cycle_id, household_id, label, duration_min, planned_start_min)"
            " values (%s, %s, 'Éplucher', 10, 0)",
            (cycle[0], foyer),
        )
        if foyer == ami.foyer_id:
            with admin.transaction():
                en_tant_que(admin, ami.id)
                admin.execute(
                    "insert into public.session_convive (cycle_id, invite_id) values (%s, %s)",
                    (cycle[0], sam.foyer_id),
                )
            admin.execute("update public.session_convive set rejoint_le = now() where cycle_id = %s", cycle)


def seme_la_cuisine(admin: psycopg.Connection[Ligne], *foyers: UUID) -> None:
    """Dans chaque foyer, une session de cuisine avec une pause, et une ligne de courses. La pause a une clé
    datée, à la microseconde près."""
    for foyer in foyers:
        session = admin.execute(
            "insert into public.cook_session (id, household_id, target_servings, created_on)"
            " values (gen_random_uuid(), %s, 4, '2026-11-02') returning id",
            (foyer,),
        ).fetchall()[0][0]
        admin.execute(
            "insert into public.cook_pause (session_id, from_at, to_at)"
            " values (%s, '2026-11-02 18:30:00.123456+00', '2026-11-02 18:45:00+00')",
            (session,),
        )
        admin.execute(
            "insert into public.shopping_line (household_id, line_key, label)"
            " values (%s, 'label:sel', 'Sel')",
            (foyer,),
        )


def seme_la_banque(admin: psycopg.Connection[Ligne], sam: Personne) -> None:
    """Une banque branchée par Sam : un compte choisi, et un autre, pas choisi, que Léa ne lit pas."""
    connexion = admin.execute(
        "insert into public.budget_bank_connection"
        " (id, household_id, account_use, aspsp_name, aspsp_country, state, granted_by)"
        " values (gen_random_uuid(), %s, 'joint', 'Banque inventée', 'FR', 'connected', %s) returning id",
        (sam.foyer_id, sam.id),
    ).fetchone()
    assert connexion is not None
    admin.execute(
        "insert into public.budget_bank_read (id, connection_id, kind, with_psu)"
        " values (gen_random_uuid(), %s, 'morning', false)",
        (connexion[0],),
    )
    for rang, choisi in [(0, True), (1, False)]:
        compte = admin.execute(
            "insert into public.budget_bank_account"
            " (id, connection_id, account_use, ordinal, last4, identity_hmac, kind, chosen)"
            " values (gen_random_uuid(), %s, 'joint', %s, %s, %s, 'CACC', %s) returning id",
            (connexion[0], rang, f"000{rang}", uuid4().bytes * 2, choisi),
        ).fetchone()
        assert compte is not None
        admin.execute(
            "insert into public.budget_balance (account_id, balance_cents, balance_kind, read_at)"
            " values (%s, 120000, 'CLBD', now())",
            (compte[0],),
        )


def cle_primaire(admin: psycopg.Connection[Ligne], table: str) -> list[str]:
    ligne = admin.execute(
        """
        select array_agg(a.attname::text order by array_position(i.indkey::int2[], a.attnum))
          from pg_index i join pg_attribute a on a.attrelid = i.indrelid and a.attnum = any(i.indkey)
         where i.indrelid = %s::regclass and i.indisprimary
        """,
        (f"public.{table}",),
    ).fetchone()
    assert ligne is not None and isinstance(ligne[0], list) and ligne[0], table
    return [str(colonne) for colonne in ligne[0]]


def colonnes_lisibles(admin: psycopg.Connection[Ligne], table: str) -> set[str]:
    lignes = admin.execute(
        """
        select a.attname::text from pg_attribute a
         where a.attrelid = %s::regclass and a.attnum > 0 and not a.attisdropped
           and has_column_privilege('authenticated', a.attrelid, a.attnum, 'select')
        """,
        (f"public.{table}",),
    ).fetchall()
    return {str(ligne[0]) for ligne in lignes}


def cles_lues_par(admin: psycopg.Connection[Ligne], personne: UUID, table: str) -> set[tuple[str, ...]]:
    """Les clés primaires des lignes de `table` que la personne lit elle-même, sous sa RLS, écrites comme
    dans la section (en JSON : un instant y a la forme ISO)."""
    colonnes = sql.SQL(", ").join(
        sql.SQL("to_jsonb({}) #>> '{{}}'").format(sql.Identifier(c)) for c in cle_primaire(admin, table)
    )
    with admin.transaction():
        en_tant_que(admin, personne)
        lignes = admin.execute(
            sql.SQL("select {} from {}").format(colonnes, sql.Identifier("public", table))
        ).fetchall()
    return {tuple(str(valeur) for valeur in ligne) for ligne in lignes}


async def toutes_les_sections(client: httpx.AsyncClient, session: SessionDeTest) -> dict[str, list[Any]]:
    index = (await client.get(ROUTE, headers=cookie(session))).json()
    return {s["name"]: await section_entiere(client, session, s["name"]) for s in index["sections"]}


# ── Le registre de la base et celui de l'API ──────────────────────────────────────────────────────────


def test_la_base_inscrit_exactement_les_tables_du_foyer_du_registre(fabrique: Fabrique) -> None:
    # Jointure gauche : une ligne dont la table a disparu (un `regclass` pendant) sort en nul et fait échouer.
    inscrites = {
        str(ligne[0])
        for ligne in fabrique.admin.execute(
            "select n.nspname || '.' || c.relname from private.export_tables e"
            " left join pg_class c on c.oid = e.tab left join pg_namespace n on n.oid = c.relnamespace"
        )
    }
    attendues = {f"public.{table}" for table in HOUSEHOLD_TABLES}
    assert inscrites - attendues == set(), "inscrite à l'export mais pas rangée au foyer dans le registre"
    assert attendues - inscrites == set(), "rangée au foyer dans le registre mais pas inscrite à l'export"


# ── Ce qui sort, table par table ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("membre", ["sam", "lea"])
async def test_chaque_table_du_foyer_sort_entiere_et_rien_d_ailleurs(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde, membre: str
) -> None:
    """Pour chaque table du registre : les lignes que le membre lit sous sa RLS, moins celles que lit aussi
    un foyer étranger (les recettes publiques) ou le foyer ami (ses recettes partagées, sa session rejointe),
    sauf les liens entre les deux foyers, qui sont à chacun ; et rien d'autre. Chaque ligne avec les colonnes
    qu'il lit, moins les masquées, plus les ajouts."""
    admin = fabrique.admin
    personne = getattr(monde, membre)
    session = fabrique.session(personne.id)
    ecarts: dict[str, object] = {}
    remplies = set()
    for table in HOUSEHOLD_TABLES:
        elements = await section_entiere(client, session, f"foyer.{table}", limit=2)
        cle = cle_primaire(admin, table)
        sorties = [tuple(str(element[c]) for c in cle) for element in elements]
        attendues = cles_lues_par(admin, personne.id, table) - cles_lues_par(admin, monde.dehors.id, table)
        if table not in ENTRE_FOYERS:
            attendues -= cles_lues_par(admin, monde.ami.id, table)
        if len(sorties) != len(set(sorties)) or set(sorties) != attendues:
            ecarts[table] = {"en trop": set(sorties) - attendues, "manquantes": attendues - set(sorties)}
        champs = colonnes_lisibles(admin, table) - MASQUEES.get(table, set()) | AJOUTS.get(table, set())
        if any(set(element) != champs for element in elements):
            ecarts[table] = {"champs": set(elements[0]) ^ champs}
        if elements:
            remplies.add(table)
    assert ecarts == {}
    # Sans lignes, la comparaison ne prouverait rien : les tables que le monde sème sortent remplies.
    assert {
        "household", "meal_slot", "meal_extra", "nutrition_target", "recipe", "aide_signalement", "revenu",
        "budget_seat", "budget_charge", "budget_transfer", "compte", "charge", "charge_participant",
        "versement_epargne", "poche_epargne", "foyer_ami", "budget_operation", "recipe_ingredient",
        "recipe_step", "recipe_step_dependency", "recipe_nutrition", "cycle", "session_task",
        "session_convive", "budget_bank_connection", "budget_bank_read", "budget_bank_account",
        "budget_balance", "recipe_step_ingredient", "cook_session", "cook_pause", "shopping_line",
    } <= remplies  # fmt: skip


async def test_sam_recoit_les_repas_et_les_objectifs_de_lea_et_rien_de_personnel_a_elle(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    admin = fabrique.admin
    sections = await toutes_les_sections(client, fabrique.session(monde.sam.id))

    objectifs = {
        (o["user_profile_id"], o["kcal"], o["effective_on"]) for o in sections["foyer.nutrition_target"]
    }
    assert (str(monde.lea.id), MARQUES_LEA.kcal, "2026-03-29") in objectifs
    assert MARQUES_LEA.extra in {e["label"] for e in sections["foyer.meal_extra"]}
    assert str(monde.lea.id) in {r["user_profile_id"] for r in sections["foyer.meal_slot"]}

    texte = json.dumps(sections, ensure_ascii=False)
    email = admin.execute("select email from auth.users where id = %s", (monde.lea.id,)).fetchone()
    sessions = admin.execute(
        "select id::text, encode(token_hash, 'hex') from public.login_session where person_id = %s",
        (monde.lea.id,),
    ).fetchall()
    assert email is not None and sessions
    for absent in [email[0], *(valeur for ligne in sessions for valeur in ligne)]:
        assert str(absent) not in texte
    # Ses habitudes et ses signalements sont à elle seule (critère 29).
    for absent in [*textes_d_ailleurs(), OPERATION_CACHEE, MARQUES_LEA.habitude, MARQUES_LEA.signalement]:
        assert absent not in texte
    jeton = admin.execute(
        "select jeton::text from public.foyer_ami where invite_par = %s", (monde.sam.foyer_id,)
    ).fetchone()
    assert jeton is not None and jeton[0] not in texte


async def test_le_foyer_dit_a_qui_sont_les_repas_et_les_objectifs(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    # Les repas et les objectifs de Léa ne portent que son identifiant : le foyer dit à qui il est, par le
    # prénom et la couleur que l'appli montre ; rien de plus de son profil.
    membres = fabrique.admin.execute(
        "select id::text, display_name, color_slot from public.user_profile where household_id = %s"
        " order by created_at, id",
        (monde.sam.foyer_id,),
    ).fetchall()
    assert {membre[0] for membre in membres} == {str(monde.sam.id), str(monde.lea.id)}
    assert all(membre[2] is not None for membre in membres)

    foyer = await section_entiere(client, fabrique.session(monde.sam.id), "foyer.household")

    assert [ligne["members"] for ligne in foyer] == [
        [{"id": id_, "display_name": prenom, "color_slot": couleur} for id_, prenom, couleur in membres]
    ]


def textes_d_ailleurs() -> list[str]:
    return [MARQUES_DEHORS.question, MARQUES_DEHORS.extra, MARQUES_DEHORS.compte, MARQUES_DEHORS.charge]


async def test_chacun_recoit_ses_reglages_et_pas_ceux_de_l_autre(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    fabrique.admin.execute(
        "update public.person_setting set speak_replies = false where person_id = %s", (monde.lea.id,)
    )
    reglages = await section_entiere(client, fabrique.session(monde.sam.id), "reglages")
    for reglage in reglages:
        for date in ("updated_at", "consented_at"):
            if date in reglage["data"]:
                reglage["data"][date] = datetime.fromisoformat(reglage["data"][date])
    admin = fabrique.admin
    assert sorted(reglages, key=lambda reglage: str(reglage["table"])) == [
        {
            "table": "person_allergy",
            "data": {
                "allergens": ["egg", "milk"],
                "consented_at": consenti_le(admin, monde.sam),
                "updated_at": mis_a_jour(admin, "person_allergy", monde.sam),
            },
        },
        {
            "table": "person_food_preference",
            "data": {
                "vegetarian": True,
                "more_protein": False,
                "updated_at": mis_a_jour(admin, "person_food_preference", monde.sam),
            },
        },
        {
            "table": "person_setting",
            "data": {
                "speak_replies": True,
                "updated_at": mis_a_jour(fabrique.admin, "person_setting", monde.sam),
            },
        },
        {
            "table": "push_setting",
            "data": {
                "world": "cuisine",
                "enabled": False,
                "updated_at": mis_a_jour(fabrique.admin, "push_setting", monde.sam),
            },
        },
    ]


def consenti_le(admin: psycopg.Connection[Ligne], personne: Personne) -> object:
    ligne = admin.execute(
        "select consented_at from public.person_allergy where person_id = %s", (personne.id,)
    ).fetchone()
    assert ligne is not None
    return ligne[0]


def mis_a_jour(admin: psycopg.Connection[Ligne], table: str, personne: Personne) -> object:
    requete = sql.SQL("select updated_at from {} where person_id = %s").format(
        sql.Identifier("public", table)
    )
    ligne = admin.execute(requete, (personne.id,)).fetchone()
    assert ligne is not None
    return ligne[0]


# ── L'index ───────────────────────────────────────────────────────────────────────────────────────────


async def test_l_index_annonce_chaque_table_du_foyer_avec_son_compte(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    session = fabrique.session(monde.sam.id)
    index = (await client.get(ROUTE, headers=cookie(session))).json()["sections"]
    du_foyer = [s for s in index if s["name"].startswith("foyer.")]
    assert [s["name"] for s in du_foyer] == SECTIONS_DU_FOYER
    for entree in du_foyer:
        assert entree["href"] == f"{ROUTE}/{entree['name']}"
        assert entree["count"] == len(await section_entiere(client, session, entree["name"])), entree["name"]


async def test_sans_foyer_aucune_section_du_foyer(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    quitte(fabrique.admin, monde.sam.id)
    session = fabrique.session(monde.sam.id)
    index = (await client.get(ROUTE, headers=cookie(session))).json()["sections"]
    assert [s["name"] for s in index if s["name"].startswith("foyer.")] == []
    assert "reglages" in {s["name"] for s in index}
    reponse = await page(client, session, "foyer.meal_slot")
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "section_introuvable"


# ── Les pages ─────────────────────────────────────────────────────────────────────────────────────────


async def test_une_ligne_ecrite_entre_deux_pages_n_en_fait_ni_doublon_ni_saut(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    session = fabrique.session(monde.sam.id)
    avant = await section_entiere(client, session, "foyer.meal_slot")
    assert len(avant) >= 2
    premiere = (await page(client, session, "foyer.meal_slot", limit=1)).json()
    fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
        " values (%s, %s, '2026-10-03', 'diner', 'prevu')",
        (monde.lea.foyer_id, monde.lea.id),
    )
    lus = premiere["items"] + await section_entiere(
        client, session, "foyer.meal_slot", limit=1, curseur=premiere["next_cursor"]
    )
    ids = [ligne["id"] for ligne in lus]
    assert len(ids) == len(set(ids)), "une ligne lue deux fois"
    assert {ligne["id"] for ligne in avant} <= set(ids), "une ligne sautée"


async def test_une_page_redemandee_avec_son_curseur_rend_le_meme_contenu(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    session = fabrique.session(monde.sam.id)
    premiere = (await page(client, session, "foyer.meal_slot", limit=1)).json()
    suite = {"limit": 1, "cursor": premiere["next_cursor"]}
    une_fois = await page(client, session, "foyer.meal_slot", **suite)
    assert une_fois.status_code == 200
    assert une_fois.content == (await page(client, session, "foyer.meal_slot", **suite)).content


# ── Les refus ─────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "section",
    [
        "foyer.login_session",
        "foyer.inconnue",
        "foyer.",
        "foyer.MEAL_SLOT",
        "meal_slot",
        "foyer.public.meal_slot",
    ],
)
async def test_une_table_hors_du_registre_rend_404(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde, section: str
) -> None:
    reponse = await page(client, fabrique.session(monde.sam.id), section)
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "section_introuvable"


async def test_un_curseur_d_une_autre_section_rend_400(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    session = fabrique.session(monde.sam.id)
    des_repas = (await page(client, session, "foyer.meal_slot", limit=1)).json()["next_cursor"]
    des_sessions = (await page(client, session, "sessions", limit=1)).json()["next_cursor"]
    assert des_repas and des_sessions
    for section, curseur in [
        ("foyer.meal_extra", des_repas),
        ("foyer.meal_slot", des_sessions),
        ("sessions", des_repas),
        ("reglages", des_repas),
    ]:
        reponse = await page(client, session, section, cursor=curseur)
        assert reponse.status_code == 400, (section, curseur)
        assert reponse.json()["code"] == "curseur_invalide"


# ── Les fonctions SQL ─────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def cx_api() -> Iterator[psycopg.Connection[Ligne]]:
    with connecte(DSN_API) as cx:
        yield cx


@pytest.mark.parametrize("table", ["login_session", "public.meal_slot", "meal_slot; select 1", ""])
def test_la_fonction_refuse_une_table_hors_de_la_liste_blanche(
    cx_api: psycopg.Connection[Ligne], monde: Monde, table: str
) -> None:
    with pytest.raises(psycopg.errors.InvalidParameterValue), cx_api.transaction():
        en_tant_que(cx_api, monde.sam.id)
        cx_api.execute("select * from public.mon_export_table(%s, null, 10)", (table,))


def test_un_curseur_quelconque_ne_deplace_la_lecture_que_dans_le_foyer(
    cx_api: psycopg.Connection[Ligne], monde: Monde
) -> None:
    """La clé de page est une empreinte comparée en texte : un curseur forgé n'échoue pas et ne sort que des
    lignes du foyer, après lui."""
    with cx_api.transaction():
        en_tant_que(cx_api, monde.sam.id)
        foyers = cx_api.execute(
            "select distinct item ->> 'household_id' from public.mon_export_table('meal_slot', %s, 500)",
            ("' or true --",),
        ).fetchall()
    assert foyers == [(str(monde.sam.foyer_id),)]


# La pile locale donne à `authenticated` les tables neuves de `public` : chaque cas fixe ses droits.
TABLE = (
    "create table public.essai_export (id int primary key, household_id uuid);"
    " revoke all on public.essai_export from authenticated;"
)
SOUS_RLS = f"{TABLE} alter table public.essai_export enable row level security;"
LISIBLE = f"{SOUS_RLS} grant select on public.essai_export to authenticated"


@pytest.mark.parametrize(
    ("definition", "inscription", "erreur"),
    [
        ("create view public.essai_export as select 1 as id", "", psycopg.errors.WrongObjectType),
        ("create table public.essai_export (id int)", "", psycopg.errors.InvalidTableDefinition),
        (f"{TABLE} grant select on public.essai_export to authenticated", "",
         psycopg.errors.InvalidTableDefinition),
        (SOUS_RLS, "", psycopg.errors.InsufficientPrivilege),
        (f"{SOUS_RLS} grant select (household_id) on public.essai_export to authenticated", "",
         psycopg.errors.InsufficientPrivilege),
        (LISIBLE, ", 't.foyer = 1'", psycopg.errors.UndefinedColumn),
        (LISIBLE, ", p_hidden_columns => '{absente}'", psycopg.errors.UndefinedColumn),
        (LISIBLE, ", p_hidden_columns => '{id}'", psycopg.errors.InvalidParameterValue),
        (LISIBLE, ", p_extra_fields => '1'", psycopg.errors.UndefinedFunction),
        (LISIBLE.replace("id int", "id date"), "", psycopg.errors.DatatypeMismatch),
    ],
)  # fmt: skip
def test_l_inscription_refuse_une_table_qu_elle_ne_saurait_pas_lire(
    fabrique: Fabrique, definition: str, inscription: str, erreur: type[Exception]
) -> None:
    """Une vue ; une table sans clé primaire, sans RLS, que la personne ne lit pas ou dont elle ne lit pas
    la clé ; une condition qui ne compile pas ; une colonne masquée absente ou de la clé ; un ajout pas en
    JSON ; une clé dont le texte dépend de la session (le fuseau d'un instant), qui déplacerait le curseur."""
    admin = fabrique.admin
    with pytest.raises(erreur), admin.transaction(force_rollback=True):
        admin.execute(definition)
        admin.execute(f"select private.inscrit_a_export('public.essai_export'{inscription})")
