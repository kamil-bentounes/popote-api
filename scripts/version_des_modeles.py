"""Refuse un `llm-config.yaml` changé sans `config_version` plus haute que celle de `main`.

Une version fusionnée nomme un contenu pour toujours (journaux, rapports d'évaluation, coûts) : la
réutiliser ferait dire deux choses au même numéro. Le job `contrat` de la CI le lance avec le fichier de `main`.

    uv run python scripts/version_des_modeles.py --base <fichier de main> --revision src/popote_api/ia/llm-config.yaml
"""

import argparse
import sys
from pathlib import Path

import yaml


def _version(texte: str) -> tuple[int, ...]:
    return tuple(int(partie) for partie in str(yaml.safe_load(texte)["config_version"]).split("."))


def erreur(base: str | None, revision: str) -> str | None:
    if base is None or base == revision or _version(revision) > _version(base):
        return None
    ecrite = ".".join(map(str, _version(base)))
    lue = ".".join(map(str, _version(revision)))
    return f"llm-config.yaml a changé : config_version doit dépasser {ecrite} (lue : {lue})"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--revision", type=Path, required=True)
    arguments = parser.parse_args()
    message = erreur(arguments.base.read_text(encoding="utf-8"), arguments.revision.read_text(encoding="utf-8"))
    if message is not None:
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
