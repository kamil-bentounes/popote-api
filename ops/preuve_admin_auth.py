#!/usr/bin/env python3
"""Prouve, sur l'essai seulement, l'administration d'Auth et Storage par la seule clé secrète (0.4, T1).

Ce que le script établit, l'un après l'autre, et vérifie lui-même (sortie non nulle au premier écart) :
1. une clé secrète fausse est refusée (`401`) ;
2. `createUser` (mot de passe de 16 caractères, e-mail confirmé, marque) écrit un hachage bcrypt et
   n'envoie aucun mail ; le compte se relit avec la clé dans `apikey` seul ; la même lecture avec `apikey`
   et `Authorization`, puis avec `Authorization` seul, est notée ;
3. `updateUserById` : un nouveau mot de passe change le hachage ; un mot de passe faible et un mot de passe
   de 73 octets sont refusés, chacun avec son code, sans toucher au hachage ;
4. une deuxième création de la même adresse, puis en majuscules, rend `email_exists` ;
5. `deleteUser` supprime le compte ; la même suppression rend ensuite `404 user_not_found` ;
6. Storage : un seau privé jetable reçoit un objet, le rend à l'octet près et le liste ; la clé publiable
   ne le lit ni par la route authentifiée ni par la route publique ; l'objet puis le seau sont supprimés ;
7. à la fin, aucun compte ni seau de test ne reste, même après un échec.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a     # lu sans rien afficher
    uv run python ops/preuve_admin_auth.py --a-blanc   # lectures seules, rien n'est écrit
    uv run python ops/preuve_admin_auth.py             # la preuve, avec écritures sur l'essai

Environnement, réseau, garde-fous et codes de sortie : ceux de `preuve_auth_sans_mot_de_passe.py`, dont ce
script reprend les accès. Les deux scripts fabriquent les mêmes comptes de test (adresse et marque) : chacun
balaie ce que l'autre a laissé. Un seau de test s'appelle `preuve-admin-<hex>` ; aucun autre n'est touché.
Le script n'affiche que des statuts HTTP, des codes d'erreur d'Auth, le schéma et le coût du hachage.
"""

import argparse
import hashlib
import os
import re
import secrets
import signal
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import httpx
from preuve_auth_sans_mot_de_passe import (
    AccesError,
    Deroulement,
    EcartError,
    Essai,
    EtatDuCompte,
    Reponse,
    Sortie,
    acces_depuis,
    adresse_de_test,
    cree_le_client,
    est_un_compte_de_test,
    etape_email_deja_pris,
    exige_les_cles_d_environnement,
    exige_les_garde_fous,
    nettoie,
    verifie,
)

TEST_BUCKET = re.compile(r"preuve-admin-[0-9a-f]{12}", re.ASCII)
OBJECT_NAME = "preuve.bin"
OBJECT_SIZE = 4096
WEAK_PASSWORD = "abc"  # noqa: S105 - refusé exprès : le mot de passe faible de la preuve
# 36 « é » de deux octets et un « a » : 73 octets pour 37 caractères. bcrypt ne lit que 72 octets : Auth doit
# refuser plutôt que tronquer, et c'est en octets, pas en caractères, que la règle de T2 compte.
LONG_PASSWORD = "é" * 36 + "a"
# Ce qu'Auth rend sur l'essai, relevé le 15/12/2026. T4 traduit ces codes.
REFUSAL_OF_A_WEAK_PASSWORD = (422, "weak_password")
REFUSAL_OF_A_LONG_PASSWORD = (400, "validation_failed")
REFUSAL_OF_A_DELETED_ACCOUNT = (404, "user_not_found")

PLANNED_CALLS = (
    ("GET", "/auth/v1/admin/users (clé fausse)"),
    ("POST", "/auth/v1/admin/users (compte de test)"),
    ("GET", "/auth/v1/admin/users/{id} (trois formes d'en-tête)"),
    ("PUT", "/auth/v1/admin/users/{id} (nouveau, faible, 73 octets)"),
    ("POST", "/auth/v1/admin/users (deux doublons)"),
    ("DELETE", "/auth/v1/admin/users/{id} (deux fois)"),
    ("POST", "/storage/v1/bucket (seau privé)"),
    ("POST", f"/storage/v1/object/{{seau}}/{OBJECT_NAME}"),
    ("GET", f"/storage/v1/object/{{seau}}/{OBJECT_NAME} (clé secrète, puis publiable)"),
    ("GET", f"/storage/v1/object/public/{{seau}}/{OBJECT_NAME} (clé publiable)"),
    ("POST", "/storage/v1/object/list/{seau}"),
    ("DELETE", "/storage/v1/object/{seau}"),
    ("DELETE", "/storage/v1/bucket/{seau}"),
)


def new_password() -> str:
    """16 caractères tirés par `secrets` (base64 pour URL)."""
    return secrets.token_urlsafe(12)


def _require_test_bucket(name: str) -> None:
    """Le nom d'un seau entre dans une adresse : seule la forme que ce script fabrique passe."""
    if not TEST_BUCKET.fullmatch(name):
        raise ValueError("Ce n'est pas un seau de test du script.")


class AdminEssai(Essai):
    """Les appels de la preuve S1, plus les formes d'en-tête de l'administration d'Auth et Storage."""

    def _auth_get(self, path: str, headers: Mapping[str, str]) -> Reponse:
        return self._envoie("GET", self._url_d_auth + path, {"Accept": "application/json", **headers})

    def read_users_with_a_wrong_key(self) -> Reponse:
        return self._auth_get(
            "/auth/v1/admin/users?per_page=1", {"apikey": f"sb_secret_{secrets.token_urlsafe(24)}"}
        )

    def read_account_by_header_form(self, identifier: UUID) -> dict[str, Reponse]:
        key = self._cle_secrete
        forms = {
            "apikey seul": {"apikey": key},
            "apikey et Authorization": {"apikey": key, "Authorization": f"Bearer {key}"},
            "Authorization seul": {"Authorization": f"Bearer {key}"},
        }
        return {
            form: self._auth_get(f"/auth/v1/admin/users/{identifier}", headers)
            for form, headers in forms.items()
        }

    def _storage(
        self,
        method: str,
        path: str,
        *,
        publishable: bool = False,
        body: dict[str, Any] | None = None,
        data: bytes | None = None,
    ) -> Reponse:
        headers = {"apikey": self._cle_publiable if publishable else self._cle_secrete}
        if data is not None:
            headers["Content-Type"] = "application/octet-stream"
        return self._envoie(method, f"{self._url_d_auth}/storage/v1{path}", headers, body, octets=data)

    def test_buckets(self) -> list[str]:
        response = self._storage("GET", "/bucket")
        listed = response.contenu()
        if response.status != 200 or not isinstance(listed, list):
            raise AccesError(f"La liste des seaux n'est pas lisible ({response.decrit()}).")
        names = [entry.get("id") for entry in listed if isinstance(entry, dict)]
        return [name for name in names if isinstance(name, str) and TEST_BUCKET.fullmatch(name)]

    def create_private_bucket(self, name: str) -> Reponse:
        _require_test_bucket(name)
        return self._storage("POST", "/bucket", body={"id": name, "name": name, "public": False})

    def upload(self, bucket: str, data: bytes) -> Reponse:
        _require_test_bucket(bucket)
        return self._storage("POST", f"/object/{bucket}/{OBJECT_NAME}", data=data)

    def download(self, bucket: str) -> Reponse:
        _require_test_bucket(bucket)
        return self._storage("GET", f"/object/{bucket}/{OBJECT_NAME}")

    def reads_with_the_publishable_key(self, bucket: str) -> dict[str, Reponse]:
        _require_test_bucket(bucket)
        return {
            "route authentifiée": self._storage("GET", f"/object/{bucket}/{OBJECT_NAME}", publishable=True),
            "route publique": self._storage(
                "GET", f"/object/public/{bucket}/{OBJECT_NAME}", publishable=True
            ),
        }

    def object_names(self, bucket: str) -> list[str]:
        _require_test_bucket(bucket)
        response = self._storage("POST", f"/object/list/{bucket}", body={"prefix": "", "limit": 100})
        listed = response.contenu()
        if response.status != 200 or not isinstance(listed, list):
            raise AccesError(f"La liste des objets n'est pas lisible ({response.decrit()}).")
        return [
            entry["name"]
            for entry in listed
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        ]

    def delete_object(self, bucket: str) -> Reponse:
        _require_test_bucket(bucket)
        return self._storage("DELETE", f"/object/{bucket}", body={"prefixes": [OBJECT_NAME]})

    def empty_bucket(self, bucket: str) -> Reponse:
        _require_test_bucket(bucket)
        return self._storage("POST", f"/bucket/{bucket}/empty")

    def delete_bucket(self, bucket: str) -> Reponse:
        _require_test_bucket(bucket)
        return self._storage("DELETE", f"/bucket/{bucket}")


@dataclass
class AdminRun(Deroulement):
    """Les comptes (suivis par la preuve S1) et les seaux qu'une exécution a créés."""

    essai: AdminEssai
    buckets_created: set[str] = field(default_factory=set)

    def create_private_bucket(self, name: str) -> Reponse:
        # Noté avant l'appel : une réponse perdue peut cacher un seau créé.
        self.buckets_created.add(name)
        return self.essai.create_private_bucket(name)


def _refused_with(response: Reponse, expected: tuple[int, str]) -> bool:
    return (response.status, response.code()) == expected


def _created_identifier(response: Reponse) -> UUID:
    try:
        return UUID(str(response.objet()["id"]))
    except (KeyError, ValueError) as error:
        raise EcartError("createUser n'a pas rendu d'identifiant lisible.") from error


def step_a_wrong_key_is_refused(run: AdminRun) -> None:
    response = run.essai.read_users_with_a_wrong_key()
    verifie(response.status == 401, f"Une clé secrète fausse est acceptée ({response.decrit()}).")
    run.ok(f"clé secrète fausse refusée ({response.decrit()})")


def step_account_is_created(run: AdminRun, address: str) -> tuple[UUID, EtatDuCompte]:
    response = run.cree(address, new_password())
    verifie(response.status in (200, 201), f"createUser refuse le compte de test ({response.decrit()}).")
    identifier = _created_identifier(response)
    account = run.essai.lit_le_compte(identifier)
    verifie(
        account is not None and est_un_compte_de_test(account, address),
        "Le compte rendu par createUser n'est pas celui qui a été demandé.",
    )
    state = run.essai.etat_du_compte(identifier)
    verifie(state.cout is not None, f"Le hachage écrit n'est pas un bcrypt lisible ({state.schema}).")
    verifie(state.confirme, "L'e-mail du compte créé n'est pas confirmé.")
    verifie(not state.mail_parti, "Auth a envoyé un mail de confirmation (confirmation_sent_at renseigné).")
    run.ok(
        f"création avec un mot de passe de 16 caractères : hachage {state.decrit_le_hachage()}, "
        "e-mail confirmé, aucun mail parti"
    )
    return identifier, state


def step_header_forms(run: AdminRun, identifier: UUID) -> None:
    responses = run.essai.read_account_by_header_form(identifier)
    verifie(
        responses["apikey seul"].status == 200,
        f"La clé secrète dans apikey seul ne lit pas le compte ({responses['apikey seul'].decrit()}).",
    )
    for form, response in responses.items():
        run.sortie(f"note    lecture d'un compte, {form} : {response.decrit()}")


def step_password_is_replaced(run: AdminRun, identifier: UUID, before: EtatDuCompte) -> EtatDuCompte:
    response = run.essai.remplace_le_mot_de_passe(identifier, new_password())
    verifie(response.status == 200, f"updateUserById refuse un nouveau mot de passe ({response.decrit()}).")
    after = run.essai.etat_du_compte(identifier)
    verifie(after.empreinte != before.empreinte, "Le hachage n'a pas changé après le nouveau mot de passe.")
    run.ok(f"nouveau mot de passe posé : hachage changé ({after.decrit_le_hachage()})")
    return after


def step_password_rules(run: AdminRun, identifier: UUID, before: EtatDuCompte) -> None:
    weak = run.essai.remplace_le_mot_de_passe(identifier, WEAK_PASSWORD)
    verifie(
        _refused_with(weak, REFUSAL_OF_A_WEAK_PASSWORD),
        f"Un mot de passe faible n'est pas refusé en weak_password ({weak.decrit()}).",
    )
    long = run.essai.remplace_le_mot_de_passe(identifier, LONG_PASSWORD)
    verifie(
        _refused_with(long, REFUSAL_OF_A_LONG_PASSWORD),
        f"Un mot de passe de 73 octets n'est pas refusé comme attendu ({long.decrit()}).",
    )
    after = run.essai.etat_du_compte(identifier)
    verifie(after.empreinte == before.empreinte, "Un mot de passe refusé a changé le hachage.")
    run.ok(
        f"mot de passe faible refusé ({weak.decrit()}), de 73 octets refusé ({long.decrit()}), hachage intact"
    )


def step_account_is_deleted_twice(run: AdminRun, identifier: UUID) -> None:
    first = run.essai.supprime(identifier)
    verifie(first.status == 200, f"deleteUser refuse de supprimer le compte de test ({first.decrit()}).")
    verifie(run.essai.lit_le_compte(identifier) is None, "Le compte supprimé se relit encore.")
    run.comptes_crees.pop(identifier, None)
    second = run.essai.supprime(identifier)
    verifie(
        _refused_with(second, REFUSAL_OF_A_DELETED_ACCOUNT),
        f"La suppression d'un compte déjà supprimé ne rend pas 404 user_not_found ({second.decrit()}).",
    )
    run.ok(f"compte supprimé, puis deuxième suppression : {second.decrit()}")


def step_storage_with_the_secret_key(run: AdminRun) -> None:
    essai = run.essai
    bucket = f"preuve-admin-{secrets.token_hex(6)}"
    data = secrets.token_bytes(OBJECT_SIZE)
    created = run.create_private_bucket(bucket)
    verifie(created.status == 200, f"La création d'un seau privé est refusée ({created.decrit()}).")
    uploaded = essai.upload(bucket, data)
    verifie(uploaded.status == 200, f"Le dépôt d'un objet est refusé ({uploaded.decrit()}).")
    read = essai.download(bucket)
    verifie(
        read.status == 200 and hashlib.sha256(read.corps).digest() == hashlib.sha256(data).digest(),
        f"L'objet relu n'est pas celui déposé ({read.decrit()}).",
    )
    verifie(OBJECT_NAME in essai.object_names(bucket), "L'objet déposé n'est pas dans la liste du seau.")
    run.ok(f"seau privé créé, objet de {OBJECT_SIZE} octets déposé, relu à l'identique et listé")
    for route, response in essai.reads_with_the_publishable_key(bucket).items():
        verifie(
            response.status != 200 and response.corps != data,
            f"La clé publiable lit l'objet ({route}, {response.decrit()}).",
        )
        run.ok(f"la clé publiable ne lit pas l'objet, {route} ({response.decrit()})")
    deleted_object = essai.delete_object(bucket)
    verifie(
        deleted_object.status == 200, f"La suppression de l'objet est refusée ({deleted_object.decrit()})."
    )
    verifie(essai.object_names(bucket) == [], "L'objet supprimé est encore listé.")
    deleted_bucket = essai.delete_bucket(bucket)
    verifie(deleted_bucket.status == 200, f"La suppression du seau est refusée ({deleted_bucket.decrit()}).")
    run.buckets_created.discard(bucket)
    run.ok("objet puis seau supprimés")


def remove_test_buckets(run: AdminRun) -> int:
    """Vide et supprime les seaux créés, puis ceux d'une exécution précédente ; rend le nombre qui reste."""
    for bucket in run.buckets_created | set(run.essai.test_buckets()):
        try:
            run.essai.empty_bucket(bucket)
            run.essai.delete_bucket(bucket)
        except AccesError as error:
            run.sortie(f"erreur  suppression d'un seau de test impossible : {error}")
    run.buckets_created.clear()
    return len(run.essai.test_buckets())


def _remaining(clean: Any, run: AdminRun) -> int:
    """Ce que rend un nettoyage, ou -1 s'il n'a pas pu lire l'essai : l'autre nettoyage se fait quand même."""
    try:
        return int(clean(run))
    except AccesError as error:
        run.sortie(f"ACCÈS   nettoyage impossible : {error}")
        return -1


def run_the_proof(essai: AdminEssai, sortie: Sortie) -> int:
    # Hors du `try/finally` : un garde-fou qui refuse ne doit pas être suivi d'un nettoyage sur ce projet.
    refusal = exige_les_garde_fous(essai, sortie)
    if refusal:
        return refusal
    run = AdminRun(essai, sortie)
    code = 0
    try:
        accounts, buckets = len(essai.comptes_de_test()), len(essai.test_buckets())
        if accounts or buckets:
            sortie(
                f"info    {accounts} compte(s) et {buckets} seau(x) d'une exécution précédente, "
                "balayés d'abord"
            )
            nettoie(run)
            remove_test_buckets(run)
        step_a_wrong_key_is_refused(run)
        address = adresse_de_test()
        identifier, state = step_account_is_created(run, address)
        step_header_forms(run, identifier)
        state = step_password_is_replaced(run, identifier, state)
        step_password_rules(run, identifier, state)
        etape_email_deja_pris(run, address)
        step_account_is_deleted_twice(run, identifier)
        step_storage_with_the_secret_key(run)
    except EcartError as error:
        sortie(f"ÉCART   {error}")
        code = 1
    except AccesError as error:
        sortie(f"ACCÈS   {error}")
        code = 2
    finally:
        accounts_left = _remaining(nettoie, run)
        buckets_left = _remaining(remove_test_buckets, run)
    if run.refus_de_supprimer:
        sortie("ÉCART   un compte rendu par Auth n'était pas celui demandé : il n'a pas été supprimé.")
        code = max(code, 1)
    if accounts_left != 0:
        sortie("ÉCART   des comptes de test restent (ou leur liste est illisible) : relancer le script.")
        code = max(code, 1)
    if buckets_left != 0:
        sortie("ÉCART   des seaux de test restent (ou leur liste est illisible) : relancer le script.")
        code = max(code, 1)
    if accounts_left == buckets_left == 0:
        sortie("ok      aucun compte ni seau de test ne reste")
    if code == 0:
        sortie("PREUVE COMPLÈTE")
    return code


def dry_run(essai: AdminEssai, sortie: Sortie) -> int:
    """Lectures seules : garde-fous, clés, administration d'Auth, base et Storage. Rien n'est écrit."""
    try:
        refusal = exige_les_garde_fous(essai, sortie)
        if refusal:
            return refusal
        sortie("ok      projet d'essai reconnu, clés secrète et publiable lues")
        reading = essai.lit_un_compte_au_hasard()
        verifie(reading.status == 200, f"L'administration d'Auth refuse la clé secrète ({reading.decrit()}).")
        accounts, buckets = len(essai.comptes_de_test()), len(essai.test_buckets())
    except EcartError as error:
        sortie(f"ÉCART   {error}")
        return 1
    except AccesError as error:
        sortie(f"ACCÈS   {error}")
        return 2
    sortie("ok      l'administration d'Auth et Storage acceptent la clé secrète")
    sortie(f"ok      {accounts} compte(s) et {buckets} seau(x) de test présent(s) avant la preuve")
    for method, path in PLANNED_CALLS:
        sortie(f"prévu   {method} {path}")
    sortie("A BLANC terminé : rien n'a été écrit sur l'essai.")
    return 0


def _interrupt_on_sigterm(_signal: int, _frame: object) -> None:
    raise KeyboardInterrupt


def main(
    argv: Sequence[str], environment: Mapping[str, str], *, transport: httpx.BaseTransport | None = None
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--a-blanc", action="store_true", help="lectures seules : rien n'est écrit sur l'essai"
    )
    arguments = parser.parse_args(argv)
    try:
        access = acces_depuis(environment)
        exige_les_cles_d_environnement(environment)
    except AccesError as error:
        print(f"ACCÈS   {error}", file=sys.stderr)
        return 2
    # SIGTERM contournerait le `finally` : on l'interrompt comme un Ctrl-C, qui, lui, nettoie.
    previous = signal.signal(signal.SIGTERM, _interrupt_on_sigterm)
    try:
        with cree_le_client(transport) as http:
            essai = AdminEssai(access, http, environment)
            return dry_run(essai, print) if arguments.a_blanc else run_the_proof(essai, print)
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
