"""Les routes qui répondent sans session (spec § 3.10), chacune avec sa raison.

Une route ajoutée ici se justifie en relecture. `tests/unit/test_routes_fermees.py` lit cette liste : toute
autre route de l'application exige `personne_connectee`. `main.ROUTES_PUBLIQUES` la reprend.
"""

from typing import Final

CONNEXION: Final = "/api/v1/sessions"
CODES_DE_CONNEXION: Final = "/api/v1/login-codes"
DEFIS_DE_CONNEXION: Final = "/api/v1/passkey-challenges"
INSPECTION: Final = "/api/v1/invitations/inspections"
ACCEPTATION: Final = "/api/v1/invitations/acceptances"
CODES_D_INVITATION: Final = "/api/v1/invitations/codes"
RENOUVELLEMENT: Final = "/api/v1/invitations/renewal-requests"
RETOUR_DE_BANQUE: Final = "/api/v1/budget/bank-authorizations/returns"

ROUTES_PUBLIQUES: Final[dict[str, str]] = {
    "/api/healthz": "le processus répond, sans donnée",
    "/api/readyz": "la base répond, sans donnée ; sert au réveil quotidien du projet",
    CODES_DE_CONNEXION: "demander un code par mail : sans session ; limitée en base avant tout envoi, "
    "même réponse pour un compte connu et inconnu",
    DEFIS_DE_CONNEXION: "demander les options d'une connexion par clé d'accès : sans session ni nom "
    "d'utilisateur ; limitée par IP et par plafond de défis vivants",
    CONNEXION: "la connexion : sans session, par définition ; limitée en base avant tout bcrypt",
    INSPECTION: "lire un lien d'invitation : sans compte encore ; sans effet, limitée par IP",
    CODES_D_INVITATION: "demander le code d'un lien : sans compte encore ; le code part à l'adresse du lien, "
    "jamais à une adresse du client ; limitée par IP et par lien avant tout envoi",
    ACCEPTATION: "accepter un lien : crée le compte ; limitée par IP et par lien avant tout appel externe",
    RENOUVELLEMENT: "redemander un lien : sans compte encore ; même réponse pour tout jeton, au plus un "
    "mail à l'hôte par lien et par 24 heures ; limitée par IP et par jeton avant toute lecture",
    RETOUR_DE_BANQUE: "revenir de la banque : la personne peut revenir dans un autre navigateur, le `state` "
    "(secret de 256 bits, usage unique, 15 minutes) désigne la demande ; limitée par IP, aucun appel "
    "à la base ni à la banque pour un `state` mal formé, aucun à la banque pour un secret faux",
}
# Sous `/api/v1/`, tant qu'aucune session n'est validée, un `404`, `405` ou `422` se rend `401` (la route
# ne se révèle pas). Les routes publiques de `/api/v1/` rendent leurs propres refus.
PUBLIQUES_DE_V1: Final = frozenset(chemin for chemin in ROUTES_PUBLIQUES if chemin.startswith("/api/v1/"))
