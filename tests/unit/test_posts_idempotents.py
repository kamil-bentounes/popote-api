"""Spec § 3.5 : tout `POST`, `PATCH` ou `PUT` d'un connecté garde sa réponse, sauf une liste écrite ici."""

import pytest
from _commun import reglages
from _routes import routes_de_l_api
from fastapi import APIRouter, FastAPI

from popote_api.api import v1
from popote_api.main import create_app
from popote_api.security.idempotence import METHODES_A_CLE, RouteIdempotente, RouteIdempotenteSaufPut

# Les écritures de `/api/v1` qui n'ont pas besoin de clé, chacune avec sa raison. Une écriture PUBLIQUE n'a
# pas de personne, donc pas de clé d'idempotence, et rejouer sa réponse garderait un jeton en base.
LISTE_BLANCHE: dict[str, str] = {
    "/api/v1/sessions": "connexion par code : publique ; un succès ouvre une session, un échec se compte",
    "/api/v1/passkey-challenges": "défi de connexion par clé : public ; rejouer en crée un autre",
    "/api/v1/login-codes": "demande de code : publique ; rejouer garderait un identifiant de demande",
    "/api/v1/invitations/inspections": "inspection d'un lien : publique ; lecture sans effet, sans clé",
    "/api/v1/invitations/codes": "code d'un lien : public ; rejouer garderait un identifiant de demande",
    "/api/v1/invitations/acceptances": "acceptation d'un lien : publique ; le lien n'entre pas en base",
    "/api/v1/invitations/renewal-requests": "nouveau lien : public ; rejouer ne met aucun mail de plus",
    "/api/v1/me/reauthentication": "réauthentification : effet naturellement idempotent",
    "/api/v1/cooking-sessions/{id}/menu-proposals": "proposer un menu : la même demande garde le même menu"
    " sous la même empreinte ; garder la réponse tiendrait la transaction pendant la lecture de la phrase",
    "/api/v1/shopping-lines/{line_key}/replacement-proposals": "« Remplacer » : la proposition est gardée"
    " une heure, la même demande la rend ; garder la réponse tiendrait la transaction pendant le modèle",
    "/api/v1/me/household-departure": "quitter le foyer : le départ efface les réponses gardées (C6) ;"
    " rejouer rend 403 aucun_foyer",
    "/api/v1/me/reauthentication-codes": "demande de code : comptée et limitée par personne",
    "/api/v1/me/passkey-challenges": "défi de clé : à usage unique, 10 minutes ; rejouer en crée un autre",
    "/api/v1/me/bug-report-views": "point vert des signalements éteint : effet naturellement idempotent",
    "/api/v1/me/bug-reports/{id}/image": "image d'un signalement : 2 Mio qu'on ne garde pas deux fois ;"
    " l'empreinte des octets reçus fait l'idempotence",
    "/api/v1/budget/bank-authorizations/returns": "retour de banque : public ; la demande rejoue son issue",
    "/api/v1/threads/{id}/messages": "tour de l'assistant : un flux, sans corps connu d'avance ; le `turn_id`"
    " le rend idempotent en base (`ia_tour`)",
    "/api/v1/threads/{id}/blocks/{block_id}/validations": "validation d'un bloc : ses refus sont rendus, pas"
    " levés, pour garder ce que la base a constaté ; la version la rend idempotente (`ia_bloc.resultat`)",
    "/api/v1/threads/{id}/blocks/{block_id}/modifications": "correction d'un bloc : à la version vue, une"
    " seule fois ; rejouée, la version dépassée est refusée avec le bloc à jour",
    "/api/v1/assistant/voix": "voix de Popote : un flux, sans corps connu d'avance ; rejouée, elle redit la"
    " même réponse, que le plafond du jour du foyer borne",
    "/api/v1/budget/bank-readings": "« Actualiser » : l'`id` du client rejoue sa lecture ; garder la réponse"
    " tiendrait la transaction de la session pendant l'appel à la banque",
    "/api/v1/recipe-readings": "lire une recette : l'`id` du brouillon tiré par le client rejoue sa lecture ;"
    " garder la réponse tiendrait la transaction de la session pendant l'appel au modèle",
    "/api/v1/recipe-inventions": "inventer une recette : l'`id` du brouillon tiré par le client rejoue"
    " l'invention ; garder la réponse tiendrait la transaction de la session pendant l'appel au modèle",
    "/api/v1/recipe-drafts/{id}/adjustments": "ajuster une recette inventée : l'`id` de l'ajustement, tiré"
    " par le client, rejoue sa version ; garder la réponse tiendrait la transaction pendant l'appel"
    " au modèle",
    "/api/v1/assistant/etiquettes": "lecture d'une étiquette : elle n'écrit rien, et les mêmes photos"
    " relues sortent du cache sans modèle ; garder la réponse tiendrait la session pendant l'appel",
    "/api/v1/receipt-readings": "lecture d'un ticket : la même photo de la même personne rend le même"
    " brouillon (clé unique en base), sans modèle ni quota ; garder la réponse tiendrait la session pendant"
    " l'appel",
    "/api/v1/stock-recaps": "« Ranger » en une phrase : un récapitulatif sans écriture ; garder la réponse"
    " tiendrait la transaction de la session pendant la lecture du modèle",
    "/api/v1/stock-photo-recaps": "« Ranger » d'une photo : un récapitulatif sans écriture ; garder la"
    " réponse tiendrait la transaction de la session pendant la lecture du modèle",
    "/api/v1/cooking-sessions/{id}/hands-free": "écoute en mains libres : reprise toutes les 20 s, effet"
    " naturellement idempotent (prolonger le bail de l'appareil) ; garder chaque réponse n'apprendrait rien",
}
# Les `PUT` publiés avant que la clé ne les couvre : le front les envoie sans clé, les y obliger casserait
# l'appli en ligne. Liste fermée : un `PUT` neuf a sa clé.
PUT_SANS_CLE: dict[str, str] = {
    "PUT /api/v1/budget/seats/{seat_id}/income": "revenu d'une place : publié sans clé",
    "PUT /api/v1/budget/share": "règle de partage : publiée sans clé",
    "PUT /api/v1/budget/bank-connections/{id}/accounts": "comptes d'un accès : publiés sans clé",
    "PUT /api/v1/me/push-settings/{world}": "interrupteur push : le front l'envoie sans clé, sans `If-Match`",
    "PUT /api/v1/recipes/{id}/photo": "photo du plat : rejouer la garde de nouveau, sous un nom neuf",
}
PREFIXE = "/api/v1/"


def _a_une_cle(route: object, methode: str) -> bool:
    return isinstance(route, RouteIdempotente) and methode in route.methodes_a_cle


def ecritures_sans_cle(app: FastAPI) -> list[str]:
    return [
        ecriture
        for route in routes_de_l_api(app)
        if route.path.startswith(PREFIXE) and route.path not in LISTE_BLANCHE
        for methode in sorted(METHODES_A_CLE & set(route.methods or ()))
        if not _a_une_cle(route.original_route, methode)
        and (ecriture := f"{methode} {route.path}") not in PUT_SANS_CLE
    ]


def application_avec(monkeypatch: pytest.MonkeyPatch, sous_routeur: APIRouter) -> FastAPI:
    monkeypatch.setattr(v1, "SOUS_ROUTEURS", (sous_routeur,))
    return create_app(reglages("local"))


@pytest.mark.parametrize("env", ["local", "essai", "prod"])
def test_toute_ecriture_de_v1_garde_sa_reponse_hors_liste_blanche(env: str) -> None:
    assert ecritures_sans_cle(create_app(reglages(env))) == []


def test_le_garde_voit_un_post_de_v1_sans_route_idempotente(monkeypatch: pytest.MonkeyPatch) -> None:
    sous_routeur = APIRouter()

    @sous_routeur.post("/essai/oubli")
    async def oubli() -> None: ...

    @sous_routeur.patch("/essai/oubli-patch")
    async def oubli_patch() -> None: ...

    @sous_routeur.put("/essai/oubli-put")
    async def oubli_put() -> None: ...

    app = application_avec(monkeypatch, sous_routeur)
    assert ecritures_sans_cle(app) == [
        "POST /api/v1/essai/oubli",
        "PATCH /api/v1/essai/oubli-patch",
        "PUT /api/v1/essai/oubli-put",
    ]


def test_le_garde_voit_un_put_d_un_routeur_sauf_put_hors_de_la_liste(monkeypatch: pytest.MonkeyPatch) -> None:
    sous_routeur = APIRouter(route_class=RouteIdempotenteSaufPut)

    @sous_routeur.put("/essai/remplace")
    async def remplace() -> None: ...

    @sous_routeur.post("/essai/pose")
    async def pose() -> None: ...

    assert ecritures_sans_cle(application_avec(monkeypatch, sous_routeur)) == ["PUT /api/v1/essai/remplace"]


def test_le_garde_accepte_un_post_d_un_routeur_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    sous_routeur = APIRouter(route_class=RouteIdempotente)

    @sous_routeur.post("/essai/pose")
    async def pose() -> None: ...

    assert ecritures_sans_cle(application_avec(monkeypatch, sous_routeur)) == []


def test_le_garde_laisse_passer_les_lectures_et_les_suppressions(monkeypatch: pytest.MonkeyPatch) -> None:
    # Une lecture n'a pas d'effet ; un `DELETE` rejoué trouve la ressource partie : même état, pas de clé.
    # Un `PUT`, lui, a une clé (§ 3.5) : rejoué derrière `If-Match`, il ne rendrait pas la même réponse.
    sous_routeur = APIRouter()

    @sous_routeur.get("/essai/lit")
    async def lit() -> None: ...

    @sous_routeur.delete("/essai/efface")
    async def efface() -> None: ...

    assert ecritures_sans_cle(application_avec(monkeypatch, sous_routeur)) == []


def test_la_liste_blanche_ne_garde_que_des_routes_qui_existent() -> None:
    routes = [r for env in ("local", "prod") for r in routes_de_l_api(create_app(reglages(env)))]
    assert set(LISTE_BLANCHE) <= {r.path for r in routes}
    assert set(PUT_SANS_CLE) <= {f"{m} {r.path}" for r in routes for m in r.methods or ()}
