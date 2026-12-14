"""Le dossier du jeu privé (`ops/_jeu_prive.py`, plan des évaluations de l'IA, § 5.2, I14c), sans base.

Le dossier est refusé dans un dépôt git, sans clé ou par un chemin relatif ; ni le tour ni la personne ne se
lisent dans un nom de fichier ou une référence ; le ménage ne garde que ce que le registre connaît. La sortie
et le ménage contre la base sont dans `tests/authz/test_ia_retours.py`.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

from _jeu_prive import DIRECTORY_VARIABLE, KEY_VARIABLE, PrivateSet, open_private_set

KEY = "une-cle-d-essai-de-trente-deux-caracteres"  # pas un secret : celle des tests


def opened(directory: Path, key: str = KEY) -> tuple[PrivateSet | None, list[str]]:
    said: list[str] = []
    environ = {DIRECTORY_VARIABLE: str(directory), KEY_VARIABLE: key}
    return open_private_set(environ, said.append), said


def test_un_dossier_hors_depot_et_une_cle_ouvrent_le_jeu(tmp_path: Path) -> None:
    private_set, said = opened(tmp_path)

    assert private_set == PrivateSet(tmp_path, KEY.encode())
    assert said == []


@pytest.mark.skipif(shutil.which("git") is None, reason="git absent")
def test_un_dossier_dans_un_depot_git_est_refuse(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    inside = tmp_path / "jeu"
    inside.mkdir()

    private_set, said = opened(inside)

    assert private_set is None
    assert said == [
        "Le dossier du jeu privé est dans un dépôt git : refusé, ses phrases ne doivent jamais y entrer."
    ]


def test_sans_git_le_dossier_n_est_pas_verifie_et_il_est_refuse(tmp_path: Path) -> None:
    def missing(_: list[str]) -> int:
        raise FileNotFoundError("git")

    said: list[str] = []
    environ = {DIRECTORY_VARIABLE: str(tmp_path), KEY_VARIABLE: KEY}

    assert open_private_set(environ, said.append, missing) is None
    assert "git est introuvable" in said[0]


@pytest.mark.parametrize("directory", ["", "relatif/jeu", "/n/existe/pas"])
def test_un_dossier_absent_ou_relatif_est_refuse(directory: str) -> None:
    private_set, said = opened(Path(directory))

    assert private_set is None
    assert DIRECTORY_VARIABLE in said[0]


@pytest.mark.parametrize("key", ["", "trop-courte"])
def test_une_cle_absente_ou_courte_est_refusee(tmp_path: Path, key: str) -> None:
    private_set, said = opened(tmp_path, key)

    assert private_set is None
    assert KEY_VARIABLE in said[0]


def test_ni_le_tour_ni_la_personne_ne_se_lisent_et_la_cle_change_tout(tmp_path: Path) -> None:
    one = UUID("6f1f0c3e-2b7a-4c2e-9d55-0a1b2c3d4e5f")
    private_set = PrivateSet(tmp_path, KEY.encode())
    other_key = PrivateSet(tmp_path, b"une-autre-cle-de-trente-deux-caracteres")

    assert private_set.line_key(one) == private_set.line_key(one)
    assert private_set.line_key(one) != private_set.person_reference(one)
    assert private_set.line_key(one) != other_key.line_key(one)
    for derived in (private_set.line_key(one), private_set.person_reference(one)):
        assert len(derived) == 32
        assert one.hex[:8] not in derived


def test_le_menage_ne_garde_que_ce_que_le_registre_connait(tmp_path: Path) -> None:
    private_set = PrivateSet(tmp_path, KEY.encode())
    kept, retired = uuid4(), uuid4()
    for turn in (kept, retired):
        private_set.write(turn, {"phrase": "⟦n1⟧ a mangé une soupe"})
    (tmp_path / "retours" / f".popote-{uuid4().hex}.tmp").write_text("⟦n1⟧ a mangé, puis l'arrêt brutal")
    (tmp_path / f".popote-{uuid4().hex}.tmp").write_text('{"id": "retour-…"}')
    notes = tmp_path / "notes.txt"
    notes.write_text("à côté du jeu, à garder")
    cases = tmp_path / "estimer.jsonl"
    lines = [
        json.dumps({"id": f"retour-{private_set.line_key(kept)}"}),
        json.dumps({"id": f"retour-{private_set.line_key(retired)}"}),
        json.dumps({"id": "soupe-01"}),
        "",
    ]
    cases.write_text("\n".join(lines) + "\n")

    removal = private_set.removal([kept])
    private_set.remove(removal)

    assert removal.removed_cases == 1
    assert [path.name for path in (tmp_path / "retours").iterdir()] == [f"{private_set.line_key(kept)}.json"]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["estimer.jsonl", "notes.txt", "retours"]
    assert cases.read_text().splitlines() == [lines[0], lines[2], ""]
    assert private_set.removal([kept]) == type(removal)((), {}, 0)


def test_une_ecriture_ratee_ne_laisse_rien(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    private_set = PrivateSet(tmp_path, KEY.encode())

    def full(*_: object) -> None:
        raise OSError("disque plein")

    monkeypatch.setattr("os.replace", full)
    with pytest.raises(OSError, match="disque plein"):
        private_set.write(uuid4(), {"phrase": "une soupe"})

    assert list((tmp_path / "retours").iterdir()) == []


def test_la_cle_ne_s_affiche_pas(tmp_path: Path) -> None:
    assert KEY not in repr(PrivateSet(tmp_path, KEY.encode()))
