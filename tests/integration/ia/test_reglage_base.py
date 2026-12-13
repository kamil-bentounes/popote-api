"""Le réglage de modèle contre la base (I17d, migration 0315) : un réglage du foyer, que chaque membre lit et
change, journalisé à chaque changement, gardé par l'API seule. La liste fermée des maillons est celle de
`llm-config.yaml`, vérifiée par la route (`tests/authz/test_ia_reglage.py`) ; la base vérifie leur forme.
"""

import asyncio
import json
from decimal import Decimal
from typing import Any, LiteralString
from uuid import UUID

import psycopg
import pytest
from _fabrique import Fabrique, Personne
from _ia import Settings
from psycopg import sql

from popote_api.ia import reglage
from popote_api.ia.llm_config import PresetName
from popote_api.ia.reglage import HouseholdSetting
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

FORT = "gemini_payant/gemini-4-hydrogen"
PETIT = "gemini_payant/gemini-3.5-flash-lite"
CF = "cloudflare/@cf/qwen/qwen3.8-27b"
TABLES = ("public.ia_reglage_modele", "public.ia_reglage_journal")
ROLES = ("anon", "authenticated", "service_role", "popote_api", "popote_internal")
MEMBER_FUNCTIONS = (
    "public.ia_reglage_du_foyer()",
    "public.ia_choisis_le_prereglage(text)",
    "public.ia_choisis_le_premier(text,text)",
)
ROUTER_FUNCTION = "private.ia_reglage_lit(uuid,uuid)"


async def lis(base: Base, personne: Personne) -> HouseholdSetting:
    async with base.personne(personne.id) as curseur:
        setting = (await reglage.read(curseur)).setting
    return setting


async def choisis(base: Base, personne: Personne, tache: str, maillon: str | None) -> None:
    async with base.personne(personne.id) as curseur:
        await reglage.choose_first(curseur, tache, maillon)


async def choisis_le_prereglage(base: Base, personne: Personne, preset: PresetName) -> None:
    async with base.personne(personne.id) as curseur:
        await reglage.choose_preset(curseur, preset)


def journal(fabrique: Fabrique, foyer: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select person_id, avant, apres from public.ia_reglage_journal where household_id = %s order by id",
        (foyer,),
    ).fetchall()


def etat(preset: str, premiers: dict[str, str]) -> dict[str, Any]:
    return {"preset": preset, "premiers": premiers}


async def test_un_foyer_qui_n_a_jamais_regle_est_en_equilibre_sans_rien_ecrire(
    base: Base, fabrique: Fabrique
) -> None:
    sam = fabrique.personne(fabrique.foyer())

    async with base.personne(sam.id) as curseur:
        lu = await reglage.read(curseur)

    assert lu.setting == HouseholdSetting()
    assert lu.usd_per_eur > 0
    assert await reglage.read_for_router(base, sam.foyer_id, sam.id) == HouseholdSetting()
    assert fabrique.admin.execute(
        "select count(*) from public.ia_reglage_modele where household_id = %s", (sam.foyer_id,)
    ).fetchone() == (0,)


async def test_le_plafond_lu_est_le_maximum_par_foyer_du_proprietaire_au_taux_du_jour(
    base: Base, fabrique: Fabrique, settings: Settings
) -> None:
    sam = fabrique.personne(fabrique.foyer())
    fabrique.admin.execute(
        "update public.household set llm_monthly_cap_eur = 1 where id = %s", (sam.foyer_id,)
    )
    settings.set("ia_plafond_foyer_max_eur", {"amount": 27.5})

    async with base.personne(sam.id) as curseur:
        lu = await reglage.read(curseur)

    assert lu.cap_microusd == int(Decimal("27.5") * lu.usd_per_eur * 1_000_000)


async def test_le_choix_d_un_membre_vaut_pour_son_foyer_seul_et_s_ecrit_au_journal(
    base: Base, fabrique: Fabrique
) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    eve = fabrique.personne(fabrique.foyer())

    await choisis(base, sam, "aider", FORT)

    choisi = HouseholdSetting(firsts={"aider": FORT})
    assert await lis(base, lea) == choisi
    assert await reglage.read_for_router(base, foyer, lea.id) == choisi
    assert await lis(base, eve) == HouseholdSetting()
    assert journal(fabrique, foyer) == [(sam.id, etat("equilibre", {}), etat("equilibre", {"aider": FORT}))]


async def test_un_choix_qui_ne_change_rien_n_ecrit_pas_au_journal(base: Base, fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer())

    await choisis(base, sam, "aider", FORT)
    await choisis(base, sam, "aider", FORT)
    await choisis(base, sam, "inventer", None)
    await choisis_le_prereglage(base, sam, PresetName.BALANCED)
    await choisis_le_prereglage(base, sam, PresetName.BALANCED)

    assert [apres for _, _, apres in journal(fabrique, sam.foyer_id)] == [
        etat("equilibre", {"aider": FORT}),
        etat("equilibre", {}),
    ]


async def test_un_maillon_nul_rend_la_tache_au_prereglage_et_un_prereglage_efface_les_choix(
    base: Base, fabrique: Fabrique
) -> None:
    sam = fabrique.personne(fabrique.foyer())
    await choisis(base, sam, "aider", FORT)
    await choisis(base, sam, "inventer", PETIT)

    await choisis(base, sam, "aider", None)
    assert await lis(base, sam) == HouseholdSetting(firsts={"inventer": PETIT})

    await choisis_le_prereglage(base, sam, PresetName.THRIFTY)
    assert await lis(base, sam) == HouseholdSetting(PresetName.THRIFTY)
    assert fabrique.admin.execute(
        "select modifie_par from public.ia_reglage_modele where household_id = %s", (sam.foyer_id,)
    ).fetchone() == (sam.id,)


async def test_des_choix_simultanes_du_foyer_s_appliquent_l_un_apres_l_autre(
    base: Base, fabrique: Fabrique
) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    taches = [f"tache_{numero}" for numero in range(12)]

    await asyncio.gather(
        *(choisis(base, (sam, lea)[numero % 2], tache, CF) for numero, tache in enumerate(taches))
    )

    assert await lis(base, sam) == HouseholdSetting(firsts=dict.fromkeys(taches, CF))
    lignes = journal(fabrique, foyer)
    # Chaque ligne part de ce que la précédente a écrit : aucun choix n'en a effacé un autre.
    assert [avant for _, avant, _ in lignes[1:]] == [apres for _, _, apres in lignes[:-1]]
    assert len(lignes) == len(taches)


@pytest.mark.parametrize(
    ("tache", "maillon"),
    [
        ("Aider", FORT),
        ("aider; drop", FORT),
        ("a" * 64, FORT),
        ("aider", "gemini_payant"),
        ("aider", "Gemini_payant/gemini-4"),
        ("aider", "gemini_payant/gemini 4"),
        ("aider", "gemini_payant/" + "a" * 101),
    ],
)
async def test_une_tache_ou_un_maillon_mal_nomme_est_refuse(
    base: Base, fabrique: Fabrique, tache: str, maillon: str
) -> None:
    sam = fabrique.personne(fabrique.foyer())

    with pytest.raises(psycopg.errors.InvalidParameterValue):
        await choisis(base, sam, tache, maillon)

    assert await lis(base, sam) == HouseholdSetting()


async def test_un_foyer_choisit_soixante_quatre_taches_au_plus(base: Base, fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer())
    async with base.personne(sam.id) as curseur:
        for numero in range(64):
            await reglage.choose_first(curseur, f"tache_{numero}", CF)

    with pytest.raises(psycopg.errors.InvalidParameterValue):
        await choisis(base, sam, "tache_64", CF)

    assert len((await lis(base, sam)).firsts) == 64


async def test_un_prereglage_inconnu_est_refuse(base: Base, fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer())

    with pytest.raises(psycopg.errors.CheckViolation):
        async with base.personne(sam.id) as curseur:
            await curseur.execute(reglage.CHOOSE_PRESET, ("luxe",))


@pytest.mark.parametrize(
    ("requete", "arguments"),
    [
        (reglage.READ, ()),
        (reglage.CHOOSE_PRESET, ("econome",)),
        (reglage.CHOOSE_FIRST, ("aider", FORT)),
    ],
)
def test_seule_la_connexion_de_l_api_regle_l_assistant(
    fabrique: Fabrique, requete: LiteralString, arguments: tuple[str, ...]
) -> None:
    # PostgREST emprunte `authenticated` sans preuve récente : les fonctions refusent toute autre connexion.
    sam = fabrique.personne(fabrique.foyer())
    admin = fabrique.admin

    with pytest.raises(psycopg.errors.InsufficientPrivilege), admin.transaction():
        admin.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(sam.id), "role": "authenticated"}),),
        )
        admin.execute("set local role authenticated")
        admin.execute(requete, arguments)


async def test_sans_foyer_on_ne_regle_rien(base: Base, fabrique: Fabrique) -> None:
    orpheline = fabrique.compte()

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        async with base.personne(orpheline) as curseur:
            await reglage.choose_first(curseur, "aider", FORT)


async def test_le_routeur_ne_lit_que_le_reglage_d_un_membre_du_foyer(base: Base, fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer())
    eve = fabrique.personne(fabrique.foyer())

    with pytest.raises(psycopg.errors.InvalidParameterValue):
        await reglage.read_for_router(base, sam.foyer_id, eve.id)


def test_aucun_role_ne_touche_les_tables_et_le_routeur_seul_lit_par_l_api(fabrique: Fabrique) -> None:
    def peut(requete: str, *arguments: str) -> bool:
        ligne = fabrique.admin.execute(requete, arguments).fetchone()
        assert ligne is not None
        return bool(ligne[0])

    tables = {
        (role, table)
        for role in ROLES
        for table in TABLES
        if peut("select has_table_privilege(%s, %s, 'select, insert, update, delete')", role, table)
    }
    membres = {
        role
        for role in ROLES
        if all(peut("select has_function_privilege(%s, %s, 'execute')", role, f) for f in MEMBER_FUNCTIONS)
    }
    routeur = {
        role
        for role in ROLES
        if peut("select has_function_privilege(%s, %s, 'execute')", role, ROUTER_FUNCTION)
    }

    assert (tables, membres, routeur) == (set(), {"authenticated"}, {"popote_api"})


async def test_le_compte_supprime_laisse_le_reglage_au_foyer_sans_son_nom(
    base: Base, fabrique: Fabrique
) -> None:
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    await choisis(base, sam, "aider", FORT)

    fabrique.admin.execute("delete from auth.users where id = %s", (sam.id,))

    assert await lis(base, lea) == HouseholdSetting(firsts={"aider": FORT})
    assert [personne for personne, _, _ in journal(fabrique, foyer)] == [None]
    assert fabrique.admin.execute(
        "select modifie_par from public.ia_reglage_modele where household_id = %s", (foyer,)
    ).fetchone() == (None,)


async def test_le_foyer_supprime_emporte_son_reglage_et_son_journal(base: Base, fabrique: Fabrique) -> None:
    sam = fabrique.personne(fabrique.foyer())
    await choisis(base, sam, "aider", FORT)

    fabrique.admin.execute("delete from public.household where id = %s", (sam.foyer_id,))

    restes = [
        fabrique.admin.execute(
            sql.SQL("select count(*) from {} where household_id = %s").format(sql.SQL(table)), (sam.foyer_id,)
        ).fetchone()
        for table in TABLES
    ]
    assert restes == [(0,), (0,)]
