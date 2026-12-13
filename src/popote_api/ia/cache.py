"""Le cache de résultats de l'assistant (§ 9b du routeur) : une lecture déterministe déjà faite pour le
foyer se réutilise sans rappeler le modèle.

La clé est une empreinte de ce qui fait la lecture : la tâche, la version du prompt, l'empreinte du schéma de
sortie, la version de la table de correspondance et l'entrée normalisée. Un changement de l'un d'eux en fait
une autre lecture. Ni l'image, ni la page, ni le texte d'entrée ne vont en base : la clé et la lecture rendue.
Par foyer, une lecture non validée vit 10 minutes, validée 30 jours (migration 0314) ; la validation désigne
la lecture rendue par son empreinte, jamais « ce qui est sous la clé ». `base.connexion()` : les fonctions
sont réservées à `popote_api` et vérifient elles-mêmes que la personne est du foyer.
"""

import hashlib
import json
import unicodedata
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel

from popote_api.ia.trace import Mode
from popote_api.infra.db import Base

READ = "select resultat, empreinte, maillon, mode from private.ia_cache_lit(%s, %s, %s)"
KEEP = "select private.ia_cache_garde(%s, %s, %s, %s, %s, %s, %s, %s, %s)"
VALIDATE = "select private.ia_cache_valide(%s, %s, %s, %s) as validated"

_DEFAULT_PORTS = {"http": 80, "https": 443}
# Les paramètres qui disent d'où vient la visite, pas quelle page : deux liens partagés vers la même recette.
_TRACKING = frozenset({"fbclid", "gclid"})


@dataclass(frozen=True, slots=True, kw_only=True)
class CacheInput:
    """Ce que le nœud sait de sa lecture ; le routeur y ajoute la tâche et le schéma."""

    prompt_version: str
    table_version: str
    normalized_input: str


@dataclass(frozen=True, slots=True)
class CachedReading:
    result: Any
    fingerprint: str
    link: str
    mode: Mode


@dataclass(frozen=True, slots=True)
class CacheToken:
    """Ce que le nœud rend à la validation : la clé, et l'empreinte de la lecture que la personne a vue."""

    key: str
    fingerprint: str


def result_key(task: str, schema: type[BaseModel], cache_input: CacheInput) -> str:
    # Un tableau JSON, pas une concaténation : aucun composant ne peut déborder sur le suivant.
    material = json.dumps(
        [
            task,
            cache_input.prompt_version,
            _schema_fingerprint(schema),
            cache_input.table_version,
            cache_input.normalized_input,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode()).hexdigest()


def _schema_fingerprint(schema: type[BaseModel]) -> str:
    return _json_fingerprint(schema.model_json_schema())


def result_fingerprint(result: Any) -> str:
    return _json_fingerprint(result)


def _json_fingerprint(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def normalized_text(text: str) -> str:
    """Les mêmes mots, quels que soient les espaces et la forme des accents."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def canonical_url(url: str) -> str:
    """Schéma et hôte en minuscules, sans port par défaut, sans fragment, sans paramètre de suivi, les
    paramètres dans l'ordre ; le chemin garde sa casse (un serveur peut la distinguer)."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        raise ValueError("ce lien n'est pas celui d'une page web")
    # Sans l'identifiant (`sam:secret@`) : il n'entre pas dans la clé. Une adresse IPv6 garde ses crochets.
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if parts.port is not None and parts.port != _DEFAULT_PORTS[scheme]:
        host = f"{host}:{parts.port}"
    query = sorted(
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
        if name not in _TRACKING and not name.startswith("utm_")
    )
    return urlunsplit((scheme, host, parts.path or "/", urlencode(query), ""))


def normalized_page(url: str, rendered_text: str) -> str:
    """L'URL canonique et l'empreinte du texte rendu : la même page modifiée est une autre lecture."""
    fingerprint = hashlib.sha256(normalized_text(rendered_text).encode()).hexdigest()
    return f"{canonical_url(url)}\n{fingerprint}"


def normalized_photo(reencoded: bytes) -> str:
    """L'image ré-encodée (sans métadonnées) : la même photo envoyée deux fois a la même empreinte."""
    return hashlib.sha256(reencoded).hexdigest()


async def read(base: Base, household_id: UUID, person_id: UUID, key: str) -> CachedReading | None:
    async with base.connexion() as cursor:
        await cursor.execute(READ, (household_id, person_id, key))
        row = await cursor.fetchone()
    if row is None:
        return None
    return CachedReading(row["resultat"], row["empreinte"], row["maillon"], Mode(row["mode"]))


async def keep(
    base: Base,
    household_id: UUID,
    person_id: UUID,
    key: str,
    task: str,
    reading: CachedReading,
    replacing: str | None,
) -> None:
    """Une lecture non validée : elle vit 10 minutes, et ne remplace une lecture validée que si c'est celle
    d'empreinte `replacing`."""
    async with base.connexion() as cursor:
        await cursor.execute(
            KEEP,
            (
                household_id,
                person_id,
                key,
                task,
                reading.link,
                str(reading.mode),
                Jsonb(reading.result),
                reading.fingerprint,
                replacing,
            ),
        )


async def validate(base: Base, household_id: UUID, person_id: UUID, token: CacheToken) -> bool:
    """La personne a validé la lecture : elle est gardée 30 jours, à son nom. Faux si elle a expiré ou si une
    autre l'a remplacée sous la même clé."""
    async with base.connexion() as cursor:
        await cursor.execute(VALIDATE, (household_id, person_id, token.key, token.fingerprint))
        row = await cursor.fetchone()
    return row is not None and bool(row["validated"])
