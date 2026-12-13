"""Le conteneur de l'API chez Scaleway (Serverless Containers v1beta1), pour les scripts de pose de clés.

La clé Scaleway n'entre que dans l'en-tête des appels à `api.scaleway.com` : ni `repr`, ni message d'erreur.
"""

import ssl
from typing import Any

import httpx
from banque_essai import AccesError

SCALEWAY = "https://api.scaleway.com"
REGION = "fr-par"
NOM_DU_CONTENEUR = "api"
CONTENEURS = f"/containers/v1beta1/regions/{REGION}/containers"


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

    def conteneur(self, projet: str) -> dict[str, Any]:
        statut, liste = self.appelle("GET", f"{CONTENEURS}?project_id={projet}&name={NOM_DU_CONTENEUR}")
        trouves = [c for c in liste.get("containers", []) if c.get("name") == NOM_DU_CONTENEUR]
        if statut != 200 or len(trouves) != 1:
            raise AccesError(f"conteneur « {NOM_DU_CONTENEUR} » introuvable (HTTP {statut})")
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
