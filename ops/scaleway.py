"""Le conteneur de l'API chez Scaleway (Serverless Containers v1beta1), pour les scripts de pose de clés.

La clé Scaleway n'entre que dans l'en-tête des appels à `api.scaleway.com` : ni `repr`, ni message d'erreur.
"""

import ssl
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx
from banque_essai import AccesError, EcartError

SCALEWAY = "https://api.scaleway.com"
REGION = "fr-par"
NOM_DU_CONTENEUR = "api"
# L'essai et la prod ont chacun leur conteneur `api`, dans le même projet : l'espace de noms les distingue.
ESPACE_DE_LA_CIBLE = {"essai": "popote-essai", "prod": "popote-prod"}
ESPACES = f"/containers/v1beta1/regions/{REGION}/namespaces"
CONTENEURS = f"/containers/v1beta1/regions/{REGION}/containers"
INTERVALLE_S = 10.0
TENTATIVES = 60  # dix minutes


class Scaleway:
    def __init__(self, cle: str, transport: httpx.BaseTransport | None) -> None:
        self._http = httpx.Client(
            base_url=SCALEWAY,
            transport=transport,
            verify=ssl.create_default_context(),
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(20.0, connect=3.0),
            headers={"X-Auth-Token": cle},
        )

    def __repr__(self) -> str:
        return "Scaleway(...)"

    def appelle(self, methode: str, chemin: str, corps: Any = None) -> tuple[int, dict[str, Any]]:
        try:
            reponse = self._http.request(methode, chemin, json=corps)
        except httpx.HTTPError as erreur:
            raise AccesError(f"Scaleway injoignable ({type(erreur).__name__})") from None
        try:
            contenu = reponse.json()
        except ValueError:
            contenu = {}
        return reponse.status_code, contenu if isinstance(contenu, dict) else {}

    def conteneur(self, projet: str, cible: str) -> dict[str, Any]:
        """Le conteneur `api` de l'espace de noms de la cible ; refuse s'il n'y en a pas exactement un."""
        nom_de_l_espace = ESPACE_DE_LA_CIBLE[cible]
        statut, liste = self.appelle("GET", f"{ESPACES}?project_id={projet}&name={nom_de_l_espace}")
        espaces = [e for e in liste.get("namespaces", []) if e.get("name") == nom_de_l_espace]
        if statut != 200 or len(espaces) != 1:
            raise AccesError(f"espace de noms « {nom_de_l_espace} » introuvable (HTTP {statut})")
        statut, liste = self.appelle(
            "GET", f"{CONTENEURS}?namespace_id={espaces[0]['id']}&name={NOM_DU_CONTENEUR}"
        )
        trouves = [c for c in liste.get("containers", []) if c.get("name") == NOM_DU_CONTENEUR]
        if statut != 200 or len(trouves) != 1:
            raise AccesError(
                f"conteneur « {NOM_DU_CONTENEUR} » introuvable dans « {nom_de_l_espace} » (HTTP {statut})"
            )
        premier: dict[str, Any] = trouves[0]
        return premier

    def lis(self, identifiant: str) -> dict[str, Any]:
        statut, conteneur = self.appelle("GET", f"{CONTENEURS}/{identifiant}")
        if statut != 200:
            raise AccesError(f"conteneur illisible (HTTP {statut})")
        return conteneur

    def etat(self, identifiant: str) -> tuple[dict[str, str], dict[str, str | None]]:
        """Les variables, et l'empreinte de chaque secret : Scaleway ne rend jamais la valeur d'un secret."""
        conteneur = self.lis(identifiant)
        variables = {str(k): str(v) for k, v in (conteneur.get("environment_variables") or {}).items()}
        secrets_vus = {
            s["key"]: s.get("hashed_value") for s in conteneur.get("secret_environment_variables", [])
        }
        return variables, secrets_vus


def attends_le_redeploiement(
    scaleway: Scaleway,
    conteneur: str,
    vu: Mapping[str, Any],
    attend: Callable[[float], None],
    transport: httpx.BaseTransport | None,
) -> None:
    """Attend la fin du redéploiement qu'un `PATCH` a déclenché (`vu` : sa réponse), puis lit la santé.

    Un `POST /deploy` en plus du `PATCH` répond 409, constaté par `ci.yml`.
    """
    # Un `ready` lu avant que le déploiement ne commence est celui de l'ancienne version : il ne compte pas.
    commence = vu.get("status") != "ready"
    for _ in range(TENTATIVES):
        attend(INTERVALLE_S)
        vu = scaleway.lis(conteneur)
        if vu.get("status") in ("error", "locked"):
            raise EcartError("clés posées, mais le redéploiement échoue : lire le journal du conteneur")
        if vu.get("status") == "ready" and commence:
            break
        commence = commence or vu.get("status") != "ready"
    else:
        raise EcartError("clés posées, mais le redéploiement est encore en cours après dix minutes")
    # L'API répond 404 à tout appel direct sans l'en-tête du relais : la santé se lit à l'adresse publique.
    publique = urlsplit(str((vu.get("environment_variables") or {}).get("POPOTE_PUBLIC_BASE_URL") or ""))
    if publique.scheme != "https" or not publique.hostname:
        raise EcartError(
            "clés posées, mais POPOTE_PUBLIC_BASE_URL n'est pas une origine https : santé non lue"
        )
    _lis_la_sante(publique.netloc, transport)


def _lis_la_sante(domaine: str, transport: httpx.BaseTransport | None) -> None:
    # Un client à part : la clé Scaleway ne part jamais vers le conteneur.
    with httpx.Client(
        transport=transport,
        verify=ssl.create_default_context(),
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(10.0, connect=3.0),
    ) as client:
        try:
            statut = client.get(f"https://{domaine}/api/healthz").status_code
        except httpx.HTTPError as erreur:
            raise EcartError(
                f"clés posées, mais /api/healthz ne répond pas ({type(erreur).__name__})"
            ) from None
    if statut != 200:
        raise EcartError(f"clés posées, mais /api/healthz répond HTTP {statut}")
