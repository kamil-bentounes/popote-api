"""Tests de ops/pose_les_cles_push.py contre un faux Scaleway (aucun réseau)."""

import base64
import hashlib
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import pose_les_cles_push as pose

API = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
JETABLE = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ESPACE = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
PROD = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
ESPACE_PROD = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
DOMAINE = "popoteessai-api.functions.fnc.fr-par.scw.cloud"
PUBLIC = "essai.popote.example"
PUBLIC_PROD = "popote.example"
CLE_SCALEWAY = "scw-cle-secrete-de-test"
AUTRE_SECRET = "valeur-d-un-autre-secret"


@dataclass
class Conteneur:
    nom: str
    espace: str = ESPACE
    variables: dict[str, str] = field(default_factory=dict)
    secrets: dict[str, str] = field(default_factory=dict)
    statuts: list[str] = field(default_factory=lambda: ["ready"])

    def vu(self, identifiant: str) -> dict[str, Any]:
        statut = self.statuts.pop(0) if len(self.statuts) > 1 else self.statuts[0]
        return {
            "id": identifiant,
            "name": self.nom,
            "namespace_id": self.espace,
            "status": statut,
            "domain_name": DOMAINE,
            "environment_variables": self.variables,
            "secret_environment_variables": [
                {"key": k, "hashed_value": hashlib.sha256(v.encode()).hexdigest()}
                for k, v in self.secrets.items()
            ],
        }


@dataclass
class FauxScaleway:
    """Les espaces de noms et conteneurs du projet, et chaque requête reçue (hôte, méthode, chemin, corps).

    L'essai et la prod ont chacun leur conteneur `api`, dans le même projet.
    """

    espaces: dict[str, str] = field(
        default_factory=lambda: {"popote-essai": ESPACE, "popote-prod": ESPACE_PROD}
    )
    conteneurs: dict[str, Conteneur] = field(default_factory=dict)
    patch_remplace_les_secrets: bool = False
    patch_abime_un_secret: bool = False
    patch_api_refuse: bool = False
    statuts_apres_deploiement: list[str] = field(default_factory=lambda: ["pending", "ready"])
    statuts_du_jetable: list[str] = field(default_factory=lambda: ["created"])
    sante: int = 200
    requetes: list[tuple[str, str, str, Any]] = field(default_factory=list)
    entetes_de_sante: list[httpx.Headers] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.conteneurs[API] = Conteneur(
            "api",
            variables={"POPOTE_ENV": "essai", "POPOTE_PUBLIC_BASE_URL": f"https://{PUBLIC}/", "AUTRE": "v"},
            secrets={"POPOTE_INTERNAL_SECRET": AUTRE_SECRET},
        )
        self.conteneurs[PROD] = Conteneur(
            "api",
            espace=ESPACE_PROD,
            variables={"POPOTE_ENV": "prod", "POPOTE_PUBLIC_BASE_URL": f"https://{PUBLIC_PROD}"},
            secrets={"POPOTE_INTERNAL_SECRET": AUTRE_SECRET},
        )

    def __call__(self, requete: httpx.Request) -> httpx.Response:
        corps = json.loads(requete.content) if requete.content else None
        self.requetes.append((requete.url.host, requete.method, requete.url.path, corps))
        if requete.url.host in (PUBLIC, PUBLIC_PROD):
            self.entetes_de_sante.append(requete.headers)
            return httpx.Response(self.sante if requete.url.path == "/api/healthz" else 404)
        if requete.url.host == DOMAINE:
            # Sans l'en-tête du relais, l'API répond 404 à tout appel direct.
            return httpx.Response(404)
        if requete.url.path == "/containers/v1beta1/regions/fr-par/namespaces":
            nom = requete.url.params["name"]
            trouves = [{"id": i, "name": n} for n, i in self.espaces.items() if n == nom]
            return httpx.Response(200, json={"namespaces": trouves})
        chemin = requete.url.path.removeprefix("/containers/v1beta1/regions/fr-par/containers")
        identifiant, _, action = chemin.strip("/").partition("/")
        match requete.method, identifiant, action:
            case "GET", "", "":
                nom, espace = requete.url.params["name"], requete.url.params.get("namespace_id")
                trouves = [
                    c.vu(i) for i, c in self.conteneurs.items() if c.nom == nom and espace in (None, c.espace)
                ]
                return httpx.Response(200, json={"containers": trouves})
            case "POST", "", "":
                espace = corps["namespace_id"]
                if any(c.nom == corps["name"] and c.espace == espace for c in self.conteneurs.values()):
                    return httpx.Response(409, json={})
                self.conteneurs[JETABLE] = Conteneur(
                    corps["name"],
                    espace=espace,
                    secrets={s["key"]: s["value"] for s in corps["secret_environment_variables"]},
                    statuts=list(self.statuts_du_jetable),
                )
                return httpx.Response(200, json=self.conteneurs[JETABLE].vu(JETABLE))
            case "GET", _, "" if identifiant in self.conteneurs:
                return httpx.Response(200, json=self.conteneurs[identifiant].vu(identifiant))
            case "PATCH", _, "" if identifiant in self.conteneurs:
                return self.patch(identifiant, corps)
            case "DELETE", _, "" if identifiant in self.conteneurs:
                del self.conteneurs[identifiant]
                return httpx.Response(200, json={})
        return httpx.Response(404, json={})

    def patch(self, identifiant: str, corps: dict[str, Any]) -> httpx.Response:
        if identifiant != JETABLE and self.patch_api_refuse:
            return httpx.Response(500, json={})
        conteneur = self.conteneurs[identifiant]
        if conteneur.statuts[0] in ("pending", "creating", "deploying"):
            return httpx.Response(409, json={})
        recus = {s["key"]: s["value"] for s in corps.get("secret_environment_variables", [])}
        conteneur.secrets = recus if self.patch_remplace_les_secrets else conteneur.secrets | recus
        if "environment_variables" in corps:
            conteneur.variables = corps["environment_variables"]
        if identifiant != JETABLE and self.patch_abime_un_secret:
            conteneur.secrets["POPOTE_INTERNAL_SECRET"] = "autre"
        reponse = conteneur.vu(identifiant)
        if identifiant != JETABLE:
            # Le `PATCH` redéploie : chaque lecture suivante rend le statut suivant.
            conteneur.statuts = list(self.statuts_apres_deploiement)
            reponse["status"] = conteneur.statuts[0]
        return httpx.Response(200, json=reponse)

    @property
    def api(self) -> Conteneur:
        return self.conteneurs[API]

    @property
    def prod(self) -> Conteneur:
        return self.conteneurs[PROD]

    def ecritures(self) -> list[tuple[str, str]]:
        """(méthode, conteneur visé) de chaque requête qui écrit, dans l'ordre."""
        cibles = {API: "api", PROD: "prod", JETABLE: "jetable"}
        ecrites = []
        for hote, methode, chemin, _ in self.requetes:
            if hote == "api.scaleway.com" and methode != "GET":
                visee = next((nom for i, nom in cibles.items() if i in chemin), "projet")
                ecrites.append((methode, visee))
        return ecrites

    def corps_poses_sur_l_api(self) -> list[dict[str, Any]]:
        return [c for _, m, chemin, c in self.requetes if m == "PATCH" and chemin.endswith(API)]

    def creation_du_jetable(self) -> dict[str, Any]:
        return next(c for _, m, chemin, c in self.requetes if m == "POST" and chemin.endswith("s"))


@dataclass
class Banc:
    scaleway: FauxScaleway
    capture: pytest.CaptureFixture[str]
    attentes: list[float] = field(default_factory=list)

    def lance(
        self, *arguments: str, cible: str = "essai", environnement: dict[str, str] | None = None
    ) -> int:
        poste = pose.Poste(
            environnement={"SCW_SECRET_KEY": CLE_SCALEWAY, "SCW_DEFAULT_PROJECT_ID": "projet"}
            if environnement is None
            else environnement,
            transport=httpx.MockTransport(self.scaleway),
            attend=self.attentes.append,
        )
        return pose.lance(["--cible", cible, *arguments], poste)

    def sortie(self) -> str:
        lu = self.capture.readouterr()
        return lu.out + lu.err


@pytest.fixture
def banc(capsys: pytest.CaptureFixture[str]) -> Iterator[Banc]:
    yield Banc(FauxScaleway(), capsys)


def poser_des_cles(banc: Banc) -> None:
    banc.scaleway.api.secrets[pose.PRIVEE] = "ancienne-privee"
    banc.scaleway.api.variables[pose.PUBLIQUE] = "ancienne-publique"
    banc.scaleway.api.variables[pose.SUJET] = pose.SUJET_DE_POPOTE


@pytest.mark.parametrize("cible", ["essai", "prod"])
def test_a_blanc_ne_fait_que_lire(banc: Banc, cible: str) -> None:
    assert banc.lance("--a-blanc", cible=cible) == 0
    assert banc.scaleway.ecritures() == []
    assert {hote for hote, *_ in banc.scaleway.requetes} == {"api.scaleway.com"}
    sortie = banc.sortie()
    assert "POPOTE_INTERNAL_SECRET" in sortie
    assert pose.PRIVEE in sortie


def test_pose_la_privee_en_secret_et_garde_toute_la_carte_des_variables(banc: Banc) -> None:
    assert banc.lance() == 0
    api = banc.scaleway.api
    assert set(api.secrets) == {"POPOTE_INTERNAL_SECRET", pose.PRIVEE}
    assert api.secrets["POPOTE_INTERNAL_SECRET"] == AUTRE_SECRET
    (corps,) = banc.scaleway.corps_poses_sur_l_api()
    # La carte complète : on ne suppose pas que le `PATCH` fusionne les variables.
    assert corps["environment_variables"] == {
        "POPOTE_ENV": "essai",
        "POPOTE_PUBLIC_BASE_URL": f"https://{PUBLIC}/",
        "AUTRE": "v",
        pose.PUBLIQUE: api.variables[pose.PUBLIQUE],
        pose.SUJET: "mailto:bonjour@notre-popote.fr",
    }
    assert [s["key"] for s in corps["secret_environment_variables"]] == [pose.PRIVEE]
    assert corps["redeploy"] is True


def test_la_paire_posee_est_celle_que_l_api_attend(banc: Banc) -> None:
    assert banc.lance() == 0
    privee, publique = banc.scaleway.api.secrets[pose.PRIVEE], banc.scaleway.api.variables[pose.PUBLIQUE]
    assert "=" not in privee + publique
    assert len(base64.urlsafe_b64decode(privee + "==")) == 32
    point = Vapid02.from_raw(privee.encode()).public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    assert len(point) == 65
    assert base64.urlsafe_b64encode(point).decode().rstrip("=") == publique


def test_la_privee_ne_sort_jamais(banc: Banc) -> None:
    assert banc.lance() == 0
    privee, publique = banc.scaleway.api.secrets[pose.PRIVEE], banc.scaleway.api.variables[pose.PUBLIQUE]
    sortie = banc.sortie()
    assert privee not in sortie
    assert publique not in sortie
    assert publique[:8] in sortie
    assert CLE_SCALEWAY not in sortie
    assert AUTRE_SECRET not in sortie


def test_deux_poses_donnent_deux_paires(banc: Banc) -> None:
    assert banc.lance() == 0
    premiere = banc.scaleway.api.secrets.pop(pose.PRIVEE)
    assert banc.lance() == 0
    assert banc.scaleway.api.secrets[pose.PRIVEE] != premiere


@pytest.mark.parametrize("options", [(), ("--a-blanc",)])
def test_des_cles_deja_posees_ne_sont_pas_remplacees_sans_tourne(
    banc: Banc, options: tuple[str, ...]
) -> None:
    poser_des_cles(banc)
    assert banc.lance(*options) == 2
    assert banc.scaleway.ecritures() == []
    assert "--tourne" in banc.sortie()


def test_tourne_remplace_la_paire_et_previent(banc: Banc) -> None:
    poser_des_cles(banc)
    assert banc.lance("--tourne") == 0
    assert banc.scaleway.api.secrets[pose.PRIVEE] != "ancienne-privee"
    assert banc.scaleway.api.variables[pose.PUBLIQUE] != "ancienne-publique"
    assert "abonnements" in banc.sortie()


def test_tourne_suppose_des_cles_posees(banc: Banc) -> None:
    assert banc.lance("--tourne") == 2
    assert banc.scaleway.ecritures() == []


def test_la_prod_se_pose_dans_son_conteneur_sans_toucher_a_l_essai(banc: Banc) -> None:
    essai_avant = (dict(banc.scaleway.api.variables), dict(banc.scaleway.api.secrets))
    assert banc.lance(cible="prod") == 0
    assert banc.scaleway.ecritures() == [
        ("POST", "projet"),
        ("PATCH", "jetable"),
        ("DELETE", "jetable"),
        ("PATCH", "prod"),
    ]
    assert banc.scaleway.creation_du_jetable()["namespace_id"] == ESPACE_PROD
    prod = banc.scaleway.prod
    assert set(prod.secrets) == {"POPOTE_INTERNAL_SECRET", pose.PRIVEE}
    assert prod.variables[pose.SUJET] == pose.SUJET_DE_POPOTE
    assert (banc.scaleway.api.variables, banc.scaleway.api.secrets) == essai_avant
    assert banc.scaleway.requetes[-1][:3] == (PUBLIC_PROD, "GET", "/api/healthz")


def test_l_espace_de_noms_de_la_cible_doit_exister(banc: Banc) -> None:
    del banc.scaleway.espaces["popote-prod"]
    assert banc.lance("--a-blanc", cible="prod") == 2
    assert banc.scaleway.ecritures() == []
    assert "popote-prod" in banc.sortie()


@pytest.mark.parametrize(("cible", "lu"), [("essai", "prod"), ("prod", "essai"), ("prod", None)])
def test_un_conteneur_dont_l_environnement_n_est_pas_la_cible_est_refuse(
    banc: Banc, cible: str, lu: str | None
) -> None:
    conteneur = banc.scaleway.api if cible == "essai" else banc.scaleway.prod
    del conteneur.variables["POPOTE_ENV"]
    if lu is not None:
        conteneur.variables["POPOTE_ENV"] = lu
    assert banc.lance(cible=cible) == 2
    assert banc.scaleway.ecritures() == []


@pytest.mark.parametrize("arguments", [[], ["--a-blanc"], ["--cible", "staging"]])
def test_la_cible_est_exigee(banc: Banc, arguments: list[str]) -> None:
    poste = pose.Poste(
        environnement={"SCW_SECRET_KEY": CLE_SCALEWAY, "SCW_DEFAULT_PROJECT_ID": "projet"},
        transport=httpx.MockTransport(banc.scaleway),
    )
    with pytest.raises(SystemExit):
        pose.lance(arguments, poste)
    assert banc.scaleway.requetes == []


def test_les_variables_scaleway_sont_exigees(banc: Banc) -> None:
    assert banc.lance(environnement={}) == 2
    assert banc.scaleway.requetes == []


def test_l_epreuve_precede_toute_ecriture_sur_l_api(banc: Banc) -> None:
    assert banc.lance() == 0
    assert banc.scaleway.ecritures() == [
        ("POST", "projet"),
        ("PATCH", "jetable"),
        ("DELETE", "jetable"),
        ("PATCH", "api"),
    ]
    creation = banc.scaleway.creation_du_jetable()
    assert creation["name"] == "popote-jetable-vapid"
    assert creation["namespace_id"] == ESPACE
    assert creation["privacy"] == "private"
    assert len(creation["secret_environment_variables"]) == 2
    assert JETABLE not in banc.scaleway.conteneurs


def test_un_patch_qui_remplace_les_secrets_arrete_tout_avant_l_api(banc: Banc) -> None:
    banc.scaleway.patch_remplace_les_secrets = True
    assert banc.lance() == 1
    assert ("PATCH", "api") not in banc.scaleway.ecritures()
    assert JETABLE not in banc.scaleway.conteneurs
    assert pose.PRIVEE not in banc.scaleway.api.secrets


def test_l_epreuve_seule_ne_touche_pas_a_l_api(banc: Banc) -> None:
    assert banc.lance("--epreuve") == 0
    assert banc.scaleway.ecritures() == [("POST", "projet"), ("PATCH", "jetable"), ("DELETE", "jetable")]
    assert "fusionne" in banc.sortie()


def test_l_epreuve_seule_dit_quand_le_patch_remplace(banc: Banc) -> None:
    banc.scaleway.patch_remplace_les_secrets = True
    assert banc.lance("--epreuve") == 1
    assert JETABLE not in banc.scaleway.conteneurs


def test_l_epreuve_se_lance_seule(banc: Banc) -> None:
    with pytest.raises(SystemExit):
        banc.lance("--epreuve", "--tourne")
    assert banc.scaleway.requetes == []


def test_un_jetable_qui_traine_arrete_avant_toute_ecriture_sur_l_api(banc: Banc) -> None:
    banc.scaleway.conteneurs[JETABLE] = Conteneur("popote-jetable-vapid")
    assert banc.lance() == 2
    assert ("PATCH", "api") not in banc.scaleway.ecritures()
    assert "popote-jetable-vapid" in banc.sortie()


def test_l_epreuve_attend_que_le_jetable_soit_cree_avant_son_patch(banc: Banc) -> None:
    banc.scaleway.statuts_du_jetable = ["pending", "creating", "deploying", "created"]
    assert banc.lance("--epreuve") == 0
    assert banc.attentes == [pose.INTERVALLE_S] * 2
    assert banc.scaleway.ecritures() == [("POST", "projet"), ("PATCH", "jetable"), ("DELETE", "jetable")]


def test_un_jetable_qui_reste_en_creation_est_efface_sans_ecrire_sur_l_api(banc: Banc) -> None:
    banc.scaleway.statuts_du_jetable = ["creating"]
    assert banc.lance() == 1
    assert "création" in banc.sortie()
    assert banc.attentes == [pose.INTERVALLE_S] * pose.TENTATIVES
    assert banc.scaleway.ecritures() == [("POST", "projet"), ("DELETE", "jetable")]


@pytest.mark.parametrize("adresse", [None, "", "http://essai.popote.example", "https://"])
def test_sans_adresse_publique_en_https_la_sante_n_est_pas_lue_et_c_est_dit(
    banc: Banc, adresse: str | None
) -> None:
    if adresse is None:
        del banc.scaleway.api.variables["POPOTE_PUBLIC_BASE_URL"]
    else:
        banc.scaleway.api.variables["POPOTE_PUBLIC_BASE_URL"] = adresse
    assert banc.lance() == 1
    sortie = banc.sortie()
    assert "POPOTE_PUBLIC_BASE_URL" in sortie and "posées" in sortie
    assert not {PUBLIC, DOMAINE} & {hote for hote, *_ in banc.scaleway.requetes}


def test_un_secret_abime_par_la_pose_arrete_le_script(banc: Banc) -> None:
    banc.scaleway.patch_abime_un_secret = True
    assert banc.lance() == 1
    assert "préviens-moi" in banc.sortie()
    assert banc.attentes == []
    assert PUBLIC not in {hote for hote, *_ in banc.scaleway.requetes}


def test_une_pose_refusee_n_attend_pas_de_redeploiement(banc: Banc) -> None:
    banc.scaleway.patch_api_refuse = True
    assert banc.lance() == 1
    assert banc.attentes == []


def test_attend_la_fin_du_redeploiement_du_patch_puis_lit_la_sante(banc: Banc) -> None:
    banc.scaleway.statuts_apres_deploiement = ["pending", "upgrading", "ready"]
    assert banc.lance() == 0
    assert banc.attentes == [pose.INTERVALLE_S] * 2
    assert banc.scaleway.requetes[-1][:3] == (PUBLIC, "GET", "/api/healthz")
    assert DOMAINE not in {hote for hote, *_ in banc.scaleway.requetes}
    # La clé Scaleway ne part jamais vers le conteneur.
    assert "x-auth-token" not in banc.scaleway.entetes_de_sante[0]


def test_un_ready_d_avant_le_redeploiement_ne_compte_pas(banc: Banc) -> None:
    banc.scaleway.statuts_apres_deploiement = ["ready", "ready", "upgrading", "ready"]
    assert banc.lance() == 0
    assert len(banc.attentes) == 3


@pytest.mark.parametrize(
    ("reglage", "message"),
    [
        ({"statuts_apres_deploiement": ["pending", "error"]}, "journal"),
        ({"statuts_apres_deploiement": ["pending", "locked"]}, "journal"),
        ({"statuts_apres_deploiement": ["pending"]}, "en cours"),
        ({"sante": 503}, "healthz"),
    ],
)
def test_un_redeploiement_qui_n_aboutit_pas_est_dit(
    banc: Banc, reglage: dict[str, Any], message: str
) -> None:
    for nom, valeur in reglage.items():
        setattr(banc.scaleway, nom, valeur)
    assert banc.lance() == 1
    sortie = banc.sortie()
    assert message in sortie
    assert "posées" in sortie
    assert len(banc.attentes) <= pose.TENTATIVES
