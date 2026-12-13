"""Le routeur `/api/v1` : fermé par défaut (spec § 3.10). Toute route montée ici exige une session.

Les routes sans session (connexion, invitation, réinitialisation : 0.4) se montent ailleurs, hors de ce
routeur, et s'écrivent dans la liste blanche de `tests/unit/test_routes_fermees.py`.
"""

from fastapi import APIRouter

from popote_api.api import (
    appareils,
    budget_banque,
    budget_banque_choix,
    budget_etat,
    budget_lecture,
    budget_mise_en_place,
    budget_operations,
    budget_partage,
    budget_propositions,
    budget_regles,
    budget_virements,
    cles,
    dressing,
    foyer,
    invitations_hote,
    kitchen,
    kitchen_crew,
    kitchen_end,
    kitchen_problems,
    kitchen_stop,
    menu,
    moi,
    plans,
    push_abonnements,
    rangement,
    reauthentification,
    recipes,
)
from popote_api.security.session import COOKIE_DU_CONTRAT, EXIGE_UNE_PERSONNE, REPONSES_DE_SESSION

# Les routes de chaque domaine, ajoutées au fil des étapes ; lue à la construction de l'application.
SOUS_ROUTEURS: tuple[APIRouter, ...] = (
    moi.router,
    foyer.router,
    foyer.routeur_du_depart,
    appareils.router,
    push_abonnements.routeur_de_la_configuration,
    push_abonnements.routeur_de_l_abonnement,
    push_abonnements.router,
    reauthentification.routeur_des_codes,
    reauthentification.routeur_de_la_preuve,
    invitations_hote.routeur_de_creation,
    invitations_hote.routeur_des_renvois,
    invitations_hote.routeur_des_liens,
    invitations_hote.router,
    budget_banque.router,
    budget_banque_choix.router,
    budget_etat.router,
    budget_lecture.router,
    budget_mise_en_place.router,
    budget_operations.router,
    budget_partage.router,
    budget_propositions.router,
    budget_virements.router,
    budget_regles.router,
    recipes.router,
    menu.router,
    plans.router,
    plans.requests_router,
    kitchen.router,
    kitchen.gestures_router,
    kitchen_crew.router,
    kitchen_problems.router,
    kitchen_end.router,
    kitchen_stop.router,
    kitchen_stop.stops_router,
    dressing.router,
    dressing.weighings_router,
    rangement.router,
    rangement.storages_router,
    cles.routeur_des_defis,
    cles.routeur_des_cles,
    cles.routeur_de_gestion,
)


def cree_routeur() -> APIRouter:
    routeur = APIRouter(
        prefix="/api/v1",
        dependencies=[EXIGE_UNE_PERSONNE, COOKIE_DU_CONTRAT],
        responses=REPONSES_DE_SESSION,
    )
    for sous_routeur in SOUS_ROUTEURS:
        routeur.include_router(sous_routeur)
    return routeur
