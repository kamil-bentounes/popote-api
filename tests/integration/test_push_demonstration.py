"""`POST /internal/push/budget-demonstration` contre la base locale : les neuf du Budget, une fois chacune.

Le faux déclencheur de l'essai (Budget cœur C14) : chacune part avec son vrai texte et son vrai écran, sans
que sa condition soit vraie ; une ligne que la route n'a pas classée n'est jamais renvoyée par la passe.
"""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from _abonne import Abonne
from _client import application_de_test, client_de
from _fabrique import Fabrique, Personne
from _vapid import paire_vapid
from fastapi import FastAPI
from py_vapid import Vapid02
from test_push_passe_en_base import abonne

from popote_api.infra.db import Base
from popote_api.infra.push_file import FilePush
from popote_api.push.demonstration import PRENOM_DE_DEMONSTRATION, envoie_la_demonstration
from popote_api.push.passe import Bilan, Expediteur, vide_la_file
from popote_api.push.types import DEFINITIONS
from popote_api.security import signature

pytestmark = pytest.mark.integration

ROUTE = "/internal/push/budget-demonstration"
SECRET = "i" * 32
PRIVEE, PUBLIQUE = paire_vapid()
ORIGINE = "http://localhost:5173"
CONFIGURE: dict[str, object] = {
    "internal_secret": SECRET,
    "vapid_private_key": PRIVEE,
    "vapid_public_key": PUBLIQUE,
    "vapid_subject": "mailto:essai@notre-popote.test",
    "public_base_url": ORIGINE,
}
# Hors des heures calmes, pour que la passe aille jusqu'à relire la condition.
MIDI_A_PARIS = datetime(2026, 12, 14, 11, tzinfo=UTC)
EXPEDITEUR = Expediteur(
    vapid=Vapid02.from_raw(PRIVEE.encode()), sujet="mailto:essai@notre-popote.test", origine=ORIGINE
)
DU_BUDGET = [definition for definition in DEFINITIONS.values() if definition.sujet_des_envois == "budget"]


class ServiceDePush:
    """Le service de push simulé : `201` sauf pour les adresses de `statuts` ; il garde chaque corps."""

    def __init__(self) -> None:
        self.statuts: dict[str, int] = {}
        self.recues: list[tuple[str, bytes]] = []

    async def __call__(self, requete: httpx.Request) -> httpx.Response:
        adresse = str(requete.url)
        self.recues.append((adresse, requete.content))
        return httpx.Response(self.statuts.get(adresse, 201))


@pytest.fixture
def service() -> ServiceDePush:
    return ServiceDePush()


@pytest.fixture
async def application(
    base: Base, monkeypatch: pytest.MonkeyPatch, service: ServiceDePush
) -> AsyncIterator[FastAPI]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(service), trust_env=False) as client:
        app = application_de_test(base, monkeypatch, **CONFIGURE)
        app.state.client_push = client
        yield app


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def corps_de(personne: UUID, demonstration: UUID) -> bytes:
    return json.dumps({"person_id": str(personne), "demonstration_id": str(demonstration)}).encode()


async def appel(app: FastAPI, corps: bytes, *, signe: bool = True) -> httpx.Response:
    en_tetes = {"Content-Type": "application/json"}
    if signe:
        valeur = signature.signe(SECRET.encode(), "POST", ROUTE.encode(), corps, int(time.time()))
        en_tetes[signature.EN_TETE] = valeur
    async with client_de(app) as client:
        return await client.post(ROUTE, headers=en_tetes, content=corps)


def lignes_de(fabrique: Fabrique, personne: Personne) -> list[tuple[str, str, str]]:
    curseur = fabrique.admin.execute(
        "select kind, state, dedupe_key from public.push_outbox where person_id = %s order by kind",
        (personne.id,),
    )
    return [(str(kind), str(state), str(cle)) for kind, state, cle in curseur.fetchall()]


class TestLaDemonstration:
    async def test_les_neuf_partent_avec_leur_vrai_texte_et_leur_ecran(
        self, application: FastAPI, service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        navigateur = Abonne()
        _, adresse = abonne(fabrique, sam, navigateur)
        demonstration = uuid.uuid4()

        reponse = await appel(application, corps_de(sam.id, demonstration))

        assert reponse.status_code == 200
        assert reponse.json() == {"taken": 9, "sent": 9, "retrying": 0, "expired": 0, "refused": 0}
        recus = {
            (notification["body"], notification["navigate"])
            for notification in (
                json.loads(navigateur.dechiffre(corps))["notification"] for _, corps in service.recues
            )
        }
        assert {adresse_vue for adresse_vue, _ in service.recues} == {adresse}
        assert recus == {
            (definition.texte.format(prenom=PRENOM_DE_DEMONSTRATION), f"{ORIGINE}{definition.chemin}")
            for definition in DU_BUDGET
            if isinstance(definition.texte, str)
        }
        assert len(recus) == len(DU_BUDGET) == 9
        cle = f"demonstration:{demonstration}"
        assert lignes_de(fabrique, sam) == sorted((d.type.value, "sent", cle) for d in DU_BUDGET)

    async def test_un_rejeu_de_la_meme_demonstration_ne_renvoie_rien(
        self, application: FastAPI, service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())
        corps = corps_de(sam.id, uuid.uuid4())

        await appel(application, corps)
        rejeu = await appel(application, corps)

        assert rejeu.json() == {"taken": 0, "sent": 0, "retrying": 0, "expired": 0, "refused": 0}
        assert len(service.recues) == 9

    async def test_chaque_appareil_en_service_et_seulement_eux(
        self, application: FastAPI, service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        _, telephone = abonne(fabrique, sam, Abonne())
        _, ordinateur = abonne(fabrique, sam, Abonne())
        _, expire = abonne(fabrique, sam, Abonne())
        fabrique.admin.execute(
            "update public.login_session set expires_at = now() - interval '1 second' where id = "
            "(select session_id from public.push_subscription where endpoint = %s)",
            (expire,),
        )
        _, d_un_autre = abonne(fabrique, fabrique.personne(fabrique.foyer()), Abonne())
        service.statuts[ordinateur] = 410

        reponse = await appel(application, corps_de(sam.id, uuid.uuid4()))

        assert reponse.json() == {"taken": 18, "sent": 9, "retrying": 0, "expired": 1, "refused": 0}
        assert {adresse for adresse, _ in service.recues} == {telephone, ordinateur}
        assert d_un_autre not in {adresse for adresse, _ in service.recues}

    async def test_sans_signature_404_et_rien_ne_part(
        self, application: FastAPI, service: ServiceDePush, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam, Abonne())

        reponse = await appel(application, corps_de(sam.id, uuid.uuid4()), signe=False)

        assert reponse.status_code == 404
        assert service.recues == []
        assert lignes_de(fabrique, sam) == []

    async def test_une_ligne_que_la_route_n_a_pas_classee_n_est_jamais_envoyee_par_la_passe(
        self, service: ServiceDePush, fabrique: Fabrique, sam: Personne, base: Base
    ) -> None:
        abonne(fabrique, sam, Abonne())
        fabrique.admin.execute(
            "select * from public.prend_la_demonstration_budget(%s, %s)", (sam.id, uuid.uuid4())
        )
        # Le processus est tombé avant de classer : la prise de deux minutes est passée.
        fabrique.admin.execute(
            "update public.push_outbox set claimed_until = now() - interval '1 second' where person_id = %s",
            (sam.id,),
        )

        async with httpx.AsyncClient(transport=httpx.MockTransport(service), trust_env=False) as client:
            bilan = await vide_la_file(FilePush(base), client, EXPEDITEUR, maintenant=lambda: MIDI_A_PARIS)

        assert bilan.dropped == 9 and bilan.sent == 0
        assert service.recues == []

    async def test_un_service_muet_rend_la_main_a_temps_et_les_lignes_restent_prises(
        self, fabrique: Fabrique, sam: Personne, base: Base
    ) -> None:
        abonne(fabrique, sam, Abonne())

        async def muet(_: httpx.Request) -> httpx.Response:
            await asyncio.sleep(60)
            return httpx.Response(201)

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(muet), trust_env=False) as client,
            asyncio.timeout(5),
        ):
            prises, bilan = await envoie_la_demonstration(
                FilePush(base), client, EXPEDITEUR, sam.id, uuid.uuid4(), delai_s=0.5
            )

        assert (prises, bilan) == (9, Bilan())
        assert {etat for _, etat, _ in lignes_de(fabrique, sam)} == {"sending"}

    def test_seul_popote_api_peut_la_prendre(self, fabrique: Fabrique) -> None:
        droits = fabrique.admin.execute(
            "select r.rolname from pg_catalog.pg_roles r where r.rolname in "
            "('anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal') and "
            "pg_catalog.has_function_privilege(r.rolname, "
            "'public.prend_la_demonstration_budget(uuid, uuid)', 'execute')"
        ).fetchall()

        assert droits == [("popote_api",)]


async def test_une_personne_sans_appareil_ne_prend_rien(
    application: FastAPI, service: ServiceDePush, fabrique: Fabrique, sam: Personne
) -> None:
    reponse = await appel(application, corps_de(sam.id, uuid.uuid4()))

    assert reponse.json() == {"taken": 0, "sent": 0, "retrying": 0, "expired": 0, "refused": 0}
    assert service.recues == []
