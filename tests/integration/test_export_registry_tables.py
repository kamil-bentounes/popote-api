"""G20a (E-A2) : le registre de l'export classe chaque table de `public`, ni plus ni moins.

Une table neuve fait échouer ce test tant que sa migration ne l'a pas rangée dans `EXPORT_REGISTRY` (à la
personne, au foyer, ou une exception avec sa raison) ; une table retirée, tant que son classement reste.
"""

import pytest
from _fabrique import Fabrique

from popote_api.domain.export_registry import EXPORT_REGISTRY

pytestmark = pytest.mark.integration


def test_chaque_table_de_public_est_classee_et_chaque_table_classee_existe(fabrique: Fabrique) -> None:
    lignes = fabrique.admin.execute(
        """
        select n.nspname || '.' || c.relname
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
         where c.relkind in ('r', 'p') and not c.relispartition
           and (n.nspname = 'public' or n.nspname || '.' || c.relname = any(%s))
        """,
        ([source for source in EXPORT_REGISTRY if not source.startswith("public.")],),
    ).fetchall()
    tables = {str(table) for (table,) in lignes}
    assert sorted(tables - EXPORT_REGISTRY.keys()) == [], "table à classer"
    assert sorted(EXPORT_REGISTRY.keys() - tables) == [], "classement d'une table disparue"
