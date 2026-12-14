#!/usr/bin/env python3
"""Le rapport de la semaine de l'assistant (plan des évaluations de l'IA, § 5.2, I14c).

Lit la semaine finie (du lundi 6 h au lundi 6 h, heure de Paris, les fenêtres des plafonds) dans le suivi en
ligne : coût par tâche et par maillon, modes réduit et repos, échecs, chiffres retirés faute de source,
premier mot par maillon, « Ce n'est pas ça » par nœud, réponses au modèle fort, alertes ouvertes. Il en tire
trois alertes : coût projeté au-delà d'un plafond, fort au-delà de 1,3 fois sa part visée, « Ce n'est pas ça »
au-delà de 5 % sur un nœud.

Usage, chaque lundi après 6 h (heure de Paris) :
    POPOTE_ADMIN_DSN=... uv run python ops/ia_rapport_hebdo.py [--semaine AAAA-MM-JJ] \\
        [--wake-url https://<essai>/api/readyz] [--applique --report-dir DOSSIER]

À blanc par défaut : le rapport s'affiche, rien n'est écrit. `--applique` l'écrit dans
`DOSSIER/ia-semaine-<lundi>.md`, ouvre ou résout les trois alertes, et prévient le propriétaire désigné sur
ses appareils ; relancé pour la même semaine, il récrit le rapport sans prévenir deux fois.
`--applique` ne porte que sur la dernière semaine finie : une autre se relit à blanc.
Codes de sortie : 0 fait (ou dit ce qui serait fait), 2 erreur d'utilisation, de la base ou du dossier (rien
n'est écrit).
"""

import argparse
import asyncio
import os
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

import httpx
import psycopg
from _geste import Say, dry_run, run
from ia_mesure_latence import WakeFailed, wake_ms
from psycopg.rows import TupleRow, class_row

from popote_api.ia.llm_config import LlmConfig, PresetName, load_llm_config, model_id_of
from popote_api.push.types import DEFINITIONS, TypeDePush

PARIS: Final = ZoneInfo("Europe/Paris")
DAY_STARTS_AT: Final = time(6)
MICRODOLLARS_PER_DOLLAR: Final = 1_000_000
ANSWER_TASKS: Final = ("repondre_directe", "repondre_outils")
# Le routeur (plan socle 0.5 IA, § 8) : le fort sert 5 % des réponses ; l'alerte s'ouvre à 1,3 fois.
STRONG_ALERT_PERMILLE: Final = 65
FEEDBACK_ALERT_PERCENT: Final = 5
# En deçà, une part ne dit rien : une réponse de plus la ferait basculer.
MINIMUM_SAMPLE: Final = 10
PROJECTION_DAYS: Final = 30
WEEK_DAYS: Final = 7
REPORT: Final = TypeDePush.IA_RAPPORT

Connection = psycopg.Connection[TupleRow]


@dataclass(frozen=True)
class TaskCost:
    task: str
    calls: int
    cost_microusd: int
    target_microusd: int


@dataclass(frozen=True)
class LinkCost:
    link: str
    calls: int
    cost_microusd: int


@dataclass(frozen=True)
class Failure:
    task: str
    outcome: str
    calls: int


@dataclass(frozen=True)
class FirstWord:
    link: str
    answers: int
    p50_ms: int
    p95_ms: int


@dataclass(frozen=True)
class NodeFeedback:
    node: str
    turns: int
    feedback: int


@dataclass(frozen=True)
class OpenAlert:
    type: str
    subject: str | None
    since: datetime


@dataclass(frozen=True)
class Week:
    monday: date
    start: datetime
    end: datetime
    tasks: tuple[TaskCost, ...]
    links: tuple[LinkCost, ...]
    calls: int
    reduced: int
    rest: int
    failures: tuple[Failure, ...]
    withdrawn_figures: int
    first_words: tuple[FirstWord, ...]
    nodes: tuple[NodeFeedback, ...]
    # Les tours servis par une tâche de réponse, et ceux où le fort a répondu.
    answers: int
    strong_answers: int
    strong_model: str
    # `None` : aucun taux de change valable à la fin de la semaine, le plafond en euros ne se convertit pas.
    global_cap_microusd: int | None
    households_over_cap: int
    open_alerts: tuple[OpenAlert, ...]

    @property
    def cost_microusd(self) -> int:
        return sum(task.cost_microusd for task in self.tasks)


@dataclass(frozen=True)
class Alerts:
    projected_over_cap: bool
    strong_over_target: bool
    nodes: tuple[str, ...]


def week_bounds(monday: date) -> tuple[datetime, datetime]:
    if monday.weekday() != 0:
        msg = f"le {monday:%d/%m/%Y} n'est pas un lundi"
        raise ValueError(msg)
    start = datetime.combine(monday, DAY_STARTS_AT, tzinfo=PARIS)
    end = datetime.combine(monday + timedelta(days=WEEK_DAYS), DAY_STARTS_AT, tzinfo=PARIS)
    return start.astimezone(UTC), end.astimezone(UTC)


def last_full_week(now: datetime) -> date:
    local = now.astimezone(PARIS)
    monday = local.date() - timedelta(days=local.weekday())
    if local < datetime.combine(monday, DAY_STARTS_AT, tzinfo=PARIS):
        monday -= timedelta(days=WEEK_DAYS)
    return monday - timedelta(days=WEEK_DAYS)


def strong_model(config: LlmConfig) -> str:
    first = config.presets[PresetName.QUALITY].tasks["repondre_outils"].first
    if first is None:
        msg = "le réglage qualite ne nomme aucun modèle pour repondre_outils"
        raise ValueError(msg)
    return model_id_of(first)


def alerts_of(week: Week) -> Alerts:
    global_over = (
        week.global_cap_microusd is not None
        and week.cost_microusd * PROJECTION_DAYS > week.global_cap_microusd * WEEK_DAYS
    )
    return Alerts(
        projected_over_cap=global_over or week.households_over_cap > 0,
        strong_over_target=week.answers >= MINIMUM_SAMPLE
        and week.strong_answers * 1000 > week.answers * STRONG_ALERT_PERMILLE,
        nodes=tuple(
            node.node
            for node in week.nodes
            if node.turns >= MINIMUM_SAMPLE and node.feedback * 100 > node.turns * FEEDBACK_ALERT_PERCENT
        ),
    )


# ── La lecture ────────────────────────────────────────────────────────────────
TASKS = """
select tache as task, count(*) as calls, sum(cout_microusd)::bigint as cost_microusd,
       sum(cout_vise_microusd)::bigint as target_microusd
  from public.ia_appel where cree_le >= %(start)s and cree_le < %(end)s and tentatives > 0
 group by tache order by tache
"""
LINKS = """
select maillon_servi as link, count(*) as calls, sum(cout_microusd)::bigint as cost_microusd
  from public.ia_appel
 where cree_le >= %(start)s and cree_le < %(end)s and tentatives > 0 and maillon_servi is not null
 group by maillon_servi order by maillon_servi
"""
MODES = """
select count(*), count(*) filter (where mode = 'reduced'), count(*) filter (where mode = 'rest')
  from public.ia_appel where cree_le >= %(start)s and cree_le < %(end)s
"""
FAILURES = """
select tache as task, issue as outcome, count(*) as calls from public.ia_appel
 where cree_le >= %(start)s and cree_le < %(end)s and issue <> 'ok'
 group by tache, issue order by count(*) desc, tache, issue
"""
WITHDRAWN = """
select coalesce(sum(chiffres_retires), 0)::bigint from public.ia_trace
 where cree_le >= %(start)s and cree_le < %(end)s
"""
# Le maillon d'une étape est celui du dernier appel servi de son nœud dans le tour ; les centiles sont ceux du
# rang le plus proche, comme `ops/ia_mesure_latence.py`.
FIRST_WORDS = """
select a.maillon_servi as link, count(*) as answers,
       percentile_disc(0.5) within group (order by t.premier_mot_ms) as p50_ms,
       percentile_disc(0.95) within group (order by t.premier_mot_ms) as p95_ms
  from public.ia_trace t
  cross join lateral (select a.maillon_servi from public.ia_appel a
                       where a.tour_id = t.tour_id and a.graphe = t.graphe and a.noeud = t.noeud
                         and a.maillon_servi is not null
                       order by a.cree_le desc limit 1) a
 where t.cree_le >= %(start)s and t.cree_le < %(end)s and t.premier_mot_ms is not null
 group by a.maillon_servi order by a.maillon_servi
"""
NODES = """
with turns as (select noeud, count(distinct tour_id) as turns from public.ia_trace
                where cree_le >= %(start)s and cree_le < %(end)s group by noeud),
     feedback as (select noeud, count(*) as feedback from public.ia_retour
                   where cree_le >= %(start)s and cree_le < %(end)s and noeud is not null group by noeud)
select noeud as node, coalesce(turns, 0) as turns, coalesce(feedback, 0) as feedback
  from turns full join feedback using (noeud) order by noeud
"""
# Un appel sans tour (hors d'un fil) compte pour une réponse.
ANSWERS = """
select count(distinct coalesce(tour_id, id)),
       count(distinct coalesce(tour_id, id)) filter (where maillon_servi = any(%(strong)s))
  from public.ia_appel
 where cree_le >= %(start)s and cree_le < %(end)s and tache = any(%(tasks)s) and maillon_servi is not null
"""
# Les plafonds en euros, convertis au taux valable à la fin de la semaine, comme `private.ia_etat` (0323) ;
# sans taux, aucune ligne.
GLOBAL_CAP = """
select pg_catalog.floor(coalesce((select (s.value ->> 'amount')::numeric from public.instance_setting s
                                   where s.key = 'llm_global_monthly_cap_eur'), 0)
                        * t.usd_par_eur * 1000000)::bigint
  from private.ia_taux_courant(%(end)s) t
"""
HOUSEHOLDS_OVER_CAP = """
select count(*)
  from (select p.household_id, sum(a.cout_microusd) as cost from public.ia_appel a
          join public.user_profile p on p.id = a.person_id
         where a.cree_le >= %(start)s and a.cree_le < %(end)s and a.tentatives > 0 group by p.household_id) c
  join public.household h on h.id = c.household_id
  cross join private.ia_taux_courant(%(end)s) t
 where c.cost * %(projection)s > %(week)s * pg_catalog.floor(
         least(h.llm_monthly_cap_eur, (select (s.value ->> 'amount')::numeric from public.instance_setting s
                                        where s.key = 'ia_plafond_foyer_max_eur'))
         * t.usd_par_eur * 1000000)
"""
OPEN_ALERTS = """
select type, coalesce(maillon, tache, noeud) as subject, depuis as since from public.ia_alerte
 where resolue_le is null order by depuis, type
"""
RAISE_ALERTS = "select ouverte, objet from private.ia_alertes_de_la_semaine(%s, %s, %s) order by 1, 2"
OWNER = "select person_id from private.proprietaire"
NOTIFY = "select private.met_en_file_push(%s, %s, %s, now(), %s)"


def read_open_alerts(connection: Connection) -> tuple[OpenAlert, ...]:
    return tuple(connection.cursor(row_factory=class_row(OpenAlert)).execute(OPEN_ALERTS))


def read_week(connection: Connection, monday: date, config: LlmConfig) -> Week:
    start, end = week_bounds(monday)
    strong = strong_model(config)
    window: dict[str, object] = {
        "start": start,
        "end": end,
        "strong": [link for link in config.links if model_id_of(link) == strong],
        "tasks": list(ANSWER_TASKS),
        "projection": PROJECTION_DAYS,
        "week": WEEK_DAYS,
    }

    def rows[Row](row: type[Row], query: str) -> tuple[Row, ...]:
        return tuple(connection.cursor(row_factory=class_row(row)).execute(query, window))

    def totals(query: str) -> TupleRow:
        # Une agrégation sans `group by` rend toujours une ligne.
        return connection.execute(query, window).fetchall()[0]

    calls, reduced, rest = totals(MODES)
    answers, strong_answers = totals(ANSWERS)
    global_cap = connection.execute(GLOBAL_CAP, window).fetchone()
    return Week(
        monday=monday,
        start=start,
        end=end,
        tasks=rows(TaskCost, TASKS),
        links=rows(LinkCost, LINKS),
        calls=calls,
        reduced=reduced,
        rest=rest,
        failures=rows(Failure, FAILURES),
        withdrawn_figures=totals(WITHDRAWN)[0],
        first_words=rows(FirstWord, FIRST_WORDS),
        nodes=rows(NodeFeedback, NODES),
        answers=answers,
        strong_answers=strong_answers,
        strong_model=strong,
        global_cap_microusd=None if global_cap is None else global_cap[0],
        households_over_cap=totals(HOUSEHOLDS_OVER_CAP)[0],
        open_alerts=read_open_alerts(connection),
    )


# ── Le rapport ────────────────────────────────────────────────────────────────
def _dollars(microusd: int) -> str:
    return f"{microusd / MICRODOLLARS_PER_DOLLAR:.4f} $".replace(".", ",")


def _milliseconds(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _percent(part: int, whole: int) -> str:
    return f"{part / whole * 100:.1f} %".replace(".", ",")


def _ratio(cost: int, target: int) -> str:
    return f"{cost / target:.2f}".replace(".", ",") if target else "—"


def _table(header: str, rows: Sequence[str], empty: str) -> list[str]:
    if not rows:
        return [empty]
    return [header, "|" + "---|" * header.count(" | ") + "---|", *rows]


def _alert_lines(alerts: Alerts) -> list[str]:
    lines = []
    if alerts.projected_over_cap:
        lines.append("- Coût projeté sur 30 jours au-delà d'un plafond du mois.")
    if alerts.strong_over_target:
        lines.append("- Le modèle fort au-delà de 1,3 fois sa part visée des réponses.")
    if alerts.nodes:
        lines.append(
            f"- « Ce n'est pas ça » au-delà de 5 % : {', '.join(f'`{node}`' for node in alerts.nodes)}."
        )
    return lines or ["Aucune."]


def _cost(week: Week) -> list[str]:
    projected = week.cost_microusd * PROJECTION_DAYS // WEEK_DAYS
    cap = (
        "aucun taux de change valable, le plafond en euros n'est pas comparé"
        if week.global_cap_microusd is None
        else f"plafond global du mois : {_dollars(week.global_cap_microusd)}"
    )
    return [
        "## Coût",
        "",
        *_table(
            "| Tâche | Appels | Coût | Coût visé | Rapport |",
            [
                f"| {task.task} | {task.calls} | {_dollars(task.cost_microusd)} "
                f"| {_dollars(task.target_microusd)} | {_ratio(task.cost_microusd, task.target_microusd)} |"
                for task in week.tasks
            ],
            "Aucun appel au modèle cette semaine.",
        ),
        "",
        *_table(
            "| Maillon | Appels | Coût |",
            [f"| {link.link} | {link.calls} | {_dollars(link.cost_microusd)} |" for link in week.links],
            "Aucun maillon servi.",
        ),
        "",
        f"Semaine : {_dollars(week.cost_microusd)} ; projeté sur 30 jours : {_dollars(projected)} ; {cap}.",
        f"Foyers dont la semaine, projetée sur 30 jours, dépasse le plafond : {week.households_over_cap}.",
    ]


def _strong(week: Week) -> str:
    noun = "réponse" if week.strong_answers < 2 else "réponses"
    said = f"`{week.strong_model}` : {week.strong_answers} {noun} sur {week.answers}"
    if not week.answers:
        return said + "."
    return (
        f"{said} ({_percent(week.strong_answers, week.answers)}) ; part visée 5 %, alerte au-delà de 6,5 %."
    )


def markdown(week: Week, alerts: Alerts, *, wake: str) -> str:
    end = week.monday + timedelta(days=WEEK_DAYS)
    modes = (
        f"Sur {week.calls} appels : mode réduit {week.reduced} ({_percent(week.reduced, week.calls)}), "
        f"repos {week.rest} ({_percent(week.rest, week.calls)})."
        if week.calls
        else "Aucun appel cette semaine."
    )
    return "\n".join(
        [
            f"# L'assistant, semaine du {week.monday:%d/%m/%Y}",
            "",
            f"Du lundi {week.monday:%d/%m/%Y} 6 h au lundi {end:%d/%m/%Y} 6 h, heure de Paris "
            "(`ops/ia_rapport_hebdo.py`). Montants en dollars, aux prix des fournisseurs.",
            "",
            "## Alertes de la semaine",
            "",
            *_alert_lines(alerts),
            "",
            *_cost(week),
            "",
            "## Modes",
            "",
            modes,
            "",
            "## Échecs",
            "",
            *_table(
                "| Tâche | Issue | Appels |",
                [f"| {failure.task} | {failure.outcome} | {failure.calls} |" for failure in week.failures],
                "Aucun.",
            ),
            "",
            f"Chiffres sans source retirés : {week.withdrawn_figures}.",
            "",
            "## Premier mot",
            "",
            *_table(
                "| Maillon | Réponses | p50 (ms) | p95 (ms) |",
                [
                    f"| {word.link} | {word.answers} | {_milliseconds(word.p50_ms)} "
                    f"| {_milliseconds(word.p95_ms)} |"
                    for word in week.first_words
                ],
                "Aucune réponse mesurée.",
            ),
            "",
            "## « Ce n'est pas ça »",
            "",
            *_table(
                "| Nœud | Tours | Retours | Part |",
                [
                    f"| {node.node} | {node.turns} | {node.feedback} "
                    f"| {_percent(node.feedback, node.turns) if node.turns else '—'} |"
                    for node in week.nodes
                ],
                "Aucun tour.",
            ),
            "",
            "## Réponses au fort",
            "",
            _strong(week),
            "",
            "## Banque",
            "",
            "Non mesurée : la mesure du rapprochement (K9, `ops/ia_banque_mesure.py`) n'existe pas encore.",
            "",
            "## Réveil du conteneur",
            "",
            f"Réveil du conteneur : {wake}.",
            "",
            "## Alertes ouvertes",
            "",
            *_table(
                "| Type | Objet | Depuis |",
                [
                    f"| {alert.type} | {alert.subject or '—'} "
                    f"| {alert.since.astimezone(PARIS):%d/%m/%Y %H:%M} |"
                    for alert in week.open_alerts
                ],
                "Aucune.",
            ),
            "",
        ]
    )


# ── Le geste ──────────────────────────────────────────────────────────────────
def _monday(text: str) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"« {text} » n'est pas une date AAAA-MM-JJ") from None
    if day.weekday() != 0:
        raise argparse.ArgumentTypeError(f"le {day:%d/%m/%Y} n'est pas un lundi")
    return day


def _wake(url: str | None) -> str:
    if url is None:
        return "non mesuré"
    try:
        return f"{_milliseconds(round(asyncio.run(wake_ms(url))))} ms"
    except (WakeFailed, httpx.HTTPError) as error:
        return f"manqué ({type(error).__name__})"


def _write(directory: Path, name: str, text: str) -> Path:
    """Le rapport entier ou rien : il s'écrit à côté, puis prend sa place."""
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False
    ) as file:
        file.write(text)
    try:
        return Path(file.name).replace(directory / name)
    except OSError:
        Path(file.name).unlink(missing_ok=True)
        raise


def _notify_owner(connection: Connection, monday: date, say: Say) -> None:
    owner = connection.execute(OWNER).fetchone()
    if owner is None:
        say("Rapport écrit ; aucun propriétaire désigné, personne n'est prévenu.")
        return
    definition = DEFINITIONS[REPORT]
    devices = connection.execute(NOTIFY, (REPORT.value, owner[0], f"ia-rapport:{monday}", definition.ttl_s))
    queued = devices.fetchall()[0][0]
    if queued:
        say(f"Rapport écrit ; le propriétaire est prévenu sur {queued} appareil{'s' if queued > 1 else ''}.")
    else:
        say("Rapport écrit ; aucun appareil à prévenir (aucun abonnement, ou déjà prévenu cette semaine).")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def main(
    argv: Sequence[str], environ: Mapping[str, str], say: Say = print, now: Callable[[], datetime] = _utc_now
) -> int:
    parser = argparse.ArgumentParser(prog="ia_rapport_hebdo.py", description=__doc__.splitlines()[0])
    parser.add_argument("--semaine", type=_monday, help="le lundi de la semaine (la dernière finie sinon)")
    parser.add_argument("--wake-url", help="l'adresse de `readyz` sur l'essai, conteneur arrêté")
    parser.add_argument("--report-dir", type=Path, help="le dossier du rapport, avec --applique")
    parser.add_argument(
        "--applique", action="store_true", help="écrit le rapport, les alertes et la notification"
    )
    arguments = parser.parse_args(argv)
    if arguments.applique and arguments.report_dir is None:
        parser.error("--applique écrit le rapport : --report-dir le place")
    if arguments.report_dir is not None and not arguments.report_dir.is_dir():
        parser.error(f"le dossier {arguments.report_dir} n'existe pas")
    last_week = last_full_week(now())
    # Les alertes disent l'état présent : une semaine plus ancienne en rouvrirait de résolues.
    if arguments.applique and arguments.semaine not in (None, last_week):
        parser.error("--applique porte sur la dernière semaine finie ; une autre se relit à blanc")
    monday: date = arguments.semaine or last_week
    config = load_llm_config()
    wake = _wake(arguments.wake_url)

    def report(connection: Connection) -> int:
        week = read_week(connection, monday, config)
        alerts = alerts_of(week)
        if not arguments.applique:
            say(markdown(week, alerts, wake=wake))
            dry_run(say)
            return 0
        opened = connection.execute(
            RAISE_ALERTS, (alerts.projected_over_cap, alerts.strong_over_target, list(alerts.nodes))
        ).fetchall()
        for kind, subject in opened:
            say(f"Alerte ouverte : {kind}{f' ({subject})' if subject else ''}.")
        text = markdown(replace(week, open_alerts=read_open_alerts(connection)), alerts, wake=wake)
        try:
            path = _write(arguments.report_dir, f"ia-semaine-{monday}.md", text)
        except OSError as error:
            connection.rollback()
            say(f"Le rapport ne s'écrit pas ({error.strerror}) : rien n'est écrit.")
            return 2
        say(str(path))
        _notify_owner(connection, monday, say)
        return 0

    return run(environ, say, report)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
