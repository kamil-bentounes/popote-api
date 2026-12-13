"""La matrice d'autorisation (spec § 7.1 API1, § 8.2) : chaque route de `/api/v1`, avec trois acteurs.

Les acteurs : une personne de MON foyer, une personne d'UN AUTRE foyer, et PERSONNE (sans session). La liste
des routes vient de l'énumération de l'application, pas d'une liste écrite à la main : une route nouvelle
sans cas ici fait échouer son test, et c'est la matrice qu'on complète, pas le test qu'on contourne.

Un cas dit, pour sa route, quel chemin vise la ressource de mon foyer et ce que chaque acteur doit en tirer :
- chez moi : la ressource ;
- chez un autre foyer : `404` pour une ressource désignée par son identifiant (on ne révèle pas qu'elle
  existe), ou pour une route « de soi » (`/me`) la propre ressource de l'autre et rien de la mienne ;
- sans session : `401`, partout.
"""

import base64
import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _commun import reglages
from _fabrique import Fabrique, Personne
from _routes import routes_de_l_api
from _vapid import paire_vapid
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, FastAPI

from popote_api.api import v1
from popote_api.formats import aujourdhui_a_paris
from popote_api.infra.db import Base
from popote_api.main import ROUTES_PUBLIQUES, create_app
from popote_api.security.session import DEFI_D_AUTHENTIFICATION

PRIVEE_VAPID, PUBLIQUE_VAPID = paire_vapid()
VAPID = {
    "vapid_private_key": PRIVEE_VAPID,
    "vapid_public_key": PUBLIQUE_VAPID,
    "vapid_subject": "mailto:essai@notre-popote.test",
}
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


def _entetes(methode: str, cas: "Cas | None" = None, monde: "Monde | None" = None) -> dict[str, str]:
    """La garde d'origine ne regarde que les écritures ; un `POST` à effet porte sa clé d'idempotence."""
    en_tetes = {} if methode == "GET" else ECRITURE
    if cas and cas.avec_cle_d_idempotence:
        en_tetes = en_tetes | {"Idempotency-Key": '"matrice"'}
    if cas and cas.entetes and monde:
        en_tetes = en_tetes | cas.entetes(monde)
    return en_tetes


@dataclass(frozen=True)
class Monde:
    """Deux foyers, une personne dans chacun."""

    moi: Personne
    autre: Personne
    a_viser: UUID  # une session de `moi`, autre que celle qui sert de cookie
    invitation: UUID  # un lien en attente du foyer de `moi`
    cle: UUID  # une clé d'accès de `moi`
    place: UUID  # la place de `moi` dans le budget de son foyer
    charge: UUID  # une charge du budget de son foyer
    regle: UUID  # une règle retenue de son foyer
    operation: UUID  # une opération du joint de son foyer, à ranger (version 1)
    connexion: UUID  # la banque jointe branchée de son foyer, donnée par `moi` (version 1)
    version_du_plan: int
    abonnement: UUID  # un abonnement push de `moi`, sur la session `a_viser`
    recette: UUID  # une recette privée du foyer de `moi`
    cuisine: UUID  # une session de cuisine du foyer de `moi`, au menu (version 1)
    calcul: UUID  # un calcul de plan échoué de la session `cuisine`


@dataclass(frozen=True)
class Cas:
    chemin: Callable[[Monde], str]
    chez_moi: Callable[[Monde, httpx.Response], None]
    chez_un_autre_foyer: Callable[[Monde, httpx.Response], None]
    corps: Callable[[Monde], dict[str, Any]] | None = None  # le corps JSON d'une écriture, le même pour tous
    avec_cle_d_idempotence: bool = False  # un `POST` à effet exige `Idempotency-Key`
    entetes: Callable[[Monde], dict[str, str]] | None = None  # en-têtes de plus (`If-Match`)


def _me_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.moi.id)
    assert reponse.json()["household"]["id"] == str(monde.moi.foyer_id)


def _me_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # `/me` est « de soi » : l'autre foyer lit sa propre fiche, jamais la mienne.
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.autre.id)
    assert reponse.json()["household"]["id"] == str(monde.autre.foyer_id)
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _foyer_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.moi.foyer_id)
    assert [m["id"] for m in reponse.json()["members"]] == [str(monde.moi.id)]
    assert reponse.json()["members"][0]["is_me"] is True


def _foyer_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre foyer lit le sien, jamais le mien ni mes membres.
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.autre.foyer_id)
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _sessions_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert str(monde.a_viser) in [i["id"] for i in reponse.json()["items"]]


def _sessions_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Liste « de soi » : l'autre foyer ne voit que ses sessions, jamais celles de `moi`.
    assert reponse.status_code == 200
    assert str(monde.a_viser) not in reponse.text
    assert len(reponse.json()["items"]) == 1


def _fermer_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _fermer_un_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Une session désignée par son identifiant : introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert str(monde.a_viser) not in reponse.text


def _fermer_les_autres_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre foyer ferme ses propres autres sessions ; celles de `moi` ne bougent pas
    # (gardé en base par `test_appareils.py`).
    assert reponse.status_code == 204


def _suppression_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204
    assert "max-age=0" in reponse.headers["set-cookie"].lower()


def _suppression_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre foyer supprime SON compte ; rien de `moi` n'est nommé ni touché.
    assert reponse.status_code == 204
    assert str(monde.moi.id) not in reponse.text


def _depart_d_une_personne_seule(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : chacun vise son propre foyer, où il est seul ; le départ chez deux est éprouvé par
    # `tests/integration/test_depart_http.py`.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "seule_dans_le_foyer"
    assert str(monde.moi.foyer_id) not in reponse.text


def _retrait_de_soi(monde: Monde, reponse: httpx.Response) -> None:
    # `moi` est seul dans son foyer : il ne peut viser que lui-même ; le retrait chez deux est éprouvé par
    # `tests/integration/test_retrait_http.py`.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "retrait_de_soi"


def _retrait_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "membre_introuvable"
    assert str(monde.moi.foyer_id) not in reponse.text


def _reauth_refusee(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : une demande de code inconnue n'est celle de personne, chez moi comme chez l'autre.
    assert reponse.status_code == 403
    assert reponse.json()["code"] == "preuve_incorrecte"
    assert str(monde.moi.id) not in reponse.text


def _code_de_reauth_demande(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : le code part à l'adresse de la session ; la réponse ne nomme personne.
    assert reponse.status_code == 202
    assert str(monde.moi.id) not in reponse.text and str(monde.autre.id) not in reponse.text


def _invitation_creee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert "token" not in reponse.json()
    assert reponse.headers["location"] == f"/api/v1/me/invitations/{reponse.json()['id']}"


def _invitation_creee_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : le lien se crée pour le foyer de l'autre (gardé en base par
    # `test_invitations_hote.py`), et rien de `moi` n'apparaît dans la réponse.
    assert reponse.status_code == 201
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _invitations_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [i["id"] for i in reponse.json()["items"]] == [str(monde.invitation)]


def _invitations_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « Du foyer » : l'autre foyer ne voit rien du mien.
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.invitation) not in reponse.text


def _revoque_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _revoque_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Le lien de `moi` n'existe pas pour l'autre foyer (le lien reste valide : gardé en base par
    # `test_invitations_hote.py`).
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "invitation_introuvable"
    assert reponse.json()["status"] == 404


def _renvoi_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["mail"] == {"state": "queued"}


def _lien_de_secours_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["link"].startswith("http")


def _defi_de_cle_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert len(reponse.json()["options"]["user"]["id"]) == 86  # 64 octets en base64url, sans remplissage


def _defi_de_cle_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : les options portent l'identifiant et l'adresse de l'autre, jamais ceux de `moi`.
    assert reponse.status_code == 200
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _cle_refusee_pour_les_deux(monde: Monde, reponse: httpx.Response) -> None:
    # Sans défi demandé par CETTE session, la réponse est refusée de la même façon pour tout le monde : une
    # clé ne s'enregistre jamais sur un défi qu'une autre personne ou une autre session a demandé
    # (gardé en base par `test_enregistrement_de_cle.py`).
    assert reponse.status_code == 422
    assert reponse.json()["code"] == "cle_refusee"
    assert str(monde.moi.id) not in reponse.text


def _cles_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [c["id"] for c in reponse.json()["items"]] == [str(monde.cle)]


def _cles_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Liste « de soi » : l'autre personne n'a aucune clé, et la mienne n'apparaît pas.
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.cle) not in reponse.text


def _cle_renommee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.cle)
    assert reponse.json()["name"] == "Renommée"


def _cle_introuvable_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Une clé désignée par son identifiant : introuvable, sans dire qu'elle existe (restée intacte : gardé
    # en base par `test_gestion_des_cles.py`).
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "cle_introuvable"
    assert str(monde.cle) not in reponse.text


def _cle_supprimee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _budget_catalogue(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert len(reponse.json()["themes"]) == 7


def _budget_etat_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert (reponse.json()["setup"]["state"], reponse.json()["tile"]) == ("drafting", {"state": "not_set"})


def _budget_etat_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « Projeté sur la personne » : l'autre foyer lit son état (pas de budget), jamais celui du mien.
    assert reponse.status_code == 200
    assert reponse.json()["setup"]["state"] == "not_posed"
    assert "Électricité" not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _budget_regles_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [r["id"] for r in reponse.json()["items"]] == [str(monde.regle)]


def _budget_regles_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.regle) not in reponse.text


def _operations_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [o["id"] for o in reponse.json()["items"]] == [str(monde.operation)]


def _operations_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.operation) not in reponse.text


def _choix_d_etiquettes_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert str(monde.charge) in [c["charge_id"] for c in reponse.json()["choices"]]


def _operation_rangee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["operation"]["id"], reponse.json()["operation"]["version"]) == (
        str(monde.operation),
        2,
    )


def _operation_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une opération désignée par son identifiant : introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "operation_introuvable"


def _operation_validee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["results"] == [{"id": str(monde.operation), "result": "validated", "version": 2}]


def _operation_a_valider_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une validation en lot rend une ligne par opération : hors du foyer, la même que pour une inconnue.
    assert reponse.status_code == 200
    assert reponse.json()["results"] == [{"id": str(monde.operation), "result": "not_found", "version": None}]


def _lecture_sans_banque(monde: Monde, reponse: httpx.Response) -> None:
    # Aucune banque n'est configurée ici : le refus précède toute réservation. Le périmètre est éprouvé
    # de bout en bout dans `tests/integration/test_budget_lecture_http.py`.
    assert reponse.status_code == 503
    assert reponse.json()["code"] == "banque_indisponible"


def _banque_absente(monde: Monde, reponse: httpx.Response) -> None:
    # Aucune banque n'est configurée ici : la liste et le départ s'arrêtent avant toute lecture du foyer.
    # Le périmètre est éprouvé de bout en bout dans `tests/integration/test_budget_banque_http.py`.
    assert reponse.status_code == 503
    assert reponse.json()["code"] == "banque_indisponible"


def _connexions_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    [connexion] = reponse.json()["items"]
    assert (connexion["id"], connexion["can_manage"]) == (str(monde.connexion), True)


def _connexions_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []


def _choix_sans_banque(monde: Monde, reponse: httpx.Response) -> None:
    # Aucune banque n'est configurée ici : le donneur s'arrête avant le choix. Le choix est éprouvé de bout
    # en bout dans `tests/integration/test_budget_banque_choix_http.py`.
    assert reponse.status_code == 503
    assert reponse.json()["code"] == "banque_indisponible"


def _connexion_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Un consentement désigné par son identifiant : introuvable, sans dire qu'il existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "connexion_introuvable"


def _connexion_debranchee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _lecture_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404


def _budget_regle_oubliee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _budget_regle_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une règle désignée par son identifiant : introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "regle_introuvable"


def _recettes_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [r["id"] for r in reponse.json()["items"]] == [str(monde.recette)]


def _recettes_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « Les miennes » de l'autre foyer : aucune, et jamais celle du foyer de `moi`.
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.recette) not in reponse.text


def _fiche_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.recette)


def _preference_posee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"kind": "like", "version": 1}


def _recette_supprimee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _recette_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "recette_introuvable"
    assert str(monde.moi.foyer_id) not in reponse.text


def _equipage_par_defaut(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["cooks"] == [{"person_id": str(monde.moi.id), "name": None}]


def _equipage_pose(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["cooks"] == [{"person_id": None, "name": "Max"}]
    assert reponse.json()["version"] == 2


def _session_de_cuisine_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "session_introuvable"
    assert str(monde.moi.foyer_id) not in reponse.text


def _plus_de_menu(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "plus_de_menu"


def _menu_perime(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "menu_perime"


def _session_au_menu_refusee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "session_etat_incompatible"
    assert reponse.json()["state"] == "menu"


def _cuisinier_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "cuisinier_introuvable"


def _appareil_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "appareil_introuvable"


def _geste_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "geste_introuvable"


def _plan_pas_calcule(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "plan_introuvable"


def _cuisine_au_menu(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["session_state"] == "menu"
    assert reponse.json()["current"] is None


def _calcul_echoue(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {
        "id": str(monde.calcul),
        "state": "failed",
        "error_code": "trop_gros",
        "plan_version": None,
        "minutes_two": None,
    }


def _calcul_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "travail_introuvable"
    assert str(monde.moi.foyer_id) not in reponse.text


def _budget_brouillon_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [c["id"] for c in reponse.json()["charges"]] == [str(monde.charge)]
    assert [p["id"] for p in reponse.json()["places"] if p["is_me"]] == [str(monde.place)]


def _budget_brouillon_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « Du foyer » : l'autre foyer lit son propre brouillon, vide, et rien du mien.
    assert reponse.status_code == 200
    assert reponse.json()["charges"] == []
    assert str(monde.charge) not in reponse.text
    assert str(monde.place) not in reponse.text


def _budget_place_posee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["display_name"] == "Léa"


def _budget_revenu_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["seat_id"] == str(monde.place)


def _budget_place_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une place désignée par son identifiant : introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "place_introuvable"
    assert str(monde.place) not in reponse.text


def _budget_charges_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [c["id"] for c in reponse.json()["items"]] == [str(monde.charge)]


def _budget_charges_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.charge) not in reponse.text


def _budget_charge_posee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["outcome"] == "created"


def _budget_charge_corrigee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.charge)
    assert reponse.json()["label"] == "Courant"


def _budget_charge_retiree(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _budget_charge_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une charge désignée par son identifiant : introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "charge_introuvable"
    assert str(monde.charge) not in reponse.text


def _budget_brouillon_avance(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["step"] == "charges"


def _budget_brouillon_perime_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # La version de `moi` n'est pas celle de l'autre foyer : il reçoit SON brouillon, jamais le mien.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "plan_perime"
    assert reponse.json()["draft"]["charges"] == []
    assert str(monde.charge) not in reponse.text
    assert str(monde.place) not in reponse.text


def _budget_rien_a_accepter(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "plan_non_pose"
    assert str(monde.place) not in reponse.text


def _budget_options_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["total"]["amount_cents"] == 6500
    assert [r["rule"] for r in reponse.json()["rules"]] == ["income", "half"]


def _budget_options_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Le total est celui de SON foyer (aucune charge), jamais celui de `moi`.
    assert reponse.status_code == 200
    assert reponse.json()["total"]["amount_cents"] == 0
    assert str(monde.place) not in reponse.text


def _budget_sans_place_de_l_autre(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "place_de_l_autre_manquante"


def _budget_incomplet(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 422
    assert reponse.json()["code"] == "budget_incomplet"
    assert reponse.json()["reasons"] == ["place_de_l_autre_manquante", "revenu_manquant"]
    assert str(monde.place) not in reponse.text


def _budget_aucune_proposition(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"proposal": None, "last_answered": None}


def _budget_proposition_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une proposition désignée par son identifiant : introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "proposition_introuvable"
    assert str(monde.place) not in reponse.text


def _budget_virement_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Le virement d'un autre foyer ou d'une autre place : introuvable, sans dire qu'il existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "virement_introuvable"
    assert str(monde.place) not in reponse.text


UNE_PROPOSITION = "00000000-0000-4000-8000-0000000000aa"
UN_VIREMENT = "00000000-0000-4000-8000-0000000000bb"


def _version_du_plan(monde: Monde) -> dict[str, str]:
    return {"If-Match": f'"v{monde.version_du_plan}"'}


def _version_de_la_charge(_: Monde) -> dict[str, str]:
    return {"If-Match": '"v1"'}


def _une_charge(_: Monde) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "scope": "shared",
        "label": "Internet",
        "code": "internet",
        "theme": 1,
        "amount": {"amount_cents": 3000, "currency": "EUR"},
        "period": "month",
        "nature": "fixed",
    }


def _push_config_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"enabled": True, "public_key": VAPID["vapid_public_key"]}


def _push_abonne(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'appareil de la session s'abonne ; la réponse ne rend ni adresse, ni clé, ni `moi`.
    assert reponse.status_code == 201
    assert set(reponse.json()) == {"id"}
    assert str(monde.moi.id) not in reponse.text


def _push_abonnements_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [a["id"] for a in reponse.json()["items"]] == [str(monde.abonnement)]
    assert "endpoint" not in reponse.text and "p256dh" not in reponse.text


def _push_abonnements_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Liste « de soi » : l'autre personne n'a aucun abonnement, et le mien n'apparaît pas.
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.abonnement) not in reponse.text


def _push_abonnement_retire(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _push_abonnement_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Un abonnement désigné par son identifiant : introuvable, sans dire qu'il existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "abonnement_push_introuvable"
    assert str(monde.abonnement) not in reponse.text


def _un_abonnement_push(_: Monde) -> dict[str, Any]:
    point = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    return {
        "endpoint": f"https://fcm.googleapis.com/fcm/send/{uuid4().hex}{uuid4().hex}",
        "keys": {
            "p256dh": base64.urlsafe_b64encode(point).decode().rstrip("="),
            "auth": base64.urlsafe_b64encode(os.urandom(16)).decode().rstrip("="),
        },
    }


MATRICE: dict[tuple[str, str], Cas] = {
    ("GET", "/api/v1/household"): Cas(
        lambda _: "/api/v1/household", _foyer_chez_moi, _foyer_chez_un_autre_foyer
    ),
    ("DELETE", "/api/v1/household/members/{member_id}"): Cas(
        lambda monde: f"/api/v1/household/members/{monde.moi.id}",
        _retrait_de_soi,
        _retrait_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/me"): Cas(lambda _: "/api/v1/me", _me_chez_moi, _me_chez_un_autre_foyer),
    ("DELETE", "/api/v1/me"): Cas(
        lambda _: "/api/v1/me", _suppression_chez_moi, _suppression_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/me/household-departure"): Cas(
        lambda _: "/api/v1/me/household-departure", _depart_d_une_personne_seule, _depart_d_une_personne_seule
    ),
    ("GET", "/api/v1/me/sessions"): Cas(
        lambda _: "/api/v1/me/sessions", _sessions_chez_moi, _sessions_chez_un_autre_foyer
    ),
    ("DELETE", "/api/v1/me/sessions/{id}"): Cas(
        lambda monde: f"/api/v1/me/sessions/{monde.a_viser}",
        _fermer_chez_moi,
        _fermer_un_chez_un_autre_foyer,
    ),
    ("DELETE", "/api/v1/me/sessions"): Cas(
        lambda _: "/api/v1/me/sessions?scope=others", _fermer_chez_moi, _fermer_les_autres_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/me/reauthentication"): Cas(
        lambda _: "/api/v1/me/reauthentication",
        _reauth_refusee,
        _reauth_refusee,
        lambda _: {"method": "email_code", "code_request_id": str(uuid4()), "code": "123456"},
    ),
    ("POST", "/api/v1/me/reauthentication-codes"): Cas(
        lambda _: "/api/v1/me/reauthentication-codes", _code_de_reauth_demande, _code_de_reauth_demande
    ),
    ("POST", "/api/v1/me/invitations"): Cas(
        lambda _: "/api/v1/me/invitations",
        _invitation_creee_chez_moi,
        _invitation_creee_chez_un_autre_foyer,
        lambda _: {"first_name": "Léa", "email": "invitee@invites.test"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/invitations/{id}/deliveries"): Cas(
        lambda monde: f"/api/v1/me/invitations/{monde.invitation}/deliveries",
        _renvoi_chez_moi,
        _revoque_chez_un_autre_foyer,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/invitations/{id}/links"): Cas(
        lambda monde: f"/api/v1/me/invitations/{monde.invitation}/links",
        _lien_de_secours_chez_moi,
        _revoque_chez_un_autre_foyer,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/invitations"): Cas(
        lambda _: "/api/v1/me/invitations", _invitations_chez_moi, _invitations_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/me/passkey-challenges"): Cas(
        lambda _: "/api/v1/me/passkey-challenges",
        _defi_de_cle_chez_moi,
        _defi_de_cle_chez_un_autre_foyer,
        lambda _: {"purpose": "registration"},
    ),
    ("POST", "/api/v1/me/passkeys"): Cas(
        lambda _: "/api/v1/me/passkeys",
        _cle_refusee_pour_les_deux,
        _cle_refusee_pour_les_deux,
        lambda _: {"credential": {}},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/passkeys"): Cas(
        lambda _: "/api/v1/me/passkeys", _cles_chez_moi, _cles_chez_un_autre_foyer
    ),
    ("PATCH", "/api/v1/me/passkeys/{id}"): Cas(
        lambda monde: f"/api/v1/me/passkeys/{monde.cle}",
        _cle_renommee_chez_moi,
        _cle_introuvable_chez_un_autre_foyer,
        lambda _: {"name": "Renommée"},
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/me/passkeys/{id}"): Cas(
        lambda monde: f"/api/v1/me/passkeys/{monde.cle}",
        _cle_supprimee_chez_moi,
        _cle_introuvable_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/me/budget"): Cas(
        lambda _: "/api/v1/me/budget", _budget_etat_chez_moi, _budget_etat_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/budget/label-rules"): Cas(
        lambda _: "/api/v1/budget/label-rules", _budget_regles_chez_moi, _budget_regles_chez_un_autre_foyer
    ),
    ("DELETE", "/api/v1/budget/label-rules/{regle_id}"): Cas(
        lambda monde: f"/api/v1/budget/label-rules/{monde.regle}",
        _budget_regle_oubliee,
        _budget_regle_introuvable,
    ),
    ("GET", "/api/v1/budget/operations"): Cas(
        lambda _: "/api/v1/budget/operations", _operations_chez_moi, _operations_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/budget/label-choices"): Cas(
        lambda monde: f"/api/v1/budget/label-choices?operation_id={monde.operation}",
        _choix_d_etiquettes_chez_moi,
        _operation_introuvable,
    ),
    ("PATCH", "/api/v1/budget/operations/{id}"): Cas(
        lambda monde: f"/api/v1/budget/operations/{monde.operation}",
        _operation_rangee,
        _operation_introuvable,
        lambda _: {"label": {"kind": "other"}, "remember_rule": False},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/budget/operation-validations"): Cas(
        lambda _: "/api/v1/budget/operation-validations",
        _operation_validee,
        _operation_a_valider_introuvable,
        lambda monde: {"operations": [{"id": str(monde.operation), "version": 1}]},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/budget/banks"): Cas(lambda _: "/api/v1/budget/banks", _banque_absente, _banque_absente),
    ("POST", "/api/v1/budget/bank-authorizations"): Cas(
        lambda _: "/api/v1/budget/bank-authorizations",
        _banque_absente,
        _banque_absente,
        lambda _: {
            "id": str(uuid4()),
            "purpose": "new",
            "account_use": "joint",
            "aspsp": {"name": "Banque d'exemple", "country": "FR"},
        },
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/bank-readings"): Cas(
        lambda _: "/api/v1/budget/bank-readings",
        _lecture_sans_banque,
        _lecture_sans_banque,
        lambda _: {"id": str(uuid4()), "connection_id": str(uuid4())},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/budget/bank-connections"): Cas(
        lambda _: "/api/v1/budget/bank-connections", _connexions_chez_moi, _connexions_chez_un_autre_foyer
    ),
    ("PUT", "/api/v1/budget/bank-connections/{id}/accounts"): Cas(
        lambda m: f"/api/v1/budget/bank-connections/{m.connexion}/accounts",
        _choix_sans_banque,
        _connexion_introuvable,
        lambda _: {"account_ids": [str(uuid4())], "confirmation": "confirm_joint"},
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("DELETE", "/api/v1/budget/bank-connections/{id}"): Cas(
        lambda m: f"/api/v1/budget/bank-connections/{m.connexion}",
        _connexion_debranchee,
        _connexion_introuvable,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("GET", "/api/v1/budget/bank-readings/{reading_id}"): Cas(
        lambda _: f"/api/v1/budget/bank-readings/{uuid4()}", _lecture_introuvable, _lecture_introuvable
    ),
    ("GET", "/api/v1/budget/catalog"): Cas(
        lambda _: "/api/v1/budget/catalog", _budget_catalogue, _budget_catalogue
    ),
    ("GET", "/api/v1/budget/setup"): Cas(
        lambda _: "/api/v1/budget/setup", _budget_brouillon_chez_moi, _budget_brouillon_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/budget/seats"): Cas(
        lambda _: "/api/v1/budget/seats",
        _budget_place_posee,
        _budget_place_posee,
        lambda _: {"id": str(uuid4()), "display_name": "Léa"},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/budget/seats/{seat_id}/income"): Cas(
        lambda monde: f"/api/v1/budget/seats/{monde.place}/income",
        _budget_revenu_chez_moi,
        _budget_place_introuvable,
        lambda _: {"amount": {"amount_cents": 260000, "currency": "EUR"}},
        entetes=_version_du_plan,
    ),
    ("PATCH", "/api/v1/budget/plan"): Cas(
        lambda _: "/api/v1/budget/plan",
        _budget_brouillon_avance,
        _budget_brouillon_perime_chez_un_autre_foyer,
        lambda _: {"step": "charges"},
        avec_cle_d_idempotence=True,
        entetes=_version_du_plan,
    ),
    ("GET", "/api/v1/budget/share-options"): Cas(
        lambda _: "/api/v1/budget/share-options",
        _budget_options_chez_moi,
        _budget_options_chez_un_autre_foyer,
    ),
    ("PUT", "/api/v1/budget/share"): Cas(
        lambda _: "/api/v1/budget/share",
        _budget_sans_place_de_l_autre,
        _budget_brouillon_perime_chez_un_autre_foyer,
        lambda _: {"rule": "half"},
        entetes=_version_du_plan,
    ),
    ("POST", "/api/v1/budget/plan-validations"): Cas(
        lambda _: "/api/v1/budget/plan-validations",
        _budget_incomplet,
        _budget_brouillon_perime_chez_un_autre_foyer,
        lambda monde: {"plan_version": monde.version_du_plan},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/budget/proposals/current"): Cas(
        lambda _: "/api/v1/budget/proposals/current", _budget_aucune_proposition, _budget_aucune_proposition
    ),
    ("POST", "/api/v1/budget/proposals/{proposition_id}/answers"): Cas(
        lambda _: f"/api/v1/budget/proposals/{UNE_PROPOSITION}/answers",
        _budget_proposition_introuvable,
        _budget_proposition_introuvable,
        lambda _: {"answer": "accept"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/proposals/{proposition_id}/withdrawals"): Cas(
        lambda _: f"/api/v1/budget/proposals/{UNE_PROPOSITION}/withdrawals",
        _budget_proposition_introuvable,
        _budget_proposition_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/transfers/{virement_id}/declarations"): Cas(
        lambda _: f"/api/v1/budget/transfers/{UN_VIREMENT}/declarations",
        _budget_virement_introuvable,
        _budget_virement_introuvable,
        lambda _: {"transfer_version": 1},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/transfers/{virement_id}/retractions"): Cas(
        lambda _: f"/api/v1/budget/transfers/{UN_VIREMENT}/retractions",
        _budget_virement_introuvable,
        _budget_virement_introuvable,
        lambda _: {"transfer_version": 1},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/transfers/{virement_id}/reminders"): Cas(
        lambda _: f"/api/v1/budget/transfers/{UN_VIREMENT}/reminders",
        _budget_virement_introuvable,
        _budget_virement_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/acceptances"): Cas(
        lambda _: "/api/v1/budget/acceptances",
        _budget_rien_a_accepter,
        _budget_rien_a_accepter,
        lambda _: {"plan_version": 1},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/budget/charges"): Cas(
        lambda _: "/api/v1/budget/charges", _budget_charges_chez_moi, _budget_charges_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/budget/charges"): Cas(
        lambda _: "/api/v1/budget/charges",
        _budget_charge_posee,
        _budget_charge_posee,
        _une_charge,
        avec_cle_d_idempotence=True,
    ),
    ("PATCH", "/api/v1/budget/charges/{id}"): Cas(
        lambda monde: f"/api/v1/budget/charges/{monde.charge}",
        _budget_charge_corrigee,
        _budget_charge_introuvable,
        lambda _: {"label": "Courant"},
        avec_cle_d_idempotence=True,
        entetes=_version_de_la_charge,
    ),
    ("DELETE", "/api/v1/budget/charges/{id}"): Cas(
        lambda monde: f"/api/v1/budget/charges/{monde.charge}",
        _budget_charge_retiree,
        _budget_charge_introuvable,
        entetes=_version_de_la_charge,
    ),
    ("GET", "/api/v1/push-config"): Cas(
        lambda _: "/api/v1/push-config", _push_config_chez_moi, _push_config_chez_moi
    ),
    ("POST", "/api/v1/me/push-subscriptions"): Cas(
        lambda _: "/api/v1/me/push-subscriptions",
        _push_abonne,
        _push_abonne,
        _un_abonnement_push,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/push-subscriptions"): Cas(
        lambda _: "/api/v1/me/push-subscriptions",
        _push_abonnements_chez_moi,
        _push_abonnements_chez_un_autre_foyer,
    ),
    ("DELETE", "/api/v1/me/push-subscriptions/{id}"): Cas(
        lambda monde: f"/api/v1/me/push-subscriptions/{monde.abonnement}",
        _push_abonnement_retire,
        _push_abonnement_introuvable,
    ),
    ("DELETE", "/api/v1/me/invitations/{id}"): Cas(
        lambda monde: f"/api/v1/me/invitations/{monde.invitation}",
        _revoque_chez_moi,
        _revoque_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/recipes"): Cas(
        lambda _: "/api/v1/recipes?filters=mine", _recettes_chez_moi, _recettes_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/recipes/{id}"): Cas(
        lambda monde: f"/api/v1/recipes/{monde.recette}", _fiche_chez_moi, _recette_introuvable
    ),
    ("PUT", "/api/v1/recipes/{id}/preference"): Cas(
        lambda monde: f"/api/v1/recipes/{monde.recette}/preference",
        _preference_posee,
        _recette_introuvable,
        lambda _: {"kind": "like"},
        entetes=lambda _: {"If-Match": '"v0"'},
    ),
    ("DELETE", "/api/v1/recipes/{id}"): Cas(
        lambda monde: f"/api/v1/recipes/{monde.recette}",
        _recette_supprimee,
        _recette_introuvable,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/crew"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/crew",
        _equipage_par_defaut,
        _session_de_cuisine_introuvable,
    ),
    ("PUT", "/api/v1/cooking-sessions/{id}/crew"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/crew",
        _equipage_pose,
        _session_de_cuisine_introuvable,
        lambda _: {"cooks": [{"name": "Max"}], "appliances": []},
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    # Après le dixième menu, il n'y en a plus, que le catalogue soit vide ou non.
    ("POST", "/api/v1/cooking-sessions/{id}/menu-proposals"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/menu-proposals",
        _plus_de_menu,
        _session_de_cuisine_introuvable,
        lambda _: {"mode": "another", "rank": 9},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/menu-confirmations"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/menu-confirmations",
        _menu_perime,
        _session_de_cuisine_introuvable,
        lambda _: {"key": str(uuid4()), "menu_hash": "0" * 64},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/plans"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/plans",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"job_id": "8f6b2c4e-1d3a-4e5f-9a7b-0c1d2e3f4a5b"},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/plans/current"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/plans/current",
        _plan_pas_calcule,
        _session_de_cuisine_introuvable,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/kitchen"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/kitchen",
        _cuisine_au_menu,
        _session_de_cuisine_introuvable,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/gestures"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/gestures",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"key": str(uuid4()), "kind": "done", "target_id": "r1:1"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/gesture-cancellations"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/gesture-cancellations",
        _geste_introuvable,
        _session_de_cuisine_introuvable,
        lambda _: {"key": str(uuid4())},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/steps/{step_id}/claims"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/steps/r1:1/claims",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"helped_cook_id": str(uuid4())},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/forced-finishes"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/forced-finishes",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"cooked": {}},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/stop-preview"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/stop-preview",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/stops"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/stops",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"cooked": {}},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/timers"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/timers",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"id": str(uuid4()), "minutes": 8},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/resumptions"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/resumptions",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/cooks/{cook_id}/departures"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/cooks/{uuid4()}/departures",
        _cuisinier_introuvable,
        _session_de_cuisine_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/cooks/{cook_id}/arrivals"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/cooks/{uuid4()}/arrivals",
        _cuisinier_introuvable,
        _session_de_cuisine_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/appliance-outages"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/appliance-outages",
        _appareil_introuvable,
        _session_de_cuisine_introuvable,
        lambda _: {"appliance": "four"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/problems"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/problems",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"key": str(uuid4()), "kind": "failed", "step_id": "r1:1", "choice": "redo"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/duration-proposals"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/duration-proposals",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"recipe_id": str(uuid4()), "step_rank": 1, "accept": True},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/thumbs"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/thumbs",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"recipe_id": str(uuid4()), "kind": "up"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/starts"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/starts",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"plan_version": "0" * 32},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/dressing"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/dressing",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
    ),
    ("PUT", "/api/v1/cooking-sessions/{id}/dressing"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/dressing",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda monde: {"recipes": [{"recipe_id": str(monde.recette), "containers": 2, "split": None}]},
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/dressing/weighings"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/dressing/weighings",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda monde: {"recipe_id": str(monde.recette), "grams": 800},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/storage-preview"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/storage-preview",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/storages"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/storages",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {
            "key": str(uuid4()),
            "dressing_version": 1,
            "cooked_on": aujourdhui_a_paris().isoformat(),
            "placements": [],
        },
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/plan-jobs/{job_id}"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/plan-jobs/{monde.calcul}",
        _calcul_echoue,
        _calcul_introuvable,
    ),
}


def routes_de_v1(app: FastAPI) -> list[tuple[str, str]]:
    """Chaque couple (méthode, chemin) de `/api/v1`, énuméré sur l'application elle-même."""
    return sorted(
        (methode, route.path)
        for route in routes_de_l_api(app)
        if route.path.startswith("/api/v1/") and route.path not in ROUTES_PUBLIQUES
        for methode in sorted(route.methods or [])
        if methode not in {"HEAD", "OPTIONS"}
    )


ROUTES = routes_de_v1(create_app(reglages("local")))


def test_l_enumeration_trouve_des_routes() -> None:
    assert ("GET", "/api/v1/me") in ROUTES


def test_la_matrice_ne_garde_que_des_routes_qui_existent() -> None:
    assert set(MATRICE) <= set(ROUTES)


def test_une_route_sans_cas_est_vue_par_l_enumeration(monkeypatch: pytest.MonkeyPatch) -> None:
    orpheline = APIRouter()

    @orpheline.get("/essai/orpheline")
    async def sans_cas() -> dict[str, bool]:
        return {"ok": True}

    monkeypatch.setattr(v1, "SOUS_ROUTEURS", (orpheline,))
    vues = routes_de_v1(create_app(reglages("local")))
    assert ("GET", "/api/v1/essai/orpheline") in vues
    assert ("GET", "/api/v1/essai/orpheline") not in MATRICE


class AuthSansEffet:
    async def supprime_compte(self, identifiant: UUID) -> None:
        return None


def _budget_de(fabrique: Fabrique, moi: Personne) -> tuple[UUID, UUID, int, UUID]:
    """Le plan du foyer de `moi`, sa place et une charge : ce que les routes du Budget désignent."""
    admin = fabrique.admin
    admin.execute(
        "insert into public.budget_plan (household_id, author_id) values (%s, %s)", (moi.foyer_id, moi.id)
    )
    place = admin.execute(
        "insert into public.budget_seat (household_id, slot, person_id) values (%s, 1, %s) returning id",
        (moi.foyer_id, moi.id),
    ).fetchone()
    charge = admin.execute(
        "insert into public.budget_charge (id, household_id, scope, label, code, theme, amount_cents, period,"
        " nature, natural_key) values (gen_random_uuid(), %s, 'shared', 'Électricité', 'electricity', 1,"
        " 6500, 'month', 'fixed', 'c:electricity') returning id",
        (moi.foyer_id,),
    ).fetchone()
    version = admin.execute(
        "select version from public.budget_plan where household_id = %s", (moi.foyer_id,)
    ).fetchone()
    regle = admin.execute(
        "insert into public.budget_label_rule (household_id, pattern, target_kind, created_by)"
        " values (%s, 'carrefour', 'other', %s) returning id",
        (moi.foyer_id, moi.id),
    ).fetchone()
    assert place is not None and charge is not None and version is not None and regle is not None
    return place[0], charge[0], version[0], regle[0]


def _operation_de(fabrique: Fabrique, moi: Personne, charge: UUID) -> UUID:
    """Une opération du joint du foyer de `moi`, proposée sur sa charge : à ranger, en version 1."""
    operation = fabrique.admin.execute(
        "insert into public.budget_operation (household_id, scope, op_date, amount_cents, label, dedupe_key,"
        " state, label_kind, charge_id, counted_month) values (%s, 'household', '2026-12-01', -6500,"
        " 'PRLV EDF', %s, 'proposed', 'fixed', %s, '2026-12-01') returning id",
        (moi.foyer_id, uuid4().bytes * 2, charge),
    ).fetchone()
    assert operation is not None
    return operation[0]


def _banque_de(fabrique: Fabrique, moi: Personne) -> UUID:
    """La banque jointe du foyer de `moi`, lue, avec son compte choisi."""
    connexion = uuid4()
    fabrique.admin.execute(
        "insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,"
        " aspsp_country, state, valid_until) values (%s, %s, %s, 'joint', 'Banque', 'FR', 'reading',"
        " now() + interval '90 days')",
        (connexion, moi.foyer_id, moi.id),
    )
    fabrique.admin.execute(
        "insert into public.budget_bank_account (id, connection_id, account_use, ordinal, last4,"
        " identity_hmac, kind, chosen) values (gen_random_uuid(), %s, 'joint', 0, '0189', %s, 'CACC', true)",
        (connexion, uuid4().bytes * 2),
    )
    return connexion


def _session_de_cuisine(fabrique: Fabrique, moi: Personne) -> UUID:
    """Une session de cuisine du foyer de `moi`, au menu, sans équipage."""
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, current_date)",
        (session, moi.foyer_id),
    )
    return session


def _calcul_echoue_de(fabrique: Fabrique, session: UUID) -> UUID:
    """Un calcul de plan échoué : la lecture ne le relance pas."""
    job = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_job"
        " (id, session_id, household_id, kind, inputs_epoch, state, error_code, finished_at)"
        " select %s, s.id, s.household_id, 'plan', s.inputs_epoch, 'failed', 'trop_gros', now()"
        " from public.cook_session s where s.id = %s",
        (job, session),
    )
    return job


@pytest.fixture
def monde(fabrique: Fabrique) -> Monde:
    moi = fabrique.personne(fabrique.foyer())
    lien = fabrique.admin.execute(
        "select id from private.cree_invitation_par_mail(%s, %s, 'Léa', 'lea@invites.test', now())",
        (moi.id, hashlib.sha256(uuid4().bytes).digest()),
    ).fetchone()
    assert lien is not None
    fabrique.admin.execute(
        "update public.invite_link set last_sent_at = now() - interval '1 hour' where id = %s", (lien[0],)
    )
    place, charge, version, regle = _budget_de(fabrique, moi)
    adresse = f"https://fcm.googleapis.com/fcm/send/{uuid4().hex}"
    a_viser = fabrique.session(moi.id).id
    abonnement = fabrique.admin.execute(
        "insert into public.push_subscription"
        " (person_id, session_id, endpoint, endpoint_sha256, p256dh, auth)"
        " values (%s, %s, %s, %s, %s, %s) returning id",
        (moi.id, a_viser, adresse, hashlib.sha256(adresse.encode()).digest(), "B" * 87, "C" * 22),
    ).fetchone()
    assert abonnement is not None
    cuisine = _session_de_cuisine(fabrique, moi)
    return Monde(
        moi=moi,
        autre=fabrique.personne(fabrique.foyer()),
        a_viser=a_viser,
        invitation=lien[0],
        cle=fabrique.cle(moi.id),
        place=place,
        charge=charge,
        regle=regle,
        operation=_operation_de(fabrique, moi, charge),
        connexion=_banque_de(fabrique, moi),
        version_du_plan=version,
        abonnement=abonnement[0],
        recette=fabrique.recette(moi.foyer_id),
        cuisine=cuisine,
        calcul=_calcul_echoue_de(fabrique, cuisine),
    )


def _cas(methode: str, chemin: str) -> Cas:
    cas = MATRICE.get((methode, chemin))
    assert cas is not None, f"{methode} {chemin} n'a pas de cas dans la matrice d'autorisation"
    return cas


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    # Le poivre : sans lui, la réauthentification refuse de compter. L'IP ne bloque pas la matrice.
    app = application_de_test(
        base,
        monkeypatch,
        identity_pepper="p" * 32,
        connexion_essais_par_ip=10000,
        public_base_url="http://localhost:5173",
        mail_provider="local",
        **VAPID,
    )
    # Ni réseau ni Auth : la matrice garde l'autorisation.
    app.state.auth_admin = AuthSansEffet()
    return client_de(app)


pytestmark = pytest.mark.integration


@pytest.mark.parametrize(("methode", "chemin"), ROUTES, ids=[f"{m} {c}" for m, c in ROUTES])
class TestMatriceParRoute:
    async def test_mon_foyer(
        self, client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde, methode: str, chemin: str
    ) -> None:
        cas = _cas(methode, chemin)
        reponse = await client.request(
            methode,
            cas.chemin(monde),
            headers=cookie(fabrique.session(monde.moi.id)) | _entetes(methode, cas, monde),
            json=cas.corps(monde) if cas.corps else None,
        )
        cas.chez_moi(monde, reponse)

    async def test_un_autre_foyer(
        self, client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde, methode: str, chemin: str
    ) -> None:
        cas = _cas(methode, chemin)
        reponse = await client.request(
            methode,
            cas.chemin(monde),
            headers=cookie(fabrique.session(monde.autre.id)) | _entetes(methode, cas, monde),
            json=cas.corps(monde) if cas.corps else None,
        )
        cas.chez_un_autre_foyer(monde, reponse)

    async def test_sans_session(
        self, client: httpx.AsyncClient, monde: Monde, methode: str, chemin: str
    ) -> None:
        cas = _cas(methode, chemin)
        reponse = await client.request(
            methode,
            cas.chemin(monde),
            headers=_entetes(methode, cas, monde),
            json=cas.corps(monde) if cas.corps else None,
        )
        assert reponse.status_code == 401
        assert reponse.headers["www-authenticate"] == DEFI_D_AUTHENTIFICATION
        assert reponse.json()["code"] == "pas_de_session"
        assert str(monde.moi.id) not in reponse.text


async def test_la_connexion_publique_ne_change_rien_pour_qui_a_deja_une_session(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    """Route publique : la session présentée ne donne ni accès ni information, et un échec ne la ferme pas."""
    ouverte = {"Cookie": f"__Host-popote_session={fabrique.session(monde.moi.id).jeton}"}
    refus = await client.post(
        "/api/v1/sessions",
        json={
            "method": "email_code",
            "email": "inconnue@test.local",
            "code_request_id": "00000000-0000-4000-8000-000000000001",
            "code": "123456",
        },
        headers=ouverte | ECRITURE,
    )
    assert refus.status_code == 401
    assert refus.json()["code"] == "code_incorrect"
    assert "set-cookie" not in refus.headers
    assert str(monde.moi.id) not in refus.text
    assert (await client.get("/api/v1/me", headers=ouverte)).status_code == 200  # l'échec ne l'a pas fermée


async def test_le_retour_de_la_banque_ne_depend_d_aucune_session(
    client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde
) -> None:
    """Route publique : chaque acteur, avec ou sans session, reçoit la même réponse, jamais un `401`.

    Aucune banque n'est configurée ici : le refus précède toute lecture. Le périmètre (autre personne,
    autre foyer, demande inconnue) est éprouvé de bout en bout dans
    `tests/integration/test_budget_banque_retour_http.py`.
    """
    sessions = {
        "mon foyer": cookie(fabrique.session(monde.moi.id)),
        "un autre foyer": cookie(fabrique.session(monde.autre.id)),
        "session illisible": {"Cookie": "__Host-popote_session=illisible"},
        "sans session": {},
    }
    corps = {"state": f"{uuid4()}.{'A' * 43}", "code": "code"}
    for acteur, entetes in sessions.items():
        reponse = await client.post(
            "/api/v1/budget/bank-authorizations/returns", json=corps, headers=entetes | ECRITURE
        )
        assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_indisponible"), acteur
        assert "set-cookie" not in reponse.headers, acteur
    assert (await client.get("/api/v1/me", headers=sessions["mon foyer"])).status_code == 200
