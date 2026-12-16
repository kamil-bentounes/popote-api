"""Tests de ops/preuve_admin_auth.py contre un faux Supabase avec Storage (transport httpx, aucun réseau)."""

import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import preuve_admin_auth as proof
import preuve_auth_sans_mot_de_passe as shared
from test_preuve_auth_sans_mot_de_passe import (
    CLE_PUBLIABLE,
    CLE_SECRETE,
    ENVIRONNEMENT,
    JETON,
    REF,
    REFERENCE_DE_LA_PROD,
    FauxSupabase,
    compte_marque,
)

BUCKET_LEFT_BY_A_PREVIOUS_RUN = "preuve-admin-aaaaaaaaaaaa"


@pytest.fixture(autouse=True)
def essai_pinned_on_the_test_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shared, "EMPREINTE_DE_LA_REFERENCE_D_ESSAI", hashlib.sha256(REF.encode()).hexdigest())


@dataclass
class FakeSupabaseWithStorage(FauxSupabase):
    """The S1 fake, plus GoTrue's password rules and a Storage that remembers its buckets."""

    buckets: dict[str, dict[str, bytes]] = field(default_factory=dict)
    public_buckets: set[str] = field(default_factory=set)
    wrong_key_accepted: bool = False
    weak_password_accepted: bool = False
    long_password_accepted: bool = False
    deleted_id_answers_200: bool = False
    publishable_reads_object: bool = False
    object_altered: bool = False
    object_not_listed: bool = False
    bucket_delete_fails: bool = False
    storage_down_at_upload: bool = False
    bearer_only_accepted: bool = False
    passwords_sent: list[str] = field(default_factory=list)

    def storage_writes(self) -> list[tuple[str, str]]:
        return [
            (method, url)
            for method, url in self.appels
            if "/storage/v1/" in url and (method != "GET" and "/object/list/" not in url)
        ]

    def _auth(self, requete: httpx.Request, chemin: str) -> httpx.Response:
        if chemin.startswith("/storage/v1/"):
            return self._storage(requete, chemin.removeprefix("/storage/v1"))
        apikey = requete.headers.get("apikey")
        if chemin.startswith("/auth/v1/admin/") and apikey is None:
            if self.bearer_only_accepted and requete.headers.get("Authorization") == f"Bearer {CLE_SECRETE}":
                return self._lit(chemin.rsplit("/", 1)[-1])
            return httpx.Response(401, json={"message": "No API key found in request"})
        if apikey is not None and apikey not in (CLE_SECRETE, CLE_PUBLIABLE):
            if self.wrong_key_accepted:
                return httpx.Response(200, json={"users": []})
            return httpx.Response(401, json={"message": "Invalid API key"})
        return super()._auth(requete, chemin)

    def _remplace(self, identifiant: str, corps: dict[str, Any]) -> httpx.Response:
        password = corps["password"]
        self.passwords_sent.append(password)
        if identifiant in self.utilisateurs:
            if len(password) < 6 and not self.weak_password_accepted:
                return httpx.Response(422, json={"error_code": "weak_password"})
            if len(password.encode()) > 72 and not self.long_password_accepted:
                return httpx.Response(400, json={"error_code": "validation_failed"})
        return super()._remplace(identifiant, corps)

    def _supprime(self, identifiant: str) -> httpx.Response:
        if self.deleted_id_answers_200 and identifiant not in self.utilisateurs:
            return httpx.Response(200, json={})
        return super()._supprime(identifiant)

    def _cree(self, corps: dict[str, Any]) -> httpx.Response:
        if "password" in corps:
            self.passwords_sent.append(corps["password"])
        return super()._cree(corps)

    def _storage(self, requete: httpx.Request, chemin: str) -> httpx.Response:
        key = requete.headers.get("apikey")
        if key not in (CLE_SECRETE, CLE_PUBLIABLE):
            return httpx.Response(401, json={"message": "Invalid API key"})
        privileged = key == CLE_SECRETE
        method = requete.method
        if chemin == "/bucket" and method == "GET":
            return httpx.Response(200, json=[{"id": name, "name": name} for name in self.buckets])
        if chemin == "/bucket" and method == "POST":
            body = json.loads(requete.content)
            self.buckets[body["id"]] = {}
            if body["public"]:
                self.public_buckets.add(body["id"])
            return httpx.Response(200, json={"name": body["id"]})
        if chemin.startswith("/bucket/") and chemin.endswith("/empty") and method == "POST":
            self.buckets.get(chemin.split("/")[2], {}).clear()
            return httpx.Response(200, json={"message": "Successfully emptied"})
        if chemin.startswith("/bucket/") and method == "DELETE":
            name = chemin.split("/")[2]
            if self.bucket_delete_fails:
                return httpx.Response(500, json={"message": "panne"})
            if self.buckets.get(name):
                return httpx.Response(409, json={"error": "Bucket not empty"})
            self.buckets.pop(name, None)
            return httpx.Response(200, json={"message": "Successfully deleted"})
        if chemin.startswith("/object/public/"):
            _, _, _, bucket, name = chemin.split("/", 4)
            if bucket in self.public_buckets and name in self.buckets.get(bucket, {}):
                return httpx.Response(200, content=self.buckets[bucket][name])
            return httpx.Response(400, json={"statusCode": "404", "error": "not_found"})
        if chemin.startswith("/object/list/") and method == "POST":
            objects = self.buckets.get(chemin.split("/")[3], {})
            names = [] if self.object_not_listed else list(objects)
            return httpx.Response(200, json=[{"name": name} for name in names])
        if chemin.startswith("/object/") and method == "DELETE":
            objects = self.buckets.get(chemin.split("/")[2], {})
            for name in json.loads(requete.content)["prefixes"]:
                objects.pop(name, None)
            return httpx.Response(200, json=[])
        if chemin.startswith("/object/"):
            _, _, bucket, name = chemin.split("/", 3)
            if method == "POST":
                if self.storage_down_at_upload:
                    raise httpx.ConnectError("réseau coupé", request=requete)
                self.buckets[bucket][name] = requete.content
                return httpx.Response(200, json={"Key": f"{bucket}/{name}"})
            stored = self.buckets.get(bucket, {}).get(name)
            if stored is None or not (privileged or self.publishable_reads_object):
                return httpx.Response(400, json={"statusCode": "404", "error": "not_found"})
            # Inverser le premier octet change l'objet quel qu'il soit ; le remplacer par « x » le laissait
            # intact une fois sur 256.
            altered = bytes([stored[0] ^ 0xFF]) + stored[1:]
            return httpx.Response(200, content=altered if self.object_altered else stored)
        return httpx.Response(404)


def run(
    fake: FakeSupabaseWithStorage,
    capsys: pytest.CaptureFixture[str],
    *arguments: str,
    environment: dict[str, str] | None = None,
) -> tuple[int, str]:
    code = proof.main(list(arguments), environment or ENVIRONNEMENT, transport=httpx.MockTransport(fake))
    captured = capsys.readouterr()
    return code, captured.out + captured.err


class TestSuccessfulProof:
    def test_proof_on_a_clean_essai_passes_and_leaves_no_account_and_no_bucket(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage(buckets={"photos": {"a.jpg": b"photo"}})

        code, output = run(fake, capsys)

        assert code == 0
        assert "PREUVE COMPLÈTE" in output
        assert fake.utilisateurs == {}
        assert fake.buckets == {"photos": {"a.jpg": b"photo"}}

    def test_account_is_created_marked_and_confirmed_with_a_16_character_password(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage()

        run(fake, capsys)

        creation = fake.corps_de_creation[0]
        assert len(creation["password"]) == 16
        assert creation["email_confirm"] is True
        assert creation["app_metadata"] == {"cree_par": shared.MARQUE}

    def test_long_password_is_73_bytes_but_fewer_characters(self, capsys: pytest.CaptureFixture[str]) -> None:
        fake = FakeSupabaseWithStorage()

        run(fake, capsys)

        (long_password,) = [p for p in fake.passwords_sent if len(p.encode()) > 72]
        assert len(long_password.encode()) == 73
        assert len(long_password) < 72

    def test_the_bucket_is_private(self, capsys: pytest.CaptureFixture[str]) -> None:
        fake = FakeSupabaseWithStorage()

        run(fake, capsys)

        assert fake.public_buckets == set()

    def test_report_names_what_each_header_form_gets_without_any_secret(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage()

        _, output = run(fake, capsys)

        assert "apikey et Authorization : HTTP 200" in output
        assert "Authorization seul : HTTP 401" in output
        for secret in (CLE_SECRETE, CLE_PUBLIABLE, "@example.com", "preuve-admin-"):
            assert secret not in output

    def test_two_runs_in_a_row_give_the_same_report(self, capsys: pytest.CaptureFixture[str]) -> None:
        fake = FakeSupabaseWithStorage()

        first = run(fake, capsys)
        second = run(fake, capsys)

        assert first[0] == second[0] == 0
        assert first[1] == second[1]

    def test_leftovers_of_a_previous_run_are_swept_first(self, capsys: pytest.CaptureFixture[str]) -> None:
        fake = FakeSupabaseWithStorage(
            utilisateurs={"11111111-1111-4111-8111-111111111111": compte_marque()},
            buckets={BUCKET_LEFT_BY_A_PREVIOUS_RUN: {"preuve.bin": b"reste"}},
        )

        code, output = run(fake, capsys)

        assert code == 0
        assert "d'une exécution précédente" in output
        assert fake.utilisateurs == {}
        assert fake.buckets == {}

    @pytest.mark.parametrize(
        "bucket", ["photos", "preuve-admin-zz", "preuve-admin-AAAAAAAAAAAA", "x-preuve-admin-aaaaaaaaaaaa"]
    )
    def test_buckets_that_are_not_ours_are_never_touched(
        self, bucket: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage(buckets={bucket: {"objet": b"garde"}})

        code, _ = run(fake, capsys)

        assert code == 0
        assert fake.buckets == {bucket: {"objet": b"garde"}}


class TestDeviations:
    @pytest.mark.parametrize(
        ("option", "expected"),
        [
            ("wrong_key_accepted", "Une clé secrète fausse est acceptée"),
            ("weak_password_accepted", "Un mot de passe faible n'est pas refusé en weak_password"),
            ("long_password_accepted", "Un mot de passe de 73 octets n'est pas refusé"),
            ("deleted_id_answers_200", "La suppression d'un compte déjà supprimé"),
            ("publishable_reads_object", "La clé publiable lit l'objet"),
            ("object_altered", "L'objet relu n'est pas celui déposé"),
            ("object_not_listed", "L'objet déposé n'est pas dans la liste"),
            ("hachage_fige", "Le hachage n'a pas changé"),
            ("doublon_avec_un_autre_code", "n'est pas refusée en email_exists"),
        ],
    )
    def test_each_deviation_exits_1_and_leaves_nothing_behind(
        self, option: str, expected: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage(**{option: True})

        code, output = run(fake, capsys)

        assert code == 1
        assert expected in output
        assert "PREUVE COMPLÈTE" not in output
        assert fake.utilisateurs == {}
        assert fake.buckets == {}

    def test_an_altered_object_is_caught_whatever_its_first_byte(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(proof.secrets, "token_bytes", lambda size: b"x" * size)
        fake = FakeSupabaseWithStorage(object_altered=True)

        code, output = run(fake, capsys)

        assert code == 1
        assert "L'objet relu n'est pas celui déposé" in output

    def test_network_failure_during_storage_exits_2_and_still_removes_account_and_bucket(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage(storage_down_at_upload=True)

        code, output = run(fake, capsys)

        assert code == 2
        assert "ConnectError" in output
        assert fake.utilisateurs == {}
        assert fake.buckets == {}

    def test_bucket_that_cannot_be_deleted_is_reported_and_exits_1(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage(bucket_delete_fails=True)

        code, output = run(fake, capsys)

        assert code == 1
        assert "des seaux de test restent" in output
        assert len(fake.buckets) == 1

    def test_unexpected_exception_in_a_step_still_cleans_up(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = FakeSupabaseWithStorage()

        def explode(*_: object) -> None:
            raise RuntimeError("bug provoqué")

        monkeypatch.setattr(proof, "step_storage_with_the_secret_key", explode)
        with httpx.Client(transport=httpx.MockTransport(fake)) as http:
            essai = proof.AdminEssai(shared.Acces(REF, JETON), http, {})
            with pytest.raises(RuntimeError, match="bug provoqué"):
                proof.run_the_proof(essai, lambda _: None)

        assert fake.utilisateurs == {}
        assert fake.buckets == {}


class TestDryRunAndGuards:
    def test_dry_run_writes_nothing_and_lists_the_planned_calls(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage(buckets={BUCKET_LEFT_BY_A_PREVIOUS_RUN: {}})

        code, output = run(fake, capsys, "--a-blanc")

        assert code == 0
        assert fake.ecritures_d_auth() == []
        assert fake.storage_writes() == []
        assert fake.buckets == {BUCKET_LEFT_BY_A_PREVIOUS_RUN: {}}
        assert "1 seau(x) de test présent(s)" in output
        assert "POST /storage/v1/bucket" in output

    def test_prod_reference_is_refused_before_any_call(self, capsys: pytest.CaptureFixture[str]) -> None:
        fake = FakeSupabaseWithStorage()

        code, _ = run(fake, capsys, environment={**ENVIRONNEMENT, "ESSAI_REF": REFERENCE_DE_LA_PROD})

        assert code == 2
        assert fake.appels == []

    def test_project_with_another_name_is_refused_without_any_write_or_cleanup(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake = FakeSupabaseWithStorage(nom="popote", buckets={BUCKET_LEFT_BY_A_PREVIOUS_RUN: {}})

        code, _ = run(fake, capsys)

        assert code == 2
        assert fake.ecritures_d_auth() == []
        assert fake.storage_writes() == []
