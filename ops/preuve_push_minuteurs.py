#!/usr/bin/env python3
"""Mesure, sur l'essai, la latence du push d'un minuteur, de sa fin à la réception (Cuisiner S14).

Ce que le script fait, et vérifie lui-même :
1. cinq foyers d'une personne, chacun avec une session prête de quatre recettes d'une seule étape
   « sans toi », de 1 à 4 minutes : « C'est parti ! » démarre leurs quatre minuteurs ensemble, 20 en tout.
   Une cinquième recette, d'une étape des mains plus longue que la mesure, garde la session en cuisine : une
   session dont la dernière étape est un repos se ferme à la fin de ce repos, et sa fermeture retire le push
   de ce dernier minuteur avant son envoi (un défaut à part, écrit dans `docs/preuves-0.2.md`) ;
2. chaque personne abonne un appareil de test : un vrai abonnement au service de push de Mozilla (autopush),
   ouvert par ce script sans navigateur, que l'API accepte comme celui de Firefox ;
3. chaque session demande son plan et lance la cuisine, à `START_GAP_S` d'écart : les 20 minuteurs finissent
   chacun à une heure différente, et les réveils de `pg_cron` (chaque minute) les trouvent à des phases
   différentes ;
4. chaque push reçu est déchiffré (« Un minuteur a sonné. ») et apparié à son minuteur ; la latence va de
   `ends_at` à la réception, l'horloge de la base ramenée à celle du poste. La part de la file (de `ends_at`
   à `sent_at`) se lit en base, le reste est le trajet par le service de push ;
5. à la fin, même après un échec, rien ne reste (`ops/_charge.py`).

La conception admet jusqu'à une minute d'attente (le réveil passe chaque minute), plus le réveil du
conteneur : la mesure dit ce qu'il en est, sans seuil propre.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a          # lu sans rien afficher
    uv run python ops/preuve_push_minuteurs.py --a-blanc    # lectures seules
    uv run python ops/preuve_push_minuteurs.py              # la mesure, sur l'essai
Sur un réseau qui inspecte le TLS, `SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt` donne son autorité à
l'API comme à autopush ; la vérification des certificats reste entière.

Environnement : `ESSAI_DSN` (base de l'essai, administrateur). Garde-fous, marque et balayage : ceux des
preuves de charge. Rien n'est affiché que des comptes et des durées : ni jeton, ni adresse d'abonnement,
ni clé.
Codes de sortie : 0 mesure complète (ou à blanc réussi), 1 écart ou reste après la mesure, 2 refus d'un
garde-fou ou accès impossible.
"""

import asyncio
import base64
import json
import math
import os
import secrets
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

import http_ece
import httpx
import websockets
from _charge import Bench, Discrepancy, Refusal, Say, Target, prove
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from preuve_auth_sans_mot_de_passe import cree_le_client
from preuve_cuisine import SERVINGS, _ready_session

from popote_api.domain.plan.scaling import Recipe, RecipeStep
from popote_api.domain.recipes.durations import ScaleRule, StepNature

AUTOPUSH: Final = "wss://push.services.mozilla.com/"
HOUSEHOLDS: Final = 5
TIMER_MINUTES: Final = (1, 2, 3, 4)
HANDS_MINUTES: Final = 30
START_GAP_S: Final = 15
PLAN_POLL_S: Final = 2
PLAN_DEADLINE_S: Final = 120
# Après la fin du dernier minuteur : une minute de réveil, le démarrage à froid, et de la marge.
RECEIVE_GRACE: Final = timedelta(minutes=3)
CLOCK_SAMPLES: Final = 5
TIMER_TEXT: Final = "Un minuteur a sonné."
SESSION_COOKIE: Final = "__Host-popote_session"
SESSIONS_PATH: Final = "/api/v1/cooking-sessions"


@dataclass(frozen=True, slots=True)
class TestDevice:
    """Un appareil de test : un canal d'autopush et les clés que le navigateur garderait."""

    channel: UUID
    private_key: ec.EllipticCurvePrivateKey = field(repr=False)
    auth: str = field(repr=False)

    @classmethod
    def create(cls) -> "TestDevice":
        # La clé `p256dh` d'un abonnement Web Push est P-256 (RFC 8291 § 3.1), comme celle d'un navigateur :
        # semgrep, qui demande P-384, est écarté pour cette seule ligne.
        # nosemgrep: python.cryptography.security.insufficient-ec-key-size.insufficient-ec-key-size
        return cls(uuid4(), ec.generate_private_key(ec.SECP256R1()), _b64(secrets.token_bytes(16)))

    @property
    def p256dh(self) -> str:
        return _b64(
            self.private_key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
        )

    def read(self, message: Mapping[str, Any]) -> str:
        """Le texte d'un push remis par autopush, déchiffré comme le navigateur le déchiffre."""
        data = message.get("data")
        if not data:
            raise Discrepancy("un push est arrivé sans corps.")
        try:
            body = http_ece.decrypt(
                base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)),
                private_key=self.private_key,
                auth_secret=base64.urlsafe_b64decode(self.auth + "=="),
                version="aes128gcm",
            )
            return str(json.loads(body)["notification"]["body"])
        except Exception as error:  # http_ece lève ses propres erreurs comme celles de `cryptography`
            raise Discrepancy(f"un push ne se déchiffre pas ({type(error).__name__}).") from error


@dataclass(frozen=True, slots=True)
class Kitchen:
    session: UUID
    person: UUID
    token: str = field(repr=False)
    device: TestDevice


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def latencies(
    received: Mapping[UUID, Sequence[datetime]], ends: Mapping[UUID, Sequence[datetime]]
) -> list[float]:
    """Les secondes de chaque minuteur, de sa fin à la réception de son push. Les minuteurs d'une personne
    finissent à une minute d'écart : le n-ième push reçu est celui du n-ième minuteur à finir."""
    seconds = []
    for person, timer_ends in ends.items():
        arrivals = sorted(received.get(person, ()))
        if len(arrivals) != len(timer_ends):
            pushes = "push reçu" if len(arrivals) == 1 else "push reçus"
            raise Discrepancy(f"{len(arrivals)} {pushes} pour {len(timer_ends)} minuteurs d'une personne.")
        for arrival, end in zip(arrivals, sorted(timer_ends), strict=True):
            if arrival < end:
                raise Discrepancy("un push est arrivé avant la fin de son minuteur.")
            seconds.append((arrival - end).total_seconds())
    return seconds


def _percentile(values: Sequence[float], rank: int) -> float:
    ordered = sorted(values)
    return ordered[max(1, math.ceil(rank / 100 * len(ordered))) - 1]


def summary(seconds: Sequence[float]) -> str:
    def shown(value: float) -> str:
        return f"{value:.1f}".replace(".", ",")

    return (
        f"p50 {shown(_percentile(seconds, 50))} s, p95 {shown(_percentile(seconds, 95))} s,"
        f" pire {shown(max(seconds))} s"
    )


def clock_offset(samples: Sequence[tuple[float, float, float]]) -> float:
    """L'avance de la base sur le poste, en secondes, d'après l'échange (envoi, réponse, heure de la base)
    le plus court : la base a lu son heure au milieu."""
    sent, answered, database = min(samples, key=lambda sample: sample[1] - sample[0])
    return database - (sent + answered) / 2


def _single_step(title: str, nature: StepNature, minutes: int) -> Recipe:
    step = RecipeStep(
        rank=1,
        nature=nature,
        minutes=Decimal(minutes),
        scale_rule=ScaleRule.FIXED,
        appliance=None,
        temperature=None,
        chained=False,
        depends_on=(),
        food=None,
        gesture=None,
        cut=None,
    )
    return Recipe(title, SERVINGS, (step,))


def seed(bench: Bench) -> list[tuple[UUID, UUID]]:
    """Les sessions prêtes, chacune avec sa personne pour seul cuisinier."""
    kitchens = []
    for _ in range(HOUSEHOLDS):
        household, (person,) = bench.add_household(["Sam"])
        with bench.connection.transaction():
            menu = [_single_step(f"Repos {minutes}", StepNature.ALONE, minutes) for minutes in TIMER_MINUTES]
            menu.append(_single_step("Dressage", StepNature.HANDS, HANDS_MINUTES))
            session = _ready_session(bench, household, menu)
            bench.connection.execute(
                "insert into public.cook_session_cook (session_id, person_id, rank, present)"
                " values (%s, %s, 1, true)",
                (session, person),
            )
        kitchens.append((session, person))
    return kitchens


def _headers(target: Target, token: str, *, key: str | None = None) -> dict[str, str]:
    headers = {
        "Cookie": f"{SESSION_COOKIE}={token}",
        "Origin": target.origin,
        "X-Popote-Client": "web",
    }
    if key is not None:
        headers["Idempotency-Key"] = f'"{key}"'
    return headers


def _expect(response: httpx.Response, status: int, gesture: str) -> dict[str, Any]:
    if response.status_code != status:
        try:
            code = response.json().get("code")
        except ValueError:
            code = None
        raise Discrepancy(f"{gesture} : {response.status_code} {code or ''}, pas {status}.")
    return dict(response.json())


class Autopush:
    """Une connexion à autopush : un canal par appareil, chaque push reçu horodaté puis acquitté."""

    def __init__(self, socket: Any) -> None:
        self.socket = socket
        self.arrivals: dict[UUID, list[tuple[float, Mapping[str, Any]]]] = {}

    async def hello(self) -> None:
        await self.socket.send(json.dumps({"messageType": "hello", "use_webpush": True, "uaid": ""}))
        if json.loads(await self.socket.recv()).get("status") != 200:
            raise Refusal("autopush refuse la connexion.")

    async def register(self, device: TestDevice, server_key: str) -> str:
        await self.socket.send(
            json.dumps({"messageType": "register", "channelID": str(device.channel), "key": server_key})
        )
        answer = json.loads(await self.socket.recv())
        if answer.get("status") != 200 or not answer.get("pushEndpoint"):
            raise Refusal("autopush refuse d'ouvrir un canal.")
        return str(answer["pushEndpoint"])

    async def unregister(self, device: TestDevice) -> None:
        await self.socket.send(json.dumps({"messageType": "unregister", "channelID": str(device.channel)}))

    async def listen(self) -> None:
        async for raw in self.socket:
            message = json.loads(raw)
            if message.get("messageType") != "notification":
                continue
            self.arrivals.setdefault(UUID(message["channelID"]), []).append((time.time(), message))
            await self.socket.send(
                json.dumps(
                    {
                        "messageType": "ack",
                        "updates": [{"channelID": message["channelID"], "version": message["version"]}],
                    }
                )
            )


def _subscribe(http: httpx.Client, target: Target, kitchen: Kitchen, endpoint: str) -> None:
    response = http.post(
        f"{target.api}/api/v1/me/push-subscriptions",
        json={"endpoint": endpoint, "keys": {"p256dh": kitchen.device.p256dh, "auth": kitchen.device.auth}},
        headers=_headers(target, kitchen.token, key=str(uuid4())),
    )
    _expect(response, 201, "l'abonnement de l'appareil de test")


def _start(http: httpx.Client, target: Target, kitchen: Kitchen) -> None:
    session = f"{target.api}{SESSIONS_PATH}/{kitchen.session}"
    job = str(uuid4())
    response = http.post(
        f"{session}/plans", json={"job_id": job}, headers=_headers(target, kitchen.token, key=job)
    )
    # 200 : le plan courant convient déjà ; 202 : un calcul en file, suivi jusqu'à sa fin.
    body = _expect(response, 200 if response.status_code == 200 else 202, "la demande du plan")
    deadline = time.monotonic() + PLAN_DEADLINE_S
    while body.get("state") in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(PLAN_POLL_S)
        body = _expect(
            http.get(f"{session}/plan-jobs/{job}", headers=_headers(target, kitchen.token)), 200, "le plan"
        )
    if body.get("plan_version") is None:
        raise Discrepancy(f"le plan n'est pas calculé ({body.get('state')} {body.get('error_code') or ''}).")
    response = http.post(
        f"{session}/starts",
        json={"plan_version": body["plan_version"]},
        headers=_headers(target, kitchen.token, key=str(uuid4())),
    )
    _expect(response, 200, "« C'est parti ! »")


def _clock_offset(bench: Bench) -> float:
    samples = []
    for _ in range(CLOCK_SAMPLES):
        sent = time.time()
        row = bench.connection.execute("select extract(epoch from clock_timestamp())::float8").fetchone()
        answered = time.time()
        assert row is not None  # noqa: S101  # un `select` d'une expression rend une ligne
        samples.append((sent, answered, float(row[0])))
    return clock_offset(samples)


def _timer_ends(bench: Bench, kitchens: Sequence[Kitchen]) -> dict[UUID, list[datetime]]:
    person_of = {kitchen.session: kitchen.person for kitchen in kitchens}
    ends: dict[UUID, list[datetime]] = {kitchen.person: [] for kitchen in kitchens}
    for session, end in bench.connection.execute(
        "select session_id, ends_at from public.cook_timer where session_id = any(%s) and state = 'running'",
        (list(person_of),),
    ):
        ends[person_of[session]].append(end)
    return ends


def _outbox_states(bench: Bench, kitchens: Sequence[Kitchen]) -> dict[str, int]:
    """Où en est chaque push de minuteur dans la file de l'API, et ce qu'a répondu le service de push."""
    return {
        f"{state} {status}" if status is not None else state: count
        for state, status, count in bench.connection.execute(
            "select state, provider_status, count(*)::int from public.push_outbox"
            " where kind = 'cook_timer_rang' and person_id = any(%s) group by state, provider_status",
            ([kitchen.person for kitchen in kitchens],),
        )
    }


def _queue_seconds(bench: Bench, kitchens: Sequence[Kitchen]) -> list[float]:
    return [
        float(row[0])
        for row in bench.connection.execute(
            "select extract(epoch from sent_at - send_at)::float8 from public.push_outbox"
            " where kind = 'cook_timer_rang' and person_id = any(%s) and sent_at is not null",
            ([kitchen.person for kitchen in kitchens],),
        )
    ]


async def _measure(bench: Bench, target: Target, say: Say) -> bool:
    kitchens = [
        Kitchen(session, person, bench.open_session(person).token, TestDevice.create())
        for session, person in seed(bench)
    ]
    expected = HOUSEHOLDS * len(TIMER_MINUTES)
    async with websockets.connect(
        AUTOPUSH, subprotocols=[websockets.Subprotocol("push-notification")]
    ) as socket:
        autopush = Autopush(socket)
        await autopush.hello()
        with cree_le_client() as http:
            config = _expect(
                http.get(f"{target.api}/api/v1/push-config", headers=_headers(target, kitchens[0].token)),
                200,
                "la configuration du push",
            )
            if not config.get("enabled") or not config.get("public_key"):
                raise Refusal("le push de l'essai est coupé ou sans clés VAPID.")
            for kitchen in kitchens:
                _subscribe(
                    http, target, kitchen, await autopush.register(kitchen.device, config["public_key"])
                )
            say(f"1. {len(kitchens)} appareils de test abonnés par autopush.")
            listening = asyncio.create_task(autopush.listen())
            for rank, kitchen in enumerate(kitchens):
                if rank:
                    await asyncio.sleep(START_GAP_S)
                await asyncio.to_thread(_start, http, target, kitchen)
        ends = _timer_ends(bench, kitchens)
        started = sum(len(timer_ends) for timer_ends in ends.values())
        if started != expected:
            raise Discrepancy(f"{started} minuteurs en cours sur {expected}.")
        say(f"2. {len(kitchens)} cuisines lancées, {started} minuteurs en cours.")
        offset = _clock_offset(bench)
        last_end = max(end for timer_ends in ends.values() for end in timer_ends)
        deadline = last_end.timestamp() - offset + RECEIVE_GRACE.total_seconds()
        while sum(map(len, autopush.arrivals.values())) < expected and time.time() < deadline:
            if listening.done():
                listening.result()  # la connexion est tombée : son erreur, pas une attente vaine
                raise Discrepancy("autopush a fermé la connexion.")
            await asyncio.sleep(1)
        listening.cancel()
        for kitchen in kitchens:
            await autopush.unregister(kitchen.device)
    say(f"   la file de l'API : {_outbox_states(bench, kitchens)}.")
    received: dict[UUID, list[datetime]] = {}
    for kitchen in kitchens:
        for arrival, message in autopush.arrivals.get(kitchen.device.channel, []):
            if (text := kitchen.device.read(message)) != TIMER_TEXT:
                raise Discrepancy(f"un push dit « {text} », pas « {TIMER_TEXT} ».")
            received.setdefault(kitchen.person, []).append(datetime.fromtimestamp(arrival + offset, UTC))
    seconds = latencies(received, ends)
    say(f"3. {len(seconds)} pushs reçus et déchiffrés, de la fin à l'appareil : {summary(seconds)}.")
    queue = _queue_seconds(bench, kitchens)
    if queue:
        say(f"   dont la file, de la fin à l'envoi par l'API : {summary(queue)}.")
    return True


def stages(bench: Bench, target: Target, say: Say) -> bool:
    try:
        return asyncio.run(_measure(bench, target, say))
    except (httpx.HTTPError, OSError, websockets.WebSocketException) as error:
        raise Refusal(f"L'API ou autopush ne répond pas ({type(error).__name__}).") from error


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ, say: Say = print) -> int:
    return prove(
        argv,
        environ,
        say,
        description="Latence du push d'un minuteur, sur l'essai (Cuisiner S14).",
        stages=stages,
    )


if __name__ == "__main__":
    sys.exit(main())
