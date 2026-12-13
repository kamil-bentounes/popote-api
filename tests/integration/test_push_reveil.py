"""Le réveil de la file push par `pg_cron` (0192) : quand il appelle, signé comment, et l'état qu'il laisse.

Chaque test tient une transaction du propriétaire, figée sur un instantané puis annulée : la ligne échue, les
secrets du coffre et les requêtes de `pg_net` n'en sortent jamais. Le processus de `pg_net` ne lit que des
requêtes validées : rien ne part sur le réseau, et la file de `pg_net` dit exactement ce qui serait parti.
"""

import sys
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from _abonne import Abonne
from _connexions import DSN_ADMIN
from _fabrique import Fabrique, Personne
from test_push_passe_en_base import abonne

from popote_api.security import signature

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import signe_interne as outil

pytestmark = [pytest.mark.integration, pytest.mark.serie("vide la file des pushs et ses passes")]

type Connexion = psycopg.Connection[tuple[Any, ...]]

CHEMIN = "/internal/push/dispatch"
SECRET = "s" * 40
ADRESSE = "https://api.essai.test"
# Le superutilisateur local : seul à pouvoir retirer une extension le temps d'une transaction.
DSN_SUPERUTILISATEUR = "postgresql://supabase_admin:postgres@127.0.0.1:54322/postgres"


def transaction_annulee(dsn: str) -> Iterator[Connexion]:
    with psycopg.connect(dsn, prepare_threshold=None) as cx:
        cx.execute("set transaction isolation level repeatable read")
        # La pile locale est partagée : ce que d'autres y ont laissé ne compte pas ici.
        cx.execute("delete from public.push_outbox")
        cx.execute("delete from private.push_passe")
        try:
            yield cx
        finally:
            cx.rollback()


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    personne = fabrique.personne(fabrique.foyer())
    abonne(fabrique, personne, Abonne())
    return personne


@pytest.fixture
def base(sam: Personne) -> Iterator[Connexion]:
    """Ouverte après l'abonnement de Sam, validé : l'instantané le voit."""
    yield from transaction_annulee(DSN_ADMIN)


def pose_les_secrets(cx: Connexion, adresse: str = ADRESSE, secret: str = SECRET) -> None:
    cx.execute("select vault.create_secret(%s, 'popote_internal_base_url')", (adresse,))
    cx.execute("select vault.create_secret(%s, 'popote_internal_secret')", (secret,))


def echue(cx: Connexion, personne: Personne, depuis: timedelta = timedelta(seconds=1)) -> None:
    cx.execute(
        "select private.met_en_file_push('test', %s, null, now() - %s, 600, null)", (personne.id, depuis)
    )


def passee(
    cx: Connexion, statut: str, il_y_a: timedelta, reponse: int | None = None, *, sans_reponse: bool = False
) -> None:
    """Une passe du réveil, `il_y_a` ; `reponse` : le statut que `pg_net` a noté pour son appel."""
    requete = None
    if statut == "appelee":
        requete = cx.execute("select -nextval('net.http_request_queue_id_seq')").fetchone()[0]  # type: ignore[index]
        if not sans_reponse:
            cx.execute(
                "insert into net._http_response (id, status_code, timed_out) values (%s, %s, %s)",
                (requete, reponse, reponse is None),
            )
    cx.execute(
        "insert into private.push_passe (appelee_le, statut, requete_id) values (now() - %s, %s, %s)",
        (il_y_a, statut, requete),
    )


def reveille(cx: Connexion) -> None:
    cx.execute("select private.reveille_le_push()")


def passes(cx: Connexion) -> list[str]:
    return [ligne[0] for ligne in cx.execute("select statut from private.push_passe order by id").fetchall()]


def appels(cx: Connexion) -> list[dict[str, Any]]:
    """Les requêtes que `pg_net` enverrait, mises en file par cette transaction (les autres sont validées)."""
    curseur = cx.execute(
        "select q.url, q.headers, q.body, q.timeout_milliseconds from net.http_request_queue q "
        "join private.push_passe p on p.requete_id = q.id order by q.id"
    )
    noms = [colonne.name for colonne in curseur.description or []]
    return [dict(zip(noms, ligne, strict=True)) for ligne in curseur.fetchall()]


def etat(cx: Connexion) -> str:
    return cx.execute("select public.etat_du_reveil_push()").fetchone()[0]  # type: ignore[index]


class TestQuandIlAppelle:
    def test_rien_d_echu_aucun_appel_et_aucune_trace(self, base: Connexion, sam: Personne) -> None:
        pose_les_secrets(base)
        base.execute(
            "select private.met_en_file_push('test', %s, null, now() + interval '1 minute', 600, null)",
            (sam.id,),
        )

        reveille(base)

        assert passes(base) == []

    def test_une_ligne_echue_un_appel_signe_vers_la_route(self, base: Connexion, sam: Personne) -> None:
        pose_les_secrets(base)
        echue(base, sam)

        reveille(base)

        assert passes(base) == ["appelee"]
        (appel,) = appels(base)
        assert appel["url"] == ADRESSE + CHEMIN
        assert appel["timeout_milliseconds"] == 60_000
        assert appel["headers"]["Content-Type"] == "application/json"
        maintenant = base.execute("select extract(epoch from now())").fetchone()[0]  # type: ignore[index]
        en_tete = signature.lit_l_en_tete(appel["headers"][signature.EN_TETE], float(maintenant))
        signature.verifie((SECRET.encode(),), en_tete, "POST", CHEMIN.encode(), bytes(appel["body"]))

    def test_une_ligne_prise_par_un_processus_tue_est_echue(self, base: Connexion, sam: Personne) -> None:
        pose_les_secrets(base)
        echue(base, sam)
        base.execute(
            "update public.push_outbox set state = 'sending', claimed_until = now() + interval '1 minute'"
        )
        reveille(base)
        assert passes(base) == []

        base.execute("update public.push_outbox set claimed_until = now() - interval '1 second'")
        reveille(base)

        assert passes(base) == ["appelee"]

    def test_l_adresse_du_coffre_peut_finir_par_une_barre(self, base: Connexion, sam: Personne) -> None:
        pose_les_secrets(base, adresse=ADRESSE + "/")
        echue(base, sam)

        reveille(base)

        assert [appel["url"] for appel in appels(base)] == [ADRESSE + CHEMIN]

    @pytest.mark.parametrize(
        ("il_y_a_s", "appelle"),
        [pytest.param(30, False, id="30-s-plus-tot"), pytest.param(56, True, id="56-s-plus-tot")],
    )
    def test_pas_deux_appels_en_moins_de_55_secondes(
        self, base: Connexion, sam: Personne, il_y_a_s: int, appelle: bool
    ) -> None:
        pose_les_secrets(base)
        echue(base, sam)
        passee(base, "appelee", timedelta(seconds=il_y_a_s), 200)

        reveille(base)

        assert len(appels(base)) == int(appelle)

    @pytest.mark.parametrize(
        ("reponse", "il_y_a_min", "appelle"),
        [
            pytest.param(500, 4, False, id="500-il-y-a-4-min"),
            pytest.param(None, 4, False, id="delai-depasse-il-y-a-4-min"),
            pytest.param(500, 6, True, id="500-il-y-a-6-min"),
            pytest.param(200, 4, True, id="200-il-y-a-4-min"),
        ],
    )
    def test_apres_un_echec_il_attend_5_minutes(
        self, base: Connexion, sam: Personne, reponse: int | None, il_y_a_min: int, appelle: bool
    ) -> None:
        pose_les_secrets(base)
        echue(base, sam)
        passee(base, "appelee", timedelta(minutes=il_y_a_min), reponse)

        reveille(base)

        assert len(appels(base)) == int(appelle)

    def test_il_n_appelle_pas_tant_que_l_appel_precedent_est_en_cours(
        self, base: Connexion, sam: Personne
    ) -> None:
        pose_les_secrets(base)
        echue(base, sam)
        passee(base, "appelee", timedelta(minutes=2), sans_reponse=True)

        reveille(base)

        assert appels(base) == []

    @pytest.mark.parametrize(
        ("adresse", "secret"),
        [
            pytest.param(None, None, id="coffre-vide"),
            pytest.param(ADRESSE, None, id="sans-secret"),
            pytest.param(None, SECRET, id="sans-adresse"),
            pytest.param(" ", SECRET, id="adresse-blanche"),
        ],
    )
    def test_un_secret_absent_se_dit_sans_erreur(
        self, base: Connexion, sam: Personne, adresse: str | None, secret: str | None
    ) -> None:
        if adresse is not None:
            base.execute("select vault.create_secret(%s, 'popote_internal_base_url')", (adresse,))
        if secret is not None:
            base.execute("select vault.create_secret(%s, 'popote_internal_secret')", (secret,))
        echue(base, sam)

        reveille(base)

        assert passes(base) == ["sans_secret"]
        assert appels(base) == []

    def test_sans_pg_net_il_le_dit_sans_erreur(self, sam: Personne) -> None:
        for cx in transaction_annulee(DSN_SUPERUTILISATEUR):
            pose_les_secrets(cx)
            echue(cx, sam)
            cx.execute("alter schema net rename to net_retire")

            reveille(cx)

            assert passes(cx) == ["sans_extension"]


class TestLaSignature:
    """Les droits du signataire, du réveil et de la table sont déclarés dans `test_surface.py`."""

    def test_la_base_signe_comme_l_outil_d_exploitation(
        self, base: Connexion, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pose_les_secrets(base)
        corps = tmp_path / "corps.json"
        corps.write_text("{}")

        signee = base.execute("select private.signe_un_appel_interne(%s, '{}')", (CHEMIN,)).fetchone()[0]  # type: ignore[index]
        instant = int(signee.removeprefix("t=").split(",")[0])
        maintenant = base.execute("select extract(epoch from now())::bigint").fetchone()[0]  # type: ignore[index]
        code = outil.main(
            ["POST", CHEMIN, "--corps", str(corps)], {"POPOTE_INTERNAL_SECRET": SECRET}, instant
        )

        assert code == 0
        assert instant == maintenant
        assert signee == capsys.readouterr().out.strip()


class TestLEtat:
    def test_rien_d_echu_c_est_le_repos_quoi_qu_il_se_soit_passe(self, base: Connexion) -> None:
        passee(base, "erreur", timedelta(minutes=1))

        assert etat(base) == "inactif_sans_travail"

    def test_du_travail_echu_et_aucune_passe(self, base: Connexion, sam: Personne) -> None:
        echue(base, sam)

        assert etat(base) == "jamais_appele"

    @pytest.mark.parametrize("statut", ["sans_secret", "sans_extension"])
    def test_un_secret_absent_avec_du_travail_echu(self, base: Connexion, sam: Personne, statut: str) -> None:
        echue(base, sam, timedelta(minutes=4))
        passee(base, statut, timedelta(seconds=10))

        assert etat(base) == "secret_absent"

    @pytest.mark.parametrize(
        ("statut", "reponse", "attendu"),
        [
            pytest.param("appelee", 200, "ok", id="200"),
            pytest.param("appelee", 500, "appel_echoue", id="500"),
            pytest.param("appelee", None, "appel_echoue", id="delai-depasse"),
            pytest.param("erreur", None, "appel_echoue", id="erreur"),
        ],
    )
    def test_le_dernier_appel_dit_l_etat(
        self, base: Connexion, sam: Personne, statut: str, reponse: int | None, attendu: str
    ) -> None:
        echue(base, sam)
        passee(base, statut, timedelta(seconds=10), reponse)

        assert etat(base) == attendu

    @pytest.mark.parametrize(
        ("il_y_a", "attendu"),
        [
            pytest.param(timedelta(seconds=90), "ok", id="en-cours"),
            pytest.param(timedelta(minutes=3), "appel_echoue", id="sans-reponse"),
        ],
    )
    def test_un_appel_sans_reponse(
        self, base: Connexion, sam: Personne, il_y_a: timedelta, attendu: str
    ) -> None:
        echue(base, sam)
        passee(base, "appelee", il_y_a, sans_reponse=True)

        assert etat(base) == attendu

    @pytest.mark.parametrize(
        ("echue_depuis", "attendu"),
        [
            pytest.param(timedelta(seconds=30), "ok", id="echue-depuis-30-s"),
            pytest.param(timedelta(minutes=4), "jamais_appele", id="echue-depuis-4-min"),
        ],
    )
    def test_un_reveil_qui_s_est_arrete_apres_un_succes(
        self, base: Connexion, sam: Personne, echue_depuis: timedelta, attendu: str
    ) -> None:
        passee(base, "appelee", timedelta(minutes=10), 200)
        echue(base, sam, echue_depuis)

        assert etat(base) == attendu


class TestLaPurge:
    def test_elle_garde_30_jours_de_passes(self, base: Connexion) -> None:
        passee(base, "sans_secret", timedelta(days=31))
        passee(base, "erreur", timedelta(days=29))

        base.execute("select private.purge_push_outbox()")

        assert passes(base) == ["erreur"]
