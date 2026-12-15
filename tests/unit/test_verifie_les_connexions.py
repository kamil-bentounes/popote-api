"""Le `check` du pool : une sonde pour une connexion douteuse seulement (#1241)."""

import os
import resource
import socket
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from popote_api.infra.db import INACTIVITE_SANS_SONDE_S, VerifieLesConnexions


@dataclass
class PgConnDeTest:
    """Le `pgconn` d'une connexion : sa socket, ou l'erreur de libpq quand elle est fermée."""

    socket_: socket.socket | None

    @property
    def socket(self) -> int:
        if self.socket_ is None:
            raise psycopg.OperationalError("the connection is lost")
        return self.socket_.fileno()


@dataclass(eq=False)
class ConnexionDeTest:
    pgconn: PgConnDeTest


@dataclass
class Horloge:
    maintenant: float = 1000.0

    def __call__(self) -> float:
        return self.maintenant


@dataclass
class Sondes:
    connexions: list[Any] = field(default_factory=list)
    echec: Exception | None = None

    async def __call__(self, connexion: Any) -> None:
        self.connexions.append(connexion)
        if self.echec is not None:
            raise self.echec


@pytest.fixture
def sondes(monkeypatch: pytest.MonkeyPatch) -> Sondes:
    faites = Sondes()
    monkeypatch.setattr(AsyncConnectionPool, "check_connection", staticmethod(faites))
    return faites


@pytest.fixture
def paire() -> Iterator[tuple[socket.socket, socket.socket]]:
    """La socket de la connexion, et celle du serveur au bout."""
    client, serveur = socket.socketpair()
    yield client, serveur
    client.close()
    serveur.close()


async def test_une_connexion_jamais_remise_est_sondee(
    sondes: Sondes, paire: tuple[socket.socket, socket.socket]
) -> None:
    connexion = ConnexionDeTest(PgConnDeTest(paire[0]))
    await VerifieLesConnexions(horloge=Horloge())(connexion)  # type: ignore[arg-type]
    assert sondes.connexions == [connexion]


async def test_une_connexion_remise_il_y_a_peu_et_muette_n_est_pas_sondee(
    sondes: Sondes, paire: tuple[socket.socket, socket.socket]
) -> None:
    horloge = Horloge()
    verifie = VerifieLesConnexions(horloge=horloge)
    connexion = ConnexionDeTest(PgConnDeTest(paire[0]))
    await verifie(connexion)  # type: ignore[arg-type]
    horloge.maintenant += INACTIVITE_SANS_SONDE_S
    await verifie(connexion)  # type: ignore[arg-type]
    assert len(sondes.connexions) == 1


async def test_une_connexion_inactive_au_dela_du_seuil_est_sondee(
    sondes: Sondes, paire: tuple[socket.socket, socket.socket]
) -> None:
    horloge = Horloge()
    verifie = VerifieLesConnexions(horloge=horloge)
    connexion = ConnexionDeTest(PgConnDeTest(paire[0]))
    await verifie(connexion)  # type: ignore[arg-type]
    horloge.maintenant += INACTIVITE_SANS_SONDE_S + 0.1
    await verifie(connexion)  # type: ignore[arg-type]
    assert len(sondes.connexions) == 2


@pytest.mark.parametrize("annonce", ["message", "fin_de_flux"])
async def test_une_connexion_qui_a_recu_quelque_chose_en_dormant_est_sondee(
    sondes: Sondes, paire: tuple[socket.socket, socket.socket], annonce: str
) -> None:
    client, serveur = paire
    verifie = VerifieLesConnexions(horloge=Horloge())
    connexion = ConnexionDeTest(PgConnDeTest(client))
    await verifie(connexion)  # type: ignore[arg-type]
    if annonce == "message":
        serveur.sendall(b"E")  # le `FATAL` d'un serveur qui coupe la connexion
    else:
        serveur.close()
    await verifie(connexion)  # type: ignore[arg-type]
    assert len(sondes.connexions) == 2


async def test_une_sonde_qui_echoue_leve_et_la_connexion_reste_douteuse(
    sondes: Sondes, paire: tuple[socket.socket, socket.socket]
) -> None:
    verifie = VerifieLesConnexions(horloge=Horloge())
    connexion = ConnexionDeTest(PgConnDeTest(paire[0]))
    sondes.echec = psycopg.OperationalError("server closed the connection unexpectedly")
    with pytest.raises(psycopg.OperationalError):
        await verifie(connexion)  # type: ignore[arg-type]
    sondes.echec = None
    await verifie(connexion)  # type: ignore[arg-type]
    assert len(sondes.connexions) == 2


async def test_une_connexion_fermee_par_libpq_leve_sans_sonde(
    sondes: Sondes, paire: tuple[socket.socket, socket.socket]
) -> None:
    verifie = VerifieLesConnexions(horloge=Horloge())
    connexion = ConnexionDeTest(PgConnDeTest(paire[0]))
    await verifie(connexion)  # type: ignore[arg-type]
    connexion.pgconn.socket_ = None
    with pytest.raises(psycopg.OperationalError):
        await verifie(connexion)  # type: ignore[arg-type]
    assert len(sondes.connexions) == 1


async def test_une_socket_au_dela_du_descripteur_1024_se_verifie_sans_sonde(
    sondes: Sondes, paire: tuple[socket.socket, socket.socket]
) -> None:
    # Sous charge, une instance ouvre plus de 1024 descripteurs : `select.select` les refuserait tous.
    souple, dure = resource.getrlimit(resource.RLIMIT_NOFILE)
    descripteur = 1500
    if dure != resource.RLIM_INFINITY and dure <= descripteur:
        pytest.skip("la limite dure des descripteurs est trop basse")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(souple, descripteur + 1), dure))
    haute = socket.socket(fileno=os.dup2(paire[0].fileno(), descripteur))
    try:
        verifie = VerifieLesConnexions(horloge=Horloge())
        connexion = ConnexionDeTest(PgConnDeTest(haute))
        await verifie(connexion)  # type: ignore[arg-type]
        await verifie(connexion)  # type: ignore[arg-type]
    finally:
        haute.close()
        resource.setrlimit(resource.RLIMIT_NOFILE, (souple, dure))
    assert len(sondes.connexions) == 1
