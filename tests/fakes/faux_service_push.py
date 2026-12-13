"""Un faux service de push : un serveur HTTP local qui garde ce qu'il reçoit et répond comme on le règle.

N'existe que dans `tests/`. L'API ne l'accepte que par `POPOTE_PUSH_HOTES_DE_TEST`, refusé hors local.
"""

import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TAILLE_D_UN_CORPS_ENORME = 10 * 1024 * 1024


@dataclass
class Requete:
    chemin: str
    en_tetes: dict[str, str]
    corps: bytes


@dataclass
class FauxService:
    statut: int = 201
    en_tetes_de_reponse: dict[str, str] = field(default_factory=dict)
    dort_s: float = 0.0
    corps_enorme: bool = False
    # Pause entre deux octets : la réponse, en-têtes compris, est distillée un octet à la fois ; chaque phase
    # reste sous le délai d'`httpx`, le total le dépasse.
    goutte_a_goutte_s: float | None = None
    redirige_vers: "FauxService | None" = None
    requetes: list[Requete] = field(default_factory=list)
    # Le plus grand nombre de requêtes traitées en même temps depuis le départ.
    simultanees_max: int = 0
    # Les requêtes reçues dont la réponse n'est pas encore partie.
    en_cours: int = 0

    def __post_init__(self) -> None:
        service = self
        verrou = threading.Lock()

        class Gestionnaire(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                with verrou:
                    service.en_cours += 1
                    service.simultanees_max = max(service.simultanees_max, service.en_cours)
                try:
                    self._recoit()
                finally:
                    # Décomptée avant la réponse : le client n'envoie la suivante qu'après l'avoir reçue.
                    with verrou:
                        service.en_cours -= 1
                self._repond()

            def _recoit(self) -> None:
                longueur = int(self.headers.get("Content-Length", "0"))
                corps = self.rfile.read(longueur)
                service.requetes.append(
                    Requete(self.path, {nom.lower(): valeur for nom, valeur in self.headers.items()}, corps)
                )
                if service.dort_s:
                    time.sleep(service.dort_s)

            def _repond(self) -> None:
                if service.redirige_vers is not None:
                    self.send_response(302)
                    self.send_header("Location", service.redirige_vers.adresse("/vers/ailleurs/abcdefgh"))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if service.goutte_a_goutte_s is not None:
                    brut = f"HTTP/1.1 {service.statut} X\r\nContent-Length: 0\r\n\r\n".encode()
                    try:
                        for octet in brut:
                            self.wfile.write(bytes([octet]))
                            self.wfile.flush()
                            time.sleep(service.goutte_a_goutte_s)
                    except OSError:
                        return
                    return
                self.send_response(service.statut)
                for nom, valeur in service.en_tetes_de_reponse.items():
                    self.send_header(nom, valeur)
                donnees = b"x" * TAILLE_D_UN_CORPS_ENORME if service.corps_enorme else b""
                self.send_header("Content-Length", str(len(donnees)))
                self.end_headers()
                try:
                    self.wfile.write(donnees)
                except OSError:
                    return

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._serveur = ThreadingHTTPServer(("127.0.0.1", 0), Gestionnaire)
        self._serveur.daemon_threads = True
        self._fil = threading.Thread(
            target=self._serveur.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )

    @property
    def port(self) -> int:
        return int(self._serveur.server_address[1])

    def hote(self) -> str:
        return f"127.0.0.1:{self.port}"

    def adresse(self, chemin: str = "/push/abcdefghijklmnop") -> str:
        return f"http://{self.hote()}{chemin}"

    def __enter__(self) -> "FauxService":
        self._fil.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._serveur.shutdown()
        self._serveur.server_close()
