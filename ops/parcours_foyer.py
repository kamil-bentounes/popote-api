#!/usr/bin/env python3
"""Rejoue sur l'essai, en HTTPS et à travers le relais, la vie d'un foyer de deux (plan 0.4ter, F11).

Ce que le script fait, et vérifie lui-même (sortie 1 au premier écart) :
1. un hôte fictif, « Sam », son foyer et sa session sont posés en base ; Sam invite « Léa » : un vrai mail
   HTML part vers la boîte de Kamil, qui colle le lien ; Léa accepte et lit le foyer de deux (`--mesures`
   lectures, mesurées) ;
2. Léa quitte le foyer avec la preuve fraîche de son acceptation : l'avis de départ part vers Sam (lui aussi
   dans la boîte de Kamil) ; elle lit `/me` sans foyer et sa copie de départ ;
3. l'horloge de son départ est avancée de 24 jours en base (le seul geste d'horloge), puis la tâche
   quotidienne est appelée par sa planification (`public.appelle_les_departs()`, la commande du job
   `departs-quotidiens` : `pg_net`, l'adresse et le secret du coffre, la signature) : la route répond 200,
   un rappel part ; la course s'arrête avant si la passe traiterait aussi le départ d'une autre personne ;
4. Sam la réinvite (deuxième lien à coller) ; elle accepte avec sa session : son effacement est annulé ;
5. Sam la retire : ses sessions tombent, le mail du retrait part ;
6. avec une session neuve, Léa ne lit plus rien du foyer (`403 aucun_foyer`) ;
7. Sam, seul, supprime son compte : le foyer part avec lui, le compte de Léa reste ;
8. aucun événement de sécurité de la course ne porte une adresse, une IP en clair ou un prénom ;
9. le p95 de chaque route mesurée contre la cible du plan (§ « Cibles non fonctionnelles »), avec un verdict
   à partir de 20 mesures ;
10. à la fin, même après un échec (`--echec-provoque` en fait un exprès), aucun compte, foyer, lien,
    départ, copie de données, mail en file ni session de la course ne reste : le balayage passe aussi en
    début de course.
Les preuves de Sam (le retrait, la suppression) sont posées en base comme sa session : la preuve par code est
prouvée sur l'essai par `parcours_sans_mot_de_passe.py`. Chaque mail de la file doit être remis (état `sent`,
paramètres effacés) dans la minute.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a     # lu sans rien afficher
    uv run python ops/parcours_foyer.py --a-blanc                  # lectures seules
    uv run python ops/parcours_foyer.py --boite prenom@exemple.fr  # la course

Environnement : `ESSAI_DSN` (base de l'essai, administrateur). Le script ne lit aucune autre variable.
Garde-fous : ceux de `parcours_sans_mot_de_passe.py` (API écrite en dur, base de l'essai reconnue par
l'empreinte de sa référence, jamais la prod). Il n'affiche ni adresse, ni lien, ni cookie : des statuts, des
codes d'erreur, des durées et des comptes. Restent à lire par Kamil (le script le rappelle) : les cinq mails
dans sa boîte (deux invitations, l'avis de départ, le rappel, le retrait), leur état dans la console TEM, et
les journaux du conteneur sur la plage de la course.
Codes de sortie : 0 preuve complète (ou à blanc réussi), 1 écart ou reste après la course, 2 refus d'un
garde-fou ou accès impossible.
"""

import argparse
import asyncio
import base64
import hashlib
import os
import secrets
import sys
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

import httpx
import psycopg
from parcours_sans_mot_de_passe import (
    BOITE,
    DELAI_DE_CONNEXION_S,
    ECHANTILLON_MIN,
    ESSAI,
    IP_EN_CLAIR,
    Cible,
    Course,
    Ecart,
    Refus,
    attendu,
    bilan,
    jeton_du_lien,
    verifie_la_base,
    verifie_le_cookie,
)
from psycopg.types.json import Jsonb
from traite_les_departs import lit_le_bilan

MARK: Final = "preuve-f11"
SWEPT_ADDRESSES: Final = f"%+{MARK}-%@%"
SWEPT_HOUSEHOLDS: Final = f"{MARK}-%"
TARGETS_MS: Final = {"lecture du foyer": 150, "invitation": 250, "départ": 1000, "retrait": 1000}
PASS_TARGET_S: Final = 20
PASS_WAIT_S: Final = 90
MAIL_WAIT_S: Final = 60
REMINDER_ADVANCE_DAYS: Final = 24
FIRST_NAMES: Final = ("Léa", "Sam")

Say = Callable[[str], None]
Ask = Callable[[str], str]


@dataclass(frozen=True, slots=True)
class Addresses:
    host: str = field(repr=False)
    guest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class DeparturesPass:
    numbers: dict[str, int]
    seconds: float


RunPass = Callable[[], Awaitable[DeparturesPass]]


def addresses(box: str, suffix: str) -> Addresses:
    """Sam et Léa reçoivent dans la boîte de Kamil, sous deux étiquettes que le balayage reconnaît."""
    found = BOITE.fullmatch(box.strip().lower())
    if found is None:
        raise Refus("--boite n'a pas la forme d'une adresse simple (sans « + »).")
    local, domain = found.groups()
    return Addresses(f"{local}+{MARK}-{suffix}-sam@{domain}", f"{local}+{MARK}-{suffix}@{domain}")


def read_pass(outcome: str, status: int | None, content: str) -> dict[str, int]:
    """Les nombres de la passe que la planification a appelée ; un écart si elle n'a pas abouti."""
    if outcome != "appelee":
        raise Ecart(f"La planification n'a pas appelé la route des départs (`{outcome}`).")
    if status is None:
        raise Ecart("La route des départs est restée sans réponse (délai ou erreur réseau de pg_net).")
    if status != 200:
        raise Ecart(f"La route des départs a répondu HTTP {status}.")
    read = lit_le_bilan(content.encode())
    if read is None:
        raise Ecart("La réponse de la route des départs est illisible.")
    return read[0]


def leaks(values: Iterable[tuple[str, str]], words: Sequence[str]) -> list[str]:
    """Le genre de chaque valeur d'événement qui porte une adresse, une IP en clair ou l'un des `words`."""
    folded = [word.casefold() for word in words]
    return [
        kind
        for kind, value in values
        if "@" in value or IP_EN_CLAIR.search(value) or any(word in value.casefold() for word in folded)
    ]


@dataclass(frozen=True, slots=True)
class Host:
    id: UUID
    household: UUID
    token: str = field(repr=False)


class Database:
    """Les gestes en base : Sam, les preuves, l'horloge, les relevés et le balayage. Rien n'y est affiché."""

    def __init__(self, connection: psycopg.Connection[tuple[Any, ...]]) -> None:
        self.connection = connection

    def rows(
        self, query: LiteralString, parameters: Sequence[object] | Mapping[str, object] = ()
    ) -> list[tuple[Any, ...]]:
        return self.connection.execute(query, parameters).fetchall()

    def exists(self, query: LiteralString, *parameters: object) -> bool:
        ((found,),) = self.rows(query, parameters)
        return bool(found)

    def now(self) -> datetime:
        ((instant,),) = self.rows("select clock_timestamp()")
        moment: datetime = instant
        return moment

    def create_host(self, suffix: str, address: str) -> Host:
        """Un compte, un foyer à son nom et une session à preuve fraîche, en une transaction. Les jetons vides
        (et non nuls) laissent Auth lire puis supprimer le compte quand Sam le supprime par l'API."""
        host, household = uuid4(), uuid4()
        with self.connection.transaction():
            self.connection.execute(
                "insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at,"
                " updated_at, confirmation_token, recovery_token, email_change_token_new, email_change,"
                " email_change_token_current, phone_change, phone_change_token, reauthentication_token)"
                " values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated', 'authenticated', %s,"
                " now(), now(), now(), '', '', '', '', '', '', '', '')",
                (host, address),
            )
            self.connection.execute(
                "insert into public.household (id, name) values (%s, %s)", (household, f"{MARK}-{suffix}")
            )
            self.connection.execute(
                "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Sam')",
                (host, household),
            )
            token = self.open_session(host)
        return Host(host, household, token)

    def open_session(self, person: UUID) -> str:
        """Une session d'une heure, preuve fraîche : le jeton du cookie, dont la base garde l'empreinte."""
        secret = secrets.token_bytes(32)
        self.connection.execute(
            "insert into public.login_session (token_hash, person_id, expires_at, absolute_expires_at,"
            " opened_with, reauth_at) values (%s, %s, now() + interval '1 hour', now() + interval '1 hour',"
            " 'autre', now())",
            (hashlib.sha256(secret).digest(), person),
        )
        return base64.urlsafe_b64encode(secret).decode("ascii").rstrip("=")

    def refresh_proof(self, person: UUID) -> None:
        self.connection.execute(
            "update public.login_session set reauth_at = now() where person_id = %s and revoked_at is null",
            (person,),
        )

    def person(self, address: str) -> UUID:
        found = self.rows("select id from auth.users where lower(email) = %s", (address.lower(),))
        if not found:
            raise Ecart("Le compte de Léa est introuvable après l'acceptation.")
        person: UUID = found[0][0]
        return person

    def departure(self, person: UUID) -> tuple[str, UUID | None] | None:
        found = self.rows(
            "select left_reason, removed_by from public.account_departure where person_id = %s", (person,)
        )
        return (found[0][0], found[0][1]) if found else None

    def advance_departure(self, person: UUID, days: int) -> None:
        self.connection.execute(
            "update public.account_departure set left_at = left_at - make_interval(days => %(d)s),"
            " scheduled_deletion_at = scheduled_deletion_at - make_interval(days => %(d)s)"
            " where person_id = %(p)s",
            {"d": days, "p": person},
        )

    def other_departures_due(self, person: UUID) -> int:
        """Ce que la passe ferait d'autre (rappels, effacements armés) : des comptes, jamais une personne."""
        ((count,),) = self.rows(
            "select count(*) from public.departs_a_traiter(100) where person_id <> %s", (person,)
        )
        return int(count)

    def call_departures(self) -> tuple[str, int | None, datetime]:
        """La commande du job `departs-quotidiens`, telle quelle : rend la passe qu'elle a notée."""
        ((last,),) = self.rows("select coalesce(max(id), 0) from public.depart_passe")
        self.connection.execute("select public.appelle_les_departs()")
        ((outcome, request, called_at),) = self.rows(
            "select outcome, request_id, called_at from public.depart_passe where id > %s"
            " order by id limit 1",
            (last,),
        )
        return outcome, request, called_at

    def pass_response(self, request: int) -> tuple[int | None, str, datetime] | None:
        """La réponse que `pg_net` a reçue, recopiée dans `depart_passe` comme le fait `departs-releve`."""
        found = self.rows(
            "select status_code, coalesce(content, ''), created from net._http_response where id = %s",
            (request,),
        )
        if not found:
            return None
        self.connection.execute("select private.releve_les_departs()")
        status, content, created = found[0]
        return status, content, created

    def mail_state(self, kind: str, person: UUID) -> tuple[str, bool] | None:
        """L'état du dernier mail de ce genre pour cette personne, et si ses paramètres sont effacés."""
        found = self.rows(
            "select state, params = '{}'::jsonb from public.mail_outbox where kind = %s and person_id = %s"
            " order by created_at desc limit 1",
            (kind, person),
        )
        return (found[0][0], found[0][1]) if found else None

    def event_values(self, since: datetime) -> list[tuple[str, str]]:
        """Chaque valeur de chaque événement né depuis `since`, sauf l'instant : toutes les colonnes, celles
        qu'une migration ajouterait comprises."""
        return [
            (kind, value)
            for kind, value in self.rows(
                "select e.kind, v.value from public.security_event e,"
                " jsonb_each_text(to_jsonb(e) - 'occurred_at') v"
                " where e.occurred_at >= %s and v.value is not null",
                (since,),
            )
        ]

    def planning(self) -> dict[str, bool]:
        """Ce que la passe par la planification demande : le job actif, les deux secrets du coffre (leurs noms
        seuls sont lus) et les droits de la course sur l'appel, la réponse de `pg_net` et son relevé."""
        ((job, secrets_in_vault, rights),) = self.rows(
            "select exists (select 1 from cron.job where jobname = 'departs-quotidiens' and active),"
            " (select count(distinct name) = 2 from vault.secrets"
            "   where name in ('popote_api_url', 'popote_internal_secret')),"
            " has_function_privilege('public.appelle_les_departs()', 'execute')"
            " and has_function_privilege('private.releve_les_departs()', 'execute')"
            " and has_table_privilege('net._http_response', 'select')"
            " and has_table_privilege('public.depart_passe', 'select')"
        )
        return {
            "job `departs-quotidiens` actif": job,
            "secrets du coffre posés": secrets_in_vault,
            "droits de la course": rights,
        }

    def household_creation(self) -> object:
        """Le réglage qu'un foyer posé par l'administrateur referme (`tg_ferme_la_creation`)."""
        ((value,),) = self.rows(
            "select value from public.instance_setting where key = 'allow_household_creation'"
        )
        return value

    def restore_household_creation(self, value: object) -> None:
        self.connection.execute(
            "update public.instance_setting set value = %s where key = 'allow_household_creation'",
            (Jsonb(value),),
        )

    def leftovers(self, people: Sequence[UUID]) -> dict[str, int]:
        """Ce que la course a pu laisser, par ses marques et par les personnes qu'elle a vues naître."""
        ((accounts, households, links, departures, copies, mails, sessions),) = self.rows(
            "select (select count(*) from auth.users where email like %(a)s or id = any(%(p)s)),"
            " (select count(*) from public.household where name like %(h)s),"
            " (select count(*) from public.invite_link where invited_email like %(a)s),"
            " (select count(*) from public.account_departure where person_id = any(%(p)s)),"
            " (select count(*) from public.account_departure_archive where person_id = any(%(p)s)),"
            " (select count(*) from public.mail_outbox where person_id = any(%(p)s)"
            "   or concerned_persons && %(p)s::uuid[]),"
            " (select count(*) from public.login_session where person_id = any(%(p)s))",
            {"a": SWEPT_ADDRESSES, "h": SWEPT_HOUSEHOLDS, "p": list(people)},
        )
        return {
            "comptes": accounts,
            "foyers": households,
            "liens": links,
            "départs": departures,
            "copies": copies,
            "mails": mails,
            "sessions": sessions,
        }

    def sweep(self) -> None:
        """Le foyer d'abord : il emporte profils et liens ; puis les comptes, et avec eux départs, copies,
        mails en file et sessions."""
        with self.connection.transaction():
            self.connection.execute("delete from public.household where name like %s", (SWEPT_HOUSEHOLDS,))
            self.connection.execute("delete from auth.users where email like %s", (SWEPT_ADDRESSES,))


def scheduled_pass(database: Database) -> RunPass:
    """La passe quotidienne appelée par sa planification sur l'essai : `pg_net` répond en différé."""

    async def run() -> DeparturesPass:
        outcome, request, called_at = database.call_departures()
        response = None
        deadline = time.monotonic() + PASS_WAIT_S
        while request is not None and response is None and time.monotonic() < deadline:
            await asyncio.sleep(1)
            response = database.pass_response(request)
        if request is not None and response is None:
            raise Ecart(f"Aucune réponse de la route des départs en {PASS_WAIT_S} s.")
        status, content, answered_at = response or (None, "", called_at)
        numbers = read_pass(outcome, status, content)
        return DeparturesPass(numbers, (answered_at - called_at).total_seconds())

    return run


async def wait_for_mail(database: Database, kind: str, person: UUID) -> None:
    """Le mail de la file est remis (`sent`) et ses paramètres effacés, dans la minute."""
    deadline = time.monotonic() + MAIL_WAIT_S
    while (state := database.mail_state(kind, person)) != ("sent", True):
        if state is not None and state[0] in ("abandoned", "dropped"):
            raise Ecart(f"Le mail « {kind} » est {state[0]}.")
        if time.monotonic() >= deadline:
            raise Ecart(f"Le mail « {kind} » n'est pas remis en {MAIL_WAIT_S} s (état : {state}).")
        await asyncio.sleep(1)


async def invite(course: Course, host: Host, guest: str, ask: Ask, rank: str) -> str:
    """Sam invite Léa par un vrai mail ; Kamil colle le lien : rend le jeton qu'il porte."""
    invitation = await course.envoie(
        "POST",
        "/api/v1/me/invitations",
        host.token,
        mesure="invitation",
        entetes={"Idempotency-Key": f'"{uuid4().hex}"'},
        json={"first_name": "Léa", "email": guest},
    )
    attendu(invitation, 201, f"{rank} invitation")
    return jeton_du_lien(ask(f"Colle le lien du mail de la {rank} invitation : "), course.cible)


async def accept(course: Course, token: str, session: str | None = None) -> str:
    acceptance = await course.envoie(
        "POST", "/api/v1/invitations/acceptances", session, json={"token": token, "first_name": "Léa"}
    )
    attendu(acceptance, 201, "acceptation")
    return verifie_le_cookie(acceptance.headers.get("set-cookie"))


async def read_json(course: Course, path: str, session: str) -> dict[str, Any]:
    response = await course.envoie("GET", path, session)
    attendu(response, 200, f"lecture de {path}")
    body: dict[str, Any] = response.json()
    return body


async def journey(
    course: Course,
    database: Database,
    box: str,
    ask: Ask,
    run_pass: RunPass,
    people: list[UUID],
    *,
    measures: int,
    provoked_failure: bool = False,
) -> None:
    """La course entière ; `people` reçoit chaque personne née, pour le relevé des restes de l'appelant."""
    say = course.dire
    since = database.now()
    suffix = secrets.token_hex(6)
    mail = addresses(box, suffix)
    host = database.create_host(suffix, mail.host)
    people.append(host.id)

    say("1. Sam (fictif) invite Léa : un vrai mail part vers ta boîte (adresse en « +preuve-f11- »).")
    session = await accept(course, await invite(course, host, mail.guest, ask, "première"))
    lea = database.person(mail.guest)
    people.append(lea)
    if provoked_failure:
        raise Ecart("Échec provoqué après l'acceptation (--echec-provoque).")
    for _ in range(measures):
        household = await course.envoie("GET", "/api/v1/household", session, mesure="lecture du foyer")
        attendu(household, 200, "lecture du foyer")
    if {member["id"] for member in household.json()["members"]} != {str(host.id), str(lea)}:
        raise Ecart("Le foyer lu par Léa n'est pas le foyer de deux.")
    say(f"   Léa a accepté (cookie conforme) et lu {measures} fois le foyer de deux.")

    departure = await course.envoie("POST", "/api/v1/me/household-departure", session, mesure="départ")
    attendu(departure, 200, "départ")
    await wait_for_mail(database, "depart_de_l_autre", host.id)
    me = await read_json(course, "/api/v1/me", session)
    if (me["household"], me["left_reason"], me["other_member_first_name"]) != (None, "left", "Sam"):
        raise Ecart("Après son départ, `/me` ne dit pas « partie du foyer de Sam ».")
    household = await course.envoie("GET", "/api/v1/household", session)
    attendu(household, 403, "foyer après le départ", "aucun_foyer")
    copy = (await read_json(course, "/api/v1/me/export/sortie", session))["items"]
    if [(item["left_reason"], item["other_member_id"]) for item in copy] != [("left", str(host.id))]:
        raise Ecart("La copie de départ de Léa n'est pas celle de son départ.")
    say("2. Léa part : l'avis de départ est remis à Sam ; elle lit `/me` sans foyer et sa copie.")

    if others := database.other_departures_due(lea):
        raise Ecart(f"La passe traiterait aussi {others} autre(s) départ(s) de l'essai : course arrêtée.")
    database.advance_departure(lea, REMINDER_ADVANCE_DAYS)
    passed = await run_pass()
    if (passed.numbers["reminders_sent"], passed.numbers["accounts_erased"]) != (1, 0):
        raise Ecart(f"La passe a rendu {passed.numbers} au lieu d'un rappel et d'aucun effacement.")
    await wait_for_mail(database, "rappel_d_effacement", lea)
    say(
        f"3. La tâche quotidienne, appelée par sa planification, répond 200 en {passed.seconds:.1f} s"
        f" (cible {PASS_TARGET_S} s pour 20 comptes ; un seul ici, sans verdict) : le rappel est remis."
    )

    session = await accept(course, await invite(course, host, mail.guest, ask, "deuxième"), session)
    if database.departure(lea) is not None:
        raise Ecart("Revenue dans le foyer, Léa garde sa ligne de départ : son effacement court encore.")
    attendu(await course.envoie("GET", "/api/v1/household", session), 200, "foyer retrouvé")
    say("4. Réinvitée, Léa accepte avec sa session : son effacement est annulé.")

    database.refresh_proof(host.id)
    removal = await course.envoie("DELETE", f"/api/v1/household/members/{lea}", host.token, mesure="retrait")
    attendu(removal, 204, "retrait")
    if database.departure(lea) != ("removed", host.id):
        raise Ecart("Le retrait n'a pas noté Léa « retirée par Sam ».")
    await wait_for_mail(database, "retrait", lea)
    attendu(await course.envoie("GET", "/api/v1/me", session), 401, "session de Léa après le retrait")
    if database.exists(
        "select exists (select 1 from public.login_session where person_id = %s and revoked_at is null)", lea
    ):
        raise Ecart("Une session de Léa survit au retrait.")
    say("5. Sam la retire : toutes ses sessions tombent, le mail du retrait est remis.")

    session = database.open_session(lea)
    me = await read_json(course, "/api/v1/me", session)
    if (me["household"], me["left_reason"]) != (None, "removed"):
        raise Ecart("Après son retrait, `/me` ne dit pas « retirée ».")
    for path in ("/api/v1/household", "/api/v1/shopping-list"):
        attendu(await course.envoie("GET", path, session), 403, f"{path} après le retrait", "aucun_foyer")
    say("6. Avec une session neuve, Léa ne lit plus rien du foyer (403 aucun_foyer).")

    database.refresh_proof(host.id)
    attendu(await course.envoie("DELETE", "/api/v1/me", host.token), 204, "suppression du compte de Sam")
    if database.exists("select exists (select 1 from auth.users where id = %s)", host.id):
        raise Ecart("Le compte de Sam survit à sa suppression.")
    if database.exists("select exists (select 1 from public.household where id = %s)", host.household):
        raise Ecart("Le foyer survit au dernier compte.")
    if not database.exists("select exists (select 1 from auth.users where id = %s)", lea):
        raise Ecart("La suppression du compte de Sam a emporté celui de Léa.")
    say("7. Sam, seul, supprime son compte : le foyer part avec lui, le compte de Léa reste.")

    if found := leaks(database.event_values(since), FIRST_NAMES):
        raise Ecart(f"Événements qui portent une adresse, une IP ou un prénom : {sorted(set(found))}.")
    say("8. Aucun événement de sécurité de la course ne porte d'adresse, d'IP en clair ni de prénom.")


async def blank_run(client: httpx.AsyncClient, database: Database, say: Say) -> int:
    ready = await client.get("/api/readyz")
    if ready.status_code != 200:
        raise Refus(f"L'API de l'essai ne répond pas prête (HTTP {ready.status_code}).")
    planning = database.planning()
    say(f"À blanc : API prête, base de l'essai joignable ; restes d'une course : {database.leftovers([])}.")
    say(f"Planification de la tâche quotidienne : {planning}.")
    say(f"Départs que la passe traiterait aujourd'hui : {database.other_departures_due(uuid4())}.")
    if not all(planning.values()):
        say("ÉCART : la tâche quotidienne ne peut pas être appelée par sa planification.")
        return 1
    return 0


async def full_run(
    client: httpx.AsyncClient,
    database: Database,
    target: Cible,
    box: str,
    ask: Ask,
    say: Say,
    run_pass: RunPass,
    *,
    measures: int,
    provoked_failure: bool = False,
) -> int:
    """La course, encadrée de deux balayages ; 0 si tout est prouvé et que rien ne reste."""
    course = Course(client, target, say)
    creation = database.household_creation()
    people: list[UUID] = []
    database.sweep()
    try:
        await journey(
            course, database, box, ask, run_pass, people, measures=measures, provoked_failure=provoked_failure
        )
        say("9. Durées :")
        held = bilan(course.durees, say, TARGETS_MS)
    except Ecart as gap:
        say(f"ÉCART : {gap}")
        held = False
    finally:
        database.sweep()
        database.restore_household_creation(creation)
    left = database.leftovers(people)
    if any(left.values()):
        say(f"ÉCART : la course laisse {left}.")
        return 1
    say("10. Rien ne reste de la course (comptes, foyers, liens, départs, copies, mails, sessions).")
    return 0 if held else 1


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] = os.environ,
    ask: Ask = input,
    say: Say = print,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--boite", help="la boîte de Kamil, sans « + » : prenom@domaine")
    parser.add_argument("--a-blanc", action="store_true", help="lectures seules, rien n'est écrit")
    parser.add_argument(
        "--mesures", type=int, default=ECHANTILLON_MIN * 3 // 2, choices=range(1, 101), metavar="1-100"
    )
    parser.add_argument("--echec-provoque", action="store_true", help="échoue après l'acceptation, balaie")
    options = parser.parse_args(argv)
    try:
        dsn = environ.get("ESSAI_DSN", "")
        verifie_la_base(dsn)
        if not options.a_blanc:
            addresses(options.boite or "", "0" * 12)
        return asyncio.run(_launch(options, dsn, ask, say))
    except Refus as refusal:
        say(f"REFUS : {refusal}")
        return 2
    except (psycopg.Error, httpx.HTTPError) as error:
        say(f"Essai injoignable ({type(error).__name__}) : rien n'est prouvé.")
        return 2


async def _launch(options: argparse.Namespace, dsn: str, ask: Ask, say: Say) -> int:
    with psycopg.connect(dsn, connect_timeout=DELAI_DE_CONNEXION_S, autocommit=True) as connection:
        database = Database(connection)
        async with httpx.AsyncClient(base_url=ESSAI.origine, timeout=httpx.Timeout(20, connect=5)) as client:
            if options.a_blanc:
                connection.read_only = True
                return await blank_run(client, database, say)
            say("Après la course : lis les cinq mails dans ta boîte (deux invitations, l'avis de départ,")
            say("le rappel, le retrait) et leur état dans la console TEM, puis cherche les adresses et les")
            say("liens dans les journaux du conteneur sur la plage de la course : rien ne doit en sortir.")
            return await full_run(
                client,
                database,
                ESSAI,
                options.boite,
                ask,
                say,
                scheduled_pass(database),
                measures=options.mesures,
                provoked_failure=options.echec_provoque,
            )


if __name__ == "__main__":
    sys.exit(main())
