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
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Any, NoReturn
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _commun import reglages
from _connexions import DSN_API, connecte
from _fabrique import Fabrique, Personne
from _fixtures import PROJET_LOCAL
from _retenu import magasin
from _routes import routes_de_l_api
from _suppression import en_tant_que
from _vapid import paire_vapid
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fake_storage import FakeStorage
from fastapi import APIRouter, FastAPI
from PIL import Image
from psycopg.types.json import Jsonb
from test_routes_de_foyer import (
    DES_IMAGES,
    DU_BUDGET_OU_DES_INVITATIONS,
    DU_MENU_LU_PAR_LE_MODELE,
    HORS_TRANSACTION,
    SANS_FOYER,
    SANS_TRANSACTION,
)

from popote_api.api import v1
from popote_api.formats import PARIS, aujourdhui_a_paris
from popote_api.infra.db import Base
from popote_api.infra.photos import PreparedPhoto
from popote_api.main import ROUTES_PUBLIQUES, create_app
from popote_api.schemas.recapitulatif import PhotoDraft, PhotoKind, RecapDraft
from popote_api.security.session import DEFI_D_AUTHENTIFICATION

PRIVEE_VAPID, PUBLIQUE_VAPID = paire_vapid()
VAPID = {
    "vapid_private_key": PRIVEE_VAPID,
    "vapid_public_key": PUBLIQUE_VAPID,
    "vapid_subject": "mailto:essai@notre-popote.test",
}
ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
OBJECTIF_DE_MOI = 2150  # kcal par jour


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
    avance: UUID  # une avance confirmée de `moi`, à se faire rembourser (version 1)
    operation: UUID  # une opération du joint de son foyer, à ranger (version 1)
    perso: UUID  # un débit « Pas prévu » du compte perso de `moi`
    suggestion: UUID  # une suggestion de charge ouverte sur `perso`
    virement: UUID  # un crédit du joint de son foyer, plus récent, à départager (« C'est le tien ? »)
    lien: UUID  # un débit du perso de `moi` : « C'est ton virement vers le joint ? »
    connexion: UUID  # la banque jointe branchée de son foyer, donnée par `moi` (version 1)
    version_du_plan: int
    abonnement: UUID  # un abonnement push de `moi`, sur la session `a_viser`
    fil: UUID  # un fil de l'assistant de `moi`
    tour: UUID  # un tour répondu de ce fil
    bloc: UUID  # le récapitulatif qui attend sa validation dans ce fil (version 1)
    fait: UUID  # un fait `moi` de `moi` que l'assistant retient : le four (version 1)
    complement: UUID  # le complément de la cuisine du foyer de `moi`, réglée (version 1)
    magasin: UUID  # un magasin de son foyer, dont Popote a retenu les rayons
    oubli: UUID  # un oubli que `moi` vient de faire, encore annulable
    plat: UUID  # un plat au frigo du foyer de `moi`, d'une part
    part: UUID  # cette part, version 1
    dejeuner: date  # un déjeuner « Autre chose » de `moi`, dans trois jours, sans part
    version_du_dejeuner: int
    geste: UUID  # un geste de la fiche, fait par `moi` à l'instant, sans part : annulable
    recette: UUID  # une recette privée du foyer de `moi`
    brouillon: UUID  # un brouillon de recette lu de `moi`, vide (version 1)
    cuisine: UUID  # une session de cuisine du foyer de `moi`, au menu (version 1)
    au_menu: UUID  # une autre recette de son foyer, retenue pour 4 parts dans `cuisine`
    calcul: UUID  # un calcul de plan échoué de la session `cuisine`
    aliment_du_foyer: UUID  # un aliment du foyer de `moi`
    saisie: UUID  # un ajout de `moi` au déjeuner d'aujourd'hui, à annuler (version 1)
    ligne_de_repas: UUID  # la ligne de 100 g d'un ajout de `moi` au dîner d'avant-hier (version 1)
    a_jeter: UUID  # une part décongelée du foyer de `moi`, due aujourd'hui
    plat_a_jeter: UUID  # le plat de cette part, au frigo lui aussi
    jete: UUID  # un « Jeté » du foyer de `moi`, encore annulable, qui a jeté une part
    habitude: UUID  # une habitude de `moi` : 2 pots de l'aliment
    prise: UUID  # un avis non lu à `moi` : on a mangé sa part du chili
    aliment: UUID  # un aliment du référentiel, partagé par tous les foyers
    produit: UUID  # un produit du placard du foyer de `moi` (version 1)
    fin: UUID  # un « Fini » de `moi`, encore annulable, d'un café du placard
    ligne: str  # une ligne ajoutée à la main sur la liste de courses de son foyer (version 1)
    signalement: UUID  # un signalement de bug de `moi`, reçu, sans mot, avec l'image `IMAGE`
    ticket_lu: UUID  # un ticket lu par `moi`, à relire (version 1)
    photo: UUID  # une photo de plat envoyée par `moi`, que le faux stockage rend en `PHOTO`


@dataclass(frozen=True)
class Cas:
    chemin: Callable[[Monde], str]
    chez_moi: Callable[[Monde, httpx.Response], None]
    chez_un_autre_foyer: Callable[[Monde, httpx.Response], None]
    corps: Callable[[Monde], dict[str, Any]] | None = None  # le corps JSON d'une écriture, le même pour tous
    avec_cle_d_idempotence: bool = False  # un `POST` ou un `PUT` à effet exige `Idempotency-Key`
    entetes: Callable[[Monde], dict[str, str]] | None = None  # en-têtes de plus (`If-Match`)
    octets: bytes | None = None  # le corps brut d'une écriture qui n'est pas du JSON (une image)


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


def _prenom_change_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.moi.id)
    assert reponse.json()["display_name"] == "Renommée"


def _prenom_change_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre foyer change SON prénom ; rien de `moi` n'est nommé (resté intact : gardé
    # en base par `test_moi.py`).
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.autre.id)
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


def _foyer_renomme_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["custom_name"] == "Matrice"
    assert reponse.json()["name_version"] == 2


def _foyer_renomme_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de son foyer » : l'autre foyer renomme le sien ; rien de `moi` n'est nommé.
    assert reponse.status_code == 200
    assert reponse.json()["custom_name"] == "Matrice"
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _couleur_choisie_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["colors"] == [{"member_id": str(monde.moi.id), "color_slot": 3}]


def _couleur_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Un membre d'un autre foyer vaut un membre inconnu : rien ne dit qu'il existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "membre_introuvable"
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


def _index_d_export_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    comptes = {s["name"]: s["count"] for s in reponse.json()["sections"]}
    assert comptes["cles"] == 1


def _index_d_export_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Export « de soi » : l'autre personne compte ses lignes (aucune clé), jamais les miennes.
    assert reponse.status_code == 200
    comptes = {s["name"]: s["count"] for s in reponse.json()["sections"]}
    assert comptes["cles"] == 0


def _photo_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.content == PHOTO


def _photo_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # La photo de `moi` n'est pas celle de l'autre : `404` avant toute lecture du stockage.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "photo_introuvable"


def _sessions_exportees_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert str(monde.a_viser) in [i["id"] for i in reponse.json()["items"]]


def _sessions_exportees_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # L'autre foyer n'exporte que ses sessions, jamais celles de `moi`.
    assert reponse.status_code == 200
    assert len(reponse.json()["items"]) == 1
    assert str(monde.a_viser) not in reponse.text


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


def _aliments_trouves(monde: Monde, reponse: httpx.Response) -> None:
    # Un référentiel : les deux foyers lisent la même liste.
    assert reponse.status_code == 200
    aliments = reponse.json()["items"]
    assert aliments and all("lait" in aliment["name"].lower() for aliment in aliments)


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


def _aujourdhui_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.json()["person"]["first_name"] == f"personne-{monde.moi.id.hex[:6]}"


def _aujourdhui_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : l'autre foyer lit son propre écran, rien du mien.
    assert reponse.status_code == 200
    assert reponse.json()["person"]["first_name"] == f"personne-{monde.autre.id.hex[:6]}"
    assert f"personne-{monde.moi.id.hex[:6]}" not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _objectifs_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["current"]["energy_kcal"] == OBJECTIF_DE_MOI


def _objectifs_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : l'autre foyer lit les siens (aucun), jamais les miens.
    assert reponse.status_code == 200
    assert reponse.json()["current"] is None
    assert reponse.json()["first_time"] is True


def _apercu_le_meme_pour_tous(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"per_meal": {"energy_kcal": 770, "protein_g": 56}}


def _changement_d_objectif_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # `moi` a déjà un objectif : son changement vaut demain, le jour du corps.
    assert reponse.status_code == 201
    assert reponse.json()["patch"]["cards"]["goals"]["energy_kcal"] == 2200


def _changement_d_objectif_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : l'autre foyer, sans objectif, règlerait le sien dès aujourd'hui ; l'état rendu est le sien.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "date_d_effet_changee"
    assert reponse.json()["settings"]["cards"]["goals"] == {
        "state": "to_set",
        "energy_kcal": None,
        "protein_g": None,
        "pending": None,
    }


def _objectifs_d_un_membre_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # `moi` est seul dans son foyer : chez moi, il ne vise que lui-même, qui n'est pas « l'autre » ; chez un
    # autre foyer, un étranger. La lecture de l'autre membre est éprouvée par `test_objectifs_http.py`.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "membre_introuvable"


def _semaine_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.json()["me"] == str(monde.moi.id)


def _semaine_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : l'autre foyer lit sa propre semaine, rien de la mienne.
    assert reponse.status_code == 200
    assert reponse.json()["me"] == str(monde.autre.id)
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _bilan_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.json()["person_id"] == str(monde.moi.id)


def _bilan_introuvable_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Mon bilan, demandé par l'autre foyer : le même `404` qu'une personne inconnue.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    assert str(monde.moi.foyer_id) not in reponse.text


def _reglage_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : la même réponse dans les deux foyers, chacun pour soi.
    assert (reponse.status_code, reponse.json()) == (200, {"fill_meals": None})


def _reglage_ecrit(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()) == (200, {"fill_meals": {"lunch": True, "dinner": False}})


def _proposition_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Sans réglage, rien n'est placé ; la part neuve du foyer se lit à son curseur.
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.json()["state"] == "needs_meals"
    assert reponse.json()["fresh_cursor"] is not None


def _proposition_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : l'autre foyer lit ses propres faits, sans part neuve, rien des miens.
    assert reponse.status_code == 200
    assert reponse.json()["fresh_cursor"] is None
    for trace in (monde.plat, monde.moi.id, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


def _frigo_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    plats = {plat["dish_id"] for plat in reponse.json()["places"]["fridge"]["dishes"]}
    assert plats == {str(monde.plat), str(monde.plat_a_jeter)}


def _frigo_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : l'autre foyer lit son propre frigo, vide, rien du mien.
    assert reponse.status_code == 200
    assert reponse.json()["places"]["fridge"]["dishes"] == []
    assert str(monde.plat) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _fiche_du_plat_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["dish"]["dish_id"] == str(monde.plat)


def _parts_choisies_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert len(reponse.json()["portions"]) == 1


def _plat_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Un plat d'un autre foyer se lit comme un plat inconnu, sans dire qu'il existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "introuvable"
    assert str(monde.plat) not in reponse.text


def _ma_part(monde: Monde) -> dict[str, Any]:
    return {"id": str(uuid4()), "parts": [{"portion_id": str(monde.part), "version": 1}]}


def _ma_part_sans_lacher(monde: Monde) -> dict[str, Any]:
    return _ma_part(monde) | {"release_planned": False}


def _ma_part_pour_nous_deux(monde: Monde) -> dict[str, Any]:
    return {"parts": [{"portion_id": str(monde.part), "version": 1}], "for_person_id": None}


def _ma_part_en_moins(monde: Monde) -> dict[str, Any]:
    return {"parts": [{"portion_id": str(monde.part), "version": 1}], "reason": "fewer"}


def _part_corrigee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["dish"]["portions"][0]["for_person_id"] is None


def _apercu_de_ma_correction(monde: Monde) -> str:
    avant_hier = (_hier() - timedelta(days=1)).isoformat()
    return f"/api/v1/dishes/{monde.plat}/correction-preview?cooked_on={avant_hier}&portion_id={monde.part}"


def _correction_apercue_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert list(reponse.json()) == ["released_meals"]


def _ma_part_mangee_hier_soir(monde: Monde) -> dict[str, Any]:
    return _ma_part(monde) | {"day": _hier().isoformat(), "meal": "dinner"}


def _part_mangee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert (reponse.json()["entry"]["kind"], reponse.json()["entry"]["day"]) == ("meal", _hier().isoformat())
    assert reponse.json()["dish"] is None  # sa seule part mangée, le plat n'a plus rien à montrer


def _part_retiree_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["dish"] is None  # sa seule part retirée, le plat n'a plus rien à montrer


def _part_jetee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")
    assert reponse.json()["dish"] is None  # sa seule part jetée, le plat n'a plus rien à montrer


def _part_pas_sortie_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # La part est au frigo : la route a lu mon plat, et dit pourquoi elle ne la sort pas.
    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_non_eligible")
    assert reponse.json()["dish"]["dish"]["dish_id"] == str(monde.plat)


def _ma_part_a_la_poubelle(monde: Monde) -> dict[str, Any]:
    return {"id": str(uuid4()), "version": 1, "fate": "trash"}


def _part_sans_question_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Ma part n'attend aucune réponse : la route l'a lue, et rend la fiche de mon plat.
    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees")
    assert reponse.json()["dish"]["dish"]["dish_id"] == str(monde.plat)


def _part_congelee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")
    assert reponse.json()["dish"]["portions"][0]["place"] == "freezer"


def _mon_produit_fini(monde: Monde) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "items": [
            {
                "type": "stock_change",
                "product_id": str(monde.produit),
                "product_version": 1,
                "change": "finish",
            }
        ],
    }


def _produit_fini_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert [offre["product_id"] for offre in reponse.json()["shopping_offers"]] == [str(monde.produit)]


def _produit_d_un_autre_foyer_change(monde: Monde, reponse: httpx.Response) -> None:
    # Le produit d'un autre foyer se lit comme un produit changé : rien de lui, ni de son foyer.
    assert (reponse.status_code, reponse.json()["code"]) == (409, "produit_change")
    for trace in (monde.produit, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


class LecteurDuRiz:
    """Le modèle de « Ranger » : quelle que soit la phrase, il reste un paquet de riz au placard."""

    async def read(
        self, text: str, *, household_id: UUID, person_id: UUID, recap_id: UUID, member_names: tuple[str, ...]
    ) -> RecapDraft:
        after = {"quantity": 1, "unit": "paquet"}
        return RecapDraft.model_validate(
            {"items": [{"type": "stock_change", "name": "Riz", "place": "pantry", "after": after}]}
        )


class LecteurDuRizEnPhoto:
    """Le modèle d'une photo de placard : quelle que soit la photo, il y voit un paquet de riz."""

    async def read(
        self,
        photos: tuple[PreparedPhoto, ...],
        kind: PhotoKind,
        *,
        household_id: UUID,
        person_id: UUID,
        recap_id: UUID,
        member_names: tuple[str, ...],
    ) -> PhotoDraft:
        riz = {"name": "Riz", "quantity": 1, "unit": "paquet", "place": "pantry", "confidence": "sure"}
        return PhotoDraft.model_validate({"items": [riz]})


def _mon_riz_deja_la(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"][0]["already_there"] is True


def _riz_d_un_autre_foyer_pas_deja_la(monde: Monde, reponse: httpx.Response) -> None:
    # « Déjà là » ne lit que le stock du foyer : le riz de `moi` n'est pas dans celui de l'autre foyer.
    assert reponse.status_code == 200
    assert reponse.json()["items"][0]["already_there"] is False
    for trace in (monde.produit, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


def _mon_riz_rapproche(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    ligne = reponse.json()["items"][0]
    assert (ligne["product_id"], ligne["before"]) == (str(monde.produit), {"quantity": 1, "unit": "paquet"})


def _riz_d_un_autre_foyer_pas_trouve(monde: Monde, reponse: httpx.Response) -> None:
    # Le rapprochement ne lit que le foyer : le riz de `moi` n'est pas celui de l'autre foyer.
    assert reponse.status_code == 200
    assert reponse.json()["items"][0]["product_id"] is None
    for trace in (monde.produit, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


def _feuille_du_produit_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["product_id"], reponse.json()["version"]) == (str(monde.produit), 1)


def _produit_change_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["product"]["quantity"], reponse.json()["product"]["version"]) == (2, 2)


def _mon_produit_dit_fini(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")
    assert reponse.json()["shopping_offer"]["product_id"] == str(monde.produit)


def _produit_d_un_autre_foyer_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Le produit d'un autre foyer se lit comme un produit inconnu : rien de lui, ni de son foyer.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "produit_introuvable")
    for trace in (monde.produit, monde.moi.foyer_id):
        assert str(trace) not in reponse.text
    assert "Riz" not in reponse.text


def _fini_annule_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["product"]["label"], reponse.json()["product"]["version"]) == ("Café", 2)


def _fini_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Le « Fini » d'un autre foyer se lit comme un « Fini » inconnu : rien du produit, ni de son foyer.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "reglement_introuvable")
    assert str(monde.moi.foyer_id) not in reponse.text
    assert "Café" not in reponse.text


def _part_d_un_autre_foyer_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Le plat d'un autre foyer se lit comme un plat inconnu : rien de lui, ni de sa part.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    for trace in (monde.part, monde.plat, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


def _geste_annule_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"dish": None, "restored": [], "not_restored": [], "lost_meals": []}


def _geste_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Le geste d'un autre foyer se lit comme un geste inconnu.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "reglement_introuvable")
    assert str(monde.moi.foyer_id) not in reponse.text


def _yaourt_du_jour(monde: Monde) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "day": datetime.now(PARIS).date().isoformat(),
        "meal": "lunch",
        "items": [
            {"type": "food", "food_id": str(monde.aliment_du_foyer), "quantity": {"amount": 1, "unit": "pot"}}
        ],
    }


def _repas_note_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["lines"] == [{"index": 0, "result": "noted", "kcal": 80, "protein_g": 8.0}]


def _repas_refuse_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # L'aliment d'un autre foyer : le même refus qu'un aliment inconnu, rien de lui dans la réponse.
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert str(monde.aliment_du_foyer) not in reponse.text
    assert "Yaourt" not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _mon_soir_de_demain(monde: Monde) -> str:
    demain = datetime.now(PARIS).date() + timedelta(days=1)
    return f"/api/v1/meal-choices?day={demain.isoformat()}&meal=dinner&person_id={monde.moi.id}"


def _plats_posables_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [choix["portion_id"] for choix in reponse.json()["choices"]] == [str(monde.part)]


def _repas_d_un_autre_foyer_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Le repas d'une personne d'un autre foyer se lit comme celui d'une inconnue, sans rien de ses plats.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    for trace in (monde.part, monde.plat, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


def _demain_soir_pour_moi(monde: Monde) -> dict[str, Any]:
    """Ma part sur mon soir de demain : posée chez moi, la semaine d'un autre foyer ne la prend pas."""
    demain = datetime.now(PARIS).date() + timedelta(days=1)
    assignment = {
        "day": demain.isoformat(),
        "meal": "dinner",
        "person_id": str(monde.moi.id),
        "portion_id": str(monde.part),
        "portion_version": 1,
        "slot_version": 0,
    }
    return {"id": str(uuid4()), "assignments": [assignment], "fresh_cursor": None}


def _placement_pose_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")
    soirs = [jour["meals"][1]["slots"][0] for jour in reponse.json()["week_patch"]["days"]]
    assert [case["plan"]["portion_id"] for case in soirs if case["plan"]] == [str(monde.part)]


def _placement_refuse_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Un convive et une part d'un autre foyer : la semaine a changé, rien des miens dans la réponse.
    assert (reponse.status_code, reponse.json()["code"]) == (409, "semaine_changee")
    for trace in (monde.part, monde.plat, monde.moi.id, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


def _mon_plat_demain_soir(monde: Monde) -> dict[str, Any]:
    demain = datetime.now(PARIS).date() + timedelta(days=1)
    convive = {
        "person_id": str(monde.moi.id),
        "slot_version": 0,
        "plan": {"kind": "portion", "dish_id": str(monde.plat)},
    }
    return {"id": str(uuid4()), "day": demain.isoformat(), "meal": "dinner", "persons": [convive]}


def _repas_change_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")
    soirs = [jour["meals"][1]["slots"][0] for jour in reponse.json()["week_patch"]["days"]]
    assert [case["plan"]["portion_id"] for case in soirs if case["plan"]] == [str(monde.part)]


def _repas_d_un_autre_foyer_inchange(monde: Monde, reponse: httpx.Response) -> None:
    # Mon repas, changé depuis un autre foyer : introuvable, sans rien de ma semaine ni de mes parts.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    for trace in (monde.part, monde.moi.foyer_id):
        assert str(trace) not in reponse.text


def _mon_dejeuner_vers_le_soir(monde: Monde) -> dict[str, Any]:
    def bout(meal: str, version: int) -> dict[str, Any]:
        convive = {"person_id": str(monde.moi.id), "slot_version": version}
        return {"day": monde.dejeuner.isoformat(), "meal": meal, "persons": [convive]}

    return {"id": str(uuid4()), "from": bout("lunch", monde.version_du_dejeuner), "to": bout("dinner", 0)}


def _repas_deplace_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")
    jour = next(j for j in reponse.json()["week_patch"]["days"] if j["day"] == monde.dejeuner.isoformat())
    assert [repas["slots"][0]["plan"] for repas in jour["meals"]] == [
        None,
        {"kind": "other", "label": "Resto"},
    ]


def _je_le_fais(monde: Monde) -> dict[str, Any]:
    return {"id": str(uuid4()), "choice": "manual", "fresh_cursor": None}


def _reponse_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (200, "done")
    assert [p["person_id"] for p in reponse.json()["week_patch"]["people"]] == [str(monde.moi.id)]


def _reponse_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « De soi » : l'autre répond pour son foyer, et lit sa semaine, jamais la mienne.
    assert (reponse.status_code, reponse.json()["outcome"]) == (200, "done")
    assert [p["person_id"] for p in reponse.json()["week_patch"]["people"]] == [str(monde.autre.id)]
    assert str(monde.moi.id) not in reponse.text


def _saisie_annulee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    entree = reponse.json()["entry"]
    assert (entree["id"], entree["version"], entree["cancelled"]) == (str(monde.saisie), 2, True)


def _saisie_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une saisie désignée par son identifiant : introuvable, sans dire qu'elle existe ni rien du foyer.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "saisie_introuvable")
    assert "today" not in reponse.json()
    assert str(monde.moi.foyer_id) not in reponse.text


def _ligne_changee(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.headers["etag"]) == (200, '"v2"')
    assert (reponse.json()["line"]["line_id"], reponse.json()["line"]["quantity"]["amount"]) == (
        str(monde.ligne_de_repas),
        150,
    )


def _ligne_du_jour_retiree(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["removed"]) == (200, "entry")


def _ligne_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une ligne désignée par son identifiant : introuvable, sans dire qu'elle existe ni rien du foyer.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    assert "today" not in reponse.json()
    assert str(monde.moi.foyer_id) not in reponse.text


def _rien_pour_hier_soir(monde: Monde) -> dict[str, Any]:
    hier = datetime.now(PARIS).date() - timedelta(days=1)
    return {
        "id": str(uuid4()),
        "person_id": str(monde.moi.id),
        "day": hier.isoformat(),
        "meal": "dinner",
        "slot_version": 0,
        "answer": "nothing",
    }


def _hier() -> date:
    return datetime.now(PARIS).date() - timedelta(days=1)


def _jour_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.headers["cache-control"] == "no-store"
    assert (reponse.json()["person_id"], reponse.json()["day"]) == (str(monde.moi.id), _hier().isoformat())


def _jour_introuvable_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Mon jour, demandé par l'autre foyer : le même `404` qu'une personne inconnue.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    assert str(monde.moi.foyer_id) not in reponse.text


def _jour_marque_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["outcome"], reponse.json()["day"]) == ("done", _hier().isoformat())


def _jour_marque_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre foyer marque SON jour ; rien de `moi` ni de son foyer dans la semaine rendue.
    assert reponse.status_code == 200
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _jour_demarque_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Rien n'était marqué : « Je le note finalement » ne change rien.
    assert reponse.status_code == 200
    assert (reponse.json()["outcome"], reponse.json()["marked"]) == ("already_done", False)


def _ma_prise(monde: Monde) -> dict[str, Any]:
    return {"ids": [str(monde.prise)]}


def _prise_lue_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (200, "done")


def _prise_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # L'avis d'une personne d'un autre foyer se lit comme un inconnu : rien de lui ni de son foyer.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    assert "week_patch" not in reponse.json()
    assert str(monde.moi.id) not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _cartes_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert isinstance(reponse.json()["meals"], list)


def _rattrapage_repondu_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["outcome"]) == (201, "done")


def _personne_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une personne d'un autre foyer se lit et s'écrit comme une inconnue : rien d'elle ni de son foyer.
    assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
    assert "today" not in reponse.json()
    assert "week_patch" not in reponse.json()
    assert str(monde.moi.foyer_id) not in reponse.text


def _jete_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["resolved"], reponse.json()["skipped"]) == (1, 0)


def _rien_a_jeter_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # La part d'un autre foyer : passée comme une part inconnue, rien d'elle ni de son foyer dans la réponse.
    corps = reponse.json()
    assert reponse.status_code == 200
    assert (corps["resolved"], corps["skipped"], corps["resolution_id"]) == (0, 1, None)
    assert str(monde.moi.foyer_id) not in reponse.text


def _jete_annule_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["restored"] == 1


def _jete_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["code"]) == (404, "reglement_introuvable")
    assert "today" not in reponse.json()
    assert str(monde.moi.foyer_id) not in reponse.text


def _aliments_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert {a["id"] for a in reponse.json()["items"]} == {str(monde.aliment_du_foyer), str(monde.complement)}


def _aliments_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.aliment_du_foyer) not in reponse.text
    assert str(monde.complement) not in reponse.text


def _le_yaourt_rejoue(monde: Monde) -> dict[str, Any]:
    """L'aliment de mon foyer, renvoyé sous son `id` et avec son contenu : un rejeu."""
    return {
        "id": str(monde.aliment_du_foyer),
        "name": "Yaourt nature",
        "basis": "per_100g",
        "kcal": 80,
        "protein_g": 8,
        "portion_g": 100,
        "unit": "pot",
        "source": "manual",
    }


def _yaourt_rejoue_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.aliment_du_foyer)


def _identifiant_pris_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # L'`id` d'un aliment d'un autre foyer : le même refus qu'un `id` pris chez soi, rien de l'aliment.
    assert (reponse.status_code, reponse.json()["code"]) == (409, "identifiant_deja_utilise")
    assert "food" not in reponse.json()
    assert "Yaourt" not in reponse.text
    assert str(monde.moi.foyer_id) not in reponse.text


def _produit_corrige_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["name"]) == (str(monde.aliment_du_foyer), "Yaourt grec")


def _produit_retire_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _produit_introuvable_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Le produit de mon foyer : introuvable ailleurs, comme un inconnu, et resté intact (`test_aliments.py`).
    assert (reponse.status_code, reponse.json()["code"]) == (404, "produit_introuvable")
    assert "current" not in reponse.json()
    assert "yaourt" not in reponse.text.casefold()
    assert str(monde.moi.foyer_id) not in reponse.text


def _version_du_produit(_: Monde) -> dict[str, str]:
    return {"If-Match": '"v1"'}


def _habitudes_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [h["id"] for h in reponse.json()["items"]] == [str(monde.habitude)]


def _habitudes_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.habitude) not in reponse.text


def _mon_yaourt_rejoue(monde: Monde) -> dict[str, Any]:
    """Mon habitude, renvoyée sous son `id` et avec ses lignes : un rejeu."""
    return {
        "id": str(monde.habitude),
        "name": "Mon yaourt",
        "items": [{"food_id": str(monde.aliment_du_foyer), "usual_quantity": 2}],
    }


def _habitude_rejouee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.habitude)


def _aliment_inconnu_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # L'aliment de mon foyer est inconnu ailleurs : refusé avant que l'`id` de mon habitude soit seulement lu.
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert [e["pointer"] for e in reponse.json()["errors"]] == ["/items/0/food_id"]
    assert "yaourt" not in reponse.text.casefold()
    assert str(monde.moi.foyer_id) not in reponse.text


def _habitude_dosee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Sans objectifs : les quantités habituelles.
    assert reponse.status_code == 200
    assert (reponse.json()["mode"], [i["quantity"] for i in reponse.json()["items"]]) == ("usual", [2])


def _habitude_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()["code"]) == (404, "habitude_introuvable")
    assert "yaourt" not in reponse.text.casefold()


def _habitude_corrigee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["name"]) == (str(monde.habitude), "Mon goûter")


def _habitude_supprimee_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _version_de_l_habitude(_: Monde) -> dict[str, str]:
    return {"If-Match": '"v1"'}


def _budget_regles_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [r["id"] for r in reponse.json()["items"]] == [str(monde.regle)]


def _budget_regles_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.regle) not in reponse.text


def _avance_reglee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["version"]) == (str(monde.avance), 1)


def _geste_sur_l_avance(statut: int, issue: str) -> Callable[[Monde, httpx.Response], None]:
    def verifie(monde: Monde, reponse: httpx.Response) -> None:
        assert reponse.status_code == statut
        assert (reponse.json()["outcome"], reponse.json()["advance"]["id"]) == (issue, str(monde.avance))

    return verifie


def _avances_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [(a["id"], a["can_cancel"]) for a in reponse.json()["advances"]] == [(str(monde.avance), True)]


def _avances_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert (reponse.status_code, reponse.json()) == (200, {"advances": []})
    assert str(monde.avance) not in reponse.text


def _avance_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une avance désignée par son identifiant : introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "avance_introuvable"


def _operations_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [o["id"] for o in reponse.json()["items"]] == [
        str(monde.perso),
        str(monde.virement),
        str(monde.operation),
        str(monde.lien),
    ]


def _mon_compte_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["owner"]["is_me"], reponse.json()["can_manage"]) == (True, True)


def _mon_compte_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["owner"]["is_me"], reponse.json()["can_manage"]) == (True, True)


def _operations_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.operation) not in reponse.text
    assert str(monde.virement) not in reponse.text
    assert str(monde.lien) not in reponse.text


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


def _virement_attribue(monde: Monde, reponse: httpx.Response) -> None:
    # Seule personne du foyer, `moi` dit « le mien » : les réponses s'accordent.
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "attributed"
    assert reponse.json()["operation"]["label"]["seat_id"] == str(monde.place)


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
    assert reponse.json()["code"] == "banque_non_configuree"


def _banque_absente(monde: Monde, reponse: httpx.Response) -> None:
    # Aucune banque n'est configurée ici : la liste et le départ s'arrêtent avant toute lecture du foyer.
    # Le périmètre est éprouvé de bout en bout dans `tests/integration/test_budget_banque_http.py`.
    assert reponse.status_code == 503
    assert reponse.json()["code"] == "banque_non_configuree"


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
    assert reponse.json()["code"] == "banque_non_configuree"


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
    assert sorted(r["id"] for r in reponse.json()["items"]) == sorted(
        [str(monde.recette), str(monde.au_menu)]
    )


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


def _correction_ouverte(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.headers["Location"] == f"/api/v1/recipe-drafts/{reponse.json()['id']}"


def _photo_gardee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _image_de_la_recette(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.headers["content-type"], reponse.content) == ("image/png", IMAGE)


def _recette_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "recette_introuvable"
    assert str(monde.moi.foyer_id) not in reponse.text


def _brouillon_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["state"]) == (str(monde.brouillon), "ready")


def _brouillon_ecrit(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"id": str(monde.brouillon), "version": 2}


def _brouillon_incomplet(monde: Monde, reponse: httpx.Response) -> None:
    # Le brouillon de `moi` est vide : il le trouve, et il manque de quoi le garder.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "brouillon_incomplet"


def _une_seule_recette(monde: Monde, reponse: httpx.Response) -> None:
    # Le brouillon de `moi` est vide : il le trouve, et il n'a rien à séparer.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "une_seule_recette"


def _brouillon_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "brouillon_introuvable"
    assert str(monde.moi.foyer_id) not in reponse.text


def _lecture_d_un_brouillon_pris(monde: Monde, reponse: httpx.Response) -> None:
    # Le brouillon de `moi` est lu d'un texte : un lien sous son identifiant est refusé avant toute lecture,
    # chez moi comme chez l'autre foyer, par la même réponse. Le reste est éprouvé de bout en bout dans
    # `tests/integration/test_recipe_readings_http.py`.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "identifiant_pris"
    assert str(monde.moi.foyer_id) not in reponse.text


def _invention_d_un_brouillon_pris(monde: Monde, reponse: httpx.Response) -> None:
    # Le brouillon de `moi` est lu d'un texte : une invention sous son identifiant est refusée avant
    # d'inventer (`InventeurInterdit`). Le reste est éprouvé dans `test_recipe_inventions_http.py`.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "identifiant_pris"
    assert str(monde.moi.foyer_id) not in reponse.text


def _ajustement_d_un_brouillon_lu(monde: Monde, reponse: httpx.Response) -> None:
    # Le brouillon de `moi` est lu d'un texte, encore vide : rien à corriger, refusé avant d'appeler le
    # modèle (`CorrecteurInterdit`) ; l'autre foyer ne le trouve pas. Le reste :
    # `test_recipe_fixes_http.py` et `test_recipe_inventions_http.py`.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "brouillon_vide"


def _equipage_par_defaut(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["cooks"] == [{"person_id": str(monde.moi.id), "name": None}]


def _equipage_pose(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["cooks"] == [{"person_id": None, "name": "Max"}]
    assert reponse.json()["version"] == 2


def _session_de_cuisine_rejouee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.cuisine)


def _identifiant_de_session_pris(monde: Monde, reponse: httpx.Response) -> None:
    # L'identifiant est celui d'une session de `moi` : l'autre foyer apprend qu'il est pris, rien d'autre.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "identifiant_pris"
    assert str(monde.moi.foyer_id) not in reponse.text
    assert "target_servings" not in reponse.text


def _session_de_cuisine_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["state"]) == (str(monde.cuisine), "menu")


def _session_de_cuisine_reglee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["target_servings"], reponse.json()["version"]) == (6, 2)


def _session_de_cuisine_annulee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["state"] == "cancelled"


def _recette_deja_au_menu(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 409
    assert (reponse.json()["code"], reponse.json()["servings"]) == ("recette_deja_retenue", 4)


def _parts_de_la_recette_reglees(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["version"] == 2
    assert [(r["recipe_id"], r["servings"]) for r in reponse.json()["recipes"]] == [(str(monde.au_menu), 2)]


def _recette_retiree_du_menu(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["version"], reponse.json()["recipes"]) == (2, [])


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


def _ecoute_deja_rendue(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"outcome": "already_done"}


def _cuisinier_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "cuisinier_introuvable"


def _appareil_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "appareil_introuvable"


def _geste_de_cuisine_introuvable(monde: Monde, reponse: httpx.Response) -> None:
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


def _etat_cuisiner_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [s["id"] for s in reponse.json()["sessions"]] == [str(monde.cuisine)]


def _etat_cuisiner_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # L'autre foyer lit son propre état : aucune session, jamais celle du foyer de `moi`.
    assert reponse.status_code == 200
    assert reponse.json() == {"sessions": [], "bubble": {"situation": "nothing"}, "ringing": []}


def _liste_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [ligne["line_key"] for rayon in reponse.json()["aisles"] for ligne in rayon["lines"]] == [
        monde.ligne
    ]


def _liste_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # « Du foyer » : l'autre foyer lit sa propre liste, vide, et rien de la mienne.
    assert reponse.status_code == 200
    assert reponse.json()["aisles"] == []
    assert monde.ligne not in reponse.text


def _article_deja_sur_ma_liste(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"outcome": "already_on_list", "line_key": monde.ligne, "version": 1}


def _article_ajoute_a_la_liste_de_l_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Le même nom donne la même clé, mais l'autre foyer ne voit pas ma ligne : il ajoute la sienne.
    assert reponse.status_code == 201
    assert reponse.json() == {"outcome": "added", "line_key": monde.ligne, "version": 1}


def _ligne_deplacee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "moved"


def _ligne_cochee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "checked"


def _ligne_deja_decochee(monde: Monde, reponse: httpx.Response) -> None:
    # La ligne du monde n'est pas cochée : le geste l'atteint et la trouve déjà décochée.
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "already_done"


def _ligne_retiree(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "removed"
    assert reponse.json()["shopping_list"]["aisles"] == []


def _ligne_absente_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Ma ligne n'existe pas pour l'autre foyer : il n'a rien à retirer, et lit sa propre liste, vide.
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "already_done"
    assert reponse.json()["shopping_list"]["aisles"] == []
    assert str(monde.moi.foyer_id) not in reponse.text


def _ligne_remise_a_chaque_fois(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "set"


def _ligne_deja_sortie_du_placard(monde: Monde, reponse: httpx.Response) -> None:
    # Le placard du monde n'a rien de la ligne : le geste l'atteint et n'a rien à en sortir.
    assert reponse.status_code == 200
    assert reponse.json() == {"outcome": "already_done", "line_key": monde.ligne, "version": 1}


def _ligne_a_reprendre(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["outcome"] == "resume_later"


def _remplacant_refuse_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Le geste atteint ma ligne : un aliment inventé n'en est pas un remplaçant sûr.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "remplacant_refuse"
    assert monde.ligne in reponse.text


def _aucun_remplacant_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Ma ligne, ajoutée à la main, n'a pas d'aliment à remplacer : Popote n'est pas appelé.
    assert reponse.status_code == 200
    assert reponse.json()["proposal"] is None


def _ligne_pas_une_recette_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Le geste atteint ma ligne : ajoutée à la main, aucune recette ne la demande.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "pas_une_recette"
    assert monde.ligne in reponse.text


def _courses_finies(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["blocking"] == []


def _aucune_course_proposee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"items": [], "speakable": False}


def _pas_encore_de_cout(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"cents_per_part": None, "approximate": False, "speakable": False}


def _operation_de_courses_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "operation_introuvable"


def _ligne_changee_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # La ligne de mon foyer n'existe pas pour l'autre : `409` avec sa propre liste, vide.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "ligne_changee"
    assert reponse.json()["shopping_list"]["aisles"] == []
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


def _suggestion_deja_proposee(monde: Monde, reponse: httpx.Response) -> None:
    # Une suggestion par opération : celle qui existe revient, sous un autre identifiant client.
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["operation_id"]) == (str(monde.suggestion), str(monde.perso))


def _suggestion_validee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["suggestion"]["id"] == str(monde.suggestion)
    assert reponse.json()["operation"]["id"] == str(monde.perso)


def _suggestion_ecartee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["state"] == "dismissed"


def _suggestion_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Une suggestion est à son seul titulaire : hors de lui, introuvable, sans dire qu'elle existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "suggestion_introuvable"
    assert str(monde.perso) not in reponse.text


def _reponse_pour_le_foyer_rendue(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["operation"]["id"] == str(monde.perso)


def _avance_sans_budget_pose(monde: Monde, reponse: httpx.Response) -> None:
    # Le plan de chaque foyer est un brouillon : le refus est le sien, et rien de l'opération ne passe. Le
    # périmètre, budget posé, est éprouvé dans `tests/integration/test_budget_avances_http.py`.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "plan_non_pose"
    assert str(monde.perso) not in reponse.text


def _reponse_au_lien_rendue(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["label"]["kind"]) == (str(monde.lien), "transfer_to_joint")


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


def _budget_charge_deplacee(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["id"] != str(monde.charge)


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


def _point_sans_place(monde: Monde, reponse: httpx.Response) -> None:
    # L'autre foyer n'a pas de budget : il n'y a pas de place, et rien du mien ne passe.
    assert reponse.status_code == 409
    assert reponse.json()["code"] == "aucune_place"
    assert str(monde.place) not in reponse.text


def _reste_sans_question(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {
        "leftover": None,
        "rule": "ask",
        "rule_proposal": None,
        "rule_refusal": None,
        "untaken_to_cushion": None,
    }


def _reglages_de_mon_budget(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert str(monde.place) in [place["seat_id"] for place in reponse.json()["seats"]]


def _reste_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "reste_introuvable"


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
UN_RESTE = "00000000-0000-4000-8000-0000000000bb"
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


def _registre_le_meme_pour_tous(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"]
    assert str(monde.moi.id) not in reponse.text and str(monde.autre.id) not in reponse.text


def _a_propos_le_meme_pour_tous(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert set(reponse.json()) == {"api_version", "news"}
    assert str(monde.moi.id) not in reponse.text and str(monde.autre.id) not in reponse.text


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


def _contenus_le_meme_pour_tous(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert set(reponse.json()) == {"personal", "household", "never_other"}
    assert str(monde.moi.id) not in reponse.text and str(monde.autre.id) not in reponse.text


def _push_essai_en_file(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 202
    assert reponse.json() == {"state": "queued"}


def _push_essai_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "abonnement_push_introuvable"
    assert str(monde.abonnement) not in reponse.text


def _preferences_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"person": {"speak_replies": True}, "device": {"hands_free": False}}


def _preferences_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre lit les siennes, jamais celles de `moi` (qui a allumé « Popote parle »).
    assert reponse.status_code == 200
    assert reponse.json() == {"person": {"speak_replies": False}, "device": {"hands_free": False}}


def _ce_que_mange_mon_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [m["member_id"] for m in reponse.json()["members"]] == [str(monde.moi.id)]


def _ce_que_mange_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # L'autre foyer ne lit que ses membres : ni `moi`, ni ce que `moi` mange.
    assert reponse.status_code == 200
    assert [m["member_id"] for m in reponse.json()["members"]] == [str(monde.autre.id)]


def _ma_ligne_de_ce_que_je_mange(qui: str) -> Callable[[Monde, httpx.Response], None]:
    # Route « de soi » : chacun écrit la sienne et la réponse est sa propre ligne.
    def verifie(monde: Monde, reponse: httpx.Response) -> None:
        assert reponse.status_code == 200
        assert reponse.json()["member_id"] == str(getattr(monde, qui).id)
        assert reponse.json()["is_me"] is True

    return verifie


def _preference_reglee(cle: str) -> Callable[[Monde, httpx.Response], None]:
    # Route « de soi » : chacun règle la sienne ; la réponse ne nomme personne.
    def verifie(monde: Monde, reponse: httpx.Response) -> None:
        assert reponse.status_code == 200
        assert (reponse.json()["key"], reponse.json()["enabled"]) == (cle, False)
        assert str(monde.moi.id) not in reponse.text

    return verifie


def _cuisine_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["version"], reponse.json()["supplement"]["food_id"]) == (1, str(monde.complement))


def _cuisine_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « du foyer » : l'autre lit la cuisine du sien, jamais la mienne.
    assert reponse.status_code == 200
    assert (reponse.json()["version"], reponse.json()["supplement"]) == (0, None)
    assert str(monde.complement) not in reponse.text


def _appareil_regle(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    four = next(a for a in reponse.json()["appliances"] if a["code"] == "four")
    assert (reponse.json()["version"], four["owned"]) == (2, False)


def _appareil_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Sa version est jugée sur la cuisine de son foyer (0), pas sur la mienne (1) : `412` avec la sienne.
    assert reponse.status_code == 412
    assert reponse.json()["current"]["version"] == 0
    assert str(monde.complement) not in reponse.text


def _complement_choisi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["supplement"]["food_id"] == str(monde.complement)


def _complement_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Le produit de mon foyer n'existe pas pour l'autre, avant même sa version.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "produit_introuvable"
    assert str(monde.complement) not in reponse.text


def _version_de_la_cuisine(_: Monde) -> dict[str, str]:
    return {"If-Match": '"v1"'}


def _retenu_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {
        "total": 3,
        "genres": [
            {"genre": "aisle_order", "scope": "household", "count": 1, "can_forget_all": True},
            {"genre": "fact", "scope": "person", "count": 1, "can_forget_all": True},
            {"genre": "habit", "scope": "person", "count": 1, "can_forget_all": True},
        ],
    }


def _retenu_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre lit ce que Popote a retenu de son foyer, rien du mien.
    assert reponse.status_code == 200
    assert reponse.json() == {"total": 0, "genres": []}


def _rayons_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [item["id"] for item in reponse.json()["items"]] == [str(monde.magasin)]


def _rayons_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"items": [], "next_cursor": None}
    assert str(monde.magasin) not in reponse.text


def _oubli_fait(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["count"] == 1


def _rayons_introuvables(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "element_introuvable"


def _tout_oublie_de_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Mon fait et mon habitude.
    assert reponse.status_code == 201
    assert reponse.json()["count"] == 2


def _rien_oublie_de_moi(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : l'autre n'oublie que ce que Popote sait de lui, rien de moi.
    assert reponse.status_code == 201
    assert reponse.json()["count"] == 0


def _oubli_annule(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _oubli_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "oubli_introuvable"
    assert str(monde.oubli) not in reponse.text


def _budget_coupe(reglages: list[dict[str, Any]], cle: str) -> bool:
    return not next(reglage["enabled"] for reglage in reglages if reglage[cle] == "budget")


def _push_reglages_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # `moi` a coupé le Budget (fixture `monde`).
    assert reponse.status_code == 200
    assert _budget_coupe(reponse.json()["items"], "world")


def _push_reglages_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Réglages « de soi » : l'autre lit la valeur par défaut, jamais le choix de `moi`.
    assert reponse.status_code == 200
    assert not _budget_coupe(reponse.json()["items"], "world")


def _reglages_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # `moi` est abonné sur sa session `a_viser`, pas sur celle de la requête.
    assert reponse.status_code == 200
    etat = reponse.json()
    assert etat["cards"]["notifications"] == {"state": "other_device", "devices_activated": 1}
    assert [m["is_me"] for m in etat["household"]["members"]].count(True) == 1


def _reglages_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Écran « de soi » : l'autre voit ses notifications coupées, jamais l'appareil de `moi`.
    assert reponse.status_code == 200
    etat = reponse.json()
    assert etat["cards"]["notifications"] == {"state": "off", "devices_activated": 0}
    assert [m["is_me"] for m in etat["household"]["members"]].count(True) == 1
    assert str(monde.moi.id) not in reponse.text and str(monde.abonnement) not in reponse.text


def _push_reglage_pose(monde: Monde, reponse: httpx.Response) -> None:
    # Chacun règle le sien : la réponse ne dit que la valeur posée, jamais une personne.
    assert reponse.status_code == 200
    assert (reponse.json()["world"], reponse.json()["enabled"]) == ("budget", True)
    assert str(monde.moi.id) not in reponse.text


def _notifications_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    # `moi` a coupé le Budget et abonné la session `a_viser`, pas celle de la requête.
    assert reponse.status_code == 200
    assert _budget_coupe(reponse.json()["subjects"], "subject")
    assert reponse.json()["devices"] == {
        "activated": 1,
        "this_device": {"subscribed": False, "subscription_id": None},
    }


def _notifications_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : ni le choix ni l'appareil de `moi`.
    assert reponse.status_code == 200
    assert not _budget_coupe(reponse.json()["subjects"], "subject")
    assert reponse.json()["devices"]["activated"] == 0
    assert str(monde.abonnement) not in reponse.text


def _derniers_envois_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"items": []}


def _signalement_envoye(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : chacun signale pour lui ; rien de `moi` ni de son signalement n'est rendu à l'autre.
    assert reponse.status_code == 201
    assert reponse.json()["report"]["state"] == "received"
    assert str(monde.signalement) not in reponse.text


def _signalements_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [s["id"] for s in reponse.json()["items"]] == [str(monde.signalement)]


def _signalements_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Liste « de soi » : l'autre personne n'a aucun signalement, et le mien n'apparaît pas.
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []
    assert str(monde.signalement) not in reponse.text


def _signalement_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.signalement)


def _mot_ajoute(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert reponse.json()["message"]["author"] == "person"


def _png() -> bytes:
    sortie = BytesIO()
    Image.new("RGB", (4, 4), "red").save(sortie, format="PNG")
    return sortie.getvalue()


IMAGE = _png()
PHOTO = b"photo du plat de moi"
FRONTIERE_DU_FORMULAIRE = "frontiere-de-la-matrice"
FORMULAIRE_D_UNE_PHOTO = (
    (
        f'--{FRONTIERE_DU_FORMULAIRE}\r\nContent-Disposition: form-data; name="kind"\r\n\r\nfridge\r\n'
        f"--{FRONTIERE_DU_FORMULAIRE}\r\n"
        'Content-Disposition: form-data; name="photo"; filename="placard.png"\r\n\r\n'
    ).encode()
    + IMAGE
    + f"\r\n--{FRONTIERE_DU_FORMULAIRE}--\r\n".encode()
)

# Le formulaire d'une lecture de ticket, sa photo `IMAGE`.
FORMULAIRE_DU_TICKET = (
    f'--{FRONTIERE_DU_FORMULAIRE}\r\nContent-Disposition: form-data; name="photo"; filename="ticket.png"\r\n'
    "Content-Type: image/png\r\n\r\n".encode()
    + IMAGE
    + f"\r\n--{FRONTIERE_DU_FORMULAIRE}--\r\n".encode()
)
TICKET_LU = {
    "store": "Épicerie de la matrice",
    "total_cents": 240,
    "needs_check": False,
    "lines": [
        {
            "label": "Riz",
            "quantity": 1,
            "unit": "kg",
            "price_cents": 240,
            "food_id": None,
            "confidence": 0,
            "line_key": None,
            "needs_check": True,
        }
    ],
}


def _ticket_lu_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.ticket_lu)


def _ticket_corrige_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["store"]) == (str(monde.ticket_lu), "Marché")


def _ticket_enregistre_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 201
    assert UUID(reponse.json()["receipt_id"])


def _ticket_lu_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "brouillon_introuvable"
    assert str(monde.moi.foyer_id) not in reponse.text


def _image_deja_jointe(monde: Monde, reponse: httpx.Response) -> None:
    # Les octets mêmes de l'image du monde : le rejeu, sans rien changer.
    assert reponse.status_code == 200
    assert reponse.json() == {"outcome": "already_done"}


def _image_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.headers["content-type"] == "image/png"
    assert reponse.content == IMAGE


def _image_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "image_introuvable"
    assert IMAGE not in reponse.content


def _signalement_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    # Un signalement désigné par son identifiant : introuvable, sans dire qu'il existe.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "signalement_introuvable"
    assert str(monde.moi.id) not in reponse.text


def _signalements_vus(monde: Monde, reponse: httpx.Response) -> None:
    # Route « de soi » : chacun éteint son point vert ; la carte rendue est la sienne.
    assert reponse.status_code == 200
    assert set(reponse.json()["patch"]["cards"]) == {"help"}


def _un_signalement(_: Monde) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "text": "Le minuteur n'a pas sonné.",
        "screen": "cuisine",
        "app_version": "1.4.2",
    }


def _un_mot(_: Monde) -> dict[str, Any]:
    return {"id": str(uuid4()), "text": "Il a sonné le lendemain."}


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


def _modeles_du_foyer(preset: str) -> Callable[[Monde, httpx.Response], None]:
    def verifie(monde: Monde, reponse: httpx.Response) -> None:
        # Un réglage « de son foyer » : chacun lit et règle le sien, rien de l'autre foyer n'y paraît.
        assert reponse.status_code == 200
        assert reponse.json()["preset"] == preset
        assert str(monde.moi.id) not in reponse.text
        assert str(monde.moi.foyer_id) not in reponse.text

    return verifie


def _services_des_donnees(_: Monde, reponse: httpx.Response) -> None:
    # Lue de la configuration, la même pour tous.
    assert reponse.status_code == 200
    assert reponse.json()["services"]


def _ce_que_popote_sait(_: Monde, reponse: httpx.Response) -> None:
    # La liste du pare-feu et les services de la configuration : les mêmes pour tous, sans rien d'un foyer.
    assert reponse.status_code == 200
    assert reponse.json()["sent_to_provider"]["never"]


def _fil_cree(monde: Monde, reponse: httpx.Response) -> None:
    # Un fil neuf, à la personne qui l'a demandé : jamais celui de `moi`.
    assert reponse.status_code == 201
    assert reponse.json()["id"] != str(monde.fil)


def _fils_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [fil["id"] for fil in reponse.json()["items"]] == [str(monde.fil)]


def _fils_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["items"] == []


def _fil_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["id"] == str(monde.fil)


def _fil_efface_chez_moi(_: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _fil_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "fil_introuvable"
    assert str(monde.fil) not in reponse.text


def _faits_chez_moi(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert [fait["id"] for fait in reponse.json()["facts"]] == [str(monde.fait)]


def _faits_chez_un_autre_foyer(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json()["facts"] == []


def _fait_corrige(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["value"]) == (str(monde.fait), "micro_ondes")


def _fait_oublie(_: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 204


def _fait_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "fait_introuvable"
    assert str(monde.fait) not in reponse.text


def _retour_note(_: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert reponse.json() == {"cause": "mauvais_chiffre", "keep_phrase": False, "phrase_kept": False}


def _accord_retire(_: Monde, reponse: httpx.Response) -> None:
    # Le geste ne vise que ses propres retours : rien de l'autre n'y passe (`tests/authz/test_ia_retours.py`).
    assert reponse.status_code == 204


def _reponse_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "reponse_introuvable"
    assert str(monde.tour) not in reponse.text


def _tour_introuvable(_: Monde, reponse: httpx.Response) -> None:
    # Le fil de la personne, sans ce tour : la voix n'a rien à dire. Une réponse dite est dans
    # `tests/integration/ia/test_voix_route.py`.
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "tour_introuvable"


def _bloc_valide(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["block"]["id"], reponse.json()["block"]["state"]) == (str(monde.bloc), "validated")


def _bloc_corrige(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 200
    assert (reponse.json()["id"], reponse.json()["version"]) == (str(monde.bloc), 2)


def _bloc_introuvable(monde: Monde, reponse: httpx.Response) -> None:
    assert reponse.status_code == 404
    assert reponse.json()["code"] == "bloc_introuvable"
    assert str(monde.bloc) not in reponse.text


def _limite_du_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Chaque foyer lit la limite de son assistant : rien de l'autre n'y entre.
    assert reponse.status_code == 200
    assert reponse.json()["mode"] in {"normal", "reduced", "rest"}
    assert str(monde.moi.foyer_id) not in reponse.text


def _compteur_du_foyer(monde: Monde, reponse: httpx.Response) -> None:
    # Chaque foyer lit le compteur de son assistant, en pourcentages : rien de l'autre n'y entre.
    assert reponse.status_code == 200
    assert reponse.json().keys() == {"today", "month", "blocking", "warn_threshold"}
    assert str(monde.moi.foyer_id) not in reponse.text


def _assistant_indisponible(monde: Monde, reponse: httpx.Response) -> None:
    # Sans modèle, aucun tour ne s'ouvre, chez moi ni ailleurs ; l'isolation d'un vrai tour est dans
    # `tests/integration/ia/test_sse_base.py`.
    assert reponse.status_code == 503
    assert reponse.json()["code"] == "assistant_indisponible"
    assert str(monde.fil) not in reponse.text


def _ecrans(_: Monde, reponse: httpx.Response) -> None:
    # Le catalogue, filtré par ce que la personne peut ouvrir : rien d'un autre foyer n'y entre.
    assert reponse.status_code == 200
    assert reponse.json()["screens"]


def _appris_pour_soi(monde: Monde, reponse: httpx.Response) -> None:
    # Le chemin ne nomme que l'aliment, commun à tous : chaque foyer apprend pour lui, jamais pour un autre.
    assert reponse.status_code == 200
    assert reponse.json()["food_id"] == str(monde.aliment)
    assert str(monde.moi.foyer_id) not in reponse.text
    assert str(monde.autre.foyer_id) not in reponse.text


MATRICE: dict[tuple[str, str], Cas] = {
    ("GET", "/api/v1/food-references"): Cas(
        lambda _: "/api/v1/food-references?q=lait", _aliments_trouves, _aliments_trouves
    ),
    ("GET", "/api/v1/household"): Cas(
        lambda _: "/api/v1/household", _foyer_chez_moi, _foyer_chez_un_autre_foyer
    ),
    ("PATCH", "/api/v1/household"): Cas(
        lambda _: "/api/v1/household",
        _foyer_renomme_chez_moi,
        _foyer_renomme_chez_un_autre_foyer,
        lambda _: {"custom_name": "Matrice"},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("PUT", "/api/v1/household/members/{member_id}/color"): Cas(
        lambda monde: f"/api/v1/household/members/{monde.moi.id}/color",
        _couleur_choisie_chez_moi,
        _couleur_chez_un_autre_foyer,
        lambda _: {"color_slot": 3},
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/household/members/{member_id}"): Cas(
        lambda monde: f"/api/v1/household/members/{monde.moi.id}",
        _retrait_de_soi,
        _retrait_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/me"): Cas(lambda _: "/api/v1/me", _me_chez_moi, _me_chez_un_autre_foyer),
    ("PATCH", "/api/v1/me"): Cas(
        lambda _: "/api/v1/me",
        _prenom_change_chez_moi,
        _prenom_change_chez_un_autre_foyer,
        lambda _: {"display_name": "Renommée"},
        avec_cle_d_idempotence=True,
    ),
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
    ("GET", "/api/v1/me/export"): Cas(
        lambda _: "/api/v1/me/export", _index_d_export_chez_moi, _index_d_export_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/me/export/photos/{id}"): Cas(
        lambda monde: f"/api/v1/me/export/photos/{monde.photo}", _photo_chez_moi, _photo_introuvable
    ),
    ("GET", "/api/v1/me/export/{section}"): Cas(
        lambda _: "/api/v1/me/export/sessions",
        _sessions_exportees_chez_moi,
        _sessions_exportees_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/me/data-contents"): Cas(
        lambda _: "/api/v1/me/data-contents", _contenus_le_meme_pour_tous, _contenus_le_meme_pour_tous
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
    ("GET", "/api/v1/me/today"): Cas(
        lambda _: "/api/v1/me/today", _aujourdhui_chez_moi, _aujourdhui_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/me/goals"): Cas(
        lambda _: "/api/v1/me/goals", _objectifs_chez_moi, _objectifs_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/me/goals/preview"): Cas(
        lambda _: "/api/v1/me/goals/preview?energy_kcal=2200&protein_g=160",
        _apercu_le_meme_pour_tous,
        _apercu_le_meme_pour_tous,
    ),
    ("POST", "/api/v1/me/goal-changes"): Cas(
        lambda _: "/api/v1/me/goal-changes",
        _changement_d_objectif_chez_moi,
        _changement_d_objectif_chez_un_autre_foyer,
        lambda _: {
            "id": str(uuid4()),
            "energy_kcal": 2200,
            "protein_g": 160,
            "effective_from": (aujourdhui_a_paris() + timedelta(days=1)).isoformat(),
        },
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/household/members/{member_id}/goals"): Cas(
        lambda monde: f"/api/v1/household/members/{monde.moi.id}/goals",
        _objectifs_d_un_membre_introuvable,
        _objectifs_d_un_membre_introuvable,
    ),
    ("GET", "/api/v1/me/week"): Cas(
        lambda _: "/api/v1/me/week", _semaine_chez_moi, _semaine_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/me/review"): Cas(
        lambda monde: f"/api/v1/me/review?person_id={monde.moi.id}",
        _bilan_chez_moi,
        _bilan_introuvable_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/days/{day}"): Cas(
        lambda monde: f"/api/v1/days/{_hier().isoformat()}?person_id={monde.moi.id}",
        _jour_chez_moi,
        _jour_introuvable_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/me/placement-settings"): Cas(
        lambda _: "/api/v1/me/placement-settings", _reglage_chez_moi, _reglage_chez_moi
    ),
    ("PUT", "/api/v1/me/placement-settings"): Cas(
        lambda _: "/api/v1/me/placement-settings",
        _reglage_ecrit,
        _reglage_ecrit,
        lambda _: {"fill_meals": {"lunch": True, "dinner": False}},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/placement-proposal"): Cas(
        lambda _: "/api/v1/me/placement-proposal", _proposition_chez_moi, _proposition_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/me/placements"): Cas(
        lambda _: "/api/v1/me/placements",
        _placement_pose_chez_moi,
        _placement_refuse_chez_un_autre_foyer,
        corps=_demain_soir_pour_moi,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/placement-answers"): Cas(
        lambda _: "/api/v1/me/placement-answers",
        _reponse_chez_moi,
        _reponse_chez_un_autre_foyer,
        corps=_je_le_fais,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/meal-choices"): Cas(
        _mon_soir_de_demain, _plats_posables_chez_moi, _repas_d_un_autre_foyer_introuvable
    ),
    ("POST", "/api/v1/meal-changes"): Cas(
        lambda _: "/api/v1/meal-changes",
        _repas_change_chez_moi,
        _repas_d_un_autre_foyer_inchange,
        corps=_mon_plat_demain_soir,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/meal-moves"): Cas(
        lambda _: "/api/v1/meal-moves",
        _repas_deplace_chez_moi,
        _repas_d_un_autre_foyer_inchange,
        corps=_mon_dejeuner_vers_le_soir,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/fridge"): Cas(
        lambda _: "/api/v1/me/fridge", _frigo_chez_moi, _frigo_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/dishes/{dish_id}"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}", _fiche_du_plat_chez_moi, _plat_introuvable
    ),
    ("GET", "/api/v1/dishes/{dish_id}/selections"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}/selections?gesture=eat&count=1",
        _parts_choisies_chez_moi,
        _plat_introuvable,
    ),
    ("POST", "/api/v1/stock-batches"): Cas(
        lambda _: "/api/v1/stock-batches",
        _produit_fini_chez_moi,
        _produit_d_un_autre_foyer_change,
        corps=_mon_produit_fini,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/stock-recaps"): Cas(
        lambda _: "/api/v1/stock-recaps",
        _mon_riz_rapproche,
        _riz_d_un_autre_foyer_pas_trouve,
        corps=lambda _: {"id": str(uuid4()), "text": "Il me reste un paquet de riz."},
    ),
    ("POST", "/api/v1/stock-photo-recaps"): Cas(
        lambda _: "/api/v1/stock-photo-recaps",
        _mon_riz_deja_la,
        _riz_d_un_autre_foyer_pas_deja_la,
        entetes=lambda _: {"Content-Type": f"multipart/form-data; boundary={FRONTIERE_DU_FORMULAIRE}"},
        octets=FORMULAIRE_D_UNE_PHOTO,
    ),
    ("GET", "/api/v1/products/{product_id}"): Cas(
        lambda monde: f"/api/v1/products/{monde.produit}",
        _feuille_du_produit_chez_moi,
        _produit_d_un_autre_foyer_introuvable,
    ),
    ("PATCH", "/api/v1/products/{product_id}"): Cas(
        lambda monde: f"/api/v1/products/{monde.produit}",
        _produit_change_chez_moi,
        _produit_d_un_autre_foyer_introuvable,
        lambda _: {"quantity": 2},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/products/{product_id}/finishes"): Cas(
        lambda monde: f"/api/v1/products/{monde.produit}/finishes",
        _mon_produit_dit_fini,
        _produit_d_un_autre_foyer_introuvable,
        lambda _: {"id": str(uuid4())},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/product-finishes/{finish_id}/cancellations"): Cas(
        lambda monde: f"/api/v1/product-finishes/{monde.fin}/cancellations",
        _fini_annule_chez_moi,
        _fini_introuvable,
        corps=lambda _: {},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/dishes/{dish_id}/discards"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}/discards",
        _part_jetee_chez_moi,
        _part_d_un_autre_foyer_introuvable,
        corps=_ma_part,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/dishes/{dish_id}/take-outs"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}/take-outs",
        _part_pas_sortie_chez_moi,
        _part_d_un_autre_foyer_introuvable,
        corps=_ma_part,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/dishes/{dish_id}/freezings"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}/freezings",
        _part_congelee_chez_moi,
        _part_d_un_autre_foyer_introuvable,
        corps=_ma_part_sans_lacher,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/dishes/{dish_id}/corrections"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}/corrections",
        _part_corrigee_chez_moi,
        _part_d_un_autre_foyer_introuvable,
        corps=_ma_part_pour_nous_deux,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/dishes/{dish_id}/correction-preview"): Cas(
        _apercu_de_ma_correction, _correction_apercue_chez_moi, _part_d_un_autre_foyer_introuvable
    ),
    ("POST", "/api/v1/dishes/{dish_id}/removals"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}/removals",
        _part_retiree_chez_moi,
        _part_d_un_autre_foyer_introuvable,
        corps=_ma_part_en_moins,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/dishes/{dish_id}/eatings"): Cas(
        lambda monde: f"/api/v1/dishes/{monde.plat}/eatings",
        _part_mangee_chez_moi,
        _part_d_un_autre_foyer_introuvable,
        corps=_ma_part_mangee_hier_soir,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/parts/{portion_id}/fates"): Cas(
        lambda monde: f"/api/v1/parts/{monde.part}/fates",
        _part_sans_question_chez_moi,
        _part_d_un_autre_foyer_introuvable,
        corps=_ma_part_a_la_poubelle,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/gestures/{gesture_id}/cancellations"): Cas(
        lambda monde: f"/api/v1/gestures/{monde.geste}/cancellations",
        _geste_annule_chez_moi,
        _geste_introuvable,
        corps=lambda _: {},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/meal-entries"): Cas(
        lambda _: "/api/v1/me/meal-entries",
        _repas_note_chez_moi,
        _repas_refuse_chez_un_autre_foyer,
        corps=_yaourt_du_jour,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/meal-entries/{entry_id}/cancellations"): Cas(
        lambda monde: f"/api/v1/me/meal-entries/{monde.saisie}/cancellations",
        _saisie_annulee,
        _saisie_introuvable,
        lambda _: {"entry_version": 1},
        avec_cle_d_idempotence=True,
    ),
    ("PATCH", "/api/v1/meal-lines/{line_id}"): Cas(
        lambda monde: f"/api/v1/meal-lines/{monde.ligne_de_repas}",
        _ligne_changee,
        _ligne_introuvable,
        lambda _: {"quantity": {"amount": 150, "unit": "g"}},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/meal-lines/{line_id}/removals"): Cas(
        lambda monde: f"/api/v1/meal-lines/{monde.ligne_de_repas}/removals",
        _ligne_du_jour_retiree,
        _ligne_introuvable,
        lambda _: {"line_version": 1},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/members/{person_id}/meal-entries"): Cas(
        lambda monde: f"/api/v1/members/{monde.moi.id}/meal-entries",
        _repas_note_chez_moi,
        _personne_introuvable,
        corps=_yaourt_du_jour,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/catch-up"): Cas(
        lambda monde: f"/api/v1/me/catch-up?for_person_id={monde.moi.id}",
        _cartes_chez_moi,
        _personne_introuvable,
    ),
    ("POST", "/api/v1/catch-up-answers"): Cas(
        lambda _: "/api/v1/catch-up-answers",
        _rattrapage_repondu_chez_moi,
        _personne_introuvable,
        _rien_pour_hier_soir,
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/me/day-marks/{day}"): Cas(
        lambda _: f"/api/v1/me/day-marks/{_hier().isoformat()}",
        _jour_marque_chez_moi,
        _jour_marque_chez_un_autre_foyer,
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/me/day-marks/{day}"): Cas(
        lambda _: f"/api/v1/me/day-marks/{_hier().isoformat()}",
        _jour_demarque_chez_moi,
        _jour_marque_chez_un_autre_foyer,
    ),
    ("POST", "/api/v1/me/taken-notices/reads"): Cas(
        lambda _: "/api/v1/me/taken-notices/reads",
        _prise_lue_chez_moi,
        _prise_introuvable,
        corps=_ma_prise,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/chore-resolutions"): Cas(
        lambda _: "/api/v1/me/chore-resolutions",
        _jete_chez_moi,
        _rien_a_jeter_chez_un_autre_foyer,
        lambda monde: {"kind": "discard", "portion_ids": [str(monde.a_jeter)]},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/chore-resolutions/{resolution_id}/cancellations"): Cas(
        lambda monde: f"/api/v1/me/chore-resolutions/{monde.jete}/cancellations",
        _jete_annule_chez_moi,
        _jete_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/foods"): Cas(
        lambda _: "/api/v1/foods", _aliments_chez_moi, _aliments_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/foods"): Cas(
        lambda _: "/api/v1/foods",
        _yaourt_rejoue_chez_moi,
        _identifiant_pris_chez_un_autre_foyer,
        _le_yaourt_rejoue,
        avec_cle_d_idempotence=True,
    ),
    ("PATCH", "/api/v1/foods/{id}"): Cas(
        lambda monde: f"/api/v1/foods/{monde.aliment_du_foyer}",
        _produit_corrige_chez_moi,
        _produit_introuvable_chez_un_autre_foyer,
        lambda _: {"name": "Yaourt grec"},
        avec_cle_d_idempotence=True,
        entetes=_version_du_produit,
    ),
    ("DELETE", "/api/v1/foods/{id}"): Cas(
        lambda monde: f"/api/v1/foods/{monde.aliment_du_foyer}",
        _produit_retire_chez_moi,
        _produit_introuvable_chez_un_autre_foyer,
        entetes=_version_du_produit,
    ),
    ("GET", "/api/v1/me/habits"): Cas(
        lambda _: "/api/v1/me/habits", _habitudes_chez_moi, _habitudes_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/me/habits"): Cas(
        lambda _: "/api/v1/me/habits",
        _habitude_rejouee_chez_moi,
        _aliment_inconnu_chez_un_autre_foyer,
        _mon_yaourt_rejoue,
        avec_cle_d_idempotence=True,
    ),
    # Mon habitude est introuvable ailleurs, comme une inconnue, et reste intacte (`test_habitudes.py`).
    ("PATCH", "/api/v1/me/habits/{habit_id}"): Cas(
        lambda monde: f"/api/v1/me/habits/{monde.habitude}",
        _habitude_corrigee_chez_moi,
        _habitude_introuvable,
        lambda _: {"name": "Mon goûter"},
        avec_cle_d_idempotence=True,
        entetes=_version_de_l_habitude,
    ),
    ("DELETE", "/api/v1/me/habits/{habit_id}"): Cas(
        lambda monde: f"/api/v1/me/habits/{monde.habitude}",
        _habitude_supprimee_chez_moi,
        _habitude_introuvable,
        entetes=_version_de_l_habitude,
    ),
    ("GET", "/api/v1/me/habits/{habit_id}/dosage"): Cas(
        lambda monde: f"/api/v1/me/habits/{monde.habitude}/dosage",
        _habitude_dosee_chez_moi,
        _habitude_introuvable,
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
    ("GET", "/api/v1/budget/personal-accounts/{seat_id}/overview"): Cas(
        lambda monde: f"/api/v1/budget/personal-accounts/{monde.place}/overview",
        _mon_compte_chez_moi,
        _budget_place_introuvable,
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
    ("POST", "/api/v1/budget/personal-charge-suggestions"): Cas(
        lambda _: "/api/v1/budget/personal-charge-suggestions",
        _suggestion_deja_proposee,
        _operation_introuvable,
        lambda monde: {"id": str(uuid4()), "operation_id": str(monde.perso)},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/personal-charge-suggestions/{id}/validations"): Cas(
        lambda monde: f"/api/v1/budget/personal-charge-suggestions/{monde.suggestion}/validations",
        _suggestion_validee,
        _suggestion_introuvable,
        lambda _: {
            "name": "Pharmacie",
            "amount": {"amount_cents": 1800, "currency": "EUR"},
            "period": "month",
            "theme": 6,
        },
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/personal-charge-suggestions/{id}/dismissals"): Cas(
        lambda monde: f"/api/v1/budget/personal-charge-suggestions/{monde.suggestion}/dismissals",
        _suggestion_ecartee,
        _suggestion_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/operations/{id}/household-answers"): Cas(
        lambda monde: f"/api/v1/budget/operations/{monde.perso}/household-answers",
        _reponse_pour_le_foyer_rendue,
        _operation_introuvable,
        lambda _: {"answer": "no"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/operations/{id}/household-advances"): Cas(
        lambda monde: f"/api/v1/budget/operations/{monde.perso}/household-advances",
        _avance_sans_budget_pose,
        _avance_sans_budget_pose,
        lambda monde: {
            "charge_id": str(monde.charge),
            "kind": "fixed",
            "amount": {"amount_cents": 1800, "currency": "EUR"},
            "incurred_on": "2026-12-03",
        },
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/operations/{id}/transfer-link-answers"): Cas(
        lambda monde: f"/api/v1/budget/operations/{monde.lien}/transfer-link-answers",
        _reponse_au_lien_rendue,
        _operation_introuvable,
        lambda _: {"answer": "yes"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/operations/{id}/transfer-attributions"): Cas(
        lambda monde: f"/api/v1/budget/operations/{monde.virement}/transfer-attributions",
        _virement_attribue,
        _operation_introuvable,
        lambda monde: {"seat_id": str(monde.place)},
        avec_cle_d_idempotence=True,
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
    ("POST", "/api/v1/budget/proposals/{proposition_id}/acknowledgements"): Cas(
        lambda _: f"/api/v1/budget/proposals/{UNE_PROPOSITION}/acknowledgements",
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
    ("GET", "/api/v1/budget/advances"): Cas(
        lambda _: "/api/v1/budget/advances", _avances_chez_moi, _avances_chez_un_autre_foyer
    ),
    ("PATCH", "/api/v1/budget/advances/{avance_id}"): Cas(
        lambda monde: f"/api/v1/budget/advances/{monde.avance}",
        _avance_reglee,
        _avance_introuvable,
        lambda _: {"recurring": False},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/budget/advances/{avance_id}/confirmations"): Cas(
        lambda monde: f"/api/v1/budget/advances/{monde.avance}/confirmations",
        _geste_sur_l_avance(200, "already_done"),
        _avance_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/advances/{avance_id}/cancellations"): Cas(
        lambda monde: f"/api/v1/budget/advances/{monde.avance}/cancellations",
        _geste_sur_l_avance(201, "done"),
        _avance_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/budget/advances/{avance_id}/reimbursements"): Cas(
        lambda monde: f"/api/v1/budget/advances/{monde.avance}/reimbursements",
        _geste_sur_l_avance(200, "already_done"),
        _avance_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/budget/reviews/{month}"): Cas(
        lambda _: "/api/v1/budget/reviews/2026-11", _budget_rien_a_accepter, _point_sans_place
    ),
    ("GET", "/api/v1/budget/leftovers/current"): Cas(
        lambda _: "/api/v1/budget/leftovers/current", _reste_sans_question, _point_sans_place
    ),
    ("POST", "/api/v1/budget/leftovers/{leftover_id}/proposals"): Cas(
        lambda _: f"/api/v1/budget/leftovers/{UN_RESTE}/proposals",
        _reste_introuvable,
        _point_sans_place,
        lambda _: {"choice": "take", "always": False},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("GET", "/api/v1/budget/settings"): Cas(
        lambda _: "/api/v1/budget/settings", _reglages_de_mon_budget, _point_sans_place
    ),
    ("POST", "/api/v1/budget/settings/leftover-rule-proposals"): Cas(
        lambda _: "/api/v1/budget/settings/leftover-rule-proposals",
        _budget_rien_a_accepter,
        _point_sans_place,
        lambda _: {"rule": "take"},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/budget/reviews/{month}/decision"): Cas(
        lambda _: "/api/v1/budget/reviews/2026-11/decision",
        _budget_rien_a_accepter,
        _point_sans_place,
        lambda _: {"choice": "pay_more"},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/budget/reviews/{month}/validations"): Cas(
        lambda _: "/api/v1/budget/reviews/2026-11/validations",
        _budget_rien_a_accepter,
        _point_sans_place,
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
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
    ("POST", "/api/v1/budget/charges/{id}/moves"): Cas(
        lambda monde: f"/api/v1/budget/charges/{monde.charge}/moves",
        _budget_charge_deplacee,
        _budget_charge_introuvable,
        _une_charge,
        avec_cle_d_idempotence=True,
        entetes=_version_de_la_charge,
    ),
    ("GET", "/api/v1/me/data-retention"): Cas(
        lambda _: "/api/v1/me/data-retention", _registre_le_meme_pour_tous, _registre_le_meme_pour_tous
    ),
    ("GET", "/api/v1/about"): Cas(
        lambda _: "/api/v1/about", _a_propos_le_meme_pour_tous, _a_propos_le_meme_pour_tous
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
    ("POST", "/api/v1/me/push-subscriptions/{id}/test-notifications"): Cas(
        lambda monde: f"/api/v1/me/push-subscriptions/{monde.abonnement}/test-notifications",
        _push_essai_en_file,
        _push_essai_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/preferences"): Cas(
        lambda _: "/api/v1/me/preferences", _preferences_chez_moi, _preferences_chez_un_autre_foyer
    ),
    ("PUT", "/api/v1/me/preferences/{key}"): Cas(
        lambda _: "/api/v1/me/preferences/speak_replies",
        _preference_reglee("speak_replies"),
        _preference_reglee("speak_replies"),
        lambda _: {"enabled": False},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/me/device-preferences/{key}"): Cas(
        lambda _: "/api/v1/me/device-preferences/hands_free",
        _preference_reglee("hands_free"),
        _preference_reglee("hands_free"),
        lambda _: {"enabled": False},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/household/food-preferences"): Cas(
        lambda _: "/api/v1/household/food-preferences", _ce_que_mange_mon_foyer, _ce_que_mange_un_autre_foyer
    ),
    ("PUT", "/api/v1/me/food-preferences/{key}"): Cas(
        lambda _: "/api/v1/me/food-preferences/vegetarian",
        _ma_ligne_de_ce_que_je_mange("moi"),
        _ma_ligne_de_ce_que_je_mange("autre"),
        lambda _: {"enabled": True},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/me/allergies"): Cas(
        lambda _: "/api/v1/me/allergies",
        _ma_ligne_de_ce_que_je_mange("moi"),
        _ma_ligne_de_ce_que_je_mange("autre"),
        lambda _: {"allergens": ["egg"], "consent": True},
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/me/allergies"): Cas(
        lambda _: "/api/v1/me/allergies",
        _ma_ligne_de_ce_que_je_mange("moi"),
        _ma_ligne_de_ce_que_je_mange("autre"),
    ),
    ("GET", "/api/v1/household/kitchen"): Cas(
        lambda _: "/api/v1/household/kitchen", _cuisine_chez_moi, _cuisine_chez_un_autre_foyer
    ),
    ("PUT", "/api/v1/household/kitchen/appliances/{code}"): Cas(
        lambda _: "/api/v1/household/kitchen/appliances/four",
        _appareil_regle,
        _appareil_chez_un_autre_foyer,
        lambda _: {"owned": False},
        avec_cle_d_idempotence=True,
        entetes=_version_de_la_cuisine,
    ),
    ("PUT", "/api/v1/household/kitchen/supplement"): Cas(
        lambda _: "/api/v1/household/kitchen/supplement",
        _complement_choisi,
        _complement_introuvable,
        lambda monde: {"food_id": str(monde.complement)},
        avec_cle_d_idempotence=True,
        entetes=_version_de_la_cuisine,
    ),
    ("GET", "/api/v1/me/push-settings"): Cas(
        lambda _: "/api/v1/me/push-settings", _push_reglages_chez_moi, _push_reglages_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/me/settings"): Cas(
        lambda _: "/api/v1/me/settings", _reglages_chez_moi, _reglages_chez_un_autre_foyer
    ),
    ("PUT", "/api/v1/me/push-settings/{world}"): Cas(
        lambda _: "/api/v1/me/push-settings/budget",
        _push_reglage_pose,
        _push_reglage_pose,
        lambda _: {"enabled": True},
    ),
    ("GET", "/api/v1/me/notification-settings"): Cas(
        lambda _: "/api/v1/me/notification-settings",
        _notifications_chez_moi,
        _notifications_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/me/push-subscriptions/{id}/deliveries"): Cas(
        lambda monde: f"/api/v1/me/push-subscriptions/{monde.abonnement}/deliveries",
        _derniers_envois_chez_moi,
        _push_abonnement_introuvable,
    ),
    ("POST", "/api/v1/me/bug-reports"): Cas(
        lambda _: "/api/v1/me/bug-reports",
        _signalement_envoye,
        _signalement_envoye,
        _un_signalement,
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/me/bug-reports"): Cas(
        lambda _: "/api/v1/me/bug-reports", _signalements_chez_moi, _signalements_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/me/bug-reports/{id}"): Cas(
        lambda monde: f"/api/v1/me/bug-reports/{monde.signalement}",
        _signalement_chez_moi,
        _signalement_introuvable,
    ),
    ("POST", "/api/v1/me/bug-reports/{id}/words"): Cas(
        lambda monde: f"/api/v1/me/bug-reports/{monde.signalement}/words",
        _mot_ajoute,
        _signalement_introuvable,
        _un_mot,
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/me/bug-reports/{id}/image"): Cas(
        lambda monde: f"/api/v1/me/bug-reports/{monde.signalement}/image",
        _image_deja_jointe,
        _signalement_introuvable,
        entetes=lambda _: {"Content-Type": "image/png"},
        octets=IMAGE,
    ),
    ("GET", "/api/v1/me/bug-reports/{id}/image"): Cas(
        lambda monde: f"/api/v1/me/bug-reports/{monde.signalement}/image", _image_chez_moi, _image_introuvable
    ),
    ("POST", "/api/v1/me/bug-report-views"): Cas(
        lambda _: "/api/v1/me/bug-report-views", _signalements_vus, _signalements_vus
    ),
    ("DELETE", "/api/v1/me/invitations/{id}"): Cas(
        lambda monde: f"/api/v1/me/invitations/{monde.invitation}",
        _revoque_chez_moi,
        _revoque_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/assistant/modeles"): Cas(
        lambda _: "/api/v1/assistant/modeles", _modeles_du_foyer("equilibre"), _modeles_du_foyer("equilibre")
    ),
    ("PUT", "/api/v1/assistant/modeles"): Cas(
        lambda _: "/api/v1/assistant/modeles",
        _modeles_du_foyer("econome"),
        _modeles_du_foyer("econome"),
        lambda _: {"preset": "econome"},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/assistant/modeles/{task}"): Cas(
        lambda _: "/api/v1/assistant/modeles/aider",
        _modeles_du_foyer("equilibre"),
        _modeles_du_foyer("equilibre"),
        lambda _: {"first": None},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/assistant/services"): Cas(
        lambda _: "/api/v1/assistant/services", _services_des_donnees, _services_des_donnees
    ),
    ("GET", "/api/v1/assistant/limite"): Cas(
        lambda _: "/api/v1/assistant/limite", _limite_du_foyer, _limite_du_foyer
    ),
    ("GET", "/api/v1/me/popote-usage"): Cas(
        lambda _: "/api/v1/me/popote-usage", _compteur_du_foyer, _compteur_du_foyer
    ),
    ("GET", "/api/v1/me/popote-knows"): Cas(
        lambda _: "/api/v1/me/popote-knows", _ce_que_popote_sait, _ce_que_popote_sait
    ),
    ("GET", "/api/v1/assistant/ecrans"): Cas(lambda _: "/api/v1/assistant/ecrans", _ecrans, _ecrans),
    ("GET", "/api/v1/assistant/faits"): Cas(
        lambda _: "/api/v1/assistant/faits", _faits_chez_moi, _faits_chez_un_autre_foyer
    ),
    ("PATCH", "/api/v1/assistant/faits/{id}"): Cas(
        lambda monde: f"/api/v1/assistant/faits/{monde.fait}",
        _fait_corrige,
        _fait_introuvable,
        lambda _: {"value": "micro_ondes"},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("DELETE", "/api/v1/assistant/faits/{id}"): Cas(
        lambda monde: f"/api/v1/assistant/faits/{monde.fait}", _fait_oublie, _fait_introuvable
    ),
    ("POST", "/api/v1/assistant/retours"): Cas(
        lambda _: "/api/v1/assistant/retours",
        _retour_note,
        _reponse_introuvable,
        lambda monde: {"thread_id": str(monde.fil), "turn_id": str(monde.tour), "cause": "mauvais_chiffre"},
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/assistant/retours/phrases"): Cas(
        lambda _: "/api/v1/assistant/retours/phrases", _accord_retire, _accord_retire
    ),
    ("POST", "/api/v1/assistant/transcriptions"): Cas(
        lambda _: "/api/v1/assistant/transcriptions",
        _assistant_indisponible,
        _assistant_indisponible,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/assistant/voix"): Cas(
        lambda _: "/api/v1/assistant/voix",
        _tour_introuvable,
        _fil_introuvable,
        lambda monde: {"thread_id": str(monde.fil), "turn_id": str(uuid4())},
    ),
    ("POST", "/api/v1/assistant/etiquettes"): Cas(
        lambda _: "/api/v1/assistant/etiquettes", _assistant_indisponible, _assistant_indisponible
    ),
    # Sans modèle, aucune photo ne se lit ; l'isolation des brouillons est dans les trois cas qui suivent.
    ("POST", "/api/v1/receipt-readings"): Cas(
        lambda _: "/api/v1/receipt-readings",
        _assistant_indisponible,
        _assistant_indisponible,
        entetes=lambda _: {"Content-Type": f"multipart/form-data; boundary={FRONTIERE_DU_FORMULAIRE}"},
        octets=FORMULAIRE_DU_TICKET,
    ),
    ("GET", "/api/v1/receipt-drafts/{id}"): Cas(
        lambda monde: f"/api/v1/receipt-drafts/{monde.ticket_lu}", _ticket_lu_chez_moi, _ticket_lu_introuvable
    ),
    ("PATCH", "/api/v1/receipt-drafts/{id}"): Cas(
        lambda monde: f"/api/v1/receipt-drafts/{monde.ticket_lu}",
        _ticket_corrige_chez_moi,
        _ticket_lu_introuvable,
        lambda _: {"store": "Marché"},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/receipts"): Cas(
        lambda _: "/api/v1/receipts",
        _ticket_enregistre_chez_moi,
        _ticket_lu_introuvable,
        lambda monde: {"draft_id": str(monde.ticket_lu), "version": 1},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/threads"): Cas(
        lambda _: "/api/v1/threads", _fil_cree, _fil_cree, avec_cle_d_idempotence=True
    ),
    ("GET", "/api/v1/threads"): Cas(lambda _: "/api/v1/threads", _fils_chez_moi, _fils_chez_un_autre_foyer),
    ("GET", "/api/v1/threads/{id}"): Cas(
        lambda monde: f"/api/v1/threads/{monde.fil}", _fil_chez_moi, _fil_introuvable
    ),
    ("DELETE", "/api/v1/threads/{id}"): Cas(
        lambda monde: f"/api/v1/threads/{monde.fil}", _fil_efface_chez_moi, _fil_introuvable
    ),
    ("POST", "/api/v1/threads/{id}/messages"): Cas(
        lambda monde: f"/api/v1/threads/{monde.fil}/messages",
        _assistant_indisponible,
        _assistant_indisponible,
        lambda _: {"turn_id": str(uuid4()), "text": "J'ai mangé une pomme", "screen": "/"},
    ),
    ("POST", "/api/v1/threads/{id}/blocks/{block_id}/validations"): Cas(
        lambda monde: f"/api/v1/threads/{monde.fil}/blocks/{monde.bloc}/validations",
        _bloc_valide,
        _bloc_introuvable,
        lambda _: {"version": 1, "action": "valider"},
    ),
    ("POST", "/api/v1/threads/{id}/blocks/{block_id}/modifications"): Cas(
        lambda monde: f"/api/v1/threads/{monde.fil}/blocks/{monde.bloc}/modifications",
        _bloc_corrige,
        _bloc_introuvable,
        lambda _: {"version": 1, "meal": "dinner", "lines": []},
    ),
    ("GET", "/api/v1/me/remembered"): Cas(
        lambda _: "/api/v1/me/remembered", _retenu_chez_moi, _retenu_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/me/remembered/{genre}"): Cas(
        lambda _: "/api/v1/me/remembered/aisle_order", _rayons_chez_moi, _rayons_chez_un_autre_foyer
    ),
    ("POST", "/api/v1/me/forgettings"): Cas(
        lambda _: "/api/v1/me/forgettings",
        _oubli_fait,
        _rayons_introuvables,
        lambda monde: {"id": str(uuid4()), "genre": "aisle_order", "item_id": str(monde.magasin)},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/me/forgettings/about-me"): Cas(
        lambda _: "/api/v1/me/forgettings/about-me",
        _tout_oublie_de_moi,
        _rien_oublie_de_moi,
        lambda _: {"id": str(uuid4())},
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/me/forgettings/{forgetting_id}"): Cas(
        lambda monde: f"/api/v1/me/forgettings/{monde.oubli}", _oubli_annule, _oubli_introuvable
    ),
    ("GET", "/api/v1/recipes"): Cas(
        lambda _: "/api/v1/recipes?filters=mine", _recettes_chez_moi, _recettes_chez_un_autre_foyer
    ),
    ("GET", "/api/v1/recipes/recent"): Cas(
        lambda _: "/api/v1/recipes/recent", _recettes_chez_moi, _recettes_chez_un_autre_foyer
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
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/recipes/{id}"): Cas(
        lambda monde: f"/api/v1/recipes/{monde.recette}",
        _recette_supprimee,
        _recette_introuvable,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/recipes/{id}/corrections"): Cas(
        lambda monde: f"/api/v1/recipes/{monde.recette}/corrections",
        _correction_ouverte,
        _recette_introuvable,
        lambda _: {"id": str(uuid4())},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/recipes/{id}/photo"): Cas(
        lambda monde: f"/api/v1/recipes/{monde.recette}/photo",
        _photo_gardee,
        _recette_introuvable,
        entetes=lambda _: {"Content-Type": "image/png"},
        octets=IMAGE,
    ),
    ("GET", "/api/v1/images/{id}"): Cas(
        lambda monde: f"/api/v1/images/{monde.recette}", _image_de_la_recette, _image_introuvable
    ),
    ("GET", "/api/v1/recipe-drafts/{id}"): Cas(
        lambda monde: f"/api/v1/recipe-drafts/{monde.brouillon}", _brouillon_chez_moi, _brouillon_introuvable
    ),
    ("PUT", "/api/v1/recipe-drafts/{id}"): Cas(
        lambda monde: f"/api/v1/recipe-drafts/{monde.brouillon}",
        _brouillon_ecrit,
        _brouillon_introuvable,
        lambda _: {"title": "Tarte"},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/recipe-drafts/{id}/answers"): Cas(
        lambda monde: f"/api/v1/recipe-drafts/{monde.brouillon}/answers",
        _brouillon_ecrit,
        _brouillon_introuvable,
        lambda _: {"question_id": "servings", "answer": {"kind": "servings", "servings": 4}},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/recipe-drafts/{id}/keeps"): Cas(
        lambda monde: f"/api/v1/recipe-drafts/{monde.brouillon}/keeps",
        _brouillon_incomplet,
        _brouillon_introuvable,
        lambda _: {"force": True},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/recipe-drafts/{id}/splits"): Cas(
        lambda monde: f"/api/v1/recipe-drafts/{monde.brouillon}/splits",
        _une_seule_recette,
        _brouillon_introuvable,
        lambda _: {"mode": "apart"},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/recipe-readings"): Cas(
        lambda _: "/api/v1/recipe-readings",
        _lecture_d_un_brouillon_pris,
        _lecture_d_un_brouillon_pris,
        lambda monde: {"id": str(monde.brouillon), "kind": "link", "url": "https://exemple.fr/tarte"},
    ),
    ("POST", "/api/v1/recipe-inventions"): Cas(
        lambda _: "/api/v1/recipe-inventions",
        _invention_d_un_brouillon_pris,
        _invention_d_un_brouillon_pris,
        lambda monde: {"id": str(monde.brouillon), "scope": "free", "wish": "Une soupe"},
    ),
    ("POST", "/api/v1/recipe-drafts/{id}/adjustments"): Cas(
        lambda monde: f"/api/v1/recipe-drafts/{monde.brouillon}/adjustments",
        _ajustement_d_un_brouillon_lu,
        _brouillon_introuvable,
        lambda _: {"id": str(uuid4()), "phrase": "Sans crème"},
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
        avec_cle_d_idempotence=True,
    ),
    # Après le dixième menu, il n'y en a plus, que le catalogue soit vide ou non.
    ("POST", "/api/v1/cooking-sessions/{id}/menu-proposals"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/menu-proposals",
        _plus_de_menu,
        _session_de_cuisine_introuvable,
        lambda _: {"mode": "another", "rank": 9},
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
        _geste_de_cuisine_introuvable,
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
    ("POST", "/api/v1/cooking-sessions/{id}/arrivals"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/arrivals",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/hands-free"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/hands-free",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
    ),
    ("DELETE", "/api/v1/cooking-sessions/{id}/hands-free"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/hands-free",
        _ecoute_deja_rendue,
        _session_de_cuisine_introuvable,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/appliance-outages"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/appliance-outages",
        _appareil_introuvable,
        _session_de_cuisine_introuvable,
        lambda _: {"appliance": "four"},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/appliance-returns"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/appliance-returns",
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
        avec_cle_d_idempotence=True,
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
    ("PUT", "/api/v1/cooking-sessions/{id}/storage-placements"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/storage-placements",
        _session_au_menu_refusee,
        _session_de_cuisine_introuvable,
        lambda _: {"placements": []},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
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
    ("POST", "/api/v1/cooking-sessions"): Cas(
        lambda _: "/api/v1/cooking-sessions",
        _session_de_cuisine_rejouee,
        _identifiant_de_session_pris,
        lambda monde: {"id": str(monde.cuisine), "target_servings": 4},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}",
        _session_de_cuisine_chez_moi,
        _session_de_cuisine_introuvable,
    ),
    ("PATCH", "/api/v1/cooking-sessions/{id}"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}",
        _session_de_cuisine_reglee,
        _session_de_cuisine_introuvable,
        lambda _: {"target_servings": 6},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/cancellations"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/cancellations",
        _session_de_cuisine_annulee,
        _session_de_cuisine_introuvable,
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/household/container-weights/{food_id}/{container}"): Cas(
        lambda monde: f"/api/v1/household/container-weights/{monde.aliment}/pot",
        _appris_pour_soi,
        _appris_pour_soi,
        lambda _: {"grams": 125},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/household/unit-weights/{food_id}"): Cas(
        lambda monde: f"/api/v1/household/unit-weights/{monde.aliment}",
        _appris_pour_soi,
        _appris_pour_soi,
        lambda _: {"grams": 110},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/household/ingredient-resolutions/{term}"): Cas(
        lambda _: "/api/v1/household/ingredient-resolutions/creme",
        _appris_pour_soi,
        _appris_pour_soi,
        lambda monde: {"food_id": str(monde.aliment)},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/recipes"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/recipes",
        _recette_deja_au_menu,
        _session_de_cuisine_introuvable,
        lambda monde: {"recipe_id": str(monde.au_menu), "servings": 2},
        avec_cle_d_idempotence=True,
    ),
    ("PATCH", "/api/v1/cooking-sessions/{id}/recipes/{recipe_id}"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/recipes/{monde.au_menu}",
        _parts_de_la_recette_reglees,
        _session_de_cuisine_introuvable,
        lambda _: {"servings": 2},
        avec_cle_d_idempotence=True,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("DELETE", "/api/v1/cooking-sessions/{id}/recipes/{recipe_id}"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/recipes/{monde.au_menu}",
        _recette_retiree_du_menu,
        _session_de_cuisine_introuvable,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("GET", "/api/v1/cooking/state"): Cas(
        lambda _: "/api/v1/cooking/state",
        _etat_cuisiner_chez_moi,
        _etat_cuisiner_chez_un_autre_foyer,
    ),
    ("GET", "/api/v1/shopping-list"): Cas(
        lambda _: "/api/v1/shopping-list", _liste_chez_moi, _liste_chez_un_autre_foyer
    ),
    ("PUT", "/api/v1/shopping-lines/{line_key}/taken"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/taken",
        _ligne_cochee,
        _ligne_changee_chez_un_autre_foyer,
        lambda _: {"taken": [{"amount": 1, "unit": "piece"}]},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/shopping-lines"): Cas(
        lambda _: "/api/v1/shopping-lines",
        _article_deja_sur_ma_liste,
        _article_ajoute_a_la_liste_de_l_autre_foyer,
        lambda _: {"id": str(uuid4()), "name": "Matrice"},
        avec_cle_d_idempotence=True,
    ),
    ("PUT", "/api/v1/shopping-lines/{line_key}/aisle"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/aisle",
        _ligne_deplacee,
        _ligne_changee_chez_un_autre_foyer,
        lambda _: {"aisle": "drinks"},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("DELETE", "/api/v1/shopping-lines/{line_key}/taken"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/taken",
        _ligne_deja_decochee,
        _ligne_changee_chez_un_autre_foyer,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("DELETE", "/api/v1/shopping-lines/{line_key}"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}",
        _ligne_retiree,
        _ligne_absente_chez_un_autre_foyer,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("PUT", "/api/v1/shopping-lines/{line_key}/recurring"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/recurring",
        _ligne_remise_a_chaque_fois,
        _ligne_changee_chez_un_autre_foyer,
        lambda _: {"recurring": True},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/shopping-lines/{line_key}/at-home-outs"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/at-home-outs",
        _ligne_deja_sortie_du_placard,
        _ligne_changee_chez_un_autre_foyer,
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/shopping-lines/{line_key}/not-found"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/not-found",
        _ligne_a_reprendre,
        _ligne_changee_chez_un_autre_foyer,
        lambda _: {"choice": "later"},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/shopping-lines/{line_key}/substitutions"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/substitutions",
        _remplacant_refuse_chez_moi,
        _ligne_changee_chez_un_autre_foyer,
        lambda _: {"food_id": str(uuid4())},
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/shopping-lines/{line_key}/replacement-proposals"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/replacement-proposals",
        _aucun_remplacant_chez_moi,
        _ligne_changee_chez_un_autre_foyer,
        entetes=lambda _: {"If-Match": '"v1"'},
    ),
    ("PUT", "/api/v1/shopping-lines/{line_key}/at-home"): Cas(
        lambda monde: f"/api/v1/shopping-lines/{monde.ligne}/at-home",
        _ligne_pas_une_recette_chez_moi,
        _ligne_changee_chez_un_autre_foyer,
        entetes=lambda _: {"If-Match": '"v1"'},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/shopping-completions"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/shopping-completions",
        _courses_finies,
        _session_de_cuisine_introuvable,
        lambda _: {"mode": "have_them"},
        avec_cle_d_idempotence=True,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/cost-candidates"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/cost-candidates",
        _aucune_course_proposee,
        _session_de_cuisine_introuvable,
    ),
    ("GET", "/api/v1/cooking-sessions/{id}/cost"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/cost",
        _pas_encore_de_cout,
        _session_de_cuisine_introuvable,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/cost-links"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/cost-links",
        _operation_de_courses_introuvable,
        _session_de_cuisine_introuvable,
        lambda _: {"operation_id": str(uuid4())},
        avec_cle_d_idempotence=True,
    ),
    ("POST", "/api/v1/cooking-sessions/{id}/cost-links/refusals"): Cas(
        lambda monde: f"/api/v1/cooking-sessions/{monde.cuisine}/cost-links/refusals",
        _operation_de_courses_introuvable,
        _session_de_cuisine_introuvable,
        lambda _: {"operation_id": str(uuid4())},
        avec_cle_d_idempotence=True,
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

# Parmi les routes sans `PersonneDuFoyer`, celles dont la fonction SQL dit `aucun_foyer` elle-même ; les
# autres sont les routes de compte, qui marchent sans foyer (0.4ter F11).
DISENT_AUCUN_FOYER = {
    DES_IMAGES,
    DU_BUDGET_OU_DES_INVITATIONS,
    DU_MENU_LU_PAR_LE_MODELE,
    HORS_TRANSACTION,
    SANS_TRANSACTION,
}
ROUTES_DE_COMPTE = {route for route, raison in SANS_FOYER.items() if raison not in DISENT_AUCUN_FOYER}
# Parmi celles-là, ces routes ne disent pas `aucun_foyer` : elles répondent à la personne sans foyer comme à
# celle d'un autre foyer, sans rien du foyer de `moi` (le cas `chez_un_autre_foyer` de la route le vérifie).
COMME_A_UN_AUTRE_FOYER = {
    ("GET", "/api/v1/budget/catalog"): "le catalogue des pastilles est le même pour tous",
    ("GET", "/api/v1/budget/banks"): "la liste des banques est la même pour tous (sans banque : 503)",
    ("POST", "/api/v1/budget/bank-authorizations"): "sans banque, 503 ; avec elle : test_budget_banque_http",
    ("POST", "/api/v1/budget/bank-readings"): "sans banque, 503 ; avec elle : test_budget_lecture_http",
    ("GET", "/api/v1/budget/bank-readings/{reading_id}"): "une lecture est celle de la personne : 404 sinon",
    ("GET", "/api/v1/budget/bank-connections"): "ses consentements : la personne n'y lit que les siens",
    ("PUT", "/api/v1/budget/bank-connections/{id}/accounts"): "le consentement d'une autre personne : 404",
    ("DELETE", "/api/v1/budget/bank-connections/{id}"): "le consentement d'une autre personne : 404",
    ("GET", "/api/v1/me/invitations"): "ses invitations : la personne n'y lit que celles de son foyer",
    ("DELETE", "/api/v1/me/invitations/{id}"): "l'invitation d'un autre foyer : 404",
    ("POST", "/api/v1/me/invitations/{id}/deliveries"): "l'invitation d'un autre foyer : 404",
    ("POST", "/api/v1/me/invitations/{id}/links"): "l'invitation d'un autre foyer : 404",
}


def test_l_enumeration_trouve_des_routes() -> None:
    assert ("GET", "/api/v1/me") in ROUTES


def test_la_matrice_ne_garde_que_des_routes_qui_existent() -> None:
    assert set(MATRICE) <= set(ROUTES)


def test_une_route_comme_a_un_autre_foyer_est_une_route_sans_foyer_qui_dit_aucun_foyer() -> None:
    assert set(COMME_A_UN_AUTRE_FOYER) <= set(SANS_FOYER) - ROUTES_DE_COMPTE
    assert all(raison.strip() for raison in COMME_A_UN_AUTRE_FOYER.values())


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


class InventeurInterdit:
    """Un modèle présent, que la matrice ne doit jamais atteindre : l'autorisation refuse avant."""

    async def invent(self, *_: object, **__: object) -> NoReturn:
        raise AssertionError("l'autorisation aurait dû refuser avant d'inventer")


class CorrecteurInterdit:
    """Un modèle présent, que la matrice ne doit jamais atteindre : l'autorisation refuse avant."""

    async def fix(self, *_: object, **__: object) -> NoReturn:
        raise AssertionError("l'autorisation aurait dû refuser avant de corriger")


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


def _avance_de(fabrique: Fabrique, moi: Personne, place: UUID, charge: UUID) -> UUID:
    """Une avance de `moi` sur la charge, confirmée, à se faire rembourser : aucun virement n'en dépend.

    Elle compte dans le mois courant de Paris, celui que lit `GET /budget/advances`.
    """
    avance = fabrique.admin.execute(
        "insert into public.budget_advance (id, household_id, payer_seat_id, incurred_on, counted_month,"
        " mode, state, created_by, total_cents) values (gen_random_uuid(), %s, %s,"
        " (public.maintenant() at time zone 'Europe/Paris')::date, public.budget_mois_courant(), 'reimburse',"
        " 'confirmed', %s, 6500) returning id",
        (moi.foyer_id, place, moi.id),
    ).fetchone()
    assert avance is not None
    fabrique.admin.execute(
        "insert into public.budget_advance_line (advance_id, position, kind, charge_id, label, amount_cents)"
        " values (%s, 1, 'fixed', %s, 'Électricité', 6500)",
        (avance[0], charge),
    )
    return avance[0]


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


def _perso_de(fabrique: Fabrique, moi: Personne) -> tuple[UUID, UUID]:
    """Un débit « Pas prévu » du perso de `moi`, ce mois-ci, et la suggestion de charge ouverte dessus.

    Daté du 3 : après le virement du 2 décembre 2026, pour que la liste ne départage pas les deux
    par leur identifiant tiré au hasard.
    """
    operation = fabrique.admin.execute(
        "insert into public.budget_operation (household_id, scope, owner_person_id, op_date, amount_cents,"
        " label, dedupe_key, state, label_kind, counted_month) values (%s, 'personal', %s,"
        " public.budget_mois_courant() + 2, -1800, 'PHARMACIE DU CENTRE', %s, 'proposed', 'unplanned',"
        " public.budget_mois_courant()) returning id",
        (moi.foyer_id, moi.id, uuid4().bytes * 2),
    ).fetchone()
    assert operation is not None
    suggestion = fabrique.admin.execute(
        "insert into public.budget_personal_charge_suggestion (id, household_id, owner_person_id,"
        " operation_id, theme, suggested_code) values (gen_random_uuid(), %s, %s, %s, 6, 'pharmacy')"
        " returning id",
        (moi.foyer_id, moi.id, operation[0]),
    ).fetchone()
    assert suggestion is not None
    return operation[0], suggestion[0]


def _virement_de(fabrique: Fabrique, moi: Personne) -> UUID:
    """Un crédit du joint du foyer de `moi` que rien ne départage : « C'est le tien ? »."""
    virement = fabrique.admin.execute(
        "insert into public.budget_operation (household_id, scope, op_date, amount_cents, label, dedupe_key,"
        " state, household_question, counted_month) values (%s, 'household', '2026-12-02', 37200,"
        " 'VIREMENT RECU', %s, 'to_tell', 'whose_transfer', '2026-12-01') returning id",
        (moi.foyer_id, uuid4().bytes * 2),
    ).fetchone()
    assert virement is not None
    return virement[0]


def _lien_de(fabrique: Fabrique, moi: Personne) -> UUID:
    """Un débit du perso de `moi` du montant de son virement, sans crédit qui le confirme."""
    lien = fabrique.admin.execute(
        "insert into public.budget_operation (household_id, scope, owner_person_id, op_date, amount_cents,"
        " label, dedupe_key, state, household_question, counted_month) values (%s, 'personal', %s,"
        " '2026-11-30', -69100, 'VIREMENT PERMANENT 0423', %s, 'to_tell', 'transfer_to_joint', '2026-11-01')"
        " returning id",
        (moi.foyer_id, moi.id, uuid4().bytes * 2),
    ).fetchone()
    assert lien is not None
    return lien[0]  # type: ignore[no-any-return]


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


def _cuisine_de(fabrique: Fabrique, moi: Personne) -> UUID:
    """La cuisine du foyer de `moi`, réglée par `moi` (version 1) avec un complément : rend le complément."""
    ligne = fabrique.admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
        " values (%s, 'Skyr', 95, 12, 'pot', 125) returning id",
        (moi.foyer_id,),
    ).fetchone()
    assert ligne is not None
    with connecte(DSN_API) as cx:
        en_tant_que(cx, moi.id)
        assert cx.execute("select etat from public.regle_le_complement(%s, 0)", (ligne[0],)).fetchone() == (
            "ok",
        )
        cx.commit()
    return UUID(str(ligne[0]))


def _oubli_de(fabrique: Fabrique, moi: Personne) -> UUID:
    """Un oubli que `moi` vient de faire : les rayons d'un second magasin de son foyer."""
    oubli = uuid4()
    halle = magasin(fabrique.admin, moi.foyer_id, "La halle", "Frais")
    with connecte(DSN_API) as connexion:
        en_tant_que(connexion, moi.id)
        connexion.execute("select public.retenu_oublie(%s, 'aisle_order', %s, false)", (oubli, halle))
        connexion.commit()
    return oubli


def _session_de_cuisine(fabrique: Fabrique, moi: Personne) -> UUID:
    """Une session de cuisine du foyer de `moi`, au menu, sans équipage."""
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, current_date)",
        (session, moi.foyer_id),
    )
    return session


def _recette_au_menu(fabrique: Fabrique, moi: Personne, session: UUID) -> UUID:
    """Une recette du foyer de `moi`, pour 4 parts, retenue pour 4 parts dans la session."""
    recette = fabrique.recette(moi.foyer_id)
    fabrique.admin.execute("update public.recipe set yield_servings = 4 where id = %s", (recette,))
    fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
        " values (%s, %s, 'Au menu', 4, 1)",
        (session, recette),
    )
    return recette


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


def _fini_de(fabrique: Fabrique, moi: Personne) -> UUID:
    """Un café du placard de `moi`, dit « Fini » à l'instant : annulable."""
    fin = uuid4()
    cafe = fabrique.admin.execute(
        "insert into public.stock_item (household_id, label, quantity, unit, location)"
        " values (%s, 'Café', 250, 'g', 'placard') returning id",
        (moi.foyer_id,),
    ).fetchone()
    assert cafe is not None
    fabrique.admin.execute(
        "insert into public.product_finish (id, household_id, person_id, product_id, product, created_at)"
        " select %s, s.household_id, %s, s.id, to_jsonb(s), public.maintenant()"
        " from public.stock_item s where s.id = %s",
        (fin, moi.id, cafe[0]),
    )
    fabrique.admin.execute("delete from public.stock_item where id = %s", (cafe[0],))
    return fin


@pytest.fixture
def monde(fabrique: Fabrique, popote_available: str) -> Iterator[Monde]:
    del popote_available  # Popote disponible (0322, 0323) : le dosage et l'accueil répondent en entier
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
    fil, bloc = fabrique.fil_et_son_bloc(moi)
    tour = fabrique.tour_fini(moi, fil, "un dîner léger")
    fait = fabrique.admin.execute(
        "insert into public.ia_fait (household_id, person_id, portee, categorie, valeur, revoir_le, cree_le,"
        " modifie_le) values (%s, %s, 'moi', 'materiel', 'four', now() + interval '6 months', now(), now())"
        " returning id",
        (moi.foyer_id, moi.id),
    ).fetchone()
    assert fait is not None
    cuisine = _session_de_cuisine(fabrique, moi)
    perso, suggestion = _perso_de(fabrique, moi)
    aliment_du_foyer = fabrique.admin.execute(
        "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
        " values (%s, 'Yaourt nature', 80, 8, 'pot', 100) returning id",
        (moi.foyer_id,),
    ).fetchone()
    assert aliment_du_foyer is not None
    saisie = uuid4()
    fabrique.admin.execute(
        "insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)"
        " values (%s, %s, %s, %s, 'dejeuner', 'addition', true, %s)",
        (saisie, moi.foyer_id, moi.id, datetime.now(PARIS).date(), bytes(32)),
    )
    ligne_de_repas = _ligne_de(fabrique, moi)
    a_jeter, jetee = (
        fabrique.admin.execute(
            "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
            " location, state, due_on) values (%s, 'Lasagnes', 340, 480, 31, 5, 40, 15, 'frigo', %s,"
            " private.jour_de_paris(now())) returning id, dish_id",
            (moi.foyer_id, etat),
        ).fetchone()
        for etat in ("decongelee", "jetee")
    )
    assert a_jeter is not None and jetee is not None
    jete = fabrique.admin.execute(
        "insert into public.portion_gesture (id, household_id, person_id, kind, contenu, created_at)"
        " values (gen_random_uuid(), %s, %s, 'discard', %s, now()) returning id",
        (moi.foyer_id, moi.id, bytes(32)),
    ).fetchone()
    assert jete is not None
    fabrique.admin.execute(
        "insert into public.portion_gesture_item (gesture_id, portion_id, before, version_after)"
        " select %s, p.id, jsonb_set(private.avant_des_parts(array[p.id]) -> p.id::text, '{state}',"
        " '\"decongelee\"'), p.version from public.portion p where p.id = %s",
        (jete[0], jetee[0]),
    )
    habitude = uuid4()
    fabrique.admin.execute(
        "insert into public.habit (id, household_id, person_id, name) values (%s, %s, %s, 'Mon yaourt')",
        (habitude, moi.foyer_id, moi.id),
    )
    fabrique.admin.execute(
        "insert into public.habit_item"
        " (habit_id, position, food_id, name, mode, unit_label, unit_g, usual_quantity) values"
        " (%s, 0, %s, 'Yaourt nature', 'unit', 'pot', 100, 2)",
        (habitude, aliment_du_foyer[0]),
    )
    part = fabrique.admin.execute(
        "insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
        " expires_at, cooked_on) values (%s, 'Chili', 340, 480, 31, 5, 40, 15, now() + interval '3 days', %s)"
        " returning dish_id, id",
        # cuite la veille, pour se manger sur un repas d'hier (`_ma_part_mangee_hier_soir`)
        (moi.foyer_id, _hier()),
    ).fetchone()
    assert part is not None
    dejeuner = datetime.now(PARIS).date() + timedelta(days=3)
    case = fabrique.admin.execute(
        "insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
        " values (%s, %s, %s, 'dejeuner', 'prevu') returning id",
        (moi.foyer_id, moi.id, dejeuner),
    ).fetchone()
    assert case is not None
    fabrique.admin.execute(
        "insert into public.meal_extra (household_id, meal_slot_id, label, planifie)"
        " values (%s, %s, 'Resto', true)",
        (moi.foyer_id, case[0]),
    )
    version_du_dejeuner = fabrique.admin.execute(
        "select version from public.meal_slot where id = %s", (case[0],)
    ).fetchone()
    assert version_du_dejeuner is not None
    prise = uuid4()
    fabrique.admin.execute(
        "insert into public.portion_taken_notice (id, household_id, owner_id, dish_id, day, meal, created_at)"
        " values (%s, %s, %s, %s, %s, 'diner', public.maintenant())",
        (prise, moi.foyer_id, moi.id, part[0], datetime.now(PARIS).date()),
    )
    geste = uuid4()
    fabrique.admin.execute(
        "insert into public.portion_gesture (id, household_id, person_id, kind, contenu, created_at)"
        " values (%s, %s, %s, 'discard', %s, public.maintenant())",
        (geste, moi.foyer_id, moi.id, hashlib.sha256(geste.bytes).digest()),
    )
    fabrique.admin.execute(
        "insert into public.person_setting (person_id, speak_replies) values (%s, true)", (moi.id,)
    )
    complement = _cuisine_de(fabrique, moi)
    fabrique.admin.execute(
        "insert into public.push_setting (person_id, world, enabled) values (%s, 'budget', false)", (moi.id,)
    )
    signalement = uuid4()
    fabrique.admin.execute(
        "insert into public.bug_report (id, person_id, text, screen, app_version, device_os, device_browser,"
        " state_at, created_at) values (%s, %s, 'Un souci.', 'reglages/aide', '1.4.2', 'autre', 'autre',"
        " now(), now())",
        (signalement, moi.id),
    )
    fabrique.admin.execute(
        "insert into public.bug_report_image (report_id, content_type, received_sha256, data)"
        " values (%s, 'image/png', %s, %s)",
        (signalement, hashlib.sha256(IMAGE).digest(), IMAGE),
    )
    ticket_lu = fabrique.admin.execute(
        "insert into public.receipt_draft (household_id, person_id, photo_fingerprint, content)"
        " values (%s, %s, %s, %s) returning id",
        (moi.foyer_id, moi.id, hashlib.sha256(uuid4().bytes).hexdigest(), Jsonb(TICKET_LU)),
    ).fetchone()
    assert ticket_lu is not None
    brouillon = uuid4()
    fabrique.admin.execute(
        "insert into public.recipe_draft (id, household_id, person_id, state, source_kind, content)"
        " values (%s, %s, %s, 'ready', 'text', '{}')",
        (brouillon, moi.foyer_id, moi.id),
    )
    aliment = fabrique.admin.execute(
        "insert into public.food (source, source_code, name) values ('ciqual', %s, 'Aliment de la matrice')"
        " returning id",
        (f"matrice-{uuid4().hex}",),
    ).fetchone()
    assert aliment is not None
    produit = fabrique.admin.execute(
        "insert into public.stock_item (household_id, label, quantity, unit, location)"
        " values (%s, 'Riz', 1, 'paquet', 'placard') returning id",
        (moi.foyer_id,),
    ).fetchone()
    assert produit is not None
    fin = _fini_de(fabrique, moi)
    ligne = "label:matrice"
    fabrique.admin.execute(
        "insert into public.shopping_line (household_id, line_key, label, detached)"
        " values (%s, %s, 'Matrice', true)",
        (moi.foyer_id, ligne),
    )
    fabrique.admin.execute(
        "insert into public.nutrition_target (user_profile_id, household_id, kcal, protein_g, fiber_g,"
        " carb_g, fat_g) values (%s, %s, %s, 160, 30, 250, 70)",
        (moi.id, moi.foyer_id, OBJECTIF_DE_MOI),
    )
    yield Monde(
        moi=moi,
        autre=fabrique.personne(fabrique.foyer()),
        a_viser=a_viser,
        invitation=lien[0],
        cle=fabrique.cle(moi.id),
        place=place,
        charge=charge,
        regle=regle,
        avance=_avance_de(fabrique, moi, place, charge),
        operation=_operation_de(fabrique, moi, charge),
        perso=perso,
        suggestion=suggestion,
        virement=_virement_de(fabrique, moi),
        lien=_lien_de(fabrique, moi),
        connexion=_banque_de(fabrique, moi),
        version_du_plan=version,
        abonnement=abonnement[0],
        fil=fil,
        tour=tour,
        bloc=bloc,
        fait=fait[0],
        complement=complement,
        magasin=magasin(fabrique.admin, moi.foyer_id, "Le marché", "Frais", "Épicerie"),
        oubli=_oubli_de(fabrique, moi),
        recette=fabrique.recette(moi.foyer_id),
        brouillon=brouillon,
        cuisine=cuisine,
        au_menu=_recette_au_menu(fabrique, moi, cuisine),
        calcul=_calcul_echoue_de(fabrique, cuisine),
        aliment_du_foyer=aliment_du_foyer[0],
        aliment=aliment[0],
        plat=part[0],
        part=part[1],
        dejeuner=dejeuner,
        version_du_dejeuner=version_du_dejeuner[0],
        geste=geste,
        saisie=saisie,
        ligne_de_repas=ligne_de_repas,
        a_jeter=a_jeter[0],
        plat_a_jeter=a_jeter[1],
        jete=jete[0],
        habitude=habitude,
        prise=prise,
        produit=produit[0],
        fin=fin,
        ligne=ligne,
        signalement=signalement,
        ticket_lu=ticket_lu[0],
        photo=fabrique.photo(moi.id, moi.foyer_id),
    )
    fabrique.admin.execute("delete from public.food where id = %s", (aliment[0],))


def _ligne_de(fabrique: Fabrique, moi: Personne) -> UUID:
    """Un ajout finalisé de `moi` au dîner d'avant-hier, d'une ligne libre de 100 g ; rend la ligne."""
    avant_hier = datetime.now(PARIS).date() - timedelta(days=2)
    saisie = uuid4()
    fabrique.admin.execute(
        "insert into public.meal_entry (id, household_id, person_id, day, meal, kind, finalisee, contenu)"
        " values (%s, %s, %s, %s, 'diner', 'addition', true, %s)",
        (saisie, moi.foyer_id, moi.id, avant_hier, bytes(32)),
    )
    ligne = fabrique.admin.execute(
        "with c as (insert into public.meal_slot (household_id, user_profile_id, day, meal, state)"
        " values (%s, %s, %s, 'diner', 'prevu') returning id)"
        " insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g)"
        " select %s, c.id, 'Pain', 100, 250, 8 from c returning id",
        (moi.foyer_id, moi.id, avant_hier, moi.foyer_id),
    ).fetchone()
    assert ligne is not None
    fabrique.admin.execute(
        "insert into public.meal_entry_line (entry_id, extra_id, item_index, amount, unit, unit_g)"
        " values (%s, %s, 0, 100, 'g', 1)",
        (saisie, ligne[0]),
    )
    return ligne[0]  # type: ignore[no-any-return]


def _cas(methode: str, chemin: str) -> Cas:
    cas = MATRICE.get((methode, chemin))
    assert cas is not None, f"{methode} {chemin} n'a pas de cas dans la matrice d'autorisation"
    return cas


@pytest.fixture
def stockage(fabrique: Fabrique, monde: Monde) -> FakeStorage:
    """Le stockage simulé, qui garde l'image de la recette de `moi` et sa photo de plat (`PHOTO`)."""
    chemin = f"{monde.moi.foyer_id}/{monde.recette}.png"
    with fabrique.admin.transaction():
        # La garde laisse écrire `image_path` à une personne du foyer, pas à l'administrateur des tests.
        fabrique.admin.execute("set local session_replication_role = replica")
        fabrique.admin.execute(
            "update public.recipe set image_path = %s where id = %s", (chemin, monde.recette)
        )
    photo = fabrique.admin.execute(
        "select bucket_id || '/' || name from storage.objects where id = %s", (monde.photo,)
    ).fetchone()
    assert photo is not None
    stockage = FakeStorage()
    stockage.objects[f"photos-des-plats/{chemin}"] = (IMAGE, "image/png")
    stockage.objects[photo[0]] = (PHOTO, "image/jpeg")
    return stockage


@pytest.fixture
def client(base: Base, monkeypatch: pytest.MonkeyPatch, stockage: FakeStorage) -> httpx.AsyncClient:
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
    # Ni réseau ni Auth ni service de push ni modèle : la matrice garde l'autorisation.
    app.state.auth_admin = AuthSansEffet()
    app.state.stock_recap_reader = LecteurDuRiz()
    app.state.storage = stockage.client(PROJET_LOCAL)
    app.state.stock_photo_reader = LecteurDuRizEnPhoto()
    app.state.client_push = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(201)), trust_env=False
    )
    app.state.recipe_inventor = InventeurInterdit()
    app.state.recipe_fixer = CorrecteurInterdit()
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
            content=cas.octets,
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
            content=cas.octets,
        )
        cas.chez_un_autre_foyer(monde, reponse)

    async def test_sans_foyer(
        self, client: httpx.AsyncClient, fabrique: Fabrique, monde: Monde, methode: str, chemin: str
    ) -> None:
        cas = _cas(methode, chemin)
        reponse = await client.request(
            methode,
            cas.chemin(monde),
            headers=cookie(fabrique.session(fabrique.compte())) | _entetes(methode, cas, monde),
            json=cas.corps(monde) if cas.corps else None,
            content=cas.octets,
        )
        assert str(monde.moi.id) not in reponse.text
        if (methode, chemin) in ROUTES_DE_COMPTE:
            assert reponse.status_code < 500, reponse.text
            probleme = reponse.headers.get("content-type", "").startswith("application/problem+json")
            assert not probleme or reponse.json()["code"] != "aucun_foyer"
        elif (methode, chemin) in COMME_A_UN_AUTRE_FOYER:
            cas.chez_un_autre_foyer(monde, reponse)
        else:
            assert reponse.status_code == 403, reponse.text
            assert reponse.json()["code"] == "aucun_foyer"

    async def test_sans_session(
        self, client: httpx.AsyncClient, monde: Monde, methode: str, chemin: str
    ) -> None:
        cas = _cas(methode, chemin)
        reponse = await client.request(
            methode,
            cas.chemin(monde),
            headers=_entetes(methode, cas, monde),
            json=cas.corps(monde) if cas.corps else None,
            content=cas.octets,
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
        assert (reponse.status_code, reponse.json()["code"]) == (503, "banque_non_configuree"), acteur
        assert "set-cookie" not in reponse.headers, acteur
    assert (await client.get("/api/v1/me", headers=sessions["mon foyer"])).status_code == 200
