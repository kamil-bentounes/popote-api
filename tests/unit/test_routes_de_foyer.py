"""Toute route de foyer prend `PersonneDuFoyer` (`403 aucun_foyer`) : la liste fermée des exceptions."""

import pytest
from _commun import reglages
from _routes import routes_de_l_api
from fastapi import APIRouter, FastAPI
from fastapi.dependencies.models import Dependant

from popote_api.api import v1
from popote_api.main import ROUTES_PUBLIQUES, create_app
from popote_api.security.session import membre_du_foyer

DE_SOI = "route de soi : sans profil, elle rend une fiche sans foyer (`GET`) ou efface le compte (`DELETE`)"
DE_COMPTE = "route de compte : une personne sans foyer ouvre des sessions, se réauthentifie et gère ses clés"
DU_BUDGET_OU_DES_INVITATIONS = "ses fonctions SQL disent `aucun_foyer` elles-mêmes (Budget, invitations)"
HORS_TRANSACTION = "route sans transaction de session : sa fonction SQL dit `aucun_foyer` elle-même"
DE_L_APPAREIL = "route de l'appareil : l'abonnement push suit la session, pas le foyer (0179 sans foyer)"
DES_PREFERENCES = "préférence de la personne ou de sa session : une personne partie la règle encore (0292)"
CE_QUE_JE_MANGE = "goûts et allergies de la personne : partie, elle règle encore et retire son accord (0350)"
DES_REGLAGES_PUSH = "réglage du compte : l'interrupteur push suit le compte Auth, pas le foyer (0180)"
DE_SES_DONNEES = "export de ses données : une personne partie y lit la copie faite à son départ"
DE_LA_CONFIGURATION = "lue de `llm-config.yaml`, la même pour tous : rien du foyer n'y entre"
DU_MENU_LU_PAR_LE_MODELE = "lit la phrase hors transaction : chacune des siennes dit `aucun_foyer` elle-même"
DES_ECRANS = "les écrans ouverts à la personne : sans foyer, elle a encore les siens (Mon compte)"
DE_L_ECRAN_DES_REGLAGES = "écran des réglages : sans foyer, une personne y lit ses notifications et son aide"
LE_MEME_POUR_TOUS = "ce que contient l'export : le registre est le même pour tous, avec ou sans foyer"
SANS_TRANSACTION = "attend un modèle hors de la session : dit `aucun_foyer` dans sa transaction courte"
DES_SIGNALEMENTS = "signalements de bug : privés à la personne, foyer ou pas (critère 38 : Léa partie)"
LA_MEME_POUR_TOUS = "réglages, données : le registre et À propos sont les mêmes pour tous, avec ou sans foyer"
SANS_TRANSACTION = "lit le modèle hors transaction : ses fonctions SQL disent `aucun_foyer` elles-mêmes"
DES_IMAGES = "appelle le stockage hors transaction : sa transaction courte dit `aucun_foyer`"

# Une route de foyer ne s'ajoute JAMAIS ici : elle prend `PersonneDuFoyer`.
# Chaque entrée dit pourquoi elle s'en passe.
SANS_FOYER: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/me"): DE_SOI,
    ("DELETE", "/api/v1/me"): DE_SOI,
    ("GET", "/api/v1/me/sessions"): DE_COMPTE,
    ("DELETE", "/api/v1/me/sessions/{id}"): DE_COMPTE,
    ("DELETE", "/api/v1/me/sessions"): DE_COMPTE,
    ("POST", "/api/v1/me/reauthentication-codes"): DE_COMPTE,
    ("POST", "/api/v1/me/reauthentication"): DE_COMPTE,
    ("POST", "/api/v1/me/passkey-challenges"): DE_COMPTE,
    ("POST", "/api/v1/me/passkeys"): DE_COMPTE,
    ("PATCH", "/api/v1/me/passkeys/{id}"): DE_COMPTE,
    ("GET", "/api/v1/me/passkeys"): DE_COMPTE,
    ("DELETE", "/api/v1/me/passkeys/{id}"): DE_COMPTE,
    ("GET", "/api/v1/me/export"): DE_SES_DONNEES,
    ("GET", "/api/v1/me/export/{section}"): DE_SES_DONNEES,
    ("GET", "/api/v1/me/export/photos/{id}"): DE_SES_DONNEES,
    ("GET", "/api/v1/me/data-contents"): LE_MEME_POUR_TOUS,
    ("GET", "/api/v1/me/data-retention"): LA_MEME_POUR_TOUS,
    ("GET", "/api/v1/about"): LA_MEME_POUR_TOUS,
    ("GET", "/api/v1/push-config"): DE_L_APPAREIL,
    ("POST", "/api/v1/me/push-subscriptions"): DE_L_APPAREIL,
    ("GET", "/api/v1/me/push-subscriptions"): DE_L_APPAREIL,
    ("DELETE", "/api/v1/me/push-subscriptions/{id}"): DE_L_APPAREIL,
    ("GET", "/api/v1/me/preferences"): DES_PREFERENCES,
    ("PUT", "/api/v1/me/preferences/{key}"): DES_PREFERENCES,
    ("PUT", "/api/v1/me/device-preferences/{key}"): DES_PREFERENCES,
    ("PUT", "/api/v1/me/food-preferences/{key}"): CE_QUE_JE_MANGE,
    ("PUT", "/api/v1/me/allergies"): CE_QUE_JE_MANGE,
    ("DELETE", "/api/v1/me/allergies"): CE_QUE_JE_MANGE,
    ("POST", "/api/v1/me/push-subscriptions/{id}/test-notifications"): DE_L_APPAREIL,
    ("GET", "/api/v1/me/push-settings"): DES_REGLAGES_PUSH,
    ("PUT", "/api/v1/me/push-settings/{world}"): DES_REGLAGES_PUSH,
    ("GET", "/api/v1/me/settings"): DE_L_ECRAN_DES_REGLAGES,
    ("POST", "/api/v1/cooking-sessions/{id}/menu-proposals"): DU_MENU_LU_PAR_LE_MODELE,
    ("GET", "/api/v1/me/notification-settings"): DES_REGLAGES_PUSH,
    ("GET", "/api/v1/me/push-subscriptions/{id}/deliveries"): DE_L_APPAREIL,
    ("POST", "/api/v1/me/bug-reports"): DES_SIGNALEMENTS,
    ("GET", "/api/v1/me/bug-reports"): DES_SIGNALEMENTS,
    ("GET", "/api/v1/me/bug-reports/{id}"): DES_SIGNALEMENTS,
    ("POST", "/api/v1/me/bug-reports/{id}/words"): DES_SIGNALEMENTS,
    ("PUT", "/api/v1/me/bug-reports/{id}/image"): DES_SIGNALEMENTS,
    ("GET", "/api/v1/me/bug-reports/{id}/image"): DES_SIGNALEMENTS,
    ("POST", "/api/v1/me/bug-report-views"): DES_SIGNALEMENTS,
    ("POST", "/api/v1/me/invitations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/me/invitations/{id}/deliveries"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/me/invitations/{id}/links"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/me/invitations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("DELETE", "/api/v1/me/invitations/{id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/me/budget"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/catalog"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/setup"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/seats"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PUT", "/api/v1/budget/seats/{seat_id}/income"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/charges"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/charges"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PATCH", "/api/v1/budget/charges/{id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("DELETE", "/api/v1/budget/charges/{id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/charges/{id}/moves"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PATCH", "/api/v1/budget/plan"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/acceptances"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/share-options"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PUT", "/api/v1/budget/share"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/plan-validations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/proposals/current"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/proposals/{proposition_id}/answers"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/proposals/{proposition_id}/withdrawals"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/proposals/{proposition_id}/acknowledgements"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/transfers/{virement_id}/declarations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/transfers/{virement_id}/retractions"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/transfers/{virement_id}/reminders"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PATCH", "/api/v1/budget/advances/{avance_id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/advances/{avance_id}/confirmations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/advances/{avance_id}/cancellations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/advances/{avance_id}/reimbursements"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/reviews/{month}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PUT", "/api/v1/budget/reviews/{month}/decision"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/reviews/{month}/validations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/leftovers/current"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/leftovers/{leftover_id}/proposals"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/settings"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/settings/leftover-rule-proposals"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/label-rules"): DU_BUDGET_OU_DES_INVITATIONS,
    ("DELETE", "/api/v1/budget/label-rules/{regle_id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/operations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/label-choices"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PATCH", "/api/v1/budget/operations/{id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/operations/{id}/transfer-attributions"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/operation-validations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/personal-accounts/{seat_id}/overview"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/personal-charge-suggestions"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/personal-charge-suggestions/{id}/validations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/personal-charge-suggestions/{id}/dismissals"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/operations/{id}/household-answers"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/operations/{id}/household-advances"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/operations/{id}/transfer-link-answers"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/bank-readings"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/bank-readings/{reading_id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/banks"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/budget/bank-authorizations"): DU_BUDGET_OU_DES_INVITATIONS,
    ("GET", "/api/v1/budget/bank-connections"): DU_BUDGET_OU_DES_INVITATIONS,
    ("PUT", "/api/v1/budget/bank-connections/{id}/accounts"): DU_BUDGET_OU_DES_INVITATIONS,
    ("DELETE", "/api/v1/budget/bank-connections/{id}"): DU_BUDGET_OU_DES_INVITATIONS,
    ("POST", "/api/v1/stock-recaps"): SANS_TRANSACTION,
    ("POST", "/api/v1/stock-photo-recaps"): SANS_TRANSACTION,
    ("GET", "/api/v1/assistant/services"): DE_LA_CONFIGURATION,
    ("GET", "/api/v1/me/popote-knows"): DE_LA_CONFIGURATION,
    ("GET", "/api/v1/assistant/ecrans"): DES_ECRANS,
    ("POST", "/api/v1/recipe-readings"): HORS_TRANSACTION,
    ("POST", "/api/v1/recipe-inventions"): HORS_TRANSACTION,
    ("POST", "/api/v1/recipe-drafts/{id}/adjustments"): HORS_TRANSACTION,
    ("POST", "/api/v1/assistant/etiquettes"): SANS_TRANSACTION,
    ("POST", "/api/v1/receipt-readings"): SANS_TRANSACTION,
    ("POST", "/api/v1/shopping-lines/{line_key}/replacement-proposals"): SANS_TRANSACTION,
    ("GET", "/api/v1/images/{id}"): DES_IMAGES,
    ("PUT", "/api/v1/recipes/{id}/photo"): DES_IMAGES,
}


def dependances(dependant: Dependant) -> set[object]:
    appels: set[object] = set()
    for dependance in dependant.dependencies:
        appels.add(dependance.call)
        appels |= dependances(dependance)
    return appels


def sans_la_dependance(app: FastAPI) -> set[tuple[str, str]]:
    return {
        (sorted(route.methods or [])[0], route.path)
        for route in routes_de_l_api(app)
        if route.path.startswith("/api/v1/")
        and route.path not in ROUTES_PUBLIQUES
        and membre_du_foyer not in dependances(route.dependant)
    }


def test_toute_route_de_foyer_prend_personne_du_foyer() -> None:
    assert sans_la_dependance(create_app(reglages("local"))) == set(SANS_FOYER)


def test_chaque_entree_de_la_liste_fermee_a_une_raison_et_une_route() -> None:
    assert all(raison.strip() for raison in SANS_FOYER.values())


def test_le_controle_attrape_une_route_de_foyer_sans_la_dependance(monkeypatch: pytest.MonkeyPatch) -> None:
    sous_routeur = APIRouter()

    @sous_routeur.get("/essai/foyer")
    async def oubli() -> dict[str, bool]:
        return {"ok": True}

    monkeypatch.setattr(v1, "SOUS_ROUTEURS", (sous_routeur,))
    assert sans_la_dependance(create_app(reglages("local"))) == {("GET", "/api/v1/essai/foyer")}
