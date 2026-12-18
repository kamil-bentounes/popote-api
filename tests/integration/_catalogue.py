"""Le catalogue des recettes, commun à toute la base, entre les tests qui y posent une recette et ceux qui
proposent un menu.

Un foyer de test qui ne veut que ses recettes au menu dit « Plus jamais » au catalogue ; une recette
planifiable qu'un test voisin y pose ensuite entrerait quand même dans ses menus. Un verrou consultatif les
sépare, pris sur la connexion d'administration du test : partagé tant qu'un foyer tient le catalogue à
l'écart (les menus se proposent en parallèle), exclusif tant qu'une recette posée au catalogue y reste."""

from typing import Any

import psycopg

_KEY = "popote-tests-catalogue-des-recettes"


class CatalogueLock:
    """Pris une fois au premier `hold`, rendu par `release` ; la connexion fermée le rend aussi."""

    def __init__(self, admin: psycopg.Connection[Any], *, shared: bool) -> None:
        self._admin = admin
        self._lock, self._unlock = (
            ("select pg_advisory_lock_shared(hashtext(%s))", "select pg_advisory_unlock_shared(hashtext(%s))")
            if shared
            else ("select pg_advisory_lock(hashtext(%s))", "select pg_advisory_unlock(hashtext(%s))")
        )
        self._held = False

    def hold(self) -> None:
        if not self._held:
            self._admin.execute(self._lock, (_KEY,))
            self._held = True

    def release(self) -> None:
        if self._held:
            self._admin.execute(self._unlock, (_KEY,))
            self._held = False
