"""La fermeture de J+2 retire le job `rappels-par-mail` de l'ancienne appli (0126), et lui seul.

Le fichier attend dans `supabase/fermeture/` : la CI ne l'applique pas. Il est joué ici dans une transaction
annulée, sur la pile locale partagée.
"""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from _connexions import DSN_ADMIN

pytestmark = pytest.mark.integration

FERMETURE = Path(__file__).parents[2] / "supabase" / "fermeture" / "0850_retire_les_rappels_par_mail.sql"
RAPPELS = "rappels-par-mail"


@pytest.fixture
def admin() -> Iterator[psycopg.Connection]:
    with psycopg.connect(DSN_ADMIN, autocommit=True) as connexion:
        if connexion.execute("select 1 from pg_extension where extname = 'pg_cron'").fetchone() is None:
            pytest.skip("pg_cron absent : rien n'est planifié, rien n'est à retirer")
        with connexion.transaction(force_rollback=True):
            yield connexion


def jobs(admin: psycopg.Connection) -> set[str]:
    return {nom for (nom,) in admin.execute("select jobname from cron.job").fetchall()}


def test_la_fermeture_retire_les_rappels_et_garde_les_autres_jobs(admin: psycopg.Connection) -> None:
    admin.execute("select cron.schedule(%s, '5 * * * *', 'select public.appelle_les_rappels()')", (RAPPELS,))
    avant = jobs(admin)
    assert RAPPELS in avant

    admin.execute(FERMETURE.read_text(encoding="utf-8"))

    assert jobs(admin) == avant - {RAPPELS}


def test_la_fermeture_se_rejoue_sans_le_job(admin: psycopg.Connection) -> None:
    admin.execute("select cron.unschedule(jobid) from cron.job where jobname = %s", (RAPPELS,))
    avant = jobs(admin)

    admin.execute(FERMETURE.read_text(encoding="utf-8"))

    assert jobs(admin) == avant
