"""Les alertes de l'assistant et les gestes du propriétaire contre la base (migration 0316, I17g).

Une alerte ne s'ouvre qu'une fois tant qu'elle n'est pas résolue ; la surveillance d'un appel ouvre et résout
celles du solde et du coût ; `ops/ia_recharge.py`, `ops/ia_remet_le_maillon.py` et
`ops/ia_pose_les_acceptations.py` ne changent rien à blanc et règlent leurs alertes quand ils agissent.
Les règles du routeur (quelle erreur lève quelle alerte) sont dans `tests/unit/ia/test_routeur.py`.
"""

import asyncio
import json
import logging
import random
import string
import sys
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import yaml
from _connexions import DSN_ADMIN
from _fabrique import Fabrique
from _ia import Settings

from popote_api.ia import alertes, quota, trace
from popote_api.ia.adaptateurs.base import Message, NoBalanceError, Role, SimulatedModel, Text, Usage
from popote_api.ia.alertes import Alert, AlertType
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, DatedSetting, LlmConfig
from popote_api.ia.quota import Granted, RefusalCause, Refused
from popote_api.ia.routeur import DatabaseStore, Request, Router, Unavailable
from popote_api.ia.trace import CallTrace, Mode
from popote_api.infra.db import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops"))

import ia_pose_les_acceptations
import ia_recharge
import ia_remet_le_maillon

pytestmark = pytest.mark.integration

BALANCE = ("solde_a_prevoir", "solde_bas", "solde_nul")
OWNER = {"POPOTE_ADMIN_DSN": DSN_ADMIN}


def letters() -> str:
    return "".join(random.choices(string.ascii_lowercase, k=12))  # un nom d'essai, pas un secret


@pytest.fixture
def balance_alerts(fabrique: Fabrique, settings: Settings) -> Iterator[None]:
    """Les alertes du solde sont uniques pour l'instance : le test part sans, et les efface. Il les efface
    sous le verrou des réglages, qu'il tient jusqu'après le ménage : sinon le test suivant poserait son solde
    pendant que les alertes du précédent sont encore ouvertes."""
    del settings
    fabrique.admin.execute("delete from public.ia_alerte where type = any(%s)", (list(BALANCE),))
    yield
    fabrique.admin.execute("delete from public.ia_alerte where type = any(%s)", (list(BALANCE),))


@pytest.fixture
def tier(fabrique: Fabrique) -> Iterator[str]:
    """Un palier à soi : ses alertes et l'état de ses maillons ne touchent aucun autre banc."""
    name = f"essai_{letters()}"
    yield name
    fabrique.admin.execute(
        "delete from public.ia_alerte where maillon = %s or maillon like %s", (name, f"{name}/%")
    )
    fabrique.admin.execute("delete from public.ia_maillon_etat where maillon like %s", (f"{name}/%",))


@pytest.fixture
def task(fabrique: Fabrique) -> Iterator[str]:
    name = f"essai_{letters()}"
    yield name
    fabrique.admin.execute("delete from public.ia_appel where tache = %s", (name,))
    fabrique.admin.execute("delete from public.ia_alerte where tache = %s", (name,))


def open_alerts(fabrique: Fabrique) -> set[tuple[object, ...]]:
    return set(
        fabrique.admin.execute(
            "select type, maillon, tache from public.ia_alerte where resolue_le is null"
        ).fetchall()
    )


def opened(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [str(record.ia_alert) for record in caplog.records if hasattr(record, "ia_alert")]


# --- l'ouverture, une seule fois ---------------------------------------------------------------------------


async def test_une_cle_refusee_a_chaque_appel_n_ouvre_qu_une_alerte_et_n_est_journalisee_qu_une_fois(
    base: Base, fabrique: Fabrique, tier: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    refused = Alert(AlertType.FREE_ACCESS_DENIED, tier)

    await alertes.raise_alert(base, refused)
    await alertes.raise_alert(base, refused)

    rows = fabrique.admin.execute(
        "select type, resolue_le from public.ia_alerte where maillon = %s", (tier,)
    ).fetchall()
    assert rows == [("acces_refuse_gratuit", None)]
    assert opened(caplog) == ["acces_refuse_gratuit"]


async def test_vingt_appels_simultanes_n_ouvrent_qu_une_alerte(
    base: Base, fabrique: Fabrique, tier: str
) -> None:
    await asyncio.gather(
        *(alertes.raise_alert(base, Alert(AlertType.PAID_ACCESS_DENIED, tier)) for _ in range(20))
    )

    assert fabrique.admin.execute(
        "select count(*) from public.ia_alerte where maillon = %s", (tier,)
    ).fetchone() == (1,)


async def test_une_alerte_resolue_se_rouvre_au_refus_suivant(
    base: Base, fabrique: Fabrique, tier: str
) -> None:
    await alertes.raise_alert(base, Alert(AlertType.FREE_ACCESS_DENIED, tier))
    fabrique.admin.execute("update public.ia_alerte set resolue_le = depuis where maillon = %s", (tier,))

    await alertes.raise_alert(base, Alert(AlertType.FREE_ACCESS_DENIED, tier))

    assert fabrique.admin.execute(
        "select count(*), count(resolue_le) from public.ia_alerte where maillon = %s", (tier,)
    ).fetchone() == (2, 1)


@pytest.mark.parametrize(
    ("type_", "maillon", "tache"),
    [
        ("acces_refuse_gratuit", None, None),
        ("acces_refuse_gratuit", "groq/qwen/qwen3.8-27b", None),
        ("maillon_retire", "groq", None),
        ("solde_bas", "groq", None),
        ("cout_hors_cible", None, None),
        ("cout_hors_cible", "groq", "aider"),
        ("modele_derive", None, None),
        ("acces_refuse_gratuit", "Léa", None),
    ],
)
def test_une_alerte_ne_porte_que_l_objet_de_son_type(
    fabrique: Fabrique, type_: str, maillon: str | None, tache: str | None
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        fabrique.admin.execute(
            "insert into public.ia_alerte (type, maillon, tache, depuis) values (%s, %s, %s, now())",
            (type_, maillon, tache),
        )


# --- la surveillance du solde ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("solde", "attendue"),
    [
        (3_000_001, set()),
        (3_000_000, {("solde_a_prevoir", None, None)}),
        (1_000_001, {("solde_a_prevoir", None, None)}),
        (1_000_000, {("solde_bas", None, None)}),
        (1, {("solde_bas", None, None)}),
        (0, {("solde_nul", None, None)}),
    ],
)
@pytest.mark.usefixtures("balance_alerts")
async def test_le_solde_declare_ouvre_l_alerte_de_son_niveau(
    base: Base,
    fabrique: Fabrique,
    settings: Settings,
    task: str,
    solde: int,
    attendue: set[tuple[object, ...]],
) -> None:
    settings.set("ia_solde_prepaye_microusd", {"amount": solde})

    await alertes.watch(base, task)

    assert {alerte for alerte in open_alerts(fabrique) if alerte[0] in BALANCE} == attendue


@pytest.mark.usefixtures("balance_alerts")
async def test_le_solde_qui_baisse_resout_le_niveau_d_avant_et_ne_journalise_que_le_nouveau(
    base: Base, fabrique: Fabrique, settings: Settings, task: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    settings.set("ia_solde_prepaye_microusd", {"amount": 2_500_000})
    await alertes.watch(base, task)
    await alertes.watch(base, task)
    settings.set("ia_solde_prepaye_microusd", {"amount": 900_000})

    await alertes.watch(base, task)

    assert {alerte for alerte in open_alerts(fabrique) if alerte[0] in BALANCE} == {("solde_bas", None, None)}
    assert opened(caplog) == ["solde_a_prevoir", "solde_bas"]


# --- la surveillance du coût d'une tâche -------------------------------------------------------------------


async def calls(base: Base, task: str, count: int, cost: int, target: int = 100) -> None:
    for _ in range(count):
        await trace.record(
            base,
            CallTrace(
                person_id=None,
                turn_id=uuid4(),
                graph="essai",
                node="repondre",
                task=task,
                requested_link="groq/qwen/qwen3.8-27b",
                served_link="groq/qwen/qwen3.8-27b",
                provider="groq",
                mode=Mode.NORMAL,
                cached=False,
                attempts=1,
                fallback_reason=None,
                usage=Usage(input_tokens=10, output_tokens=10),
                reserved_microusd=1_000,
                cost_microusd=cost,
                target_cost_microusd=target,
                duration_ms=100,
                outcome="ok",
            ),
        )


@pytest.mark.usefixtures("settings")  # la surveillance juge aussi le solde de l'instance
async def test_vingt_appels_au_dela_de_1_3_fois_le_vise_ouvrent_l_alerte_de_cout(
    base: Base, fabrique: Fabrique, task: str
) -> None:
    await calls(base, task, 19, cost=131)
    await alertes.watch(base, task)
    assert ("cout_hors_cible", None, task) not in open_alerts(fabrique)

    await calls(base, task, 1, cost=131)
    await alertes.watch(base, task)

    assert ("cout_hors_cible", None, task) in open_alerts(fabrique)


@pytest.mark.usefixtures("settings")  # la surveillance juge aussi le solde de l'instance
async def test_un_cout_moyen_de_1_3_fois_le_vise_n_ouvre_rien(
    base: Base, fabrique: Fabrique, task: str
) -> None:
    await calls(base, task, 20, cost=130)

    await alertes.watch(base, task)

    assert ("cout_hors_cible", None, task) not in open_alerts(fabrique)


@pytest.mark.usefixtures("settings")  # la surveillance juge aussi le solde de l'instance
async def test_le_cout_revenu_sous_le_seuil_resout_l_alerte(
    base: Base, fabrique: Fabrique, task: str
) -> None:
    await calls(base, task, 20, cost=200)
    await alertes.watch(base, task)

    await calls(base, task, 20, cost=100)
    await alertes.watch(base, task)

    assert fabrique.admin.execute(
        "select count(*) filter (where resolue_le is null), count(*) from public.ia_alerte where tache = %s",
        (task,),
    ).fetchone() == (0, 1)


# --- le 402, puis la recharge ------------------------------------------------------------------------------


def config_paid_only(link: str) -> LlmConfig:
    """Le catalogue livré, `resumer` servi par le seul maillon payant d'essai."""
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    model = link.split("/", 1)[1]
    data["models"][model] = {"capabilities": ["tools", "json"], "status": "ga"}
    data["links"][link] = {"prices": {"input": 1, "cached_input": 1, "output": 1}}
    admission = {"report": "0" * 64, "level": "equivalent", "date": "2026-11-20"}
    data["chains"] = {
        name: [{**entry, "admission": admission} for entry in chain] for name, chain in data["chains"].items()
    }
    for entry in data["chains"]["parler"]:
        entry["voice"] = "Kore"  # admis, un maillon qui parle exige sa voix écrite
    data["chains"]["resumer"] = [{"link": link, "admission": admission}]
    return LlmConfig.model_validate(data)


@pytest.mark.usefixtures("balance_alerts")
async def test_un_402_ouvre_solde_nul_et_la_recharge_rouvre_le_payant_et_resout_l_alerte(
    base: Base, fabrique: Fabrique, settings: Settings, task: str
) -> None:
    link = f"gemini_payant/essai-{uuid4().hex[:12]}"
    person = fabrique.personne(fabrique.foyer())
    router = Router(
        config_paid_only(link),
        {ProviderTier.GEMINI_PAID: SimulatedModel({link: [NoBalanceError()]})},
        DatabaseStore(base),
    )
    request = Request(
        graph="essai",
        node="resumer",
        task="resumer",
        household_id=person.foyer_id,
        person_id=person.id,
        turn_id=uuid4(),
        system="Résume.",
        messages=(Message(Role.USER, (Text("Trois poireaux."),)),),
        member_names=("Sam",),
    )
    try:
        assert isinstance(await router.complete(request), Unavailable)
        assert ("solde_nul", None, None) in open_alerts(fabrique)
        refused = await quota.reserve(base, person.foyer_id, person.id, 1_000)
        assert isinstance(refused, Refused)
        assert refused.cause == RefusalCause.BALANCE

        assert ia_recharge.main(["--montant-usd", "20", "--applique"], OWNER, lambda _: None) == 0

        assert settings.amount("ia_solde_prepaye_microusd") == 20_000_000
        assert not {alerte for alerte in open_alerts(fabrique) if alerte[0] in BALANCE}
        granted = await quota.reserve(base, person.foyer_id, person.id, 1_000)
        assert isinstance(granted, Granted)
        assert granted.reservation_id is not None
        await quota.settle(base, granted.reservation_id, 0)
    finally:
        fabrique.admin.execute("delete from public.ia_appel where graphe = 'essai' and tache = 'resumer'")
        for table in ("ia_maillon_reservation", "ia_maillon_conso", "ia_maillon_etat"):
            fabrique.admin.execute(f"delete from public.{table} where maillon = %s", (link,))  # noqa: S608


# --- les gestes du propriétaire ----------------------------------------------------------------------------


@pytest.mark.usefixtures("balance_alerts")
def test_la_recharge_a_blanc_ne_change_rien_et_dit_ce_qu_elle_ferait(
    fabrique: Fabrique, settings: Settings
) -> None:
    settings.set("ia_solde_prepaye_microusd", {"amount": 500_000})
    fabrique.admin.execute("select private.ia_solde_evalue()")
    said: list[str] = []

    assert ia_recharge.main(["--montant-usd", "25.50"], OWNER, said.append) == 0

    assert settings.amount("ia_solde_prepaye_microusd") == 500_000
    assert ("solde_bas", None, None) in open_alerts(fabrique)
    assert any("0.50 $" in line and "25.50 $" in line for line in said)
    assert not any("postgres:" in line for line in said)


@pytest.mark.parametrize("montant", ["-1", "0.0000001", "abc", "100001"])
def test_la_recharge_refuse_un_montant_invalide(montant: str, settings: Settings) -> None:
    before = settings.amount("ia_solde_prepaye_microusd")

    with pytest.raises(SystemExit) as sortie:
        ia_recharge.main(["--montant-usd", montant, "--applique"], OWNER, lambda _: None)

    assert sortie.value.code == 2
    assert settings.amount("ia_solde_prepaye_microusd") == before


def test_un_geste_sans_base_designee_ne_fait_rien() -> None:
    said: list[str] = []

    assert ia_recharge.main(["--montant-usd", "10", "--applique"], {}, said.append) == 2
    assert (
        ia_recharge.main(
            ["--montant-usd", "10"], {"POPOTE_ADMIN_DSN": "postgresql://x:secret@127.0.0.1:1/x"}, said.append
        )
        == 2
    )
    assert not any("secret" in line for line in said)


def retire(fabrique: Fabrique, link: str, state: str = "retire", motif: str = "acces_refuse") -> None:
    """Un maillon épuisé l'est jusqu'à demain ; un maillon retiré, jusqu'au geste du propriétaire."""
    fabrique.admin.execute(
        "insert into public.ia_maillon_etat (maillon, etat, jusqu_a, depuis, motif)"
        " values (%(link)s, %(state)s, case when %(state)s = 'epuise' then now() + interval '1 day' end,"
        " now(), %(motif)s)",
        {"link": link, "state": state, "motif": motif},
    )


def test_remettre_un_maillon_retire_le_remet_a_ok_et_resout_ses_alertes(
    fabrique: Fabrique, tier: str
) -> None:
    link = f"{tier}/modele-a"
    retire(fabrique, link)
    fabrique.admin.execute("select private.ia_alerte_leve('acces_refuse_payant', %s, null)", (tier,))
    fabrique.admin.execute("select private.ia_alerte_leve('maillon_retire', %s, null)", (link,))

    assert ia_remet_le_maillon.main([link, "--applique"], OWNER, lambda _: None) == 0

    assert fabrique.admin.execute(
        "select etat from public.ia_maillon_etat where maillon = %s", (link,)
    ).fetchone() == ("ok",)
    assert not {alerte for alerte in open_alerts(fabrique) if alerte[1] in (tier, link)}


def test_l_alerte_de_la_cle_reste_tant_qu_un_maillon_est_retire(fabrique: Fabrique, tier: str) -> None:
    retire(fabrique, f"{tier}/modele-a")
    retire(fabrique, f"{tier}/modele-b")
    fabrique.admin.execute("select private.ia_alerte_leve('acces_refuse_gratuit', %s, null)", (tier,))

    assert ia_remet_le_maillon.main([f"{tier}/modele-a", "--applique"], OWNER, lambda _: None) == 0

    assert ("acces_refuse_gratuit", tier, None) in open_alerts(fabrique)


def test_un_modele_retire_du_palier_ne_garde_pas_l_alerte_de_la_cle(fabrique: Fabrique, tier: str) -> None:
    retire(fabrique, f"{tier}/modele-a")
    retire(fabrique, f"{tier}/modele-b", motif="modele_retire")
    fabrique.admin.execute("select private.ia_alerte_leve('acces_refuse_gratuit', %s, null)", (tier,))
    fabrique.admin.execute("select private.ia_alerte_leve('maillon_retire', %s, null)", (f"{tier}/modele-b",))

    assert ia_remet_le_maillon.main([f"{tier}/modele-a", "--applique"], OWNER, lambda _: None) == 0

    assert {alerte for alerte in open_alerts(fabrique) if alerte[1] in (tier, f"{tier}/modele-b")} == {
        ("maillon_retire", f"{tier}/modele-b", None)
    }


def test_un_maillon_epuise_se_remet_aussi(fabrique: Fabrique, tier: str) -> None:
    link = f"{tier}/modele-a"
    retire(fabrique, link, "epuise")

    assert ia_remet_le_maillon.main([link, "--applique"], OWNER, lambda _: None) == 0

    assert fabrique.admin.execute(
        "select etat from public.ia_maillon_etat where maillon = %s", (link,)
    ).fetchone() == ("ok",)


def test_remettre_a_blanc_ne_change_rien(fabrique: Fabrique, tier: str) -> None:
    link = f"{tier}/modele-a"
    retire(fabrique, link)
    said: list[str] = []

    assert ia_remet_le_maillon.main([link], OWNER, said.append) == 0

    assert fabrique.admin.execute(
        "select etat from public.ia_maillon_etat where maillon = %s", (link,)
    ).fetchone() == ("retire",)
    assert any("retire" in line for line in said)


def test_un_maillon_qui_n_est_ni_retire_ni_epuise_n_a_rien_a_remettre(tier: str) -> None:
    said: list[str] = []

    assert ia_remet_le_maillon.main([f"{tier}/modele-a", "--applique"], OWNER, said.append) == 1


@pytest.fixture
def dated_lines(fabrique: Fabrique) -> Iterator[None]:
    keys = [str(line) for line in DatedSetting]
    saved = fabrique.admin.execute(
        "select key, value from public.instance_setting where key = any(%s)", (keys,)
    ).fetchall()
    yield
    fabrique.admin.execute("delete from public.instance_setting where key = any(%s)", (keys,))
    for key, value in saved:
        fabrique.admin.execute(
            "insert into public.instance_setting (key, value) values (%s, %s)", (key, json.dumps(value))
        )


def dated(fabrique: Fabrique, line: DatedSetting) -> object:
    row = fabrique.admin.execute(
        "select value from public.instance_setting where key = %s", (line,)
    ).fetchone()
    return None if row is None else row[0]


@pytest.mark.usefixtures("dated_lines")
def test_poser_une_acceptation_ecrit_sa_date(fabrique: Fabrique) -> None:
    fabrique.admin.execute(
        "delete from public.instance_setting where key = %s", (DatedSetting.GROQ_ZERO_RETENTION,)
    )
    argv = ["--ligne", DatedSetting.GROQ_ZERO_RETENTION, "--date", "2026-11-14"]

    assert ia_pose_les_acceptations.main(argv, OWNER, lambda _: None) == 0
    assert dated(fabrique, DatedSetting.GROQ_ZERO_RETENTION) is None

    assert ia_pose_les_acceptations.main([*argv, "--applique"], OWNER, lambda _: None) == 0
    assert dated(fabrique, DatedSetting.GROQ_ZERO_RETENTION) == {"date": "2026-11-14"}


@pytest.mark.parametrize(
    "argv",
    [
        ["--ligne", "ia_solde_prepaye_microusd", "--date", "2026-11-14", "--applique"],
        ["--ligne", DatedSetting.BANK_IMPACT_ASSESSMENT, "--date", "14/11/2026", "--applique"],
    ],
)
@pytest.mark.usefixtures("dated_lines")
def test_une_acceptation_ne_pose_qu_une_ligne_datee_connue_a_une_date_valide(
    fabrique: Fabrique, argv: list[str]
) -> None:
    before = dated(fabrique, DatedSetting.BANK_IMPACT_ASSESSMENT)

    with pytest.raises(SystemExit) as sortie:
        ia_pose_les_acceptations.main(argv, OWNER, lambda _: None)

    assert sortie.value.code == 2
    assert dated(fabrique, DatedSetting.BANK_IMPACT_ASSESSMENT) == before
