"""La passe d'envoi contre la base locale : la vraie file (`0191`), un service de push simulé par `httpx`."""

import dataclasses
import json
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _abonne import Abonne
from _connexions import DSN_API, connecte
from _fabrique import Fabrique, Personne
from _vapid import paire_vapid
from py_vapid import Vapid02

from popote_api.infra.db import Base
from popote_api.infra.push_file import FilePush
from popote_api.push.passe import Bilan, Expediteur, vide_la_file

pytestmark = [pytest.mark.integration, pytest.mark.serie("vide la file des pushs de toute la base")]

type Reponse = Callable[[httpx.Request], Awaitable[httpx.Response]]


def abonne(fabrique: Fabrique, personne: Personne, navigateur: Abonne) -> tuple[UUID, str]:
    """Un abonnement aux vraies clés du navigateur, sur une session neuve : son identifiant et son adresse."""
    session = fabrique.session(personne.id)
    adresse = f"https://fcm.googleapis.com/fcm/send/{uuid4().hex}"
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne.id), "role": "authenticated"}),),
        )
        ligne = cx.execute(
            "select id from public.enregistre_mon_abonnement_push(%s, %s, %s, %s)",
            (adresse, navigateur.p256dh, navigateur.auth, session.id),
        ).fetchone()
        cx.commit()
    assert ligne is not None
    return UUID(str(ligne[0])), adresse


def met_en_file(fabrique: Fabrique, personne: Personne) -> UUID:
    fabrique.admin.execute(
        "select private.met_en_file_push('test', %s, null, now(), 300, null)", (personne.id,)
    )
    ligne = fabrique.admin.execute(
        "select id from public.push_outbox where person_id = %s order by created_at desc limit 1",
        (personne.id,),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def ligne_de_la_file(fabrique: Fabrique, identifiant: UUID) -> dict[str, Any] | None:
    curseur = fabrique.admin.execute(
        "select state, attempts, provider_status from public.push_outbox where id = %s", (identifiant,)
    )
    ligne = curseur.fetchone()
    noms = [colonne.name for colonne in curseur.description or []]
    return dict(zip(noms, ligne, strict=True)) if ligne else None


def abonnement_existe(fabrique: Fabrique, abonnement: UUID) -> bool:
    return (
        fabrique.admin.execute(
            "select 1 from public.push_subscription where id = %s", (abonnement,)
        ).fetchone()
        is not None
    )


async def vide(base: Base, repond: Reponse) -> Bilan:
    expediteur = Expediteur(
        vapid=Vapid02.from_raw(paire_vapid()[0].encode()),
        sujet="mailto:essai@notre-popote.test",
        origine="https://notre-popote.fr",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(repond), trust_env=False) as client:
        return await vide_la_file(FilePush(base), client, expediteur)


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


async def test_un_abonne_recoit_et_l_abonnement_disparu_de_l_autre_est_efface(
    base: Base, fabrique: Fabrique, sam: Personne, lea: Personne
) -> None:
    _, adresse_de_sam = abonne(fabrique, sam, Abonne())
    abonnement_de_lea, adresse_de_lea = abonne(fabrique, lea, Abonne())
    pour_sam, pour_lea = met_en_file(fabrique, sam), met_en_file(fabrique, lea)
    recues: Counter[str] = Counter()

    async def repond(requete: httpx.Request) -> httpx.Response:
        recues[str(requete.url)] += 1
        return httpx.Response(410 if str(requete.url) == adresse_de_lea else 201)

    bilan = await vide(base, repond)

    assert bilan == Bilan(sent=1, expired=1)
    assert recues == {adresse_de_sam: 1, adresse_de_lea: 1}
    assert ligne_de_la_file(fabrique, pour_sam) == {"state": "sent", "attempts": 1, "provider_status": 201}
    assert not abonnement_existe(fabrique, abonnement_de_lea)
    assert ligne_de_la_file(fabrique, pour_lea) is None


async def test_la_prise_est_validee_avant_l_appel_au_service(
    base: Base, fabrique: Fabrique, sam: Personne
) -> None:
    abonne(fabrique, sam, Abonne())
    identifiant = met_en_file(fabrique, sam)
    vue_pendant_l_envoi: list[dict[str, Any] | None] = []

    async def repond(_: httpx.Request) -> httpx.Response:
        # Une autre connexion : elle ne voit la prise que si sa transaction est déjà validée.
        vue_pendant_l_envoi.append(ligne_de_la_file(fabrique, identifiant))
        return httpx.Response(201)

    await vide(base, repond)

    assert vue_pendant_l_envoi == [{"state": "sending", "attempts": 1, "provider_status": None}]


async def test_une_ligne_dont_le_travailleur_est_mort_apres_l_envoi_est_reprise_et_renvoyee(
    base: Base, fabrique: Fabrique, sam: Personne
) -> None:
    _, adresse = abonne(fabrique, sam, Abonne())
    identifiant = met_en_file(fabrique, sam)
    # Le travailleur précédent l'a prise et envoyée, puis il est mort avant de la classer.
    [prise] = [ligne for ligne in await FilePush(base).prend(50) if ligne.id == identifiant]
    fabrique.admin.execute(
        "update public.push_outbox set claimed_until = now() - interval '1 second' where id = %s", (prise.id,)
    )
    recues: list[str] = []

    async def repond(requete: httpx.Request) -> httpx.Response:
        recues.append(str(requete.url))
        return httpx.Response(201)

    bilan = await vide(base, repond)

    # Au moins une fois : le second envoi est voulu, l'appareil a pu recevoir le premier.
    assert bilan.sent == 1
    assert recues == [adresse]
    assert ligne_de_la_file(fabrique, identifiant) == {"state": "sent", "attempts": 2, "provider_status": 201}


async def test_rendre_et_differer_passent_le_numero_de_la_prise(
    base: Base, fabrique: Fabrique, sam: Personne
) -> None:
    abonne(fabrique, sam, Abonne())
    identifiant = met_en_file(fabrique, sam)
    file = FilePush(base)

    [prise] = [ligne for ligne in await file.prend(50) if ligne.id == identifiant]
    assert await file.rend(prise)
    assert ligne_de_la_file(fabrique, identifiant) == {
        "state": "queued",
        "attempts": 0,
        "provider_status": None,
    }

    [reprise] = [ligne for ligne in await file.prend(50) if ligne.id == identifiant]
    assert await file.differe(reprise, datetime.now(UTC) + timedelta(hours=1))
    assert not await file.rend(reprise)  # plus prise : rien à rendre
    assert ligne_de_la_file(fabrique, identifiant) == {
        "state": "queued",
        "attempts": 0,
        "provider_status": None,
    }


async def test_le_retard_compte_les_lignes_echues(base: Base, fabrique: Fabrique, sam: Personne) -> None:
    abonne(fabrique, sam, Abonne())
    identifiant = met_en_file(fabrique, sam)
    fabrique.admin.execute(
        "update public.push_outbox set next_attempt_at = now() - interval '10 minutes' where id = %s",
        (identifiant,),
    )

    retard = await FilePush(base).retard()

    assert retard.due >= 1
    assert retard.overdue >= 1


async def test_la_condition_d_une_ligne_est_lue_dans_la_base(
    base: Base, fabrique: Fabrique, sam: Personne
) -> None:
    abonne(fabrique, sam, Abonne())
    identifiant = met_en_file(fabrique, sam)
    [prise] = [ligne for ligne in await FilePush(base).prend(50) if ligne.id == identifiant]

    # L'essai ne déclare aucune condition : vraie ; une ligne disparue (effacée, purgée) : fausse.
    assert await FilePush(base).condition_vraie(prise) is True
    assert await FilePush(base).condition_vraie(dataclasses.replace(prise, id=uuid4())) is False


async def test_les_parametres_d_une_ligne_sont_lus_dans_la_base(
    base: Base, fabrique: Fabrique, sam: Personne
) -> None:
    abonne(fabrique, sam, Abonne())
    identifiant = met_en_file(fabrique, sam)
    [prise] = [ligne for ligne in await FilePush(base).prend(50) if ligne.id == identifiant]

    # L'essai n'a pas de fonction de paramètres : un objet vide ; une ligne disparue (`null`) : vide aussi.
    assert await FilePush(base).parametres(prise) == {}
    assert await FilePush(base).parametres(dataclasses.replace(prise, id=uuid4())) == {}
