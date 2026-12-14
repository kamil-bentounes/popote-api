"""0.4ter F10a : télécharger ses données, `GET /api/v1/me/export` (l'index) et `GET …/me/export/{section}`.

Le droit d'accès complet de la personne : ses données (vivantes, ou la copie faite à son départ), sa ligne de
départ, ses sessions, son journal de sécurité, ses clés, ses mails et son adresse. Jamais un secret, jamais
rien d'une autre personne. Chaque page est un JSON complet, se redemande avec le même curseur, et exige une
preuve récente (E-A1). Données inventées.
"""

import json
import logging
import time
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _fabrique import Fabrique, Personne, SessionDeTest
from _suppression import en_tant_que, seme_foyer
from psycopg import sql
from psycopg.types.json import Jsonb
from test_export_de_la_personne import (
    MARQUES_A,
    MARQUES_B,
    Marques,
    export,
    seme_les_donnees_de,
    seme_trois_ans,
)
from test_quitter_le_foyer_sql import quitte

from popote_api.domain.export_registry import HOUSEHOLD_TABLES
from popote_api.formats import jour_a_paris
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]

ROUTE = "/api/v1/me/export"
SECTIONS = ["donnees", "sortie", "sessions", "evenements", "cles", "mails", "compte", "reglages", "photos"]
# Lues dans `tests/integration/ia/test_export.py` : ce foyer n'a pas d'assistant, elles y sont vides.
SECTIONS_DE_L_ASSISTANT = [
    "assistant_fils",
    "assistant_faits",
    "assistant_usage",
    "assistant_retours",
    "assistant_phrases",
]
# Les champs exacts de chaque élément : un champ de plus (une empreinte, une clé, une IP) fait échouer.
CHAMPS = {
    "donnees": {"table", "data"},
    "sortie": {
        "first_name",
        "left_at",
        "scheduled_deletion_at",
        "left_reason",
        "removed_by",
        "other_member_id",
        "reminder_queued_at",
    },
    "sessions": {
        "id",
        "browser",
        "os",
        "opened_with",
        "created_at",
        "last_seen_at",
        "expires_at",
        "revoked_at",
    },
    "evenements": {"id", "kind", "occurred_at"},
    "cles": {"id", "name", "created_at", "last_used_at", "device_type", "backed_up", "transports"},
    "mails": {"id", "kind", "state", "created_at", "sent_at", "abandoned_at", "provider_id"},
    "compte": {"email"},
    "reglages": {"table", "data"},
    "photos": {"id", "bucket", "name", "size", "content_type", "created_at"},
}


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def foyer_de_deux(fabrique: Fabrique) -> Iterator[tuple[Personne, Personne]]:
    """Deux personnes d'un foyer, chacune avec une ligne par section de ses données et ses traces d'accès."""
    seme = seme_foyer(fabrique, a_deux=True)
    assert seme.b is not None
    seme_les_donnees_de(fabrique, seme.foyer_id, seme.a, MARQUES_A, 1)
    seme_les_donnees_de(fabrique, seme.foyer_id, seme.b, MARQUES_B, 2)
    for personne, marques in ((seme.a, MARQUES_A), (seme.b, MARQUES_B)):
        fabrique.session(personne.id, vue_il_y_a=timedelta(days=3))
        fabrique.cle(personne.id, nom=f"Clé {marques.place}")
        seme_les_traces_de(fabrique.admin, personne.id, marques)
        fabrique.admin.execute(
            "insert into public.person_setting (person_id, speak_replies) values (%s, true)", (personne.id,)
        )
        fabrique.photo(personne.id, seme.foyer_id)
    yield seme.a, seme.b


def seme_les_traces_de(admin: psycopg.Connection[Ligne], personne: UUID, marques: Marques) -> None:
    """Un événement de sécurité et ses empreintes, un mail reçu et ses paramètres : ce qui ne sort jamais."""
    admin.execute(
        "insert into public.security_event (kind, person_id, account_key, ip_hash)"
        " values ('code_demande', %s, %s, %s)",
        (personne, b"K" * 32, b"I" * 32),
    )
    admin.execute(
        "insert into public.mail_outbox (kind, person_id, params, dedupe_key, deadline_at, provider_id)"
        " values ('depart_de_l_autre', %s, %s, %s, now() + interval '1 day', 'tem-1')",
        (personne, Jsonb({"prenom_parti": f"Prénom caché de {marques.place}"}), f"essai-{personne}"),
    )


async def page(
    client: httpx.AsyncClient, session: SessionDeTest, section: str, **parametres: object
) -> httpx.Response:
    return await client.get(f"{ROUTE}/{section}", params=parametres, headers=cookie(session))


async def section_entiere(
    client: httpx.AsyncClient,
    session: SessionDeTest,
    section: str,
    limit: int = 500,
    curseur: str | None = None,
) -> list[dict[str, Any]]:
    """Les pages d'une section depuis `curseur` (le début par défaut), dans l'ordre, chacune vérifiée comme un
    JSON complet."""
    elements: list[dict[str, Any]] = []
    while True:
        parametres: dict[str, object] = {"limit": limit} | ({"cursor": curseur} if curseur else {})
        reponse = await page(client, session, section, **parametres)
        assert reponse.status_code == 200, reponse.text
        corps = reponse.json()
        assert set(corps) == {"section", "items", "next_cursor"}
        assert corps["section"] == section
        assert len(corps["items"]) <= limit
        elements += corps["items"]
        curseur = corps["next_cursor"]
        if curseur is None:
            return elements


async def tout(client: httpx.AsyncClient, session: SessionDeTest, limit: int = 500) -> dict[str, list[Any]]:
    return {section: await section_entiere(client, session, section, limit) for section in SECTIONS}


def par_table(elements: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Les données rangées par table, chaque ligne en JSON canonique : l'ordre des lignes ne compte pas."""
    tables: dict[str, list[str]] = defaultdict(list)
    for element in elements:
        tables[element["table"]].append(json.dumps(element["data"], sort_keys=True))
    return {table: sorted(lignes) for table, lignes in tables.items()}


def attendu(admin: psycopg.Connection[Ligne], personne: UUID) -> dict[str, list[str]]:
    return {
        table: sorted(json.dumps(ligne, sort_keys=True) for ligne in lignes)
        for table, lignes in export(admin, personne).items()
    }


def prenom_et_email(admin: psycopg.Connection[Ligne], personne: UUID) -> tuple[str, str]:
    ligne = admin.execute(
        "select p.display_name, u.email from auth.users u join public.user_profile p on p.id = u.id"
        " where u.id = %s",
        (personne,),
    ).fetchone()
    assert ligne is not None
    return str(ligne[0]), str(ligne[1])


def textes_de(marques: Marques) -> list[str]:
    return [marques.question, marques.recette, marques.compte, marques.charge, marques.extra]


def ids_de(admin: psycopg.Connection[Ligne], table: str, personne: UUID) -> set[str]:
    requete = sql.SQL("select id::text from {} where person_id = %s").format(sql.Identifier("public", table))
    lignes = admin.execute(requete, (personne,)).fetchall()
    return {str(ligne[0]) for ligne in lignes}


def photos_de(admin: psycopg.Connection[Ligne], personne: UUID) -> set[str]:
    lignes = admin.execute("select id::text from storage.objects where owner_id = %s", (str(personne),))
    return {str(ligne[0]) for ligne in lignes.fetchall()}


# ── L'index ───────────────────────────────────────────────────────────────────────────────────────────


async def test_l_index_compte_chaque_section_et_se_telecharge_en_piece_jointe(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    session = fabrique.session(a.id)
    reponse = await client.get(ROUTE, headers=cookie(session))
    assert reponse.status_code == 200, reponse.text
    corps = reponse.json()
    assert set(corps) == {"sections", "exported_at", "format_version"}
    assert corps["format_version"] == 1
    personnelles = [*SECTIONS, *SECTIONS_DE_L_ASSISTANT]
    assert [s["name"] for s in corps["sections"]] == [
        *personnelles,
        *(f"foyer.{t}" for t in HOUSEHOLD_TABLES),
    ]
    sections = await tout(client, session) | {
        nom: await section_entiere(client, session, nom) for nom in SECTIONS_DE_L_ASSISTANT
    }
    for entree in corps["sections"][: len(personnelles)]:
        assert entree == {
            "name": entree["name"],
            "count": len(sections[entree["name"]]),
            "href": f"{ROUTE}/{entree['name']}",
        }
    assert reponse.headers["content-type"] == "application/json"
    assert reponse.headers["cache-control"] == "no-store"
    jour = jour_a_paris(datetime.fromisoformat(corps["exported_at"]))
    assert reponse.headers["content-disposition"] == f'attachment; filename="popote-mes-donnees-{jour}.json"'


async def test_une_page_n_est_pas_une_piece_jointe_et_ne_se_garde_pas(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    reponse = await page(client, fabrique.session(a.id), "sessions")
    assert reponse.status_code == 200
    assert reponse.headers["content-type"] == "application/json"
    assert reponse.headers["cache-control"] == "no-store"
    assert "content-disposition" not in reponse.headers


# ── Ce qui sort, et ce qui ne sort jamais ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("qui", ["a", "b"])
async def test_chacun_recoit_ses_donnees_et_rien_de_l_autre(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne], qui: str
) -> None:
    a, b = foyer_de_deux
    moi, autre = (a, b) if qui == "a" else (b, a)
    mes_marques, ses_marques = (MARQUES_A, MARQUES_B) if qui == "a" else (MARQUES_B, MARQUES_A)
    admin = fabrique.admin
    session = fabrique.session(moi.id)
    sections = await tout(client, session)

    assert par_table(sections["donnees"]) == attendu(admin, moi.id)
    assert sections["sortie"] == []
    assert {s["id"] for s in sections["sessions"]} == ids_de(admin, "login_session", moi.id)
    assert {c["id"] for c in sections["cles"]} == ids_de(admin, "webauthn_credential", moi.id)
    assert {m["id"] for m in sections["mails"]} == ids_de(admin, "mail_outbox", moi.id)
    assert [e["kind"] for e in sections["evenements"]] == ["code_demande"]
    assert sections["compte"] == [{"email": prenom_et_email(admin, moi.id)[1]}]
    assert [r["table"] for r in sections["reglages"]] == ["person_setting"]
    assert {p["id"] for p in sections["photos"]} == photos_de(admin, moi.id)

    texte = json.dumps(sections, ensure_ascii=False)
    assert all(marque in texte for marque in textes_de(mes_marques))
    son_prenom, son_email = prenom_et_email(admin, autre.id)
    for absent in [str(autre.id), son_prenom, son_email, *textes_de(ses_marques)]:
        assert absent not in texte
    assert not photos_de(admin, autre.id) & {e.get("id") for s in sections.values() for e in s}
    for table in ("login_session", "webauthn_credential", "mail_outbox"):
        assert not ids_de(admin, table, autre.id) & {e.get("id") for s in sections.values() for e in s}


async def test_aucun_element_ne_porte_un_secret_ni_un_champ_de_plus(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    # Partie : toutes les sections ont des éléments, sa ligne de départ comprise.
    quitte(fabrique.admin, a.id)
    session = fabrique.session(a.id)
    sections = await tout(client, session)
    for section, elements in sections.items():
        assert elements, f"{section} est vide : le test ne prouverait rien"
        for element in elements:
            assert set(element) == CHAMPS[section], section
    texte = json.dumps(sections)
    empreinte = fabrique.admin.execute(
        "select encode(token_hash, 'hex'), encode(token_hash, 'base64') from public.login_session"
        " where id = %s",
        (session.id,),
    ).fetchone()
    assert empreinte is not None
    for secret in [*empreinte, session.jeton, "Prénom caché", "4b4b4b4b", "S0tLS0tL", "SUlJSUlJ", "essai-"]:
        assert str(secret) not in texte
    assert sections["cles"][0] | {"id": None, "created_at": None} == {
        "id": None,
        "name": f"Clé {MARQUES_A.place}",
        "created_at": None,
        "last_used_at": None,
        "device_type": "single_device",
        "backed_up": False,
        "transports": ["internal"],
    }
    assert sections["mails"][0]["provider_id"] == "tem-1"


async def test_lire_son_export_n_ecrit_rien(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    session = fabrique.session(a.id)

    def journal() -> object:
        ligne = fabrique.admin.execute(
            "select count(*) from public.security_event where person_id = %s", (a.id,)
        ).fetchone()
        return ligne and ligne[0]

    avant = journal()
    await client.get(ROUTE, headers=cookie(session))
    await tout(client, session)
    assert journal() == avant


async def test_le_journal_de_l_appli_ne_porte_aucun_contenu(
    client: httpx.AsyncClient,
    fabrique: Fabrique,
    foyer_de_deux: tuple[Personne, Personne],
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, _ = foyer_de_deux
    session = fabrique.session(a.id)
    with caplog.at_level(logging.DEBUG):
        await client.get(ROUTE, headers=cookie(session))
        sections = await tout(client, session, limit=2)
    assert sections["donnees"]
    prenom, email = prenom_et_email(fabrique.admin, a.id)
    for contenu in [prenom, email, *textes_de(MARQUES_A)]:
        assert contenu not in caplog.text


# ── Sans foyer : la copie du départ, plus les traces vivantes ─────────────────────────────────────────


async def test_sans_foyer_les_donnees_sont_la_copie_du_depart(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, b = foyer_de_deux
    admin = fabrique.admin
    prenom, email = prenom_et_email(admin, a.id)
    copie = attendu(admin, a.id)
    quitte(admin, a.id)
    # Ce qui reste au foyer change après le départ : la copie, elle, ne bouge pas.
    admin.execute("update public.revenu set net_mensuel_cents = 1 where user_profile_id = %s", (b.id,))
    session = fabrique.session(a.id)

    sections = await tout(client, session, limit=3)
    assert par_table(sections["donnees"]) == copie
    [sortie] = sections["sortie"]
    assert sortie["first_name"] == prenom
    assert (sortie["left_reason"], sortie["other_member_id"], sortie["removed_by"]) == (
        "left",
        str(b.id),
        None,
    )
    assert str(session.id) in {s["id"] for s in sections["sessions"]}
    assert sections["cles"] and sections["mails"] and sections["evenements"]
    assert sections["compte"] == [{"email": email}]


async def test_partie_puis_revenue_elle_recoit_l_export_vivant(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    admin = fabrique.admin
    quitte(admin, a.id)
    foyer = fabrique.foyer()
    admin.execute(
        "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Revenue')",
        (a.id, foyer),
    )
    sections = await tout(client, fabrique.session(a.id))
    assert par_table(sections["donnees"]) == attendu(admin, a.id)
    [profil] = [element["data"] for element in sections["donnees"] if element["table"] == "user_profile"]
    assert profil["display_name"] == "Revenue"
    assert sections["sortie"] == []


async def test_une_copie_de_plusieurs_mio_sort_entiere(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    admin = fabrique.admin
    quitte(admin, a.id)
    gros = [{"note": f"{i:03d}" + "é" * 100_000} for i in range(30)]
    for i, payload in enumerate(gros, start=1):
        admin.execute(
            "insert into public.account_departure_archive (person_id, section, seq, payload)"
            " values (%s, 'gros_volume', %s, %s)",
            (a.id, i, Jsonb(payload)),
        )
    session = fabrique.session(a.id)
    reponse = await page(client, session, "donnees", limit=500)
    assert reponse.status_code == 200
    assert len(reponse.content) > 5 * 2**20
    lignes = [e["data"] for e in reponse.json()["items"] if e["table"] == "gros_volume"]
    assert lignes == gros


# ── Les pages ─────────────────────────────────────────────────────────────────────────────────────────


async def test_les_pages_mises_bout_a_bout_font_la_section_entiere(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    fabrique.session(a.id, vue_il_y_a=timedelta(days=1))
    session = fabrique.session(a.id)
    for section in SECTIONS:
        une_par_une = await section_entiere(client, session, section, limit=1)
        d_un_coup = await section_entiere(client, session, section, limit=500)
        assert une_par_une == d_un_coup, section
    assert len(await section_entiere(client, session, "sessions", limit=1)) >= 3


async def test_une_cle_native_longue_se_pagine(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    # `rappel_envoye.cle` est un texte sans borne : le curseur ne peut pas la porter telle quelle.
    a, _ = foyer_de_deux
    for lettre in "ab":
        fabrique.admin.execute(
            "insert into public.rappel_envoye (user_id, type, cle) values (%s, 'courses', %s)",
            (a.id, lettre * 1000),
        )
    session = fabrique.session(a.id)
    une_par_une = await section_entiere(client, session, "donnees", limit=1)
    assert par_table(une_par_une) == attendu(fabrique.admin, a.id)
    assert sum(element["table"] == "rappel_envoye" for element in une_par_une) >= 2


async def test_une_page_redemandee_avec_son_curseur_rend_le_meme_contenu(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    session = fabrique.session(a.id)
    premiere = (await page(client, session, "donnees", limit=3)).json()
    suite = {"limit": 3, "cursor": premiere["next_cursor"]}
    une_fois = await page(client, session, "donnees", **suite)
    deux_fois = await page(client, session, "donnees", **suite)
    assert une_fois.status_code == 200
    assert une_fois.content == deux_fois.content
    assert une_fois.json()["items"] and une_fois.json()["items"] != premiere["items"]


async def test_une_ligne_ecrite_entre_deux_pages_ne_decale_pas_les_suivantes(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    """La clé de page est celle de la ligne : une ligne écrite avant le curseur n'en fait ni doublon ni saut,
    une ligne écrite après lui apparaît. Un rang recalculé (`offset`, `row_number`) décalerait tout."""
    a, _ = foyer_de_deux
    session = fabrique.session(a.id)
    avant = await section_entiere(client, session, "donnees")
    lus: list[dict[str, Any]] = []
    curseur = None
    while not lus or lus[-1]["table"] <= "nutrition_target":
        parametres = {"limit": 1} | ({"cursor": curseur} if curseur else {})
        corps = (await page(client, session, "donnees", **parametres)).json()
        lus += corps["items"]
        curseur = corps["next_cursor"]
    assert curseur is not None
    fabrique.admin.execute(
        "insert into public.nutrition_target (household_id, user_profile_id, kcal, protein_g, fiber_g,"
        " carb_g, fat_g, valid_from) values (%s, %s, 1, 1, 1, 1, 1, now())",
        (a.foyer_id, a.id),
    )
    recette = fabrique.recette(a.foyer_id, titre="Écrite entre deux pages", auteur=a.id)
    lus += await section_entiere(client, session, "donnees", limit=1, curseur=curseur)

    canoniques = [json.dumps(element, sort_keys=True) for element in lus]
    assert len(canoniques) == len(set(canoniques)), "une ligne lue deux fois"
    assert all(element in lus for element in avant), "une ligne sautée"
    assert [(e["table"], e["data"]["id"]) for e in lus if e not in avant] == [("recipe", str(recette))]


async def test_une_session_vue_entre_deux_pages_n_est_ni_sautee_ni_relue(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    """Ses autres appareils restent actifs pendant le téléchargement : paginer sur `last_seen_at`, qui avance,
    sauterait ou relirait des sessions. La clé est `(created_at, id)`, qui ne bouge pas."""
    a, _ = foyer_de_deux
    for jours in (5, 4, 2, 1):
        fabrique.session(a.id, vue_il_y_a=timedelta(days=jours))
    session = fabrique.session(a.id, vue_il_y_a=timedelta(days=6))
    corps = (await page(client, session, "sessions", limit=2)).json()
    fabrique.admin.execute(
        "update public.login_session set last_seen_at = now() + interval '1 second' where person_id = %s",
        (a.id,),
    )
    suite = await section_entiere(client, session, "sessions", limit=1, curseur=corps["next_cursor"])
    ids = [s["id"] for s in corps["items"] + suite]
    assert sorted(ids) == sorted(ids_de(fabrique.admin, "login_session", a.id))


# ── Les refus ─────────────────────────────────────────────────────────────────────────────────────────


async def test_un_curseur_forge_ou_d_une_autre_section_rend_400(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    a, _ = foyer_de_deux
    fabrique.session(a.id, vue_il_y_a=timedelta(days=1))
    session = fabrique.session(a.id)
    de_sessions = (await page(client, session, "sessions", limit=1)).json()["next_cursor"]
    de_la_liste = (
        await client.get("/api/v1/me/sessions", params={"limit": 1}, headers=cookie(session))
    ).json()["next_cursor"]
    assert de_sessions and de_la_liste
    for section, curseur in [
        ("sessions", "abc"),
        ("sessions", de_sessions + "A"),
        ("cles", de_sessions),
        ("mails", de_sessions),
        ("sessions", de_la_liste),
        ("sortie", de_sessions),
        ("compte", de_sessions),
    ]:
        reponse = await page(client, session, section, cursor=curseur)
        assert reponse.status_code == 400, (section, curseur)
        assert reponse.headers["content-type"].startswith("application/problem+json")
        assert reponse.json()["code"] == "curseur_invalide"


async def test_une_section_inconnue_rend_404(client: httpx.AsyncClient, fabrique: Fabrique) -> None:
    moi = fabrique.personne(fabrique.foyer())
    reponse = await page(client, fabrique.session(moi.id), "albums")
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "section_introuvable"


@pytest.mark.parametrize("limit", ["0", "501", "-1", "abc"])
async def test_une_taille_de_page_hors_de_un_a_cinq_cents_rend_422(
    client: httpx.AsyncClient, fabrique: Fabrique, limit: str
) -> None:
    moi = fabrique.personne(fabrique.foyer())
    reponse = await page(client, fabrique.session(moi.id), "donnees", limit=limit)
    assert reponse.status_code == 422
    assert reponse.json()["errors"][0]["parameter"] == {"name": "limit", "in": "query"}


async def test_sans_preuve_recente_rien_ne_sort_puis_la_preuve_refaite_reprend_au_meme_curseur(
    client: httpx.AsyncClient, fabrique: Fabrique, foyer_de_deux: tuple[Personne, Personne]
) -> None:
    """E-A1 : la fenêtre de 300 s passe pendant le téléchargement ; le front refait la preuve et reprend."""
    a, _ = foyer_de_deux
    admin = fabrique.admin
    session = fabrique.session(a.id)
    premiere = (await page(client, session, "donnees", limit=2)).json()
    suite = {"limit": 2, "cursor": premiere["next_cursor"]}
    attendue = await page(client, session, "donnees", **suite)

    admin.execute(
        "update public.login_session set reauth_at = now() - interval '301 seconds' where id = %s",
        (session.id,),
    )
    for reponse in (
        await client.get(ROUTE, headers=cookie(session)),
        await page(client, session, "donnees", **suite),
    ):
        assert reponse.status_code == 403
        assert reponse.json()["code"] == "reauthentification_requise"
        assert MARQUES_A.question not in reponse.text

    admin.execute("update public.login_session set reauth_at = now() where id = %s", (session.id,))
    reprise = await page(client, session, "donnees", **suite)
    assert reprise.status_code == 200
    assert reprise.content == attendue.content


# ── Trois ans de données ──────────────────────────────────────────────────────────────────────────────


@pytest.mark.serie("mesure une durée")
async def test_chaque_page_de_trois_ans_de_donnees_sort_en_moins_de_cinq_secondes(
    client: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    _, a, _ = seme_trois_ans(fabrique)
    session = fabrique.session(a.id)
    total, curseur, durees = 0, None, []
    while True:
        debut = time.perf_counter()
        reponse = await page(
            client, session, "donnees", limit=500, **({"cursor": curseur} if curseur else {})
        )
        durees.append(time.perf_counter() - debut)
        assert reponse.status_code == 200
        total += len(reponse.json()["items"])
        curseur = reponse.json()["next_cursor"]
        if curseur is None:
            break
    lignes = fabrique.admin.execute(
        "select count(*) from private.export_de_la_personne(%s)", (a.id,)
    ).fetchone()
    assert lignes is not None and total == lignes[0] > 8_000
    assert max(durees) < 5, f"page la plus lente : {max(durees):.2f} s sur {len(durees)} pages"


# ── Les fonctions SQL, appelées en direct ─────────────────────────────────────────────────────────────

FONCTIONS = [
    "select * from public.mon_export_donnees(null, null, %s)",
    "select * from public.mon_export_sessions(null, null, %s)",
    "select * from public.mon_export_evenements(null, %s)",
    "select * from public.mon_export_cles(null, null, %s)",
    "select * from public.mon_export_mails(null, null, %s)",
    "select * from public.mon_export_assistant_fils(null, null, %s)",
    "select * from public.mon_export_assistant_faits(null, null, %s)",
    "select * from public.mon_export_assistant_usage(null, null, %s)",
    "select * from public.mon_export_assistant_retours(null, null, %s)",
    "select * from public.mon_export_assistant_phrases(null, null, %s)",
    "select * from public.mon_export_table('meal_slot', null, %s)",
    "select * from public.mon_export_photos(null, null, %s)",
]


TOUTES = [
    *(requete.replace("%s", "1") for requete in FONCTIONS),
    "select * from public.mon_export_sortie()",
    "select * from public.mon_export_compte()",
    "select * from public.mon_export_index()",
    "select * from public.mon_export_assistant_index()",
    "select * from public.mon_export_reglages()",
    "select * from public.mon_export_index_du_foyer()",
    "select * from public.mon_export_photos_index()",
    "select * from public.mon_export_photo('00000000-0000-0000-0000-000000000000')",
]


@pytest.fixture
def cx_api() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """La connexion de l'API : `popote_api`, qui emprunte `authenticated` le temps d'une transaction."""
    with connecte(DSN_API) as cx:
        assert cx.execute("select session_user").fetchone() == ("popote_api",)
        cx.rollback()
        yield cx


@pytest.mark.parametrize("requete", FONCTIONS)
@pytest.mark.parametrize("limite", [0, 502, None])
def test_une_fonction_refuse_une_page_hors_de_un_a_cinq_cent_un(
    fabrique: Fabrique, cx_api: psycopg.Connection[tuple[object, ...]], requete: str, limite: int | None
) -> None:
    moi = fabrique.personne(fabrique.foyer())
    with pytest.raises(psycopg.errors.InvalidParameterValue), cx_api.transaction():
        en_tant_que(cx_api, moi.id)
        cx_api.execute(requete, (limite,))


@pytest.mark.parametrize("requete", TOUTES)
def test_une_fonction_refuse_un_contexte_sans_personne(
    cx_api: psycopg.Connection[tuple[object, ...]], requete: str
) -> None:
    with pytest.raises(psycopg.errors.InvalidAuthorizationSpecification), cx_api.transaction():
        cx_api.execute("set local role authenticated")
        cx_api.execute(requete)


@pytest.mark.parametrize("requete", TOUTES)
def test_une_fonction_refuse_toute_connexion_autre_que_l_api(fabrique: Fabrique, requete: str) -> None:
    """PostgREST (`authenticator`) emprunte `authenticated` avec un jeton GoTrue, sans session ni preuve
    récente : l'export n'y sort pas. Tout rôle de connexion autre que `popote_api` est refusé (ici
    `postgres`)."""
    moi = fabrique.personne(fabrique.foyer())
    admin = fabrique.admin
    with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
        en_tant_que(admin, moi.id)
        admin.execute(requete)
