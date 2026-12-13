"""0.4ter F1b : vider la file d'envoi (`vide_la_file`) contre la base locale, avec une boîte de test."""

import asyncio
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique, Personne

from popote_api.infra.db import Base
from popote_api.infra.file_d_envoi import BilanDeLaFile, vide_la_file
from popote_api.infra.mails import BoiteDeTest, MessageRetrait

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("une passe de la file prend les mails de tous les tests"),
]

PRENOM = "Prénom-Secret"


class BoiteAvecIdentifiant(BoiteDeTest):
    async def envoie_le_retrait(self, message: MessageRetrait) -> str | None:
        await super().envoie_le_retrait(message)
        return "tem-42"


@pytest.fixture
def destinataire(fabrique: Fabrique) -> Iterator[Personne]:
    personne = fabrique.personne(fabrique.foyer())
    yield personne
    fabrique.admin.execute("delete from public.mail_outbox where person_id = %s", (personne.id,))
    fabrique.admin.execute("delete from public.security_event where person_id = %s", (personne.id,))


def en_file(
    fabrique: Fabrique, destinataire: Personne, params: dict[str, str], kind: str = "retrait"
) -> UUID:
    ligne = fabrique.admin.execute(
        "select private.met_en_file(%s, %s, %s, %s::jsonb, %s, now() + interval '7 days')",
        (kind, destinataire.id, [], json.dumps(params), uuid4().hex),
    ).fetchone()
    assert ligne is not None
    return UUID(str(ligne[0]))


def etat(fabrique: Fabrique, ligne: UUID) -> tuple[object, ...]:
    resultat = fabrique.admin.execute(
        "select state, attempts, provider_id, params, next_attempt_at - now()"
        " from public.mail_outbox where id = %s",
        (ligne,),
    ).fetchone()
    assert resultat is not None
    return resultat


async def test_un_mail_en_file_part_avec_l_adresse_lue_chez_auth_et_la_ligne_est_confirmee(
    fabrique: Fabrique, destinataire: Personne, base: Base
) -> None:
    ligne = en_file(fabrique, destinataire, {"prenom_reste": PRENOM})
    boite = BoiteAvecIdentifiant()
    assert await vide_la_file(base, boite) == BilanDeLaFile(1, 0, 0)
    (message,) = boite.retraits
    assert message.prenom_reste == PRENOM
    row = fabrique.admin.execute("select email from auth.users where id = %s", (destinataire.id,)).fetchone()
    assert row is not None and message.destinataire == row[0]
    assert etat(fabrique, ligne)[:4] == ("sent", 1, "tem-42", {})


async def test_les_quatre_genres_partent_chacun_par_sa_methode(
    fabrique: Fabrique, destinataire: Personne, base: Base
) -> None:
    en_file(fabrique, destinataire, {"prenom_demandeur": "Léa"}, "demande_de_lien")
    en_file(fabrique, destinataire, {"prenom_reste": "Sam"}, "retrait")
    en_file(fabrique, destinataire, {"prenom_parti": "Léa"}, "depart_de_l_autre")
    en_file(fabrique, destinataire, {"efface_le": "2027-01-01T04:11:00+00:00"}, "rappel_d_effacement")
    boite = BoiteDeTest()
    assert await vide_la_file(base, boite) == BilanDeLaFile(4, 0, 0)
    assert (len(boite.demandes_de_lien), len(boite.retraits), len(boite.departs), len(boite.rappels)) == (
        1,
        1,
        1,
        1,
    )
    assert boite.rappels[0].efface_le == datetime(2027, 1, 1, 4, 11, tzinfo=UTC)


async def test_un_envoi_en_panne_remet_la_ligne_en_file_pour_une_minute_plus_tard(
    fabrique: Fabrique, destinataire: Personne, base: Base
) -> None:
    ligne = en_file(fabrique, destinataire, {"prenom_reste": "Sam"})
    boite = BoiteDeTest(en_panne=True)
    assert await vide_la_file(base, boite) == BilanDeLaFile(0, 1, 0)
    statut, tentatives, _, params, attente = etat(fabrique, ligne)
    assert (statut, tentatives, params) == ("queued", 1, {"prenom_reste": "Sam"})
    assert isinstance(attente, timedelta) and timedelta(seconds=30) < attente <= timedelta(minutes=1)
    assert await vide_la_file(base, BoiteDeTest()) == BilanDeLaFile(0, 0, 0)  # pas encore due


async def test_des_parametres_de_la_mauvaise_forme_sont_comptes_et_repris(
    fabrique: Fabrique, destinataire: Personne, base: Base
) -> None:
    ligne = en_file(fabrique, destinataire, {"efface_le": "pas une date"}, "rappel_d_effacement")
    boite = BoiteDeTest()
    assert await vide_la_file(base, boite) == BilanDeLaFile(0, 0, 1)
    assert boite.rappels == [] and etat(fabrique, ligne)[0] == "queued"


async def test_la_prise_est_bornee_et_les_indices_passent_en_tete(
    fabrique: Fabrique, destinataire: Personne, base: Base
) -> None:
    anciennes = [en_file(fabrique, destinataire, {"prenom_reste": nom}) for nom in ("Ancien", "Vieux")]
    recente = en_file(fabrique, destinataire, {"prenom_reste": "Dernier"})
    boite = BoiteDeTest()
    assert await vide_la_file(base, boite, limite=1, indice=[recente]) == BilanDeLaFile(1, 0, 0)
    assert [m.prenom_reste for m in boite.retraits] == ["Dernier"]
    assert etat(fabrique, recente)[0] == "sent"
    assert {etat(fabrique, ligne)[0] for ligne in anciennes} == {"queued"}


async def test_le_journal_ne_dit_ni_adresse_ni_prenom(
    fabrique: Fabrique, destinataire: Personne, base: Base, caplog: pytest.LogCaptureFixture
) -> None:
    en_file(fabrique, destinataire, {"prenom_reste": PRENOM})
    en_file(fabrique, destinataire, {"efface_le": PRENOM}, "rappel_d_effacement")
    with caplog.at_level(logging.DEBUG):
        await vide_la_file(base, BoiteDeTest(en_panne=True))
    row = fabrique.admin.execute("select email from auth.users where id = %s", (destinataire.id,)).fetchone()
    assert row is not None
    assert PRENOM not in caplog.text and row[0] not in caplog.text
    assert "Mail (retrait) non envoyé" in caplog.text


async def test_une_annulation_pendant_l_envoi_repart_et_laisse_la_ligne_prise_pour_la_prochaine_passe(
    fabrique: Fabrique, destinataire: Personne, base: Base
) -> None:
    class Bloquee(BoiteDeTest):
        async def envoie_le_retrait(self, message: MessageRetrait) -> str | None:
            await asyncio.sleep(60)
            return None

    ligne = en_file(fabrique, destinataire, {"prenom_reste": "Sam"})
    tache = asyncio.create_task(vide_la_file(base, Bloquee()))
    await asyncio.sleep(0.5)
    tache.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tache
    statut, tentatives, *_ = etat(fabrique, ligne)
    assert (statut, tentatives) == ("sending", 1)
