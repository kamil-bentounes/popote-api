"""Le contrat de la banque : les types lus, les erreurs et le `Protocol` que K4 à K6 appellent.

Aucune route ne parle à `httpx` : elle appelle une `Banque`. `AucuneBanque` est la réalisation par défaut
(`POPOTE_BANK_PROVIDER=aucun`) ; `EnableBanking` (`infra/banque_enable.py`) la réalisation réelle.

Ce que le prestataire rend est de la donnée hostile : seuls les champs listés ici sont gardés, jamais un IBAN,
un nom de titulaire, ni un message du prestataire. Les erreurs ne portent que le statut et le code `error`.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

# Valeur de la FAQ d'Enable Banking : attendre six heures après un refus de débit.
ATTENTE_APRES_LIMITE_S = 6 * 3600


class BanqueError(Exception):
    """Racine des erreurs de la banque. Le texte ne porte rien du prestataire : ni message, ni identifiant."""

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class BanqueIndisponible(BanqueError):
    """Pas de réponse utile : non configurée, coupure, délai, `5xx`, `408`, `ASPSP_ERROR`, `ASPSP_TIMEOUT`."""


class LimiteDeLecture(BanqueError):
    """La banque refuse de lire plus (`ASPSP_RATE_LIMIT_EXCEEDED`, `429`) : attendre `attente_s`."""

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message, status=status, code=code)
        self.attente_s = ATTENTE_APRES_LIMITE_S


class AccesPerdu(BanqueError):
    """La session est expirée, révoquée, fermée ou inconnue, ou la banque n'ouvre plus ce compte."""


class CodeRefuse(BanqueError):
    """Le `code` du retour est périmé, faux ou déjà utilisé : la personne recommence l'accord."""


class EnTetesPsuRefuses(BanqueError):
    """Les en-têtes `Psu-*` manquent ou sont refusés : la lecture se refait sans eux, au quota."""


class ActionRequise(BanqueError):
    """La personne doit se rendre chez sa banque (`ASPSP_PSU_ACTION_REQUIRED`)."""


class ConfigurationRefusee(BanqueError):
    """Une faute de réglage chez nous (adresse de retour, IP, hôte) : journalisée par type, jamais montrée."""


class ReponseInattendue(BanqueError):
    """Le prestataire a répondu autrement que le contrat : forme, statut sans `error`, devise, adresse."""


@dataclass(frozen=True, slots=True)
class EnTetesPsu:
    """Les en-têtes qui disent que la personne est présente. `Psu-Geo-Location` n'existe pas ici."""

    ip_address: str
    user_agent: str
    referer: str | None = None
    accept: str | None = None
    accept_charset: str | None = None
    accept_encoding: str | None = None
    accept_language: str | None = None


@dataclass(frozen=True, slots=True)
class BanqueDeLaListe:
    name: str
    country: str
    group: str | None
    maximum_consent_validity_s: int
    required_psu_headers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Demarrage:
    url: str
    authorization_id: str


@dataclass(frozen=True, slots=True)
class CompteLu:
    """Un compte d'une session. `uid` est absent d'un compte bloqué ou clos : il n'est jamais offert."""

    uid: str | None
    last4: str
    kind: str
    currency: str
    identification_hash: str


@dataclass(frozen=True, slots=True)
class Session:
    """`aspsp_*` : la banque où l'accord a été donné, que le retour compare à celle de la demande."""

    session_id: str
    aspsp_name: str
    aspsp_country: str
    comptes: tuple[CompteLu, ...]
    valid_until: datetime


@dataclass(frozen=True, slots=True)
class SoldeLu:
    kind: str
    amount_cents: int


@dataclass(frozen=True, slots=True)
class CompteDeSession:
    uid: str
    identification_hash: str


@dataclass(frozen=True, slots=True)
class DetailDeSession:
    """Ce que dit `GET /sessions/{id}` : l'état, la fin du consentement, les comptes qu'il couvre."""

    status: str
    valid_until: datetime
    comptes: tuple[CompteDeSession, ...]


@dataclass(frozen=True, slots=True)
class OperationLue:
    """`amount_cents` est signé (crédit positif, débit négatif) ; `label` joint les informations."""

    status: str
    date: date | None
    amount_cents: int
    label: str
    entry_reference: str | None


@dataclass(frozen=True, slots=True)
class PageDOperations:
    """Les opérations `BOOK` en euro d'une page, et le compte de celles qui n'y sont pas.

    `pending` : en attente (`PDNG`, `HOLD`, `SCHD`), à relire plus tard. `ecartees` : annulées, rejetées,
    `OTHR` ou en devise : jamais rangées, à dire à la personne. Une opération au montant illisible lève
    `ReponseInattendue` : la page entière est perdue, et ce refus se répète à chaque lecture.
    L'appelant dédoublonne sur (compte, `entry_reference`), jamais une opération sans référence ;
    il plafonne le nombre de pages et refuse une `continuation_key` déjà vue.
    """

    operations: tuple[OperationLue, ...]
    pending: int
    ecartees: int
    continuation_key: str | None


class Banque(Protocol):
    async def banques(self, country: str) -> tuple[BanqueDeLaListe, ...]: ...

    async def demarre(
        self,
        aspsp: BanqueDeLaListe,
        valid_until: datetime,
        redirect_url: str,
        state: str,
        *,
        avec_soldes: bool,
    ) -> Demarrage: ...

    async def echange(self, code: str) -> Session: ...

    async def session(self, session_id: str) -> DetailDeSession: ...

    async def soldes(self, uid: str, psu: EnTetesPsu | None) -> tuple[SoldeLu, ...]: ...

    async def operations(
        self,
        uid: str,
        date_from: date,
        continuation_key: str | None,
        psu: EnTetesPsu | None,
    ) -> PageDOperations: ...

    async def ferme(self, session_id: str) -> None: ...


class AucuneBanque:
    """Aucune banque configurée : chaque appel lève `BanqueIndisponible`, sans rien envoyer."""

    def __repr__(self) -> str:
        return "AucuneBanque()"

    async def banques(self, country: str) -> tuple[BanqueDeLaListe, ...]:
        raise self._absente()

    async def demarre(
        self,
        aspsp: BanqueDeLaListe,
        valid_until: datetime,
        redirect_url: str,
        state: str,
        *,
        avec_soldes: bool,
    ) -> Demarrage:
        raise self._absente()

    async def echange(self, code: str) -> Session:
        raise self._absente()

    async def session(self, session_id: str) -> DetailDeSession:
        raise self._absente()

    async def soldes(self, uid: str, psu: EnTetesPsu | None) -> tuple[SoldeLu, ...]:
        raise self._absente()

    async def operations(
        self, uid: str, date_from: date, continuation_key: str | None, psu: EnTetesPsu | None
    ) -> PageDOperations:
        raise self._absente()

    async def ferme(self, session_id: str) -> None:
        raise self._absente()

    @staticmethod
    def _absente() -> BanqueIndisponible:
        return BanqueIndisponible("Aucune banque n'est configurée.")
