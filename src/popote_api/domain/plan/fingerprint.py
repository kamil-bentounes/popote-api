"""La version d'un plan et la graine de sa recherche (spec Cuisiner § 10.3, amendement A8).

La version est l'empreinte des entrées du plan : les mêmes entrées donnent la même version, sur toutes les
machines. Une instance ne porte ni prénom ni identifiant de personne (un cuisinier y est un rang) : la
version n'en dépend pas. La graine sort de la session et des entrées du calcul, jamais de `hash()`, qui
change d'un processus à l'autre.
"""

import hashlib
import json
from dataclasses import asdict
from typing import Final
from uuid import UUID

from popote_api.domain.plan.model import Instance, Plan

# À augmenter quand la recherche change : les mêmes entrées ne donnent plus le même plan.
PLAN_ALGO_VERSION: Final = 1


def fingerprint(instance: Instance) -> str:
    """32 chiffres hexadécimaux : les 16 premiers octets du SHA-256 du JSON canonique des entrées."""
    fields = asdict(instance)
    if not instance.pins:
        # Un plan d'avant les épingles garde sa version : la cuisine ne le croit pas périmé.
        del fields["pins"]
    return _sha256({"algorithm": PLAN_ALGO_VERSION, "instance": fields})[:32]


def replan_version(plan: Plan) -> str:
    """La version d'un plan recalculé : ce qui restait et le plan trouvé. Les mêmes restes, partis d'un autre
    plan, peuvent en trouver un autre, et la base garde un plan par version."""
    placements = [asdict(placement) for placement in sorted(plan.placements, key=lambda p: p.step)]
    return _sha256({"residual": fingerprint(plan.instance), "placements": placements})[:32]


def inputs_hash(version: str, base_version: str | None) -> str:
    """Les entrées d'un calcul : la version du plan voulu et celle du plan d'où il part, s'il y en a un."""
    return _sha256([version, base_version])


def plan_seed(session_id: UUID, hashed_inputs: str) -> int:
    digest = hashlib.sha256(session_id.bytes + bytes.fromhex(hashed_inputs)).digest()
    return int.from_bytes(digest[:8], "big")


def _sha256(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode()).hexdigest()
