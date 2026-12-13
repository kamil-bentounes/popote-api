"""Généré par `scripts/genere_ecrans.py` depuis `ecrans.yaml` : ne pas modifier à la main."""

from enum import StrEnum


class ScreenId(StrEnum):
    ROOT = "/"
    SEMAINE = "/semaine"
    FRIGO = "/frigo"
    CUISINER = "/cuisiner"
    CUISINER_NOUVELLE = "/cuisiner/nouvelle"
    BUDGET = "/budget"
    BUDGET_OPERATIONS = "/budget/operations"
    BUDGET_POINT = "/budget/point"
    BUDGET_POSER = "/budget/poser"
    BUDGET_REGLAGES = "/budget/reglages"
    BUDGET_BANQUE = "/budget/banque"
    BUDGET_BANQUE_PERSO = "/budget/banque/perso"
    BUDGET_BANQUE_RENOUVELER = "/budget/banque/renouveler"
    BUDGET_BANQUE_REPRENDRE = "/budget/banque/reprendre"
    COMPTE = "/compte"
    COMPTE_SUPPRIMER = "/compte/supprimer"
    COMPTE_PARTIR = "/compte/partir"
    COMPTE_QUITTER = "/compte/quitter"
    FOYER = "/foyer"
    FOYER_RETIRER_ID = "/foyer/retirer/$id"
    REGLAGES_OBJECTIFS = "/reglages/objectifs"
    REGLAGES_NOTIFICATIONS = "/reglages/notifications"
    REGLAGES_AIDE_BUG = "/reglages/aide/bug"
