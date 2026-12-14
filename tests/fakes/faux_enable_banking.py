"""Un faux Enable Banking : une application ASGI qui suit le contrat publié et ses règles.

Sert aux tests du client, à l'essai local et à la fable. Il ne simule que ce que Popote appelle (liste des
banques, accord, session, soldes, opérations, fermeture) et refuse comme le prestataire : jeton RS256 vérifié,
code d'accord à usage unique, tout ou rien des en-têtes `Psu-*`, quatre lectures par jour sans eux.
Les boutons de scénario sont sous `/_test` : ils ne font pas partie du contrat.
"""

import base64
import json
import re
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

VALIDITE_MAX_S = 15_552_000
VIE_D_UN_CODE_S = 600
VIE_MAX_DU_JETON_S = 86_400
LECTURES_PAR_JOUR_SANS_PSU = 4
TAILLE_DE_PAGE = 10
OPERATIONS_PAR_COMPTE = 23
EN_TETES_REQUIS = ("Psu-Ip-Address", "Psu-User-Agent")
EN_TETES_PSU = (
    *EN_TETES_REQUIS,
    "Psu-Referer",
    "Psu-Accept",
    "Psu-Accept-Charset",
    "Psu-Accept-Encoding",
    "Psu-Accept-language",
    "Psu-Geo-Location",
)
FORME_DE_LA_LOCALISATION = re.compile(r"-?\d{1,2}\.\d{1,6},-?\d{1,3}\.\d{1,6}")
FORME_D_UN_PAYS = re.compile(r"[A-Z]{2}")
GROUPE = {"name": "Groupe d'exemple", "logo": "https://enablebanking.com/brands/FR/Groupe%20d%27exemple/"}
LOGO = "https://enablebanking.com/brands/FR/Banque%20d%27exemple/"
REDIRECTIONS_PERMISES = ("https://popote.example/",)


def _base64url_decode(texte: str) -> bytes:
    return base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))


def _rfc3339(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class _Compte:
    uid: str | None
    nom: str
    iban: str
    soldes: dict[str, str]


@dataclass
class _Session:
    session_id: str
    comptes: list[_Compte]
    valid_until: datetime
    creee: datetime
    statut: str = "AUTHORIZED"


@dataclass
class _Autorisation:
    authorization_id: str
    aspsp: dict[str, str]
    state: str
    redirect_url: str
    valid_until: datetime
    balances: bool
    code: str | None = None
    code_cree_a: float = 0.0
    code_utilise: bool = False
    session_id: str | None = None


@dataclass
class _Etat:
    autorisations: dict[str, _Autorisation] = field(default_factory=dict)
    sessions: dict[str, _Session] = field(default_factory=dict)
    lectures_sans_psu: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    cles_de_suite: dict[str, tuple[str, str, int]] = field(default_factory=dict)
    en_panne: bool = False
    refuse_le_prochain_accord: bool = False


class FauxEnableBanking:
    """`app` est l'application ASGI ; les attributs publics sont les réglages d'un scénario."""

    def __init__(
        self,
        cle_publique: rsa.RSAPublicKey,
        application_id: str,
        *,
        horloge: Callable[[], float] = time.time,
        redirections_permises: tuple[str, ...] = REDIRECTIONS_PERMISES,
        types_de_solde: tuple[str, ...] = ("CLBD", "ITAV"),
        avec_un_compte_bloque: bool = False,
        avec_un_second_perso: bool = False,
        operations_generees: int = OPERATIONS_PAR_COMPTE,
        validite_max_s: int = VALIDITE_MAX_S,
    ) -> None:
        self._cle_publique = cle_publique
        self._application_id = application_id
        self._horloge = horloge
        self._redirections = redirections_permises
        self.types_de_solde = types_de_solde
        self.avec_un_compte_bloque = avec_un_compte_bloque
        self.avec_un_second_perso = avec_un_second_perso
        self.operations_generees = operations_generees
        self.validite_max_s = validite_max_s
        self.etat = _Etat()
        self._ajoutees: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.app = Starlette(
            routes=[
                Route("/aspsps", self._aspsps, methods=["GET"]),
                Route("/auth", self._demarre, methods=["POST"]),
                Route("/sessions", self._echange, methods=["POST"]),
                Route("/sessions/{session_id}", self._session, methods=["GET"]),
                Route("/sessions/{session_id}", self._ferme, methods=["DELETE"]),
                Route("/accounts/{account_id}/balances", self._soldes, methods=["GET"]),
                Route("/accounts/{account_id}/transactions", self._operations, methods=["GET"]),
                Route("/_test/panne", self._bouton_panne, methods=["POST"]),
                Route("/_test/expire-la-session", self._bouton_expire, methods=["POST"]),
                Route("/_test/refuse-l-accord", self._bouton_refuse, methods=["POST"]),
                Route("/_test/accord/{authorization_id}", self._bouton_accord, methods=["POST"]),
            ]
        )

    # --- règles communes ---

    def _maintenant(self) -> datetime:
        return datetime.fromtimestamp(self._horloge(), UTC)

    @staticmethod
    def _erreur(statut: int, code: str, message: str = "Erreur simulée.") -> JSONResponse:
        return JSONResponse({"message": message, "code": statut, "error": code}, status_code=statut)

    def _jeton_refuse(self, requete: Request) -> JSONResponse | None:
        autorisation = requete.headers.get("authorization", "")
        if not autorisation.lower().startswith("bearer "):
            return self._erreur(401, "AUTHORIZATION_NOT_PROVIDED")
        refus = self._erreur(401, "UNAUTHORIZED_ACCESS")
        try:
            en_tete_brut, corps_brut, signature_brute = autorisation[7:].split(".")
            en_tete = json.loads(_base64url_decode(en_tete_brut))
            corps = json.loads(_base64url_decode(corps_brut))
            signature = _base64url_decode(signature_brute)
        except (ValueError, UnicodeDecodeError):
            return refus
        if not (isinstance(en_tete, dict) and isinstance(corps, dict)):
            return refus
        if en_tete.get("alg") != "RS256" or en_tete.get("kid") != self._application_id:
            return refus
        if corps.get("iss") != "enablebanking.com" or corps.get("aud") != "api.enablebanking.com":
            return refus
        emis, expire = corps.get("iat"), corps.get("exp")
        if not (isinstance(emis, int) and isinstance(expire, int)):
            return refus
        if expire <= self._horloge() or expire - emis > VIE_MAX_DU_JETON_S:
            return refus
        try:
            self._cle_publique.verify(
                signature, f"{en_tete_brut}.{corps_brut}".encode(), padding.PKCS1v15(), hashes.SHA256()
            )
        except InvalidSignature:
            return refus
        return None

    def _garde(self, requete: Request) -> JSONResponse | None:
        if self.etat.en_panne:
            return self._erreur(500, "ASPSP_ERROR")
        return self._jeton_refuse(requete)

    @staticmethod
    async def _corps(requete: Request) -> dict[str, Any] | None:
        try:
            corps = json.loads(await requete.body())
        except ValueError:
            return None
        return corps if isinstance(corps, dict) else None

    def _compte_de(self, account_id: str) -> tuple[_Session, _Compte] | JSONResponse:
        try:
            uuid.UUID(account_id)
        except ValueError:
            return self._erreur(422, "INVALID_ACCOUNT_ID")
        for session in self.etat.sessions.values():
            for compte in session.comptes:
                if compte.uid == account_id:
                    refus = self._session_inutilisable(session)
                    return refus if refus else (session, compte)
        return self._erreur(404, "ACCOUNT_DOES_NOT_EXIST")

    def _session_inutilisable(self, session: _Session) -> JSONResponse | None:
        if session.statut == "AUTHORIZED" and session.valid_until <= self._maintenant():
            session.statut = "EXPIRED"
        refus = {
            "EXPIRED": "EXPIRED_SESSION",
            "REVOKED": "REVOKED_SESSION",
            "CLOSED": "CLOSED_SESSION",
        }.get(session.statut)
        return self._erreur(401, refus) if refus else None

    def _presence(self, requete: Request, uid: str) -> JSONResponse | None:
        """Tout ou rien des en-têtes `Psu-*` ; sans eux, quatre lectures par jour et par compte."""
        presents = {nom for nom in EN_TETES_PSU if nom in requete.headers}
        if presents:
            if not set(EN_TETES_REQUIS) <= presents:
                return self._erreur(422, "PSU_HEADER_NOT_PROVIDED")
            localisation = requete.headers.get("Psu-Geo-Location")
            if localisation is not None and not FORME_DE_LA_LOCALISATION.fullmatch(localisation):
                return self._erreur(422, "PSU_HEADER_INVALID")
            return None
        maintenant = self._horloge()
        recentes = [t for t in self.etat.lectures_sans_psu[uid] if maintenant - t < 86_400]
        if len(recentes) >= LECTURES_PAR_JOUR_SANS_PSU:
            self.etat.lectures_sans_psu[uid] = recentes
            return self._erreur(429, "ASPSP_RATE_LIMIT_EXCEEDED")
        self.etat.lectures_sans_psu[uid] = [*recentes, maintenant]
        return None

    # --- les banques ---

    async def _aspsps(self, requete: Request) -> Response:
        if refus := self._garde(requete):
            return refus
        pays = requete.query_params.get("country")
        if pays is not None and not FORME_D_UN_PAYS.fullmatch(pays):
            return self._erreur(422, "WRONG_REQUEST_PARAMETERS")
        if pays not in (None, "FR"):
            return JSONResponse({"aspsps": []})
        noms = [("Banque d'exemple", None)] + [(f"Caisse d'exemple {i:02d}", GROUPE) for i in range(1, 16)]
        return JSONResponse(
            {
                "aspsps": [
                    {
                        "name": nom,
                        "country": "FR",
                        "logo": LOGO,
                        "psu_types": ["personal"],
                        "auth_methods": [
                            {
                                "name": "redirect",
                                "psu_type": "personal",
                                "approach": "REDIRECT",
                                "hidden_method": False,
                            }
                        ],
                        "maximum_consent_validity": self.validite_max_s,
                        "beta": False,
                        "required_psu_headers": list(EN_TETES_REQUIS),
                        **({"group": groupe} if groupe else {}),
                    }
                    for nom, groupe in noms
                ]
            }
        )

    # --- l'accord ---

    async def _demarre(self, requete: Request) -> Response:
        if refus := self._garde(requete):
            return refus
        corps = await self._corps(requete)
        invalide = self._erreur(422, "WRONG_REQUEST_PARAMETERS")
        if corps is None:
            return invalide
        acces, aspsp = corps.get("access"), corps.get("aspsp")
        state, redirection = corps.get("state"), corps.get("redirect_url")
        if not (isinstance(acces, dict) and isinstance(aspsp, dict)):
            return invalide
        if not (isinstance(state, str) and isinstance(redirection, str) and state and redirection):
            return invalide
        try:
            fin = datetime.fromisoformat(str(acces.get("valid_until")))
        except ValueError:
            return invalide
        if fin.tzinfo is None:
            return invalide
        if not isinstance(aspsp.get("name"), str) or aspsp.get("country") != "FR":
            return self._erreur(422, "WRONG_ASPSP_PROVIDED")
        if not redirection.startswith(self._redirections):
            return self._erreur(422, "REDIRECT_URI_NOT_ALLOWED")
        plafond = self._maintenant() + timedelta(seconds=self.validite_max_s)
        identifiant = str(uuid.uuid4())
        self.etat.autorisations[identifiant] = _Autorisation(
            authorization_id=identifiant,
            aspsp={"name": aspsp["name"], "country": "FR"},
            state=state,
            redirect_url=redirection,
            valid_until=min(fin, plafond),
            balances=acces.get("balances") is True,
        )
        return JSONResponse(
            {
                "url": f"https://auth.enablebanking.com/faux/{identifiant}",
                "authorization_id": identifiant,
                "psu_id_hash": "hash-du-psu",
            }
        )

    async def _echange(self, requete: Request) -> Response:
        if refus := self._garde(requete):
            return refus
        corps = await self._corps(requete)
        code = corps.get("code") if corps else None
        if not isinstance(code, str) or not code:
            return self._erreur(422, "WRONG_REQUEST_PARAMETERS")
        autorisation = next((a for a in self.etat.autorisations.values() if a.code == code), None)
        if autorisation is None:
            return self._erreur(400, "WRONG_AUTHORIZATION_CODE")
        if autorisation.code_utilise:
            return self._erreur(422, "ALREADY_AUTHORIZED")
        if self._horloge() - autorisation.code_cree_a > VIE_D_UN_CODE_S:
            return self._erreur(400, "EXPIRED_AUTHORIZATION_CODE")
        autorisation.code_utilise = True
        comptes = [
            _Compte(
                str(uuid.uuid4()), "joint", "FR76" + "3000600001" + "12345678901" + "89", self._soldes_du(1)
            ),
            _Compte(
                str(uuid.uuid4()),
                "personnel",
                "FR76" + "3000600001" + "98765432109" + "12",
                self._soldes_du(2),
            ),
        ]
        if self.avec_un_second_perso:
            comptes.append(
                _Compte(
                    str(uuid.uuid4()),
                    "second",
                    "FR76" + "3000600001" + "24681357902" + "46",
                    self._soldes_du(3),
                )
            )
        if self.avec_un_compte_bloque:
            comptes.append(_Compte(None, "bloqué", "FR76" + "3000600001" + "55555555555" + "34", {}))
        session = _Session(str(uuid.uuid4()), comptes, autorisation.valid_until, self._maintenant())
        autorisation.session_id = session.session_id
        self.etat.sessions[session.session_id] = session
        return JSONResponse(
            {
                "session_id": session.session_id,
                "accounts": [self._compte_complet(c) for c in comptes],
                "aspsp": autorisation.aspsp,
                "psu_type": "personal",
                "access": {
                    "valid_until": _rfc3339(session.valid_until),
                    "balances": autorisation.balances,
                    "transactions": True,
                },
            }
        )

    def _soldes_du(self, rang: int) -> dict[str, str]:
        return {
            type_: f"{rang * 1000 + position * 111}.{rang}5"
            for position, type_ in enumerate(self.types_de_solde)
        }

    @staticmethod
    def _compte_complet(compte: _Compte) -> dict[str, Any]:
        empreinte = f"empreinte-{compte.nom}"
        brut: dict[str, Any] = {
            "account_id": {"iban": compte.iban},
            "name": compte.nom,
            "cash_account_type": "CACC",
            "currency": "EUR",
            "identification_hash": empreinte,
            "identification_hashes": [empreinte],
        }
        if compte.uid:
            brut["uid"] = compte.uid
        return brut

    async def _session(self, requete: Request) -> Response:
        if refus := self._garde(requete):
            return refus
        session = self._session_connue(requete.path_params["session_id"])
        if isinstance(session, JSONResponse):
            return session
        self._session_inutilisable(session)
        ouverts = [c for c in session.comptes if c.uid]
        return JSONResponse(
            {
                "status": session.statut,
                "accounts": [c.uid for c in ouverts],
                "accounts_data": [
                    {
                        "uid": c.uid,
                        "identification_hash": f"empreinte-{c.nom}",
                        "identification_hashes": [f"empreinte-{c.nom}"],
                    }
                    for c in ouverts
                ],
                "aspsp": {"name": "Banque d'exemple", "country": "FR"},
                "psu_type": "personal",
                "psu_id_hash": "hash-du-psu",
                "access": {"valid_until": _rfc3339(session.valid_until)},
                "created": _rfc3339(session.creee),
            }
        )

    def _session_connue(self, session_id: str) -> _Session | JSONResponse:
        try:
            uuid.UUID(session_id)
        except ValueError:
            return self._erreur(422, "WRONG_REQUEST_PARAMETERS")
        session = self.etat.sessions.get(session_id)
        return session if session else self._erreur(404, "SESSION_DOES_NOT_EXIST")

    async def _ferme(self, requete: Request) -> Response:
        if refus := self._garde(requete):
            return refus
        session = self._session_connue(requete.path_params["session_id"])
        if isinstance(session, JSONResponse):
            return session
        if refus := self._session_inutilisable(session):
            return refus
        session.statut = "CLOSED"
        return JSONResponse({"message": "Session fermée."})

    # --- le scénario ---

    def ajoute_une_operation(self, compte: str, jour: date, centimes: int, libelle: str) -> None:
        """Une opération posée de plus sur le compte nommé (`joint`, `personnel`, `second`) ; < 0 : débit."""
        rang = len(self._ajoutees[compte])
        self._ajoutees[compte].append(
            {
                "_jour": jour.isoformat(),
                "status": "BOOK",
                "credit_debit_indicator": "CRDT" if centimes > 0 else "DBIT",
                "transaction_amount": {
                    "currency": "EUR",
                    "amount": f"{abs(centimes) // 100}.{abs(centimes) % 100:02d}",
                },
                "booking_date": jour.isoformat(),
                "value_date": jour.isoformat(),
                "remittance_information": [libelle],
                "entry_reference": f"ref-{compte}-ajoutee-{rang:02d}",
            }
        )

    # --- les lectures ---

    async def _soldes(self, requete: Request) -> Response:
        if refus := self._garde(requete):
            return refus
        trouve = self._compte_de(requete.path_params["account_id"])
        if isinstance(trouve, JSONResponse):
            return trouve
        _, compte = trouve
        if refus := self._presence(requete, str(compte.uid)):
            return refus
        return JSONResponse(
            {
                "balances": [
                    {
                        "name": f"Solde {type_}",
                        "balance_amount": {"currency": "EUR", "amount": montant},
                        "balance_type": type_,
                    }
                    for type_, montant in compte.soldes.items()
                ]
            }
        )

    async def _operations(self, requete: Request) -> Response:
        if refus := self._garde(requete):
            return refus
        trouve = self._compte_de(requete.path_params["account_id"])
        if isinstance(trouve, JSONResponse):
            return trouve
        session, compte = trouve
        parametres = requete.query_params
        try:
            depart = self._date_de(parametres.get("date_from"))
            fin = self._date_de(parametres.get("date_to"))
        except ValueError:
            return self._erreur(422, "WRONG_DATE_INTERVAL")
        if fin and not depart:
            return self._erreur(422, "DATE_TO_WITHOUT_DATE_FROM")
        aujourd_hui = self._maintenant().date()
        if depart and depart > aujourd_hui:
            return self._erreur(422, "DATE_FROM_IN_FUTURE")
        if depart and fin and depart > fin:
            return self._erreur(422, "WRONG_DATE_INTERVAL")
        decalage = 0
        cle = parametres.get("continuation_key")
        if cle:
            lien = self.etat.cles_de_suite.get(cle)
            if lien is None or lien[:2] != (session.session_id, str(compte.uid)):
                return self._erreur(422, "WRONG_CONTINUATION_KEY")
            decalage = lien[2]
        if refus := self._presence(requete, str(compte.uid)):
            return refus
        generees = [self._operation(compte, rang, aujourd_hui) for rang in range(self.operations_generees)]
        toutes = sorted(
            (
                o
                for o in [*generees, *self._ajoutees[compte.nom]]
                if (not depart or date.fromisoformat(o["_jour"]) >= depart)
                and (not fin or date.fromisoformat(o["_jour"]) <= fin)
            ),
            key=lambda o: str(o["_jour"]),
            reverse=True,
        )
        page = toutes[decalage : decalage + TAILLE_DE_PAGE]
        reponse: dict[str, Any] = {
            "transactions": [{k: v for k, v in o.items() if k != "_jour"} for o in page]
        }
        if decalage + TAILLE_DE_PAGE < len(toutes):
            suivante = f"suite-{uuid.uuid4()}"
            self.etat.cles_de_suite[suivante] = (
                session.session_id,
                str(compte.uid),
                decalage + TAILLE_DE_PAGE,
            )
            reponse["continuation_key"] = suivante
        return JSONResponse(reponse)

    @staticmethod
    def _date_de(texte: str | None) -> date | None:
        return None if texte is None else date.fromisoformat(texte)

    @staticmethod
    def _operation(compte: _Compte, rang: int, aujourd_hui: date) -> dict[str, Any]:
        """La n-ième opération, plus récente d'abord ; certaines en attente, certaines sans date de pose."""
        jour = aujourd_hui - timedelta(days=rang)
        en_attente = rang % 7 == 3
        credit = rang % 9 == 4
        brute: dict[str, Any] = {
            "_jour": jour.isoformat(),
            "status": "PDNG" if en_attente else "BOOK",
            "credit_debit_indicator": "CRDT" if credit else "DBIT",
            "transaction_amount": {"currency": "EUR", "amount": f"{(rang + 1) * 3}.{rang % 100:02d}"},
            "value_date": jour.isoformat(),
            "remittance_information": [f"OPERATION {compte.nom.upper()} {rang:02d}"],
            "creditor": {"name": "Nom de tiers d'exemple"},
        }
        if rang % 5 != 2:
            brute["booking_date"] = jour.isoformat()
        if not en_attente:
            brute["entry_reference"] = f"ref-{compte.nom}-{rang:02d}"
        return brute

    # --- les boutons de scénario ---

    async def _bouton_panne(self, requete: Request) -> Response:
        corps = await self._corps(requete)
        self.etat.en_panne = bool(corps.get("active", True)) if corps else True
        return JSONResponse({"en_panne": self.etat.en_panne})

    async def _bouton_expire(self, requete: Request) -> Response:
        for session in self.etat.sessions.values():
            session.statut = "EXPIRED"
        return JSONResponse({"sessions": len(self.etat.sessions)})

    async def _bouton_refuse(self, requete: Request) -> Response:
        self.etat.refuse_le_prochain_accord = True
        return JSONResponse({"refuse_le_prochain_accord": True})

    async def _bouton_accord(self, requete: Request) -> Response:
        """La banque : la personne s'y est rendue. Rend l'adresse où elle serait renvoyée."""
        autorisation = self.etat.autorisations.get(requete.path_params["authorization_id"])
        if autorisation is None:
            return self._erreur(404, "WRONG_REQUEST_PARAMETERS")
        if self.etat.refuse_le_prochain_accord:
            self.etat.refuse_le_prochain_accord = False
            retour = f"{autorisation.redirect_url}?error=access_denied&state={autorisation.state}"
            return JSONResponse({"redirect_url": retour})
        autorisation.code = f"code-{uuid.uuid4()}"
        autorisation.code_cree_a = self._horloge()
        retour = f"{autorisation.redirect_url}?code={autorisation.code}&state={autorisation.state}"
        return JSONResponse({"code": autorisation.code, "state": autorisation.state, "redirect_url": retour})
