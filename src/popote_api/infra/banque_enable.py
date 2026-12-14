"""Le client d'Enable Banking : lit les comptes d'une personne qui y a consenti, sans jamais agir dessus.

Calqué sur `infra/auth_admin.py`. Garde-fous : hôte fixe, redirections refusées, `trust_env=False`, réponse
bornée à 1 Mio, échéance totale de 15 s par appel, reprises seulement pour une lecture (`GET`), jamais pour
`POST /auth`, `POST /sessions` ni `DELETE` (un `code` ne sert qu'une fois). On décide sur le champ `error`,
jamais sur le statut seul (un `401` n'est pas toujours une session échue). Un succès se lit à son corps :
des modèles qui ne lisent que les champs gardés ; rien d'autre n'est copié en mémoire. Le message du
prestataire n'est ni gardé ni journalisé : une erreur ne porte que le statut et le code `error`.
"""

import asyncio
import json
import re
import secrets
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import fields
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from popote_api.infra.banque import (
    AccesPerdu,
    ActionRequise,
    BanqueDeLaListe,
    BanqueError,
    BanqueIndisponible,
    CodeRefuse,
    CompteDeSession,
    CompteLu,
    ConfigurationRefusee,
    Demarrage,
    DetailDeSession,
    EnTetesPsu,
    EnTetesPsuRefuses,
    LimiteDeLecture,
    OperationLue,
    PageDOperations,
    ReponseInattendue,
    Session,
    SoldeLu,
)
from popote_api.infra.jwt_banque import SignataireBanque

BASE_URL = "https://api.enablebanking.com"
DELAI_CONNEXION_S = 3.0
DELAI_LECTURE_S = 10.0
DELAI_TOTAL_S = 15.0
OCTETS_MAX_REPONSE = 1024 * 1024
# Toute la liste du bac à sable dépassait déjà 1 Mio le 14/12 ; celle d'un pays n'est lue qu'une fois par
# jour (`banque_liste`) : elle a sa borne, avec la marge que le relevé `octets_de_la_liste_fr` surveille.
OCTETS_MAX_LISTE_DE_BANQUES = 8 * 1024 * 1024
REPRISES_MAX = 2
ATTENTE_DE_BASE_S = 0.2
LONGUEUR_MAX_DU_LIBELLE = 140
DEVISE = "EUR"
STATUTS_EN_ATTENTE = frozenset({"PDNG", "HOLD", "SCHD"})
STATUTS_D_OPERATION = STATUTS_EN_ATTENTE | {"BOOK", "CNCL", "RJCT", "OTHR"}
STATUTS_DE_SESSION = frozenset(
    {
        "INVALID",
        "PENDING_AUTHORIZATION",
        "RETURNED_FROM_BANK",
        "AUTHORIZED",
        "EXPIRED",
        "CLOSED",
        "REVOKED",
        "CANCELLED",
    }
)
SESSIONS_DEJA_FINIES = frozenset(
    {"EXPIRED_SESSION", "REVOKED_SESSION", "CLOSED_SESSION", "SESSION_DOES_NOT_EXIST"}
)
FORME_D_UN_CODE = re.compile(r"[A-Z][A-Z_]{0,63}")
FORME_D_UN_MONTANT = re.compile(r"-?\d{1,13}(\.\d{1,12})?", re.ASCII)
FORME_DE_L_HOTE = re.compile(r"([a-z0-9-]+\.)*enablebanking\.com")
FORME_D_UN_IDENTIFIANT = re.compile(r"[A-Za-z0-9_-]{1,128}")
CATEGORIES_MASQUEES = frozenset({"Cc", "Cf", "Zl", "Zp"})

# Chaque valeur de l'énumération `ErrorCode` du contrat publié a sa classe : un test lit le contrat copié et
# échoue pour une valeur ajoutée sans entrée. Ce qui est une faute de notre requête ou un paiement (que
# Popote n'appelle jamais) est `ReponseInattendue`.
TABLE_DES_ERREURS: dict[str, type[BanqueError]] = {
    "ASPSP_ERROR": BanqueIndisponible,
    "ASPSP_TIMEOUT": BanqueIndisponible,
    "ASPSP_RATE_LIMIT_EXCEEDED": LimiteDeLecture,
    "EXPIRED_SESSION": AccesPerdu,
    "REVOKED_SESSION": AccesPerdu,
    "CLOSED_SESSION": AccesPerdu,
    "SESSION_DOES_NOT_EXIST": AccesPerdu,
    "WRONG_SESSION_STATUS": AccesPerdu,
    "ASPSP_ACCOUNT_NOT_ACCESSIBLE": AccesPerdu,
    "ACCOUNT_DOES_NOT_EXIST": AccesPerdu,
    "UNAUTHORIZED_ACCESS": AccesPerdu,
    "EXPIRED_AUTHORIZATION_CODE": CodeRefuse,
    "WRONG_AUTHORIZATION_CODE": CodeRefuse,
    "ALREADY_AUTHORIZED": CodeRefuse,
    "PSU_HEADER_NOT_PROVIDED": EnTetesPsuRefuses,
    "PSU_HEADER_INVALID": EnTetesPsuRefuses,
    "ASPSP_PSU_ACTION_REQUIRED": ActionRequise,
    "ACCESS_DENIED": ConfigurationRefusee,
    "UNAUTHORIZED_IP": ConfigurationRefusee,
    "AUTHORIZATION_NOT_PROVIDED": ConfigurationRefusee,
    "INVALID_HOST": ConfigurationRefusee,
    "REDIRECT_URI_NOT_ALLOWED": ConfigurationRefusee,
    "WEBHOOK_URI_NOT_ALLOWED": ConfigurationRefusee,
    "NO_ACCOUNTS_ADDED": ConfigurationRefusee,
    "WRONG_ASPSP_PROVIDED": ConfigurationRefusee,
    "DATE_TO_WITHOUT_DATE_FROM": ReponseInattendue,
    "DATE_FROM_IN_FUTURE": ReponseInattendue,
    "INVALID_ACCOUNT_ID": ReponseInattendue,
    "WRONG_CREDENTIALS_PROVIDED": ReponseInattendue,
    "WRONG_REQUEST_PARAMETERS": ReponseInattendue,
    "WRONG_DATE_INTERVAL": ReponseInattendue,
    "WRONG_TRANSACTIONS_PERIOD": ReponseInattendue,
    "WRONG_CONTINUATION_KEY": ReponseInattendue,
    "TRANSACTION_DOES_NOT_EXIST": ReponseInattendue,
    "PAYMENT_NOT_FOUND": ReponseInattendue,
    "UNTRUSTED_PAYMENT_PARTY": ReponseInattendue,
    "PAYMENT_LIMIT_EXCEEDED": ReponseInattendue,
    "ASPSP_PAYMENT_NOT_ACCESSIBLE": ReponseInattendue,
    "INVALID_PAYMENT": ReponseInattendue,
    "PAYMENT_NOT_FINALIZED": ReponseInattendue,
    "PAYMENT_SUBMISSION_NOT_SUPPORTED": ReponseInattendue,
    "PAYMENT_NOT_AUTHORIZED": ReponseInattendue,
    "PAYMENT_SUBMISSION_NOT_DEFERRED": ReponseInattendue,
}
# Lu avec une session en cause, un `UNAUTHORIZED_ACCESS` dit que l'accès est perdu ; sinon que notre
# application est mal réglée.
CODES_SANS_SESSION = {"UNAUTHORIZED_ACCESS": ConfigurationRefusee}


Identifiant = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[A-Z_]{1,32}$")]
Pays = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
Texte = Annotated[str, StringConstraints(max_length=256)]
Cle = Annotated[str, StringConstraints(max_length=512)]
Ligne = Annotated[str, StringConstraints(max_length=2048)]


class _Lu(BaseModel):
    """Un modèle de réponse : les champs listés, rien d'autre (le contrat étranger en ajoute)."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class _Groupe(_Lu):
    name: Texte


class _Banque(_Lu):
    name: Texte
    country: Pays
    maximum_consent_validity: int
    required_psu_headers: list[Texte] = []
    group: _Groupe | None = None


class _ListeDeBanques(_Lu):
    aspsps: list[_Banque]


class _Depart(_Lu):
    url: Annotated[str, StringConstraints(max_length=2048)]
    authorization_id: Identifiant


class _Montant(_Lu):
    currency: Code
    amount: Annotated[str, StringConstraints(max_length=64)]


class _Autre(_Lu):
    identification: Texte | None = None


class _Identification(_Lu):
    iban: Texte | None = None
    other: _Autre | None = None


class _Compte(_Lu):
    uid: Texte | None = None
    account_id: _Identification | None = None
    cash_account_type: Code
    currency: Code
    identification_hash: Texte


class _Acces(_Lu):
    valid_until: Texte


class _BanqueDeLaSession(_Lu):
    name: Texte
    country: Pays


class _SessionOuverte(_Lu):
    session_id: Identifiant
    aspsp: _BanqueDeLaSession
    accounts: list[_Compte]
    access: _Acces


class _CompteDeSession(_Lu):
    uid: Identifiant
    identification_hash: Texte


class _DetailDeSession(_Lu):
    status: Code
    accounts_data: list[_CompteDeSession]
    access: _Acces


class _Solde(_Lu):
    balance_type: Code
    balance_amount: _Montant


class _Soldes(_Lu):
    balances: list[_Solde]


class _Operation(_Lu):
    status: Code
    credit_debit_indicator: Code
    transaction_amount: _Montant
    booking_date: Texte | None = None
    value_date: Texte | None = None
    transaction_date: Texte | None = None
    remittance_information: list[Ligne] | None = None
    entry_reference: Texte | None = None


class _Operations(_Lu):
    transactions: list[_Operation]
    continuation_key: Cle | None = None


def _valide[Modele: BaseModel](modele: type[Modele], contenu: Any) -> Modele:
    try:
        return modele.model_validate(contenu)
    except ValidationError:
        raise ReponseInattendue("Réponse du prestataire de forme inattendue.") from None


def _hote_du_prestataire(adresse: str) -> bool:
    try:
        morceaux = urlsplit(adresse)
        port = morceaux.port
    except ValueError:
        return False
    hote = morceaux.hostname or ""
    return (
        morceaux.scheme == "https"
        and port in (None, 443)
        and FORME_DE_L_HOTE.fullmatch(hote) is not None
        and morceaux.username is None
        and morceaux.password is None
        and adresse.isascii()
        and adresse.isprintable()
        and not any(car in adresse for car in "\\% ")
    )


def _centimes(montant: _Montant) -> int:
    """Le montant en centimes. La devise se contrôle avant : seul l'euro entre ici."""
    if not FORME_D_UN_MONTANT.fullmatch(montant.amount):
        raise ReponseInattendue("Montant du prestataire hors forme.")
    try:
        en_centimes = Decimal(montant.amount).scaleb(2)
    except InvalidOperation:
        raise ReponseInattendue("Montant du prestataire illisible.") from None
    if en_centimes != en_centimes.to_integral_value():
        raise ReponseInattendue("Montant du prestataire à plus de deux décimales.")
    return int(en_centimes)


def _en_euro(montant: _Montant) -> bool:
    return montant.currency == DEVISE


def _date(texte: str | None) -> date | None:
    if not texte:
        return None
    try:
        return date.fromisoformat(texte[:10])
    except ValueError:
        return None


def _fin_du_consentement(acces: _Acces) -> datetime:
    try:
        fin = datetime.fromisoformat(acces.valid_until)
    except ValueError:
        raise ReponseInattendue("Fin du consentement illisible.") from None
    if fin.tzinfo is None:
        raise ReponseInattendue("Fin du consentement sans fuseau horaire.")
    return fin


def _quatre_derniers_chiffres(identification: _Identification | None) -> str:
    if identification is None:
        return ""
    brut = (
        identification.iban or (identification.other.identification if identification.other else None) or ""
    )
    return "".join(car for car in brut if car.isascii() and car.isalnum())[-4:]


def _libelle(morceaux: list[str] | None) -> str:
    brut = " ".join(morceaux or [])
    propre = "".join(" " if unicodedata.category(car) in CATEGORIES_MASQUEES else car for car in brut)
    return " ".join(propre.split())[:LONGUEUR_MAX_DU_LIBELLE]


def _compte(brut: _Compte) -> CompteLu:
    # Hors euro ou sans identifiant de lecture : le compte est décrit mais jamais offert (`uid` nul).
    lisible = brut.currency == DEVISE and bool(brut.uid) and FORME_D_UN_IDENTIFIANT.fullmatch(brut.uid or "")
    return CompteLu(
        uid=brut.uid if lisible else None,
        last4=_quatre_derniers_chiffres(brut.account_id),
        kind=brut.cash_account_type,
        currency=brut.currency,
        identification_hash=brut.identification_hash,
    )


def _en_tetes_psu(psu: EnTetesPsu | None) -> dict[str, str]:
    if psu is None:
        return {}
    noms = {
        "ip_address": "Psu-Ip-Address",
        "user_agent": "Psu-User-Agent",
        "referer": "Psu-Referer",
        "accept": "Psu-Accept",
        "accept_charset": "Psu-Accept-Charset",
        "accept_encoding": "Psu-Accept-Encoding",
        "accept_language": "Psu-Accept-language",
    }
    en_tetes: dict[str, str] = {}
    for champ in fields(psu):
        valeur = getattr(psu, champ.name)
        if valeur is None:
            continue
        if not (
            isinstance(valeur, str)
            and 0 < len(valeur) <= 512
            and valeur == valeur.strip()
            and valeur.isascii()
            and valeur.isprintable()
        ):
            raise EnTetesPsuRefuses("En-tête de présence non transmissible.")
        en_tetes[noms[champ.name]] = valeur
    return en_tetes


def _identifiant(valeur: str) -> str:
    if not FORME_D_UN_IDENTIFIANT.fullmatch(valeur):
        raise ValueError("Identifiant de compte ou de session hors forme.")
    return quote(valeur, safe="")


class EnableBanking:
    """Réalise `Banque` par l'API d'Enable Banking. Un client HTTP par appel : les lectures sont rares."""

    def __init__(
        self,
        signataire: SignataireBanque,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        dort: Callable[[float], Awaitable[None]] = asyncio.sleep,
        base_url: str = BASE_URL,
    ) -> None:
        self._base_url = base_url
        self._signataire = signataire
        self._transport = transport
        self._dort = dort

    def __repr__(self) -> str:
        return "EnableBanking(...)"

    async def banques(self, country: str) -> tuple[BanqueDeLaListe, ...]:
        contenu = await self._appelle(
            "GET", "/aspsps", params={"country": country}, octets_max=OCTETS_MAX_LISTE_DE_BANQUES
        )
        return tuple(
            BanqueDeLaListe(
                name=b.name,
                country=b.country,
                group=b.group.name if b.group else None,
                maximum_consent_validity_s=b.maximum_consent_validity,
                required_psu_headers=tuple(b.required_psu_headers),
            )
            for b in _valide(_ListeDeBanques, contenu).aspsps
        )

    async def demarre(
        self,
        aspsp: BanqueDeLaListe,
        valid_until: datetime,
        redirect_url: str,
        state: str,
        *,
        avec_soldes: bool,
    ) -> Demarrage:
        if valid_until.tzinfo is None:
            raise ValueError("valid_until doit porter un décalage horaire.")
        corps = {
            "access": {
                "valid_until": valid_until.astimezone(UTC).isoformat(),
                "balances": avec_soldes,
                "transactions": True,
                "transactions_extended_history": False,
            },
            "aspsp": {"name": aspsp.name, "country": aspsp.country},
            "state": state,
            "redirect_url": redirect_url,
            "psu_type": "personal",
        }
        depart = _valide(_Depart, await self._appelle("POST", "/auth", corps=corps))
        if not _hote_du_prestataire(depart.url):
            raise ReponseInattendue("Adresse de départ hors de l'hôte du prestataire.")
        return Demarrage(url=depart.url, authorization_id=depart.authorization_id)

    async def echange(self, code: str) -> Session:
        brut = _valide(_SessionOuverte, await self._appelle("POST", "/sessions", corps={"code": code}))
        return Session(
            session_id=brut.session_id,
            aspsp_name=brut.aspsp.name,
            aspsp_country=brut.aspsp.country,
            comptes=tuple(_compte(c) for c in brut.accounts),
            valid_until=_fin_du_consentement(brut.access),
        )

    async def session(self, session_id: str) -> DetailDeSession:
        chemin = f"/sessions/{_identifiant(session_id)}"
        brut = _valide(_DetailDeSession, await self._appelle("GET", chemin, avec_session=True))
        if brut.status not in STATUTS_DE_SESSION:
            raise ReponseInattendue("Statut de session inconnu.")
        return DetailDeSession(
            status=brut.status,
            valid_until=_fin_du_consentement(brut.access),
            comptes=tuple(CompteDeSession(c.uid, c.identification_hash) for c in brut.accounts_data),
        )

    async def soldes(self, uid: str, psu: EnTetesPsu | None) -> tuple[SoldeLu, ...]:
        chemin = f"/accounts/{_identifiant(uid)}/balances"
        brut = _valide(_Soldes, await self._appelle("GET", chemin, psu=psu, avec_session=True))
        return tuple(
            SoldeLu(s.balance_type, _centimes(s.balance_amount))
            for s in brut.balances
            if _en_euro(s.balance_amount)
        )

    async def operations(
        self, uid: str, date_from: date, continuation_key: str | None, psu: EnTetesPsu | None
    ) -> PageDOperations:
        chemin = f"/accounts/{_identifiant(uid)}/transactions"
        params = {"date_from": date_from.isoformat()}
        if continuation_key:
            params["continuation_key"] = continuation_key
        brut = _valide(
            _Operations, await self._appelle("GET", chemin, params=params, psu=psu, avec_session=True)
        )
        gardees: list[OperationLue] = []
        en_attente = ecartees = 0
        for operation in brut.transactions:
            if operation.status not in STATUTS_D_OPERATION:
                raise ReponseInattendue("Statut d'opération inconnu.")
            if operation.status in STATUTS_EN_ATTENTE:
                en_attente += 1
            elif operation.status == "BOOK" and _en_euro(operation.transaction_amount):
                gardees.append(self._operation(operation))
            else:
                ecartees += 1
        return PageDOperations(tuple(gardees), en_attente, ecartees, brut.continuation_key or None)

    async def ferme(self, session_id: str) -> None:
        try:
            await self._appelle("DELETE", f"/sessions/{_identifiant(session_id)}", avec_session=True)
        except AccesPerdu as erreur:
            # Une session déjà finie est fermée ; un jeton ou un compte refusé ne l'est pas.
            if erreur.code not in SESSIONS_DEJA_FINIES:
                raise

    @staticmethod
    def _operation(operation: _Operation) -> OperationLue:
        montant = _centimes(operation.transaction_amount)
        if montant < 0:
            raise ReponseInattendue(
                "Montant d'opération négatif : le sens est dans `credit_debit_indicator`."
            )
        if operation.credit_debit_indicator not in ("CRDT", "DBIT"):
            raise ReponseInattendue("Sens d'opération inconnu.")
        if operation.booking_date and _date(operation.booking_date) is None:
            raise ReponseInattendue("Date de comptabilisation illisible.")
        jour = (
            _date(operation.booking_date) or _date(operation.value_date) or _date(operation.transaction_date)
        )
        return OperationLue(
            status=operation.status,
            date=jour,
            amount_cents=montant if operation.credit_debit_indicator == "CRDT" else -montant,
            label=_libelle(operation.remittance_information),
            entry_reference=operation.entry_reference or None,
        )

    async def _appelle(
        self,
        methode: str,
        chemin: str,
        *,
        params: Mapping[str, str] | None = None,
        corps: Mapping[str, Any] | None = None,
        psu: EnTetesPsu | None = None,
        avec_session: bool = False,
        octets_max: int = OCTETS_MAX_REPONSE,
    ) -> Any:
        """Une requête, reprise si c'est une lecture, dans une échéance totale. Rend le JSON du succès."""
        lecture = methode == "GET"
        essais = 1 + (REPRISES_MAX if lecture else 0)
        en_tetes_psu = _en_tetes_psu(psu)
        try:
            async with asyncio.timeout(DELAI_TOTAL_S):
                for essai in range(essais):
                    dernier = essai == essais - 1
                    try:
                        statut, octets = await self._une_requete(
                            methode, chemin, params, corps, en_tetes_psu, octets_max
                        )
                    except (httpx.HTTPError, httpx.InvalidURL) as erreur:
                        if dernier:
                            raise BanqueIndisponible("Le prestataire est injoignable.") from erreur
                        await self._attend(essai)
                        continue
                    if 200 <= statut < 300:
                        return self._corps_du_succes(octets)
                    echec = self._traduit(statut, octets, avec_session)
                    # Rejouer un refus que la banque a nommé consommerait son quota de lectures.
                    if dernier or not (isinstance(echec, BanqueIndisponible) and echec.code is None):
                        raise echec
                    await self._attend(essai)
        except TimeoutError as erreur:
            raise BanqueIndisponible("Le prestataire est trop lent.") from erreur
        raise BanqueIndisponible("Le prestataire n'a pas répondu.")

    async def _attend(self, essai: int) -> None:
        gigue = secrets.randbelow(1000) / 1000 * ATTENTE_DE_BASE_S
        await self._dort(ATTENTE_DE_BASE_S * 2**essai + gigue)

    async def _une_requete(
        self,
        methode: str,
        chemin: str,
        params: Mapping[str, str] | None,
        corps: Mapping[str, Any] | None,
        en_tetes_psu: dict[str, str],
        octets_max: int,
    ) -> tuple[int, bytes]:
        en_tetes = {
            "Authorization": f"Bearer {self._signataire.jeton()}",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "popote",
            **en_tetes_psu,
        }
        delais = httpx.Timeout(DELAI_LECTURE_S, connect=DELAI_CONNEXION_S, pool=DELAI_CONNEXION_S)
        # trust_env=False : ni HTTP(S)_PROXY ni SSL_CERT_* du poste ne détournent le jeton.
        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=delais,
            transport=self._transport,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            async with client.stream(methode, chemin, params=params, json=corps, headers=en_tetes) as reponse:
                # `identity` est demandé ; une réponse compressée malgré tout n'est pas lue : sa taille
                # décompressée échapperait à la borne.
                if reponse.headers.get("content-encoding", "identity").lower() not in ("", "identity"):
                    raise ReponseInattendue("Réponse du prestataire compressée.", status=reponse.status_code)
                lu = bytearray()
                async for morceau in reponse.aiter_bytes():
                    lu += morceau
                    if len(lu) > octets_max:
                        raise ReponseInattendue(
                            "Réponse du prestataire trop grosse.", status=reponse.status_code
                        )
                return reponse.status_code, bytes(lu)

    @staticmethod
    def _corps_du_succes(octets: bytes) -> Any:
        try:
            return json.loads(octets)
        except (ValueError, RecursionError):
            raise ReponseInattendue("Réponse du prestataire sans corps JSON.") from None

    @staticmethod
    def _traduit(statut: int, octets: bytes, avec_session: bool) -> BanqueError:
        """L'erreur à lever : décidée sur `error` ; sans lui, sur le seul statut sans ambiguïté."""
        code: str | None = None
        try:
            contenu = json.loads(octets)
        except (ValueError, RecursionError):
            contenu = None
        if isinstance(contenu, dict):
            brut = contenu.get("error")
            if isinstance(brut, str) and FORME_D_UN_CODE.fullmatch(brut):
                code = brut
        if code is not None:
            classe = TABLE_DES_ERREURS.get(code)
            if classe is not None:
                if code in CODES_SANS_SESSION and not avec_session:
                    classe = CODES_SANS_SESSION[code]
                return classe(f"Le prestataire a refusé la demande ({code}).", status=statut, code=code)
            return ReponseInattendue("Le prestataire a rendu un code inconnu.", status=statut)
        if statut == 429:
            return LimiteDeLecture("Le prestataire limite les lectures.", status=statut)
        if statut == 408 or statut >= 500:
            return BanqueIndisponible("Le prestataire est en panne.", status=statut)
        return ReponseInattendue("Le prestataire a refusé sans dire pourquoi.", status=statut)
