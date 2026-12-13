"""Tests de ops/preuve_banque.py : la preuve sur l'essai ne publie que des nombres et des noms d'énumération,
entre ses repères de docs/preuves-banque.md ; le nom du compte destinataire de N15 ne sort jamais."""

import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import banque_essai
import preuve_banque as outil

from popote_api.security import signature

SECRET = "s" * 32
T0 = 1_765_000_000  # le 6 décembre 2025, UTC
API = "https://api.essai.invalide"
FOYER = UUID("00000000-0000-4000-8000-000000000001")
DSN_LOCAL = "postgresql://postgres:mot-de-passe@127.0.0.1:54322/postgres"
ENV = {outil.VARIABLE_DSN: DSN_LOCAL}
NOM_DU_JOINT = "Compte joint Sam et Léa"
MESURES: dict[str, Any] = {
    "consentements_joints": 1,
    "consentements_perso": 1,
    "lectures_ok": 6,
    "lectures_partial": 1,
    "lectures_unreachable": 0,
    "lectures_rate_limited": 1,
    "lectures_lost_access": 0,
    "lectures_failed": 0,
    "lecture_p50_ms": 1200,
    "lecture_p95_ms": 4100,
    "en_tetes_psu_exiges": ["Psu-Ip-Address", "Psu-User-Agent"],
    "types_de_solde": ["CLBD", "ITAV"],
    "pages_max": 3,
    "operations_gardees": 214,
    "operations_sans_date": 0,
    "en_attente_max_par_lecture": 2,
    "joint_lu": True,
    "requetes_sans_psu_max_par_lecture": 4,
    "requetes_24h_jusqu_au_premier_429": 5,
}
BILAN = {
    "read": 1, "failed": 0, "rate_limited": 0, "lost_access": 0, "closed": 0, "closure_failed": 0,
    "remaining": 0, "stale": 0, "cron_alive": True,
}  # fmt: skip
DOCUMENT = """# Preuves

<!-- essai:reel:debut -->
Relevé de K0.
<!-- essai:reel:fin -->

## Preuve : bac à sable

<!-- preuve:bac-a-sable:debut -->
Pas encore relevée.
<!-- preuve:bac-a-sable:fin -->

## Preuve : réelle

<!-- preuve:reel:debut -->
Pas encore relevée.
<!-- preuve:reel:fin -->
"""

Vue = tuple[str, Mapping[str, str], bytes]


class FausseBase:
    def __init__(self, mesures: Mapping[str, Any] | None = MESURES, n15: tuple[int, int] = (7, 0)) -> None:
        self._mesures = None if mesures is None else dict(mesures)
        self._n15 = n15
        self.noms: list[str] = []

    def mesures(self, foyer: UUID) -> dict[str, Any] | None:
        assert foyer == FOYER
        return self._mesures

    def n15(self, foyer: UUID, nom: str) -> tuple[int, int]:
        assert foyer == FOYER
        self.noms.append(nom)
        return self._n15


class Banc:
    def __init__(
        self,
        tmp_path: Path,
        base: FausseBase | None = None,
        reponse: tuple[int, bytes] = (200, json.dumps(BILAN).encode()),
        duree_de_la_passe: float = 2.5,
        saisie: str = NOM_DU_JOINT,
    ) -> None:
        self.base = base or FausseBase()
        self.document = tmp_path / "preuves-banque.md"
        self.document.write_text(DOCUMENT, encoding="utf-8")
        self.ouvertures: list[str] = []
        self.envois: list[Vue] = []
        self.invites: list[str] = []
        self._reponse = reponse
        self._instants = iter([100.0, 100.0 + duree_de_la_passe])
        self._saisie = saisie

    @contextmanager
    def ouvre(self, dsn: str) -> Iterator[FausseBase]:
        self.ouvertures.append(dsn)
        yield self.base

    def transmet(self, url: str, en_tetes: Mapping[str, str], corps: bytes) -> tuple[int, bytes]:
        self.envois.append((url, dict(en_tetes), corps))
        return self._reponse

    def demande(self, invite: str) -> str:
        self.invites.append(invite)
        return self._saisie

    def horloge(self) -> float:
        return next(self._instants)

    def lance(self, argv: Sequence[str], environ: Mapping[str, str] = ENV) -> int:
        return outil.main(
            argv,
            environ,
            T0,
            ouvre=self.ouvre,
            transmet=self.transmet,
            demande=self.demande,
            horloge=self.horloge,
            document=self.document,
        )

    def section(self, mode: str) -> str:
        texte = self.document.read_text(encoding="utf-8")
        return texte.split(f"<!-- preuve:{mode}:debut -->")[1].split(f"<!-- preuve:{mode}:fin -->")[0]


@pytest.fixture
def banc(tmp_path: Path) -> Banc:
    return Banc(tmp_path)


class TestLesArguments:
    @pytest.mark.parametrize(
        "argv",
        [
            [str(FOYER)],
            ["--bac-a-sable", "--reel", str(FOYER)],
            ["--reel", "pas-un-uuid"],
            ["--reel", str(FOYER), "--passe", "http://api.essai.invalide"],
            ["--reel", str(FOYER), "--inconnue"],
        ],
    )
    def test_un_usage_invalide_sort_en_2_sans_rien_ouvrir(
        self, banc: Banc, argv: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert banc.lance(argv) == 2
        assert banc.ouvertures == [] and banc.envois == []
        assert "Usage" in capsys.readouterr().err

    def test_la_prod_est_refusee_avant_toute_ouverture(self, banc: Banc) -> None:
        prod = {
            outil.VARIABLE_DSN: "postgresql://postgres:x@db.mjlxfffdirlqmmjzhorg.supabase.co:5432/postgres"
        }

        assert banc.lance(["--reel", str(FOYER)], prod) == 2
        assert banc.ouvertures == []

    def test_la_passe_demande_le_secret_interne(self, banc: Banc, capsys: pytest.CaptureFixture[str]) -> None:
        assert banc.lance(["--reel", str(FOYER), "--passe", API]) == 2
        assert banc.envois == [] and banc.ouvertures == []
        assert outil.VARIABLE_SECRET not in capsys.readouterr().out


class TestLeReleve:
    def test_ecrit_les_nombres_dans_la_section_du_mode_et_rien_ailleurs(
        self, banc: Banc, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert banc.lance(["--reel", str(FOYER)]) == 0

        section = banc.section("reel")
        assert "Relevé le 2025-12-06." in section
        assert "| N4 | `types_de_solde` | CLBD, ITAV |" in section
        assert "| N8 | `joint_lu` | oui |" in section
        assert "| C5 | `lecture_p95_ms` | 4100 |" in section
        assert "| N13 | `requetes_24h_jusqu_au_premier_429` | 5 |" in section
        assert banc.section("bac-a-sable") == "\nPas encore relevée.\n"
        assert (
            "<!-- essai:reel:debut -->\nRelevé de K0.\n<!-- essai:reel:fin -->" in banc.document.read_text()
        )
        assert "types_de_solde : CLBD, ITAV" in capsys.readouterr().out

    def test_a_blanc_affiche_sans_rien_ecrire(self, banc: Banc, capsys: pytest.CaptureFixture[str]) -> None:
        assert banc.lance(["--bac-a-sable", str(FOYER), "--a-blanc"]) == 0

        assert banc.document.read_text(encoding="utf-8") == DOCUMENT
        assert "lectures_ok : 6" in capsys.readouterr().out

    def test_une_mesure_absente_n_est_pas_ecrite(self, tmp_path: Path) -> None:
        sans_lecture = MESURES | {"lecture_p50_ms": None, "lecture_p95_ms": None}
        banc = Banc(tmp_path, FausseBase(sans_lecture | {"requetes_24h_jusqu_au_premier_429": None}))

        assert banc.lance(["--reel", str(FOYER)]) == 0
        assert "lecture_p95_ms" not in banc.section("reel")
        assert "premier_429" not in banc.section("reel")

    def test_un_foyer_sans_consentement_n_a_rien_a_prouver(self, tmp_path: Path) -> None:
        banc = Banc(tmp_path, FausseBase(None))

        assert banc.lance(["--reel", str(FOYER)]) == 1
        assert banc.document.read_text(encoding="utf-8") == DOCUMENT

    def test_un_document_sans_ses_reperes_est_refuse(self, banc: Banc) -> None:
        banc.document.write_text("# Preuves\n", encoding="utf-8")

        assert banc.lance(["--reel", str(FOYER)]) == 2
        assert banc.document.read_text(encoding="utf-8") == "# Preuves\n"

    def test_une_valeur_en_forme_d_iban_n_entre_jamais(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        iban = "FR76" + "3000600001" + "1234567890189"
        banc = Banc(tmp_path, FausseBase(MESURES | {"en_tetes_psu_exiges": [iban]}))

        assert banc.lance(["--reel", str(FOYER)]) == 2
        assert banc.document.read_text(encoding="utf-8") == DOCUMENT
        assert iban not in capsys.readouterr().err

    def test_une_erreur_de_la_base_ne_dit_que_son_code(
        self, banc: Banc, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def mesures(_: UUID) -> dict[str, Any]:
            raise psycopg.errors.InsufficientPrivilege(f"connexion {DSN_LOCAL} refusée")

        banc.base.mesures = mesures  # type: ignore[method-assign]

        assert banc.lance(["--reel", str(FOYER)]) == 2
        erreur = capsys.readouterr().err
        assert "42501" in erreur and "mot-de-passe" not in erreur


class TestN15:
    def test_le_nom_est_saisi_cache_compte_en_base_et_ne_sort_jamais(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        banc = Banc(tmp_path, FausseBase(n15=(7, 2)))

        assert banc.lance(["--reel", str(FOYER), "--n15"]) == 0

        assert banc.base.noms == ["COMPTE JOINT SAM ET LÉA"]
        assert len(banc.invites) == 1 and NOM_DU_JOINT not in banc.invites[0]
        assert "| N15 | `virements_sortants_perso` | 7 |" in banc.section("reel")
        assert "| N15 | `dont_nomment_le_joint` | 2 |" in banc.section("reel")
        sorties = capsys.readouterr()
        traces = sorties.out + sorties.err + banc.document.read_text(encoding="utf-8")
        assert NOM_DU_JOINT.upper() not in traces.upper()

    @pytest.mark.parametrize("saisie", ["", "  ", "AB"])
    def test_un_nom_trop_court_est_refuse(self, tmp_path: Path, saisie: str) -> None:
        banc = Banc(tmp_path, saisie=saisie)

        assert banc.lance(["--reel", str(FOYER), "--n15"]) == 2
        assert banc.base.noms == [] and banc.ouvertures == []


class TestLaPasse:
    def test_la_passe_signee_est_chronometree_avant_le_releve(self, tmp_path: Path) -> None:
        banc = Banc(tmp_path, duree_de_la_passe=12.3456)

        assert (
            banc.lance(["--bac-a-sable", str(FOYER), "--passe", API], ENV | {outil.VARIABLE_SECRET: SECRET})
            == 0
        )

        ((url, en_tetes, corps),) = banc.envois
        assert url == API + "/internal/budget/readings" and corps == b"{}"
        attendu = signature.signe(SECRET.encode(), "POST", b"/internal/budget/readings", b"{}", T0)
        assert en_tetes[signature.EN_TETE] == attendu
        assert "| C5 | `passe_ms` | 12346 |" in banc.section("bac-a-sable")

    def test_une_passe_de_plus_de_18_secondes_est_ecrite_et_fait_echouer(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        banc = Banc(tmp_path, duree_de_la_passe=18.001)

        assert banc.lance(["--reel", str(FOYER), "--passe", API], ENV | {outil.VARIABLE_SECRET: SECRET}) == 1
        assert "| C5 | `passe_ms` | 18001 |" in banc.section("reel")
        assert "18 s" in capsys.readouterr().err

    @pytest.mark.parametrize("reponse", [(404, b""), (200, b"{}"), (200, b"pas du json")])
    def test_une_reponse_inattendue_arrete_tout(self, tmp_path: Path, reponse: tuple[int, bytes]) -> None:
        banc = Banc(tmp_path, reponse=reponse)

        assert banc.lance(["--reel", str(FOYER), "--passe", API], ENV | {outil.VARIABLE_SECRET: SECRET}) == 2
        assert banc.ouvertures == [] and banc.document.read_text(encoding="utf-8") == DOCUMENT


def test_les_releves_suivent_l_ordre_et_les_inconnues_du_plan() -> None:
    releves = outil.releves_de(MESURES)

    assert [r.cle for r in releves] == list(MESURES)
    assert {r.inconnue for r in releves} <= {"K9", "C5", "N3", "N4", "N5", "N6", "N8", "N13"}
    assert all(isinstance(r, banque_essai.Releve) for r in releves)


def test_une_mesure_inconnue_est_refusee() -> None:
    with pytest.raises(KeyError):
        outil.releves_de(MESURES | {"libelle": "CB BOULANGERIE"})


@pytest.mark.parametrize("mode", ["bac-a-sable", "reel"])
def test_le_vrai_document_a_la_section_de_chaque_preuve(tmp_path: Path, mode: str) -> None:
    vrai = outil.DOCUMENT.read_text(encoding="utf-8")
    banc = Banc(tmp_path)
    banc.document.write_text(vrai, encoding="utf-8")

    assert banc.lance([f"--{mode}", str(FOYER)]) == 0

    apres = banc.document.read_text(encoding="utf-8")
    assert "| C5 | `lecture_p95_ms` | 4100 |" in banc.section(mode)
    assert apres.split("## La preuve de bout en bout")[0] == vrai.split("## La preuve de bout en bout")[0]
