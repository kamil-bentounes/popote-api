"""Le dossier du jeu privé, que partagent `ia_exporte_les_retours.py` et `ia_efface_les_retours.py`.

Le dossier (`POPOTE_JEU_PRIVE_DIR`) est hors de tout dépôt : un dossier suivi par git est refusé. Chaque
phrase gardée y est un fichier `retours/<clé>.json` ; la clé et la référence de la personne sont des HMAC
(`POPOTE_JEU_PRIVE_CLE`, au moins 32 caractères) : ni le tour ni la personne ne se lisent dans le dossier, et
la base, qui tient le registre de ce qui y est, retrouve chaque fichier. Un cas tiré d'une phrase pour un jeu
(`<jeu>.jsonl`) porte l'identifiant `retour-<clé>` : il part avec elle.
"""

import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

DIRECTORY_VARIABLE = "POPOTE_JEU_PRIVE_DIR"
KEY_VARIABLE = "POPOTE_JEU_PRIVE_CLE"
MINIMUM_KEY_LENGTH = 32
FEEDBACK_FOLDER = "retours"
CASE_ID = re.compile(r"retour-(?P<key>[0-9a-f]{32})")
FEEDBACK_FILE = re.compile(r"(?P<key>[0-9a-f]{32})\.json")
# Un arrêt brutal peut laisser un fichier temporaire, phrase comprise : le ménage le reconnaît à ce préfixe.
TEMPORARY_PREFIX = ".popote-"

Say = Callable[[str], None]
RunGit = Callable[[list[str]], int]


def _git(arguments: list[str]) -> int:
    if (git := shutil.which("git")) is None:
        raise FileNotFoundError("git")
    return subprocess.run(  # noqa: S603  # des arguments fixes et un chemin
        [git, *arguments], capture_output=True, check=False, timeout=10
    ).returncode


@dataclass(frozen=True)
class Removal:
    """Les fichiers à effacer, et les jeux à réécrire avec les lignes qu'ils gardent."""

    files: tuple[Path, ...]
    rewrites: Mapping[Path, tuple[str, ...]]
    removed_cases: int


@dataclass(frozen=True)
class PrivateSet:
    directory: Path
    key: bytes = field(repr=False)

    def _digest(self, purpose: str, value: UUID) -> str:
        return hmac.new(self.key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()[:32]

    def line_key(self, turn: UUID) -> str:
        return self._digest("tour", turn)

    def person_reference(self, person: UUID) -> str:
        return self._digest("personne", person)

    def write(self, turn: UUID, line: Mapping[str, object]) -> None:
        folder = self.directory / FEEDBACK_FOLDER
        folder.mkdir(mode=0o700, exist_ok=True)
        _replace(folder / f"{self.line_key(turn)}.json", json.dumps(line, ensure_ascii=False, sort_keys=True))

    def removal(self, kept: Collection[UUID]) -> Removal:
        """Tout ce que le registre ne garde pas : les phrases retirées, ce qu'une sortie ratée ou un arrêt
        brutal a laissé. Le sous-dossier `retours` est au script seul : rien d'autre n'y reste."""
        keys = {self.line_key(turn) for turn in kept}
        folder = self.directory / FEEDBACK_FOLDER
        files = tuple(
            sorted(
                [
                    *(
                        path
                        for path in (folder.iterdir() if folder.is_dir() else ())
                        if not ((match := FEEDBACK_FILE.fullmatch(path.name)) and match["key"] in keys)
                    ),
                    *self.directory.glob(f"{TEMPORARY_PREFIX}*.tmp"),
                ]
            )
        )
        rewrites: dict[Path, tuple[str, ...]] = {}
        removed_cases = 0
        for path in sorted(self.directory.glob("*.jsonl")):
            lines = path.read_text(encoding="utf-8").splitlines()
            if len(kept_lines := tuple(line for line in lines if _keeps(line, keys))) < len(lines):
                rewrites[path] = kept_lines
                removed_cases += len(lines) - len(kept_lines)
        return Removal(files, rewrites, removed_cases)

    @staticmethod
    def remove(removal: Removal) -> None:
        for path, lines in removal.rewrites.items():
            _replace(path, "".join(f"{line}\n" for line in lines))
        for path in removal.files:
            path.unlink(missing_ok=True)


def _keeps(line: str, keys: Collection[str]) -> bool:
    """Une ligne de jeu reste, sauf un cas tiré d'une phrase qui n'est plus au registre."""
    try:
        case_id = json.loads(line).get("id")
    except (ValueError, AttributeError):
        return True
    match = CASE_ID.fullmatch(case_id) if isinstance(case_id, str) else None
    return match is None or match["key"] in keys


def _replace(path: Path, text: str) -> None:
    """D'un bloc, par un fichier temporaire renommé : une coupure ne laisse jamais une ligne à moitié."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=TEMPORARY_PREFIX, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def open_private_set(environ: Mapping[str, str], say: Say, git: RunGit = _git) -> PrivateSet | None:
    """Le dossier et la clé, ou `None` après avoir dit pourquoi (rien n'est lu ni écrit)."""
    directory = Path(environ.get(DIRECTORY_VARIABLE, ""))
    key = environ.get(KEY_VARIABLE, "")
    if not directory.is_absolute() or not directory.is_dir():
        say(f"La variable {DIRECTORY_VARIABLE} doit désigner un dossier existant, par un chemin absolu.")
        return None
    try:
        inside_a_repository = git(["-C", str(directory), "rev-parse", "--git-dir"]) == 0
    except (OSError, subprocess.SubprocessError):
        say("git est introuvable : impossible de vérifier que le dossier est hors de tout dépôt.")
        return None
    if inside_a_repository:
        say("Le dossier du jeu privé est dans un dépôt git : refusé, ses phrases ne doivent jamais y entrer.")
        return None
    if len(key) < MINIMUM_KEY_LENGTH:
        say(f"La variable {KEY_VARIABLE} est absente ou fait moins de {MINIMUM_KEY_LENGTH} caractères.")
        return None
    return PrivateSet(directory, key.encode())
