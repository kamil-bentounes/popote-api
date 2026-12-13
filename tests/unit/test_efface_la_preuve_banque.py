"""Tests de ops/efface_la_preuve_banque.py : rien n'est effacé tant que la banque n'a pas confirmé chaque
fermeture ; puis le foyer d'essai seul, et le compte de ce qui reste."""

import json
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import efface_la_preuve_banque as outil

from popote_api.security import signature

SECRET = "s" * 32
T0 = 1_700_000_000
API = "https://api.essai.invalide"
FOYER = UUID("00000000-0000-4000-8000-000000000001")
DSN_LOCAL = "postgresql://postgres:mot-de-passe@127.0.0.1:54322/postgres"
ENV = {outil.VARIABLE_SECRET: SECRET, outil.VARIABLE_DSN: DSN_LOCAL}
S3 = {"S3_BUCKET": "seau", "S3_ACCESS_KEY": "cle-d-acces", "S3_SECRET_KEY": "cle-secrete"}
EFFACE_OK = {"status": "ok", "operations": 12, "balances": 1, "accounts": 1, "authorizations": 2}
RIEN_NE_RESTE = dict.fromkeys(outil.DOIVENT_ETRE_VIDES, 0) | dict.fromkeys(outil.RESIDUS_PERMIS, 3)

Vue = tuple[str, Mapping[str, str], bytes]
Appel = tuple[list[str], Mapping[str, str]]


class FausseBase:
    def __init__(
        self,
        *,
        ouverts: int = 0,
        fermetures: Sequence[tuple[UUID, bool]] = (),
        efface: Mapping[str, Any] = EFFACE_OK,
        restes: Mapping[str, int] = RIEN_NE_RESTE,
    ) -> None:
        self._ouverts, self._fermetures = ouverts, list(fermetures)
        self._efface, self._restes = dict(efface), dict(restes)
        self.effaces: list[UUID] = []

    def acces_ouverts(self, foyer: UUID) -> int:
        assert foyer == FOYER
        return self._ouverts

    def fermetures(self, foyer: UUID) -> list[tuple[UUID, bool]]:
        assert foyer == FOYER
        return self._fermetures

    def efface(self, foyer: UUID) -> dict[str, Any]:
        self.effaces.append(foyer)
        return self._efface

    def restes(self, foyer: UUID) -> dict[str, int]:
        assert self.effaces == [foyer]
        return self._restes


def ouverture(base: FausseBase, dsns: list[str] | None = None) -> outil.Ouverture:
    @contextmanager
    def ouvre(dsn: str) -> Iterator[outil.BaseDeLEssai]:
        if dsns is not None:
            dsns.append(dsn)
        yield base

    return ouvre


def banque(vues: list[Vue], **issues: int) -> Callable[[str, Mapping[str, str], bytes], tuple[int, bytes]]:
    """La route rend chaque fermeture du lot dans l'issue nommée, `closed` par défaut."""

    def transmet(url: str, en_tetes: Mapping[str, str], envoye: bytes) -> tuple[int, bytes]:
        vues.append((url, en_tetes, envoye))
        lot = len(json.loads(envoye)["closures"])
        bilan = dict.fromkeys(outil.ISSUES, 0) | issues
        bilan["closed"] = lot - sum(issues.values())
        return 200, json.dumps(bilan).encode()

    return transmet


def fermees(nombre: int) -> list[tuple[UUID, bool]]:
    return [(uuid4(), True) for _ in range(nombre)]


def lance(
    base: FausseBase,
    *options: str,
    environ: Mapping[str, str] = ENV,
    transmet: Callable[[str, Mapping[str, str], bytes], tuple[int, bytes]] | None = None,
    lancement: outil.Lancement | None = None,
) -> int:
    def jamais(commande: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
        raise AssertionError("le seau n'est pas touché")

    return outil.main(
        [API, str(FOYER), *options],
        environ,
        T0,
        ouverture(base),
        transmet or banque([]),
        lancement or jamais,
    )


class TestLOrdreDuPlan:
    def test_un_acces_ouvert_arrete_tout_avant_la_banque(self, capsys: pytest.CaptureFixture[str]) -> None:
        base, vues = FausseBase(ouverts=1, fermetures=fermees(1)), []

        assert lance(base, transmet=banque(vues)) == 1
        assert vues == [] and base.effaces == []
        assert "débrancher dans l'appli" in capsys.readouterr().err

    def test_une_session_pas_encore_fermee_renvoie_a_la_passe_de_fermeture(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        base, vues = FausseBase(fermetures=[*fermees(2), (uuid4(), False)]), []

        assert lance(base, transmet=banque(vues)) == 1
        assert vues == [] and base.effaces == []
        assert "ops/lit_le_budget.py" in capsys.readouterr().err

    @pytest.mark.parametrize("issue", ["open", "unverified", "unchecked"])
    def test_une_seule_fermeture_non_confirmee_n_efface_rien(self, issue: str) -> None:
        base = FausseBase(fermetures=fermees(3))

        assert lance(base, transmet=banque([], **{issue: 1})) == 1
        assert base.effaces == []

    def test_toutes_confirmees_le_foyer_est_efface_puis_le_rappel_de_g7(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        base = FausseBase(fermetures=fermees(3))

        assert lance(base) == 0
        assert base.effaces == [FOYER]
        sortie = capsys.readouterr().out
        assert "12 opération(s)" in sortie and "budget_bank_closure : 3" in sortie
        assert sortie.rstrip().endswith(outil.RAPPEL_G7)

    def test_sans_aucune_session_rien_n_est_demande_a_la_banque(self) -> None:
        base, vues = FausseBase(), []

        assert lance(base, transmet=banque(vues)) == 0
        assert vues == [] and base.effaces == [FOYER]

    @pytest.mark.parametrize("statut", ["acces_ouvert", "fermeture_en_cours", "introuvable"])
    def test_un_refus_de_la_base_donne_1(self, statut: str) -> None:
        assert lance(FausseBase(efface={"status": statut})) == 1

    @pytest.mark.parametrize("table", outil.DOIVENT_ETRE_VIDES)
    def test_une_donnee_lue_qui_reste_donne_1(self, table: str, capsys: pytest.CaptureFixture[str]) -> None:
        assert lance(FausseBase(restes=RIEN_NE_RESTE | {table: 1})) == 1
        assert table in capsys.readouterr().err

    def test_a_blanc_verifie_chez_la_banque_et_n_efface_rien(self) -> None:
        base, vues = FausseBase(fermetures=fermees(2)), []

        assert (
            lance(base, "--a-blanc", "--archives", "2026-12-14", environ=ENV | S3, transmet=banque(vues)) == 0
        )
        assert len(vues) == 1 and base.effaces == []


class TestLaVerificationChezLaBanque:
    def test_par_lots_de_vingt_chacun_signe_pour_la_route(self) -> None:
        fermetures, vues = fermees(45), []

        assert lance(FausseBase(fermetures=fermetures), transmet=banque(vues)) == 0
        assert [len(json.loads(envoye)["closures"]) for _, _, envoye in vues] == [20, 20, 5]
        envoyees = [f for _, _, envoye in vues for f in json.loads(envoye)["closures"]]
        assert envoyees == [str(f) for f, _ in fermetures]
        for url, en_tetes, envoye in vues:
            assert url == API + outil.CHEMIN
            lu = signature.lit_l_en_tete(en_tetes[signature.EN_TETE], T0)
            signature.verifie([SECRET.encode()], lu, "POST", outil.CHEMIN.encode(), envoye)

    @pytest.mark.parametrize(
        ("statut", "corps"),
        [
            pytest.param(404, b"", id="introuvable"),
            pytest.param(503, b"", id="banque-indisponible"),
            pytest.param(200, b"<html>", id="illisible"),
            pytest.param(200, b"[]", id="pas-un-objet"),
            pytest.param(200, json.dumps({"closed": 1}).encode(), id="incomplet"),
            pytest.param(200, json.dumps(dict.fromkeys(outil.ISSUES, "0")).encode(), id="nombre-en-texte"),
        ],
    )
    def test_une_reponse_inattendue_donne_2_sans_rien_effacer(self, statut: int, corps: bytes) -> None:
        base = FausseBase(fermetures=fermees(1))

        assert lance(base, transmet=lambda url, en_tetes, envoye: (statut, corps)) == 2
        assert base.effaces == []


class TestLesGardeFous:
    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param([API], id="sans-foyer"),
            pytest.param([API, "pas-un-uuid"], id="foyer-invalide"),
            pytest.param(["http://api.essai.invalide", str(FOYER)], id="http-distant"),
            pytest.param([API, str(FOYER), "--tout"], id="option-inconnue"),
            pytest.param([API, str(FOYER), "--archives", "14/12/2026"], id="jour-mal-ecrit"),
            pytest.param([API, str(FOYER), "--archives", "2026-02-30"], id="jour-inexistant"),
        ],
    )
    def test_un_appel_mal_forme_ne_touche_a_rien(self, argv: list[str]) -> None:
        dsns: list[str] = []
        assert outil.main(argv, ENV, T0, ouverture(FausseBase(), dsns), banque([])) == 2
        assert dsns == []

    @pytest.mark.parametrize(
        ("environ", "raison"),
        [
            pytest.param({outil.VARIABLE_DSN: DSN_LOCAL}, "secret", id="sans-secret"),
            pytest.param(ENV | {outil.VARIABLE_SECRET: "court"}, "secret", id="secret-court"),
            pytest.param({outil.VARIABLE_SECRET: SECRET}, "vide", id="sans-dsn"),
            pytest.param(
                ENV
                | {outil.VARIABLE_DSN: "postgresql://postgres@db.mjlxfffdirlqmmjzhorg.supabase.co/postgres"},
                "prod",
                id="prod",
            ),
            pytest.param(
                ENV
                | {
                    outil.VARIABLE_DSN: "postgresql://postgres@db.autreautreautreautre.supabase.co/postgres",
                    outil.VARIABLE_REF: "essaiessaiessaiessai",
                },
                "liste",
                id="hors-de-l-essai",
            ),
        ],
    )
    def test_une_cible_ou_un_secret_refuse_ne_se_connecte_pas(
        self, environ: dict[str, str], raison: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        dsns: list[str] = []
        assert outil.main([API, str(FOYER)], environ, T0, ouverture(FausseBase(), dsns), banque([])) == 2
        assert dsns == [] and raison in capsys.readouterr().err

    def test_la_base_de_l_essai_nommee_par_sa_ref_est_permise(self) -> None:
        dsn = "postgresql://postgres.essaiessaiessaiessai@aws-0-eu-west-3.pooler.supabase.com:5432/postgres"
        dsns: list[str] = []
        environ = ENV | {outil.VARIABLE_DSN: dsn, outil.VARIABLE_REF: "essaiessaiessaiessai"}

        assert outil.main([API, str(FOYER)], environ, T0, ouverture(FausseBase(), dsns), banque([])) == 0
        assert dsns == [dsn]

    def test_une_erreur_de_la_base_ne_montre_que_son_code(self, capsys: pytest.CaptureFixture[str]) -> None:
        @contextmanager
        def ouvre(dsn: str) -> Iterator[outil.BaseDeLEssai]:
            raise psycopg.OperationalError(f"connexion refusée pour {dsn}")
            yield FausseBase()

        assert outil.main([API, str(FOYER)], ENV, T0, ouvre, banque([])) == 2
        erreur = capsys.readouterr().err
        assert "mot-de-passe" not in erreur and "code inconnu" in erreur


class TestLesArchivesDeLaNuit:
    JOUR = "2026-12-14"
    CLES = (f"essai/popote-{JOUR}T0230Z.tar.age", f"essai/popote-{JOUR}T1415Z.tar.age")

    def seau(
        self,
        appels: list[tuple[list[str], Mapping[str, str]]],
        listes: list[Any],
        code_de_suppression: int = 0,
    ) -> outil.Lancement:
        def lancement(commande: Sequence[str], environ: Mapping[str, str]) -> tuple[int, str]:
            appels.append((list(commande), environ))
            if "list-objects-v2" in commande:
                liste = listes.pop(0)
                return 0, liste if isinstance(liste, str) else json.dumps(liste)
            return code_de_suppression, ""

        return lancement

    def test_supprime_les_archives_du_jour_et_verifie_le_seau_vide(self) -> None:
        appels: list[Appel] = []

        code = lance(
            FausseBase(),
            "--archives",
            self.JOUR,
            environ=ENV | S3,
            lancement=self.seau(appels, [list(self.CLES), None]),
        )

        assert code == 0
        listes = [commande for commande, _ in appels if "list-objects-v2" in commande]
        assert len(listes) == 2 and all(f"essai/popote-{self.JOUR}" in commande for commande in listes)
        supprimees = [
            commande[commande.index("--key") + 1] for commande, _ in appels if "delete-object" in commande
        ]
        assert supprimees == list(self.CLES)
        for commande, environ in appels:
            assert "cle-secrete" not in " ".join(commande)
            assert environ["AWS_SECRET_ACCESS_KEY"] == "cle-secrete"
            assert outil.VARIABLE_DSN not in environ and outil.VARIABLE_SECRET not in environ

    def test_une_archive_qui_reste_donne_1(self) -> None:
        lancement = self.seau([], [list(self.CLES), [self.CLES[1]]])
        assert lance(FausseBase(), "--archives", self.JOUR, environ=ENV | S3, lancement=lancement) == 1

    def test_une_cle_hors_du_prefixe_de_l_essai_n_est_jamais_supprimee(self) -> None:
        appels: list[Appel] = []
        lancement = self.seau(appels, [[self.CLES[0], f"prod/popote-{self.JOUR}T0230Z.tar.age"]])

        assert lance(FausseBase(), "--archives", self.JOUR, environ=ENV | S3, lancement=lancement) == 2
        assert all("delete-object" not in commande for commande, _ in appels)

    @pytest.mark.parametrize("sortie", ["", "<Error>", '{"Contents": []}'])
    def test_une_liste_illisible_ne_vaut_pas_un_seau_vide(self, sortie: str) -> None:
        appels: list[Appel] = []

        assert (
            lance(
                FausseBase(), "--archives", self.JOUR, environ=ENV | S3, lancement=self.seau(appels, [sortie])
            )
            == 2
        )
        assert all("delete-object" not in commande for commande, _ in appels)

    def test_une_suppression_refusee_donne_2(self) -> None:
        lancement = self.seau([], [list(self.CLES)], code_de_suppression=254)
        assert lance(FausseBase(), "--archives", self.JOUR, environ=ENV | S3, lancement=lancement) == 2

    def test_sans_les_cles_du_seau_rien_ne_commence(self, capsys: pytest.CaptureFixture[str]) -> None:
        dsns: list[str] = []
        argv = [API, str(FOYER), "--archives", self.JOUR]

        assert (
            outil.main(argv, ENV | {"S3_BUCKET": "seau"}, T0, ouverture(FausseBase(), dsns), banque([])) == 2
        )
        assert dsns == [] and "S3_ACCESS_KEY" in capsys.readouterr().err

    def test_l_effacement_refuse_ne_touche_pas_au_seau(self) -> None:
        base = FausseBase(fermetures=fermees(1))
        assert lance(base, "--archives", self.JOUR, environ=ENV | S3, transmet=banque([], open=1)) == 1
