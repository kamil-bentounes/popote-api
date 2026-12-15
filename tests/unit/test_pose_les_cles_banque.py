"""Tests de ops/pose_les_cles_banque.py contre un faux Scaleway et un faux Enable Banking (aucun réseau)."""

import base64
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import banque_essai as essai
import pose_les_cles_banque as pose

APPLICATION = "00000000-0000-4000-8000-000000000001"
CONTENEUR = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ESPACES = {
    "popote-essai": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
    "popote-prod": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
}
CLE_SCALEWAY = "scw-cle-secrete-de-test"
AUTRE_SECRET = "valeur-d-un-autre-secret"
PUBLIC = "essai.popote.example"


@dataclass
class FauxServeurs:
    """Le conteneur visé vit dans `espace` ; le projet a un autre conteneur `api`, dans l'autre espace."""

    env: str = "essai"
    espace: str = "popote-essai"
    application_active: bool = True
    application_env: str = "PRODUCTION"
    patch_abime_un_secret: bool = False
    supprime_apres_patch: str | None = None
    variables: dict[str, str] = field(
        default_factory=lambda: {
            "POPOTE_ENV": "essai",
            "POPOTE_PUBLIC_BASE_URL": f"https://{PUBLIC}/",
            "AUTRE": "v",
        }
    )
    secrets: dict[str, str] = field(default_factory=lambda: {"POPOTE_INTERNAL_SECRET": AUTRE_SECRET})
    statuts: list[str] = field(default_factory=lambda: ["ready"])
    statuts_apres_patch: list[str] = field(default_factory=lambda: ["pending", "ready"])
    sante: int = 200
    requetes: list[tuple[str, str, str]] = field(default_factory=list)
    corps_poses: list[Any] = field(default_factory=list)
    entetes_de_sante: list[httpx.Headers] = field(default_factory=list)

    def __call__(self, requete: httpx.Request) -> httpx.Response:
        self.requetes.append((requete.url.host, requete.method, requete.url.path))
        if requete.url.host == PUBLIC:
            self.entetes_de_sante.append(requete.headers)
            return httpx.Response(self.sante if requete.url.path == "/api/healthz" else 404)
        if requete.url.host == "api.enablebanking.com":
            return httpx.Response(
                200,
                json={"active": self.application_active, "environment": self.application_env},
            )
        chemin = requete.url.path
        if chemin.endswith("/namespaces") and requete.method == "GET":
            nom = requete.url.params["name"]
            return httpx.Response(200, json={"namespaces": [{"id": ESPACES[nom], "name": nom}]})
        if chemin.endswith("/containers") and requete.method == "GET":
            espace = requete.url.params.get("namespace_id")
            if espace is None:
                autre = {"id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "name": "api"}
                return httpx.Response(200, json={"containers": [{"id": CONTENEUR, "name": "api"}, autre]})
            trouves = [{"id": CONTENEUR, "name": "api"}] if espace == ESPACES[self.espace] else []
            return httpx.Response(200, json={"containers": trouves})
        if chemin.endswith(CONTENEUR) and requete.method == "GET":
            return httpx.Response(200, json=self.conteneur())
        if chemin.endswith(CONTENEUR) and requete.method == "PATCH":
            corps = json.loads(requete.content)
            self.corps_poses.append(corps)
            for secret in corps.get("secret_environment_variables", []):
                self.secrets[secret["key"]] = secret["value"]
            if "environment_variables" in corps:
                self.variables = corps["environment_variables"]
            if self.supprime_apres_patch:
                del self.secrets[self.supprime_apres_patch]
            if self.patch_abime_un_secret:
                self.secrets["POPOTE_INTERNAL_SECRET"] = "autre"
            # Le `PATCH` redéploie : chaque lecture suivante rend le statut suivant.
            self.statuts = list(self.statuts_apres_patch)
            return httpx.Response(200, json=self.conteneur())
        return httpx.Response(404, json={})

    def conteneur(self) -> dict[str, Any]:
        return {
            "status": self.statuts.pop(0) if len(self.statuts) > 1 else self.statuts[0],
            "environment_variables": self.variables,
            "secret_environment_variables": [
                {"key": k, "hashed_value": hashlib.sha256(v.encode()).hexdigest()}
                for k, v in self.secrets.items()
            ],
        }


@dataclass
class Banc:
    serveurs: FauxServeurs
    sorties: list[str] = field(default_factory=list)
    copies: list[str] = field(default_factory=list)
    presse_papiers_vide: int = 0
    reponses: list[str] = field(default_factory=lambda: [APPLICATION])
    attentes: list[float] = field(default_factory=list)

    def poste(self) -> pose.Poste:
        reponses = iter(self.reponses)

        def vide() -> None:
            self.presse_papiers_vide += 1

        moyens = essai.Moyens(
            presse_papiers=lambda: "",
            vide_le_presse_papiers=vide,
            saisie_secrete=lambda _: "",
            saisie=lambda _: next(reponses),
            sortie=self.sorties.append,
        )
        return pose.Poste(
            moyens,
            {"SCW_SECRET_KEY": CLE_SCALEWAY, "SCW_DEFAULT_PROJECT_ID": "projet"},
            transport=httpx.MockTransport(self.serveurs),
            copie=self.copies.append,
            saisie=lambda invite: next(reponses),
            attend=self.attentes.append,
        )

    def lance(self, *arguments: str) -> int:
        return pose.lance(arguments, self.poste())


@pytest.fixture
def banc() -> Banc:
    return Banc(FauxServeurs())


def ecritures(banc: Banc) -> list[tuple[str, str, str]]:
    return [r for r in banc.serveurs.requetes if r[1] != "GET"]


def test_a_blanc_ne_fait_que_lire(banc: Banc) -> None:
    assert banc.lance("--cible", "essai", "--application", "production", "--a-blanc") == 0
    assert ecritures(banc) == []
    assert banc.copies == []
    assert all(hote == "api.scaleway.com" for hote, _, _ in banc.serveurs.requetes)


def test_pose_les_trois_secrets_et_les_deux_variables(banc: Banc) -> None:
    assert banc.lance("--cible", "essai", "--application", "production") == 0
    assert set(banc.serveurs.secrets) == {"POPOTE_INTERNAL_SECRET", *pose.SECRETS_POSES}
    assert banc.serveurs.variables == {
        "POPOTE_ENV": "essai",
        "POPOTE_PUBLIC_BASE_URL": f"https://{PUBLIC}/",
        "AUTRE": "v",
        "POPOTE_BANK_APP_ID": APPLICATION,
        "POPOTE_BANK_PROVIDER": "enable_banking",
    }
    assert banc.serveurs.secrets["POPOTE_INTERNAL_SECRET"] == AUTRE_SECRET
    assert "CERTIFICATE" in banc.copies[0]
    assert "PRIVATE" not in banc.copies[0]
    assert banc.presse_papiers_vide == 1


def test_l_application_est_verifiee_avant_toute_ecriture(banc: Banc) -> None:
    banc.serveurs.application_active = False
    assert banc.lance("--cible", "essai", "--application", "production") == 1
    assert ecritures(banc) == []
    assert banc.presse_papiers_vide == 1


def test_une_application_d_un_autre_environnement_est_refusee(banc: Banc) -> None:
    banc.serveurs.application_env = "SANDBOX"
    assert banc.lance("--cible", "essai", "--application", "production") == 2
    assert ecritures(banc) == []


def test_un_conteneur_d_un_autre_environnement_est_refuse_avant_tout(banc: Banc) -> None:
    banc.serveurs.variables["POPOTE_ENV"] = "prod"
    assert banc.lance("--cible", "essai", "--application", "production") == 2
    assert ecritures(banc) == []
    assert banc.copies == []


@pytest.mark.parametrize(("cible", "attendu"), [("prod", 0), ("essai", 2)])
def test_le_conteneur_se_cherche_dans_l_espace_de_noms_de_la_cible(
    banc: Banc, cible: str, attendu: int
) -> None:
    banc.serveurs.espace = "popote-prod"
    banc.serveurs.variables["POPOTE_ENV"] = "prod"
    assert banc.lance("--cible", cible, "--application", "production", "--a-blanc") == attendu
    assert ecritures(banc) == []


def test_un_secret_du_conteneur_qui_change_fait_echouer_le_script(banc: Banc) -> None:
    banc.serveurs.patch_abime_un_secret = True
    assert banc.lance("--cible", "essai", "--application", "production") == 1
    assert any("prévenir" in ligne for ligne in banc.sorties)
    assert banc.attentes == []
    assert PUBLIC not in {hote for hote, _, _ in banc.serveurs.requetes}


def test_un_identifiant_qui_n_est_pas_un_uuid_est_refuse(banc: Banc) -> None:
    banc.reponses[:] = ["pas un uuid"]
    assert banc.lance("--cible", "essai", "--application", "production") == 2
    assert ecritures(banc) == []


def pose_complete(banc: Banc) -> None:
    banc.serveurs.variables["POPOTE_BANK_APP_ID"] = APPLICATION
    banc.serveurs.secrets |= {nom: "deja-la" for nom in pose.SECRETS_POSES}


def test_tourne_ne_remplace_que_la_cle_privee(banc: Banc) -> None:
    pose_complete(banc)
    assert banc.lance("--cible", "essai", "--application", "production", "--tourne") == 0
    envoye = banc.serveurs.corps_poses[0]
    assert [s["key"] for s in envoye["secret_environment_variables"]] == ["POPOTE_BANK_PRIVATE_KEY_B64"]
    assert "environment_variables" not in envoye
    assert banc.serveurs.secrets["POPOTE_BANK_VAULT_KEY"] == "deja-la"


def test_une_seconde_pose_sans_tourne_ne_touche_a_rien(banc: Banc) -> None:
    assert banc.lance("--cible", "essai", "--application", "production") == 0
    posees = dict(banc.serveurs.secrets)
    banc.reponses[:] = [APPLICATION]
    for options in ([], ["--a-blanc"]):
        assert banc.lance("--cible", "essai", "--application", "production", *options) == 2
    assert banc.serveurs.secrets == posees
    assert len(banc.serveurs.corps_poses) == 1


def test_tourne_exige_une_premiere_pose_complete(banc: Banc) -> None:
    assert banc.lance("--cible", "essai", "--application", "production", "--tourne") == 2
    assert ecritures(banc) == []
    banc.serveurs.secrets["POPOTE_BANK_VAULT_KEY"] = "x"
    assert banc.lance("--cible", "essai", "--application", "production", "--tourne") == 2


def test_le_bac_a_sable_ne_se_pose_pas_dans_un_conteneur(banc: Banc) -> None:
    with pytest.raises(SystemExit):
        banc.lance("--cible", "essai", "--application", "sandbox")
    assert ecritures(banc) == []


def test_un_secret_supprime_pendant_la_pose_est_detecte(banc: Banc) -> None:
    banc.serveurs.secrets["SANS_EMPREINTE"] = ""
    banc.serveurs.supprime_apres_patch = "SANS_EMPREINTE"
    assert banc.lance("--cible", "essai", "--application", "production") == 1


def test_aucun_secret_dans_la_sortie_ni_dans_les_copies(banc: Banc) -> None:
    banc.lance("--cible", "essai", "--application", "production")
    envoye = banc.serveurs.corps_poses[0]["secret_environment_variables"]
    tout = "\n".join([*banc.sorties, *banc.copies])
    for secret in envoye:
        assert secret["value"] not in tout
        assert base64.b64decode(secret["value"]).decode("latin-1") not in tout
    assert CLE_SCALEWAY not in tout
    assert AUTRE_SECRET not in tout


@pytest.mark.parametrize("tourne", [[], ["--tourne"]])
def test_la_pose_redeploie_l_api_l_attend_puis_lit_sa_sante(banc: Banc, tourne: list[str]) -> None:
    if tourne:
        pose_complete(banc)
    assert banc.lance("--cible", "essai", "--application", "production", *tourne) == 0
    assert banc.serveurs.corps_poses[0]["redeploy"] is True
    assert banc.attentes
    assert banc.serveurs.requetes[-1] == (PUBLIC, "GET", "/api/healthz")
    # La clé Scaleway ne part jamais vers l'API.
    assert "x-auth-token" not in banc.serveurs.entetes_de_sante[0]
    assert "redémarré" in banc.sorties[-1]


@pytest.mark.parametrize(
    ("reglage", "message"),
    [
        ({"statuts_apres_patch": ["pending", "error"]}, "journal"),
        ({"sante": 503}, "healthz"),
    ],
)
def test_un_redeploiement_qui_n_aboutit_pas_est_dit(
    banc: Banc, reglage: dict[str, Any], message: str
) -> None:
    for nom, valeur in reglage.items():
        setattr(banc.serveurs, nom, valeur)
    assert banc.lance("--cible", "essai", "--application", "production") == 1
    assert message in banc.sorties[-1]
    assert "posées" in banc.sorties[-1]
    assert banc.attentes
    assert banc.presse_papiers_vide == 1


def test_les_variables_scaleway_sont_exigees(banc: Banc) -> None:
    poste = banc.poste()
    poste.environnement = {}
    assert pose.lance(["--cible", "essai", "--application", "production"], poste) == 2


@pytest.fixture(scope="module")
def cle_enregistree() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(65537, 3072)


def ecrit_la_cle(dossier: Path, cle: rsa.RSAPrivateKey, mode: int = 0o600) -> Path:
    """La clé au format PKCS#1 d'OpenSSL, précédée d'une ligne vide : la pose doit la rendre canonique."""
    chemin = dossier / "application.pem"
    chemin.write_bytes(
        b"\n"
        + cle.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    chemin.chmod(mode)
    return chemin


def test_la_cle_enregistree_est_posee_sans_certificat_ni_presse_papiers(
    banc: Banc, cle_enregistree: rsa.RSAPrivateKey, tmp_path: Path
) -> None:
    chemin = ecrit_la_cle(tmp_path, cle_enregistree)
    assert banc.lance("--cible", "essai", "--application", "production", "--cle", str(chemin)) == 0
    posee = base64.b64decode(banc.serveurs.secrets["POPOTE_BANK_PRIVATE_KEY_B64"])
    assert posee.startswith(b"-----BEGIN PRIVATE KEY-----")
    relue = serialization.load_pem_private_key(posee, None)
    assert isinstance(relue, rsa.RSAPrivateKey)
    assert relue.private_numbers() == cle_enregistree.private_numbers()
    assert {"POPOTE_BANK_VAULT_KEY", "POPOTE_BANK_DEDUPE_KEY"} <= set(banc.serveurs.secrets)
    assert banc.copies == []
    assert banc.presse_papiers_vide == 0
    assert chemin.read_bytes().strip().decode() not in "\n".join(banc.sorties)


def test_une_cle_enregistree_qui_ne_correspond_pas_n_est_pas_posee(
    banc: Banc, cle_enregistree: rsa.RSAPrivateKey, tmp_path: Path
) -> None:
    banc.serveurs.application_active = False
    chemin = ecrit_la_cle(tmp_path, cle_enregistree)
    assert banc.lance("--cible", "essai", "--application", "production", "--cle", str(chemin)) == 1
    assert ecritures(banc) == []


@pytest.mark.parametrize("a_blanc", [[], ["--a-blanc"]])
def test_une_cle_lisible_par_d_autres_est_refusee_avant_tout_appel(
    banc: Banc, cle_enregistree: rsa.RSAPrivateKey, tmp_path: Path, a_blanc: list[str]
) -> None:
    chemin = ecrit_la_cle(tmp_path, cle_enregistree, 0o644)
    arguments = ["--cible", "essai", "--application", "production", "--cle", str(chemin), *a_blanc]
    assert banc.lance(*arguments) == 2
    assert ecritures(banc) == []
    assert all(hote == "api.scaleway.com" for hote, _, _ in banc.serveurs.requetes)
    assert any("chmod 600" in ligne for ligne in banc.sorties)


def cle_d_un_algorithme_inconnu() -> bytes:
    """Une clé Ed25519 dont l'OID (1.3.101.112) devient 1.3.101.121, qu'aucune bibliothèque ne connaît."""
    der = ed25519.Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    der = der.replace(bytes.fromhex("06032b6570"), bytes.fromhex("06032b6579"))
    return b"-----BEGIN PRIVATE KEY-----\n" + base64.encodebytes(der) + b"-----END PRIVATE KEY-----\n"


@pytest.mark.parametrize(
    "contenu",
    [
        b"ce n'est pas une cle",
        ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        cle_d_un_algorithme_inconnu(),
    ],
)
def test_un_fichier_qui_n_est_pas_une_cle_rsa_est_refuse(banc: Banc, tmp_path: Path, contenu: bytes) -> None:
    chemin = tmp_path / "application.pem"
    chemin.write_bytes(contenu)
    chemin.chmod(0o600)
    assert banc.lance("--cible", "essai", "--application", "production", "--cle", str(chemin)) == 2
    assert ecritures(banc) == []


def test_a_blanc_avec_la_cle_enregistree_ne_fait_que_lire(
    banc: Banc, cle_enregistree: rsa.RSAPrivateKey, tmp_path: Path
) -> None:
    chemin = ecrit_la_cle(tmp_path, cle_enregistree)
    arguments = ["--cible", "essai", "--application", "production", "--cle", str(chemin), "--a-blanc"]
    assert banc.lance(*arguments) == 0
    assert ecritures(banc) == []
    assert all(hote == "api.scaleway.com" for hote, _, _ in banc.serveurs.requetes)
    assert any("clé enregistrée" in ligne for ligne in banc.sorties)
