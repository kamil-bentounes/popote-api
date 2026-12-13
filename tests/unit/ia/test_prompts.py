"""Les prompts versionnés (plan 0.5 IA, § Les prompts) : une version fusionnée ne change jamais, son
empreinte SHA-256 est gardée dans `prompts.lock` ; un changement est un nouveau fichier `v<N+1>`."""

import hashlib
import re
from pathlib import Path

import popote_api.ia

IA = Path(popote_api.ia.__file__).parent
PROMPTS = IA / "prompts"
NAME = re.compile(r"[a-z_]+/[a-z_]+\.v[1-9][0-9]*\.md")


def test_chaque_prompt_a_son_empreinte_et_aucun_n_a_change() -> None:
    current = {
        path.relative_to(PROMPTS).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in PROMPTS.rglob("*.md")
    }
    locked = {}
    for line in (IA / "prompts.lock").read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ")
        locked[name] = digest

    assert current == locked


def test_un_prompt_est_nomme_par_son_graphe_et_sa_version() -> None:
    names = [path.relative_to(PROMPTS).as_posix() for path in PROMPTS.rglob("*.md")]

    assert names and all(NAME.fullmatch(name) for name in names), names
