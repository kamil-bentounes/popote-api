#!/usr/bin/env python3
"""Rejoue sur l'essai, en HTTPS et à travers le relais, l'entrée sans mot de passe (plan 0.4bis, S16).

Ce que le script fait, et vérifie lui-même (sortie 1 au premier écart) :
1. un hôte fictif, son foyer et sa session sont posés en base ; l'hôte invite « Léa » à une adresse
   `<boîte>+preuve-s16-<hex>@<domaine>` : un vrai mail part vers la boîte de Kamil ;
2. Kamil colle le lien reçu : l'ouverture fait passer l'invitation à « ouverte » ; l'acceptation pose
   le cookie, dont les attributs se lisent sur l'en-tête brut (`__Host-`, `Secure`, `HttpOnly`,
   `SameSite=Lax`, `Path=/`) ;
3. une clé d'accès s'enregistre (l'authentificateur logiciel des tests joue le navigateur), la session se
   ferme et son cookie ne lit plus rien ; la clé, refusée sans `X-Popote-Client` ou depuis une autre
   origine, ouvre ensuite `--mesures` sessions sans adresse (le `Retry-After` d'une limite atteinte est
   attendu) ;
4. un code est demandé : Kamil le tape, avec l'en-tête `Authentication-Results` du mail (SPF, DKIM et DMARC
   `pass`) ; le code ouvre une session ; la liste des appareils distingue clé et code ; supprimer la clé ferme
   ses sessions ;
5. un deuxième code est demandé, et cinq codes faux passés : le sixième essai rend `429` avec `Retry-After` ;
   les événements de sécurité de la course portent une empreinte d'IP, la même du début à la fin ;
6. Léa supprime son compte : ni compte, ni session, ni code, ni clé ne restent ; aucun événement de sécurité
   de la course ne contient une adresse ou une IP en clair ;
7. le p95 de chaque route mesurée, confronté à sa cible quand l'échantillon compte au moins 20 mesures ; en
   dessous, il est affiché sans verdict (les limites par adresse et par foyer bornent les échantillons) ;
8. à la fin, même après un échec (`--echec-provoque` en fait un exprès), aucun compte, foyer, clé ni lien de
   la course ne reste : le balayage passe aussi en début de course, pour les restes d'une course interrompue.
Les défis de connexion sans personne expirent seuls en 10 minutes ; ils ne portent aucune donnée personnelle.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a     # lu sans rien afficher
    uv run python ops/parcours_sans_mot_de_passe.py --a-blanc                  # lectures seules
    uv run python ops/parcours_sans_mot_de_passe.py --boite prenom@exemple.fr  # la course

Environnement : `ESSAI_DSN` (base de l'essai, administrateur). Le script ne lit aucune autre variable.
Garde-fous : l'API visée est écrite en dur (`essai.notre-popote.fr`) ; la base doit être celle de l'essai
(empreinte de sa référence, comme `preuve_auth_sans_mot_de_passe.py`), jamais la prod. Il n'affiche ni
adresse, ni code, ni lien, ni cookie, ni clé : des statuts, des codes d'erreur, des durées et des comptes.
Restent à lire par Kamil (le script le rappelle) : l'état des mails dans la console TEM, et les journaux du
conteneur sur la plage de la course, où ni l'adresse de test, ni le code, ni le lien ne doivent paraître.
Codes de sortie : 0 preuve complète (ou à blanc réussi), 1 écart ou reste après la course, 2 refus d'un
garde-fou ou accès impossible.
"""

import argparse
import asyncio
import base64
import hashlib
import hmac
import math
import os
import re
import secrets
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

import httpx
import psycopg
from aligne_droits import FORBIDDEN_PROJECT_REF, project_ref_of_dsn
from preuve_auth_sans_mot_de_passe import EMPREINTE_DE_LA_REFERENCE_D_ESSAI
from psycopg.types.json import Jsonb

# Le navigateur est joué par l'authentificateur logiciel des tests (0.4bis S8a) : le même double qu'en CI.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "unit"))
from _authentificateur import Authentificateur

MARQUE: Final = "preuve-s16"
NOM_DU_COOKIE: Final = "__Host-popote_session"
MOTIF_DE_L_HOTE: Final = f"{MARQUE}-%@example.com"
MOTIF_DE_L_INVITEE: Final = f"%+{MARQUE}-%@%"
MOTIF_DU_FOYER: Final = f"{MARQUE}-%"
BOITE: Final = re.compile(r"([a-z0-9._-]{1,40})@([a-z0-9.-]{1,120}\.[a-z]{2,24})")
CODE: Final = re.compile(r"[0-9]{6}")
VERDICT: Final = re.compile(r"\b(spf|dkim|dmarc)=([a-z]+)", re.IGNORECASE)
IP_EN_CLAIR: Final = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]{1,4}(?::[0-9a-f]{0,4}){2,7}\b", re.I)
CIBLES_MS: Final = {
    "création d'invitation": 250,
    "demande de code": 250,
    "ouverture par code": 300,
    "ouverture par clé": 400,
}
ECHANTILLON_MIN: Final = 20
ATTENTE_MAX_S: Final = 960
ESSAIS_FAUX: Final = 5
DELAI_DE_CONNEXION_S: Final = 10


class Ecart(Exception):
    """Une vérification échoue : sortie 1. Le texte ne porte ni adresse, ni code, ni lien."""


class Refus(Exception):
    """Un garde-fou refuse : sortie 2."""


@dataclass(frozen=True, slots=True)
class Cible:
    """L'origine du front, que l'API attend dans `Origin` et dans les clés d'accès."""

    origine: str
    rp_id: str


ESSAI: Final = Cible("https://essai.notre-popote.fr", "essai.notre-popote.fr")


@dataclass(frozen=True, slots=True)
class Hote:
    id: UUID
    jeton: str = field(repr=False)


Dire = Callable[[str], None]
Demander = Callable[[str], str]


def adresse_de_l_invitee(boite: str, suffixe: str) -> str:
    """`prenom+preuve-s16-<suffixe>@domaine` : la boîte de Kamil la reçoit, le balayage la reconnaît."""
    trouve = BOITE.fullmatch(boite.strip().lower())
    if trouve is None:
        raise Refus("--boite n'a pas la forme d'une adresse simple (sans « + »).")
    return f"{trouve.group(1)}+{MARQUE}-{suffixe}@{trouve.group(2)}"


def jeton_du_lien(lien: str, cible: Cible) -> str:
    trouve = re.fullmatch(rf"{re.escape(cible.origine)}/invitation#([A-Za-z0-9_-]{{43}})", lien.strip())
    if trouve is None:
        raise Ecart("Le lien collé n'est pas un lien d'invitation de l'essai.")
    return trouve.group(1)


def verdicts_du_mail(entete: str) -> dict[str, str]:
    """`spf`, `dkim` et `dmarc` lus dans `Authentication-Results` ; le premier verdict de chacun compte."""
    verdicts: dict[str, str] = {}
    for nom, verdict in VERDICT.findall(entete):
        verdicts.setdefault(nom.lower(), verdict.lower())
    return verdicts


def verifie_le_cookie(entete: str | None) -> str:
    """Le jeton de session, après contrôle des attributs exacts sur l'en-tête brut."""
    if entete is None:
        raise Ecart("Aucun cookie posé.")
    paire, *attributs = (morceau.strip() for morceau in entete.split(";"))
    nom, _, jeton = paire.partition("=")
    if nom != NOM_DU_COOKIE or not jeton:
        raise Ecart(f"Le cookie posé n'est pas `{NOM_DU_COOKIE}`.")
    lus = {a.partition("=")[0].lower(): a.partition("=")[2].lower() for a in attributs}
    attendus = {"httponly": "", "secure": "", "samesite": "lax", "path": "/"}
    manquants = [attribut for attribut, attendu in attendus.items() if lus.get(attribut) != attendu]
    if manquants or "domain" in lus:
        raise Ecart(f"Attributs du cookie inattendus : {sorted(manquants) or ['domain']}.")
    return jeton


def p95(durees: Sequence[float]) -> float:
    """Le rang le plus proche : la mesure sous laquelle tombent 95 % des autres."""
    rangees = sorted(durees)
    return rangees[math.ceil(0.95 * len(rangees)) - 1]


def verifie_la_base(dsn: str) -> None:
    """La base de l'essai, et elle seule : la référence se compare par son empreinte (le dépôt est public)."""
    if not dsn:
        raise Refus("ESSAI_DSN est absente.")
    if FORBIDDEN_PROJECT_REF in dsn:
        raise Refus("La prod n'est jamais une cible.")
    ref = project_ref_of_dsn(dsn) or ""
    if not hmac.compare_digest(hashlib.sha256(ref.encode()).hexdigest(), EMPREINTE_DE_LA_REFERENCE_D_ESSAI):
        raise Refus("ESSAI_DSN ne désigne pas la base de l'essai de Popote : refus.")


class Base:
    """Les gestes en base : l'hôte fictif, les relevés et le balayage. Rien n'y est affiché."""

    def __init__(self, connexion: psycopg.Connection[tuple[Any, ...]]) -> None:
        self.connexion = connexion

    def lignes(
        self, requete: LiteralString, parametres: Sequence[object] | Mapping[str, object] = ()
    ) -> list[tuple[Any, ...]]:
        return self.connexion.execute(requete, parametres).fetchall()

    def instant(self) -> datetime:
        ((maintenant,),) = self.lignes("select clock_timestamp()")
        instant: datetime = maintenant
        return instant

    def cree_l_hote(self, suffixe: str) -> Hote:
        """Un compte, un foyer à son nom et une session à preuve fraîche, en une transaction."""
        hote, foyer = uuid4(), uuid4()
        adresse = f"{MARQUE}-{suffixe}@example.com"
        octets = secrets.token_bytes(32)
        jeton = base64.urlsafe_b64encode(octets).decode("ascii").rstrip("=")
        with self.connexion.transaction():
            self.connexion.execute(
                "insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at,"
                " updated_at) values ('00000000-0000-0000-0000-000000000000', %s, 'authenticated',"
                " 'authenticated', %s, now(), now(), now())",
                (hote, adresse),
            )
            self.connexion.execute(
                "insert into public.household (id, name) values (%s, %s)", (foyer, f"{MARQUE}-{suffixe}")
            )
            self.connexion.execute(
                "insert into public.user_profile (id, household_id, display_name) values (%s, %s, 'Sam')",
                (hote, foyer),
            )
            self.connexion.execute(
                "insert into public.login_session (token_hash, person_id, expires_at, absolute_expires_at,"
                " opened_with, reauth_at) values (%s, %s, now() + interval '1 hour', now() + interval"
                " '1 hour', 'autre', now())",
                (hashlib.sha256(octets).digest(), hote),
            )
        return Hote(hote, jeton)

    def personne(self, adresse: str) -> UUID | None:
        lignes = self.lignes("select id from auth.users where lower(email) = %s", (adresse.lower(),))
        return lignes[0][0] if lignes else None

    def empreintes_d_ip(self, debut: datetime, personnes: Sequence[UUID], invitation: UUID) -> set[bytes]:
        """Les empreintes d'IP des événements de la course : ceux de ses personnes, de son invitation, et ceux
        qui ne portent que la clé du compte (un code faux)."""
        lignes = self.lignes(
            "select distinct ip_hash from public.security_event where occurred_at >= %(debut)s"
            " and ip_hash is not null and (person_id = any(%(personnes)s) or invitation_id = %(invitation)s"
            "  or account_key in (select account_key from public.security_event"
            "   where occurred_at >= %(debut)s and person_id = any(%(personnes)s)"
            "   and account_key is not null))",
            {"debut": debut, "personnes": list(personnes), "invitation": invitation},
        )
        return {bytes(ip) for (ip,) in lignes}

    def textes_des_evenements(self, debut: datetime) -> list[tuple[str, str]]:
        """Le genre et les colonnes de texte de chaque événement né depuis `debut` : les autres sont des
        identifiants, des empreintes et des instants."""
        return [
            (genre, texte)
            for genre, texte in self.lignes(
                "select kind, concat_ws(' ', kind, request_id) from public.security_event"
                " where occurred_at >= %s",
                (debut,),
            )
        ]

    def traces_de(self, personne: UUID) -> list[str]:
        """Les tables qui gardent encore une ligne de `personne`."""
        ((compte, sessions, codes, cles, poignee),) = self.lignes(
            "select exists (select 1 from auth.users where id = %(p)s),"
            " exists (select 1 from public.login_session where person_id = %(p)s),"
            " exists (select 1 from public.login_code where person_id = %(p)s),"
            " exists (select 1 from public.webauthn_credential where person_id = %(p)s),"
            " exists (select 1 from public.webauthn_user where person_id = %(p)s)",
            {"p": personne},
        )
        noms = ("auth.users", "login_session", "login_code", "webauthn_credential", "webauthn_user")
        return [
            nom for nom, reste in zip(noms, (compte, sessions, codes, cles, poignee), strict=True) if reste
        ]

    def creation_de_foyer(self) -> object:
        """Le réglage qu'un foyer posé par l'administrateur referme (`tg_ferme_la_creation`)."""
        ((valeur,),) = self.lignes(
            "select value from public.instance_setting where key = 'allow_household_creation'"
        )
        return valeur

    def retablit_la_creation_de_foyer(self, valeur: object) -> None:
        self.connexion.execute(
            "update public.instance_setting set value = %s where key = 'allow_household_creation'",
            (Jsonb(valeur),),
        )

    def restes(self) -> dict[str, int]:
        """Ce que la course a pu laisser : comptes, foyers, clés et liens marqués."""
        ((comptes, foyers, cles, liens),) = self.lignes(
            "select (select count(*) from auth.users where email like %(hote)s or email like %(invitee)s),"
            " (select count(*) from public.household where name like %(foyer)s),"
            " (select count(*) from public.webauthn_credential c join auth.users u on u.id = c.person_id"
            "   where u.email like %(hote)s or u.email like %(invitee)s),"
            " (select count(*) from public.invite_link where invited_email like %(invitee)s)",
            {"hote": MOTIF_DE_L_HOTE, "invitee": MOTIF_DE_L_INVITEE, "foyer": MOTIF_DU_FOYER},
        )
        return {"comptes": comptes, "foyers": foyers, "clés": cles, "liens": liens}

    def balaie(self) -> None:
        """Le foyer d'abord : il emporte profils, liens et ce qui en dépend ; puis les comptes et les clés."""
        with self.connexion.transaction():
            self.connexion.execute("delete from public.household where name like %s", (MOTIF_DU_FOYER,))
            self.connexion.execute(
                "delete from auth.users where email like %s or email like %s",
                (MOTIF_DE_L_HOTE, MOTIF_DE_L_INVITEE),
            )


@dataclass(slots=True)
class Course:
    """Un client HTTP sans pot à cookies : chaque session passe par son jeton, explicitement."""

    client: httpx.AsyncClient
    cible: Cible
    dire: Dire
    durees: dict[str, list[float]] = field(default_factory=dict)

    async def envoie(
        self,
        methode: str,
        chemin: str,
        jeton: str | None = None,
        *,
        mesure: str | None = None,
        entetes: Mapping[str, str] | None = None,
        **plus: Any,
    ) -> httpx.Response:
        tous = {"Origin": self.cible.origine, "X-Popote-Client": "web"} | dict(entetes or {})
        if jeton is not None:
            tous["Cookie"] = f"{NOM_DU_COOKIE}={jeton}"
        debut = time.perf_counter()
        reponse = await self.client.request(methode, chemin, headers=tous, **plus)
        if mesure is not None and reponse.status_code < 300:
            self.durees.setdefault(mesure, []).append((time.perf_counter() - debut) * 1000)
        self.client.cookies.clear()
        return reponse

    async def attend(self, reponse: httpx.Response, raison: str) -> None:
        texte = reponse.headers.get("Retry-After", "")
        attente = int(texte) if texte.isdigit() else 0
        if not 0 < attente <= ATTENTE_MAX_S:
            raise Ecart(f"429 sans Retry-After utilisable ({raison}).")
        self.dire(f"Limite par adresse atteinte ({raison}) : attente de {attente} s.")
        await asyncio.sleep(attente)

    async def ouvre_par_cle(
        self, cle: Authentificateur, entetes: Mapping[str, str] | None = None
    ) -> httpx.Response:
        """Un défi sans adresse, signé : la réponse de la connexion (attend la fin d'une limite atteinte)."""
        while True:
            defi = await self.envoie("POST", "/api/v1/passkey-challenges")
            if defi.status_code == 429:
                await self.attend(defi, "défis")
                continue
            attendu(defi, 200, "défi de connexion")
            credential = cle.signe(defi.json()["options"])
            reponse = await self.envoie(
                "POST",
                "/api/v1/sessions",
                json={"method": "passkey", "credential": credential},
                entetes=entetes,
                mesure="ouverture par clé" if entetes is None else None,
            )
            if reponse.status_code != 429:
                return reponse
            await self.attend(reponse, "ouvertures par clé")


def attendu(reponse: httpx.Response, statut: int, geste: str, code: str | None = None) -> None:
    lu = reponse.json().get("code") if reponse.headers.get("content-type", "").endswith("json") else None
    if reponse.status_code != statut or (code is not None and lu != code):
        raise Ecart(
            f"{geste} : HTTP {reponse.status_code} ({lu}) au lieu de {statut}{f' ({code})' if code else ''}."
        )


async def parcours(
    course: Course, base: Base, boite: str, demander: Demander, *, mesures: int, echec_provoque: bool = False
) -> None:
    """La course entière ; le balayage final est l'affaire de l'appelant (dans un `finally`)."""
    dire, cible = course.dire, course.cible
    debut = base.instant()
    suffixe = secrets.token_hex(6)
    hote = base.cree_l_hote(suffixe)
    adresse = adresse_de_l_invitee(boite, suffixe)

    invitation = await course.envoie(
        "POST",
        "/api/v1/me/invitations",
        hote.jeton,
        mesure="création d'invitation",
        entetes={"Idempotency-Key": f'"{uuid4().hex}"'},
        json={"first_name": "Léa", "email": adresse},
    )
    attendu(invitation, 201, "invitation")
    envoi = time.monotonic()
    dire("1. Invitation créée : un mail part vers ta boîte (adresse en « +preuve-s16- »).")
    jeton = jeton_du_lien(demander("Colle le lien du mail « invitation » : "), cible)
    dire(f"   Mail lu au plus {time.monotonic() - envoi:.0f} s après l'envoi (borne haute, saisie comprise).")

    attendu(
        await course.envoie("POST", "/api/v1/invitations/inspections", json={"token": jeton}),
        200,
        "ouverture",
    )
    liste = (await course.envoie("GET", "/api/v1/me/invitations", hote.jeton)).json()["items"]
    if [i["status"] for i in liste if i["id"] == invitation.json()["id"]] != ["opened"]:
        raise Ecart("L'ouverture du lien n'a pas fait passer l'invitation à « ouverte ».")
    acceptation = await course.envoie(
        "POST", "/api/v1/invitations/acceptances", json={"token": jeton, "first_name": "Léa"}
    )
    attendu(acceptation, 201, "acceptation")
    session_du_lien = verifie_le_cookie(acceptation.headers.get("set-cookie"))
    dire("2. Lien ouvert puis accepté : cookie `__Host-`, Secure, HttpOnly, SameSite=Lax, Path=/.")
    if echec_provoque:
        raise Ecart("Échec provoqué après l'acceptation (--echec-provoque).")

    defi = await course.envoie(
        "POST", "/api/v1/me/passkey-challenges", session_du_lien, json={"purpose": "registration"}
    )
    attendu(defi, 200, "défi d'enregistrement")
    cle = Authentificateur(rp_id=cible.rp_id, origine=cible.origine)
    enregistrement = await course.envoie(
        "POST",
        "/api/v1/me/passkeys",
        session_du_lien,
        entetes={"Idempotency-Key": f'"{uuid4().hex}"'},
        json={"credential": cle.cree(defi.json()["options"])},
    )
    attendu(enregistrement, 201, "enregistrement de la clé")
    attendu(await course.envoie("DELETE", "/api/v1/me/sessions/current", session_du_lien), 204, "déconnexion")
    attendu(await course.envoie("GET", "/api/v1/me", session_du_lien), 401, "cookie d'une session fermée")
    for entetes, geste in (
        ({"X-Popote-Client": ""}, "clé sans X-Popote-Client"),
        ({"Origin": "https://ailleurs.example"}, "clé depuis une autre origine"),
    ):
        attendu(await course.ouvre_par_cle(cle, entetes), 403, geste)
    session_de_la_cle = ""
    for _ in range(mesures):
        ouverture = await course.ouvre_par_cle(cle)
        attendu(ouverture, 201, "ouverture par clé")
        session_de_la_cle = verifie_le_cookie(ouverture.headers.get("set-cookie"))
    dire(
        f"3. Clé enregistrée ; {mesures} ouvertures sans adresse ; refus sans client déclaré et hors origine."
    )

    demande = await course.envoie(
        "POST", "/api/v1/login-codes", mesure="demande de code", json={"email": adresse}
    )
    attendu(demande, 202, "demande de code")
    envoi = time.monotonic()
    code = demander("Tape le code reçu par mail : ").strip()
    dire(f"   Code lu au plus {time.monotonic() - envoi:.0f} s après la demande (borne haute).")
    if CODE.fullmatch(code) is None:
        raise Ecart("Le code tapé n'a pas six chiffres.")
    verdicts = verdicts_du_mail(demander("Colle l'en-tête Authentication-Results de ce mail : "))
    if any(verdicts.get(nom) != "pass" for nom in ("spf", "dkim", "dmarc")):
        raise Ecart(f"Authentification du mail : {verdicts} (SPF, DKIM et DMARC doivent valoir pass).")
    corps = {"method": "email_code", "email": adresse, "code_request_id": demande.json()["code_request_id"]}
    ouverture = await course.envoie(
        "POST", "/api/v1/sessions", mesure="ouverture par code", json=corps | {"code": code}
    )
    attendu(ouverture, 201, "ouverture par code")
    session_du_code = verifie_le_cookie(ouverture.headers.get("set-cookie"))
    appareils = (await course.envoie("GET", "/api/v1/me/sessions", session_du_code)).json()["items"]
    if {a["opened_with"] for a in appareils} != {"cle", "code"}:
        raise Ecart("La liste des appareils ne distingue pas la clé et le code.")
    retrait = await course.envoie(
        "DELETE", f"/api/v1/me/passkeys/{enregistrement.json()['id']}", session_du_code
    )
    attendu(retrait, 204, "suppression de la clé")
    attendu(
        await course.envoie("GET", "/api/v1/me", session_de_la_cle),
        401,
        "session ouverte par la clé supprimée",
    )
    dire("4. Code reçu et saisi, mail authentifié (SPF, DKIM, DMARC) ; la clé supprimée ferme ses sessions.")

    deuxieme = await course.envoie(
        "POST", "/api/v1/login-codes", mesure="demande de code", json={"email": adresse}
    )
    attendu(deuxieme, 202, "deuxième demande de code")
    faux = corps | {"code_request_id": deuxieme.json()["code_request_id"]}
    for _ in range(ESSAIS_FAUX):
        attendu(
            await course.envoie("POST", "/api/v1/sessions", json=faux | {"code": code_au_hasard()}),
            401,
            "code faux",
            "code_incorrect",
        )
    sixieme = await course.envoie("POST", "/api/v1/sessions", json=faux | {"code": code_au_hasard()})
    attendu(sixieme, 429, "sixième essai faux")
    if not sixieme.headers.get("Retry-After", "").isdigit():
        raise Ecart("Le 429 du sixième essai n'a pas de Retry-After.")
    lea = base.personne(adresse)
    if lea is None:
        raise Ecart("Le compte de l'invitée est introuvable.")
    empreintes = base.empreintes_d_ip(debut, (hote.id, lea), UUID(invitation.json()["id"]))
    if len(empreintes) != 1:
        raise Ecart(f"{len(empreintes)} empreintes d'IP dans les événements de la course, au lieu d'une.")
    dire("5. Cinq codes faux, puis 429 avec Retry-After ; une même empreinte d'IP sur toute la course.")

    attendu(await course.envoie("DELETE", "/api/v1/me", session_du_code), 204, "suppression du compte")
    attendu(await course.envoie("GET", "/api/v1/me", session_du_code), 401, "session après la suppression")
    if traces := base.traces_de(lea):
        raise Ecart(f"Le compte supprimé laisse des lignes : {traces}.")
    for genre, texte in base.textes_des_evenements(debut):
        if "@" in texte or IP_EN_CLAIR.search(texte):
            raise Ecart(f"Un événement `{genre}` porte une adresse ou une IP en clair.")
    dire("6. Compte supprimé sans reste ; aucun événement de sécurité ne porte d'adresse ni d'IP en clair.")


def code_au_hasard() -> str:
    """Le second code n'est jamais lu : un tirage n'a qu'une chance sur un million de tomber juste, et le
    statut le dirait (201 au lieu de 401)."""
    return f"{secrets.randbelow(10**6):06d}"


def bilan(
    durees: Mapping[str, Sequence[float]], dire: Dire, cibles: Mapping[str, int] = CIBLES_MS
) -> bool:
    """Le p95 de chaque route ; vrai si aucune route assez mesurée ne dépasse sa cible."""
    tenu = True
    for route, cible in cibles.items():
        mesures = durees.get(route, [])
        if not mesures:
            continue
        valeur = p95(mesures)
        mesure = f"   {route} : p95 {valeur:.0f} ms sur {len(mesures)} mesure(s)"
        if len(mesures) < ECHANTILLON_MIN:
            dire(f"{mesure}, sans verdict (cible {cible} ms).")
            continue
        tenu = tenu and valeur < cible
        dire(f"{mesure}, cible {cible} ms : {'tenu' if valeur < cible else 'DÉPASSÉ'}.")
    return tenu


async def a_blanc(client: httpx.AsyncClient, base: Base, dire: Dire) -> int:
    pret = await client.get("/api/readyz")
    if pret.status_code != 200:
        raise Refus(f"L'API de l'essai ne répond pas prête (HTTP {pret.status_code}).")
    restes = base.restes()
    dire(f"À blanc : API prête, base de l'essai joignable ; restes d'une course passée : {restes}.")
    return 0


async def course_entiere(
    client: httpx.AsyncClient,
    base: Base,
    cible: Cible,
    boite: str,
    demander: Demander,
    dire: Dire,
    *,
    mesures: int,
    echec_provoque: bool = False,
) -> int:
    """La course, encadrée de deux balayages ; 0 si tout est prouvé et que rien ne reste."""
    course = Course(client, cible, dire)
    creation = base.creation_de_foyer()
    base.balaie()
    try:
        await parcours(course, base, boite, demander, mesures=mesures, echec_provoque=echec_provoque)
        dire("7. Durées :")
        tenu = bilan(course.durees, dire)
    except Ecart as ecart:
        dire(f"ÉCART : {ecart}")
        tenu = False
    finally:
        base.balaie()
        base.retablit_la_creation_de_foyer(creation)
    restes = base.restes()
    if any(restes.values()):
        dire(f"ÉCART : la course laisse {restes}.")
        return 1
    dire("8. Rien ne reste de la course (comptes, foyers, clés, liens).")
    return 0 if tenu else 1


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] = os.environ,
    demander: Demander = input,
    dire: Dire = print,
) -> int:
    lecteur = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    lecteur.add_argument("--boite", help="la boîte de Kamil, sans « + » : prenom@domaine")
    lecteur.add_argument("--a-blanc", action="store_true", help="lectures seules, rien n'est écrit")
    lecteur.add_argument("--mesures", type=int, default=30, choices=range(1, 101), metavar="1-100")
    lecteur.add_argument(
        "--echec-provoque", action="store_true", help="échoue après l'acceptation, puis balaie"
    )
    options = lecteur.parse_args(argv)
    try:
        dsn = environ.get("ESSAI_DSN", "")
        verifie_la_base(dsn)
        if not options.a_blanc:
            adresse_de_l_invitee(options.boite or "", "0" * 12)
        return asyncio.run(_lance(options, dsn, demander, dire))
    except Refus as refus:
        dire(f"REFUS : {refus}")
        return 2
    except (psycopg.Error, httpx.HTTPError) as erreur:
        dire(f"Essai injoignable ({type(erreur).__name__}) : rien n'est prouvé.")
        return 2


async def _lance(options: argparse.Namespace, dsn: str, demander: Demander, dire: Dire) -> int:
    with psycopg.connect(dsn, connect_timeout=DELAI_DE_CONNEXION_S, autocommit=True) as connexion:
        base = Base(connexion)
        async with httpx.AsyncClient(base_url=ESSAI.origine, timeout=httpx.Timeout(20, connect=5)) as client:
            if options.a_blanc:
                connexion.read_only = True
                return await a_blanc(client, base, dire)
            dire("Après la course : lis l'état des deux mails dans la console TEM, puis cherche l'adresse,")
            dire(
                "le code et le lien dans les journaux du conteneur sur la plage de la course : rien ne sort."
            )
            return await course_entiere(
                client,
                base,
                ESSAI,
                options.boite,
                demander,
                dire,
                mesures=options.mesures,
                echec_provoque=options.echec_provoque,
            )


if __name__ == "__main__":
    sys.exit(main())
