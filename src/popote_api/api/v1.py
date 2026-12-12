"""Le routeur `/api/v1` : fermé par défaut (spec § 3.10). Toute route montée ici exige une session.

Les routes sans session (connexion, invitation, réinitialisation : 0.4) se montent ailleurs, hors de ce
routeur, et s'écrivent dans la liste blanche de `tests/unit/test_routes_fermees.py`.
"""

from fastapi import APIRouter

from popote_api.api import (
    about,
    aliments,
    appareils,
    aujourdhui,
    budget_avances,
    budget_banque,
    budget_banque_choix,
    budget_etat,
    budget_lecture,
    budget_mise_en_place,
    budget_operations,
    budget_partage,
    budget_perso,
    budget_propositions,
    budget_regles,
    budget_suggestions,
    budget_virements,
    choses,
    cles,
    cooking_sessions,
    export,
    food_references,
    foyer,
    frigo,
    habitudes,
    household_learning,
    invitations_hote,
    moi,
    placement,
    plats,
    preferences,
    push_abonnements,
    push_reglages,
    reauthentification,
    recipes,
    repas,
    repas_semaine,
    retention,
    semaine,
)
from popote_api.security.session import COOKIE_DU_CONTRAT, EXIGE_UNE_PERSONNE, REPONSES_DE_SESSION

# Les routes de chaque domaine, ajoutées au fil des étapes ; lue à la construction de l'application.
SOUS_ROUTEURS: tuple[APIRouter, ...] = (
    moi.router,
    moi.routeur_du_prenom,
    aujourdhui.router,
    repas.router,
    repas.routeur_des_membres,
    semaine.router,
    frigo.router,
    plats.router,
    placement.router,
    repas_semaine.router,
    choses.router,
    aliments.router,
    aliments.routeur_de_l_apprentissage,
    habitudes.router,
    habitudes.routeur_de_l_enregistrement,
    foyer.router,
    foyer.routeur_du_depart,
    appareils.router,
    preferences.router,
    preferences.writing_router,
    export.router,
    retention.router,
    about.router,
    push_abonnements.routeur_de_la_configuration,
    push_abonnements.routeur_de_l_abonnement,
    push_abonnements.router,
    push_reglages.router,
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
    budget_perso.router,
    budget_suggestions.router,
    budget_propositions.router,
    budget_virements.router,
    budget_avances.router,
    budget_regles.router,
    recipes.router,
    cooking_sessions.router,
    cooking_sessions.reading_router,
    household_learning.router,
    cles.routeur_des_defis,
    cles.routeur_des_cles,
    cles.routeur_de_gestion,
    food_references.router,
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
