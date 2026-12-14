"""Toutes les erreurs de l'API au format Problem Details (RFC 9457).

Règle de levée : une route ou une dépendance FastAPI lève `Probleme` (ou `HTTPException`) ; un
middleware, lui, rend `reponse(...)` directement. Une exception levée dans un middleware échappe
aux handlers ci-dessous et finit en 500. L'authentification est donc une dépendance FastAPI, pas un
middleware. Seule exception : la limite de débit par adresse, qui doit refuser avant que le corps soit lu et
compter aussi les routes inconnues ; son middleware rend `reponse(...)` et ne lève jamais.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any, Final
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from popote_api import suivi
from popote_api.infra.auth_admin import AuthIndisponible, CompteDejaExistant
from popote_api.infra.photos import MAX_PHOTOS, PHOTO_MAX_BYTES, PhotoRefused, Refusal
from popote_api.infra.storage import StorageUnavailable
from popote_api.journal import CONTEXTE, gabarit_de_la_route
from popote_api.routes_publiques import PUBLIQUES_DE_V1
from popote_api.security.signature import ETAT_SIGNATURE_VERIFIEE, PREFIXE_INTERNE

journal = logging.getLogger(__name__)

TYPE_DE_BASE = "https://notre-popote.fr/problemes/"
MEDIA = "application/problem+json"
PREFIXE_V1: Final = "/api/v1/"
# Posé dans l'état de la requête quand `personne_connectee` a validé la session.
ETAT_SESSION_VALIDEE: Final = "session_validee"
# Vrai si le cookie de la requête ouvre une session (`security.session.session_ouverte`).
type LectureDeSession = Callable[[Request], Awaitable[bool]]
# RFC 9110 § 15.5.2 : un `401` porte au moins un défi. Aucun schéma enregistré ne décrit un cookie de
# session ; `Cookie` est un nom à nous (jamais `Basic`, `Digest` ou `Negotiate` : le navigateur ouvrirait
# une fenêtre de saisie).
DEFI_D_AUTHENTIFICATION: Final = 'Cookie realm="popote"'
# Le même texte pour tous les refus : la réponse n'apprend rien sur les jetons.
PAS_DE_SESSION: Final = "Connecte-toi pour continuer."
# Sauf une session fermée (`session_fermee`) : seul qui a tenu son jeton vrai l'apprend (migration 0524).
SESSION_FERMEE: Final = "Cet appareil a été déconnecté. Connecte-toi pour continuer."
# Ou une session ouverte quand son compte a été supprimé (`compte_supprime`, migration 0606) : la réponse de
# `DELETE /me` perdue, l'appareil qui rejoue apprend que la suppression a eu lieu.
COMPTE_SUPPRIME: Final = "Ce compte a été supprimé."
# `403`, jamais `401` : la session est valide, c'est le geste qui exige une preuve récente (le front ne se
# déconnecte que sur `401`). Codes stables : `preuve_incorrecte` et `reauthentification_requise`.
PREUVE_INCORRECTE: Final = "Ce code ou cette clé n'est pas valable. Recommence, ou demande un nouveau code."
REAUTHENTIFICATION_REQUISE: Final = (
    "Confirme que c'est bien toi (code reçu par mail ou clé d'accès) pour continuer."
)
CODE_AUTH_INDISPONIBLE = "auth_indisponible"
CODE_SUPPRESSION_INCOMPLETE: Final = "suppression_incomplete"
CODE_COMPTE_EXISTANT = "compte_existant"
CODE_AUCUN_FOYER: Final = "aucun_foyer"
AUCUN_FOYER: Final = "Tu n'es dans aucun foyer."
NOT_YET_POSSIBLE: Final = "pas_encore_possible"
TITRE_PAR_DEFAUT = "Erreur"
CODE_PAR_DEFAUT = "erreur"
# statut: (titre, code stable). Un statut absent prend le titre et le code par défaut.
STATUTS: dict[int, tuple[str, str]] = {
    400: ("Requête mal formée", "requete_mal_formee"),
    401: ("Pas de session", "pas_de_session"),
    403: ("Interdit", "interdit"),
    404: ("Introuvable", "introuvable"),
    405: ("Méthode non permise", "methode_non_permise"),
    406: ("Format non acceptable", "non_acceptable"),
    409: ("Conflit", "conflit"),
    410: ("Disparu", "disparu"),
    412: ("Précondition échouée", "precondition_echouee"),
    413: ("Corps trop gros", "corps_trop_gros"),
    415: ("Type de contenu non supporté", "type_non_supporte"),
    422: ("Données invalides", "donnees_invalides"),
    428: ("Précondition requise", "precondition_requise"),
    429: ("Trop de requêtes", "trop_de_requetes"),
    500: ("Erreur interne", "erreur_interne"),
    502: ("Mauvaise passerelle", "mauvaise_passerelle"),
    503: ("Service indisponible", "service_indisponible"),
    504: ("Délai de passerelle dépassé", "delai_de_passerelle_depasse"),
}
# En-têtes que `reponse()` pose elle-même : l'appelant ne peut pas les remplacer.
EN_TETES_RESERVES = {"cache-control", "content-type", "content-length", "x-request-id"}


def _too_many_photos(max_photos: int) -> str:
    return "Envoie une seule photo." if max_photos == 1 else f"Envoie {max_photos} photos au plus."


PHOTO_REFUSALS: dict[Refusal, tuple[int, str, str]] = {
    Refusal.MALFORMED: (400, "requete_mal_formee", "Le formulaire des photos est mal formé ou incomplet."),
    Refusal.TOO_MANY: (422, "photos_trop_nombreuses", _too_many_photos(MAX_PHOTOS)),
    Refusal.TOO_LARGE: (413, "corps_trop_gros", f"Une photo dépasse {PHOTO_MAX_BYTES // (1024 * 1024)} Mio."),
    Refusal.NO_PHOTO: (422, "donnees_invalides", "Ajoute au moins une photo."),
    Refusal.INVALID_FIELD: (
        422,
        "donnees_invalides",
        "Un champ du formulaire est inattendu, répété ou trop long.",
    ),
    Refusal.UNREADABLE: (
        422,
        "lecture_illisible",
        "Cette photo ne se lit pas : envoie une photo JPEG, PNG ou WEBP.",
    ),
}
CHAMPS_DU_PROBLEME = frozenset({"type", "title", "status", "detail", "instance", "code", "errors"})

LONGUEUR_MAX_POINTEUR = 256
MESSAGE_PAR_DEFAUT = "Valeur invalide."
MESSAGE_JSON_INVALIDE = "Le corps n'est pas un JSON valide."
# type d'erreur pydantic -> message ; les champs entre accolades viennent de `ctx`.
# Le corps de `POST /sessions` est une union discriminée par `method` : le chemin d'une erreur porte
# l'étiquette.
CHAMP_D_ETIQUETTE = "method"
ETIQUETTES_D_UNION = frozenset({"email_code", "passkey"})
ETIQUETTE_D_UNION_ABSENTE_OU_INCONNUE = frozenset({"union_tag_not_found", "union_tag_invalid"})
MESSAGES_422 = {
    "missing": "Ce champ est obligatoire.",
    "union_tag_not_found": "Ce champ est obligatoire.",
    "union_tag_invalid": "Valeur non admise.",
    "string_too_short": "Trop court : {min_length} caractères au minimum.",
    "string_too_long": "Trop long : {max_length} caractères au maximum.",
    "int_parsing": "Un nombre entier est attendu.",
    "int_type": "Un nombre entier est attendu.",
    "float_parsing": "Un nombre est attendu.",
    "bool_parsing": "Un booléen (vrai ou faux) est attendu.",
    "dict_type": "Un objet JSON est attendu.",
    "model_attributes_type": "Un objet JSON est attendu.",
    "literal_error": "Valeur attendue parmi : {expected}.",
    "enum": "Valeur attendue parmi : {expected}.",
    "greater_than": "Doit être strictement supérieur à {gt}.",
    "greater_than_equal": "Doit être supérieur ou égal à {ge}.",
    "less_than": "Doit être strictement inférieur à {lt}.",
    "less_than_equal": "Doit être inférieur ou égal à {le}.",
    "uuid_parsing": "Un identifiant UUID valide est attendu.",
    "date_parsing": "Une date valide est attendue (AAAA-MM-JJ).",
    "date_from_datetime_parsing": "Une date valide est attendue (AAAA-MM-JJ).",
    "datetime_parsing": "Une date et une heure valides sont attendues (ISO 8601).",
    "datetime_from_date_parsing": "Une date et une heure valides sont attendues (ISO 8601).",
    "extra_forbidden": "Ce champ n'est pas permis.",
    "value_error": "La valeur n'est pas acceptée.",
}


class ValeurRefusee(ValueError):
    """Un refus de validation dont le message, écrit pour la personne, sort tel quel dans le `422`."""


class ParametreEnCause(BaseModel):
    """Le paramètre de requête, d'en-tête ou de chemin que la validation a refusé."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    # `in` est un mot réservé de Python : le champ s'appelle `emplacement`, le JSON dit `in`.
    emplacement: str = Field(alias="in", description="query, header, path ou cookie")


class ErreurDeChamp(BaseModel):
    """Une erreur de validation (`422`) : `pointer` pour le corps, `parameter` pour le reste."""

    pointer: str | None = Field(None, description="JSON Pointer (RFC 6901) vers le champ du corps.")
    parameter: ParametreEnCause | None = None
    message: str


class ProblemDetails(BaseModel):
    """Le corps de toute erreur de l'API (RFC 9457). Sa forme est celle que `reponse()` produit."""

    type: str = Field(description=f"URI stable du problème : `{TYPE_DE_BASE}<code>`.")
    title: str
    status: int
    detail: str
    instance: str = Field(description="Identifiant de la requête, repris dans le journal.")
    code: str = Field(description="Code machine stable, par exemple `base_indisponible`.")
    errors: list[ErreurDeChamp] | None = Field(None, description="Seulement pour `422`.")


def reponses_erreur(*statuts: int) -> dict[int | str, dict[str, Any]]:
    """Les réponses d'erreur d'une route, à passer à `responses=` du décorateur.

    Le contrat les publie en `application/problem+json` (voir `contrat.py`) avec le schéma
    `ProblemDetails`. Un statut inconnu de `STATUTS` est une faute de programmation.
    """
    return {statut: {"model": ProblemDetails, "description": STATUTS[statut][0]} for statut in statuts}


# Marque posée sur l'exception qu'on a déjà journalisée avec son `request_id`.
DEJA_JOURNALISEE = "_popote_deja_journalisee"


class DoubleJournalisation(logging.Filter):
    """Écarte, sur `uvicorn.error`, la seconde trace d'une 500 que `_inattendue` a déjà journalisée.

    Starlette relève l'exception après notre réponse, et uvicorn l'écrit alors une deuxième fois.
    Seul cet enregistrement-là est écarté ; tout le reste de `uvicorn.error` passe.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.getMessage().startswith("Exception in ASGI application"):
            return True
        exc = record.exc_info[1] if record.exc_info else None
        return not getattr(exc, DEJA_JOURNALISEE, False)


FILTRE_UVICORN = DoubleJournalisation()


class Probleme(Exception):
    """Une erreur métier qui doit sortir telle quelle, avec son code stable."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        headers: Mapping[str, str] | None = None,
        extensions: Mapping[str, Any] | None = None,
        errors: list[dict[str, Any]] | None = None,
    ) -> None:
        """`errors` : pour un `422` métier, le champ ou le paramètre en cause, comme ceux de la validation."""
        super().__init__(detail)
        self.status, self.code, self.detail, self.headers = status, code, detail, headers
        self.extensions, self.errors = extensions, errors


def not_yet_possible() -> Probleme:
    """Aucun maillon admis ne sert la tâche (`impossible` pour le routeur) : un état de la configuration,
    pas une panne ; réessayer n'y change rien, l'écran le dit tel quel."""
    return Probleme(503, NOT_YET_POSSIBLE, "Popote ne sait pas encore faire ça.")


# Le statut que rend une fonction de la base : le statut HTTP, le code, le texte.
Refus = Mapping[str, tuple[int, str, str]]


def refus_de_la_base(
    refus: Refus,
    resultat: Mapping[str, Any],
    morceau: type[BaseModel],
    server_now: datetime,
    extensions: Mapping[str, Any] | None = None,
) -> Probleme:
    """Le refus que désigne `resultat["status"]` ; un `409` porte l'état à jour (`today`) à `server_now`, et
    `extensions` s'il y en a.

    À lever avant que `RouteIdempotente` garde la réponse : un refus n'est jamais rejoué comme un succès.
    """
    statut = resultat["status"]
    if statut not in refus:
        msg = f"Statut inattendu de la base : {statut}."
        raise RuntimeError(msg)
    http, code, detail = refus[statut]
    if http != 409:
        return Probleme(http, code, detail)
    today = morceau.model_validate(resultat["today"] | {"server_now": server_now})
    champs = {**(extensions or {}), "today": today.model_dump(mode="json", by_alias=True)}
    return Probleme(http, code, detail, extensions=champs)


def _identifiant(request: Request) -> str:
    """L'identifiant de la requête ; une erreur peut précéder le middleware qui le pose."""
    identifiant: str | None = getattr(request.state, "request_id", None)
    if not identifiant:
        identifiant = uuid4().hex
        request.state.request_id = identifiant
    return identifiant


def reponse(
    request: Request,
    status: int,
    code: str,
    detail: str,
    errors: list[dict[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
    extensions: Mapping[str, Any] | None = None,
) -> JSONResponse:
    """`extensions` : des champs de plus (RFC 9457 § 3.2), prêts pour le JSON ; aucun ne remplace un champ."""
    identifiant = _identifiant(request)
    corps: dict[str, Any] = {
        "type": TYPE_DE_BASE + code,
        "title": STATUTS.get(status, (TITRE_PAR_DEFAUT, CODE_PAR_DEFAUT))[0],
        "status": status,
        "detail": detail,
        "instance": identifiant,
        "code": code,
    }
    if errors:
        corps["errors"] = errors
    if extensions:
        remplaces = CHAMPS_DU_PROBLEME & extensions.keys()
        if remplaces:
            msg = f"Une extension ne remplace pas {sorted(remplaces)}."
            raise ValueError(msg)
        corps |= extensions
    en_tetes = {k: v for k, v in (headers or {}).items() if k.lower() not in EN_TETES_RESERVES}
    en_tetes |= {"Cache-Control": "no-store", "X-Request-Id": identifiant}
    return JSONResponse(corps, status_code=status, media_type=MEDIA, headers=en_tetes)


def _pointeur(chemin: tuple[Any, ...]) -> str:
    """Pointeur JSON (RFC 6901) vers un champ du corps ; la racine s'écrit `""`.

    Une clé saisie par le client revient entière dans le pointeur : au-delà de
    `LONGUEUR_MAX_POINTEUR`, on remonte au parent le plus proche qui tient, et le pointeur reste valide.
    """
    segments = ["/" + str(p).replace("~", "~0").replace("/", "~1") for p in chemin]
    while segments and sum(len(s) for s in segments) > LONGUEUR_MAX_POINTEUR:
        segments.pop()
    return "".join(segments)


def _message(erreur: Mapping[str, Any]) -> str:
    refus = (erreur.get("ctx") or {}).get("error")
    if isinstance(refus, ValeurRefusee):
        return str(refus)
    modele = MESSAGES_422.get(erreur["type"])
    if modele is None:
        return MESSAGE_PAR_DEFAUT
    contexte = dict(erreur.get("ctx") or {})
    if "expected" in contexte:
        contexte["expected"] = str(contexte["expected"]).replace("' or '", "' ou '")
    return modele.format(**contexte)


def _erreur_de_validation(erreur: Mapping[str, Any]) -> dict[str, Any]:
    emplacement, *chemin = erreur["loc"]
    if emplacement == "body":
        if erreur["type"] == "json_invalid":
            return {"pointer": "", "message": MESSAGE_JSON_INVALIDE}
        if erreur["type"] in ETIQUETTE_D_UNION_ABSENTE_OU_INCONNUE:
            return {"pointer": _pointeur((CHAMP_D_ETIQUETTE,)), "message": _message(erreur)}
        # Pydantic place l'étiquette de l'union (`method`) dans le chemin : le pointeur du client vise le
        # champ.
        if chemin and chemin[0] in ETIQUETTES_D_UNION:
            chemin = chemin[1:]
        return {"pointer": _pointeur(tuple(chemin)), "message": _message(erreur)}
    nom = str(chemin[0]) if chemin else ""
    return {"parameter": {"name": nom, "in": str(emplacement)}, "message": _message(erreur)}


def _route_cachee(request: Request) -> bool:
    """Vrai sous `/internal/` tant que la signature n'a pas été vérifiée.

    Une `405` (mauvaise méthode) ou une `422` (corps mal formé, lu avant les dépendances) répondrait à qui
    n'est pas signé que la route existe : elles se rendent `404`, comme tout refus interne.
    """
    verifiee = getattr(request.state, ETAT_SIGNATURE_VERIFIEE, False)
    return request.scope["path"].startswith(PREFIXE_INTERNE) and not verifiee


def _introuvable(request: Request) -> JSONResponse:
    return reponse(request, 404, "introuvable", "Cette adresse n'existe pas.")


def pas_de_session(request: Request) -> JSONResponse:
    return reponse(
        request, 401, "pas_de_session", PAS_DE_SESSION, headers={"WWW-Authenticate": DEFI_D_AUTHENTIFICATION}
    )


async def _route_fermee(request: Request, session_ouverte: LectureDeSession) -> bool:
    """Vrai sous `/api/v1/` tant qu'aucune session n'a été validée.

    Un `404` (adresse inconnue), une `405` (mauvaise méthode, avec son `Allow`) ou une `422` (JSON invalide,
    lu avant les dépendances) répondrait à qui n'a pas de session que la route existe : sous `/api/v1/`,
    ces refus se rendent `401`, comme l'absence de session. Une route qui a validé la session rend ses
    refus tels quels ; avant la dépendance, le cookie est lu ici, car un `401` déconnecterait le front.
    """
    validee = getattr(request.state, ETAT_SESSION_VALIDEE, False)
    chemin = request.scope["path"]
    if not chemin.startswith(PREFIXE_V1) or chemin in PUBLIQUES_DE_V1 or validee:
        return False
    return not await session_ouverte(request)


async def _aucune_session(request: Request) -> bool:
    return False


def _refus_sans_session(request: Request, raison: str) -> JSONResponse:
    journal.info("Session refusée : %s", raison)
    return pas_de_session(request)


def installe(app: FastAPI, session_ouverte: LectureDeSession = _aucune_session) -> None:
    """Les gestionnaires d'erreur de l'application ; `session_ouverte` lit le cookie d'un refus précoce."""
    logging.getLogger("uvicorn.error").addFilter(FILTRE_UVICORN)  # sans doublon : même instance

    @app.exception_handler(Probleme)
    async def _probleme(request: Request, exc: Probleme) -> JSONResponse:
        return reponse(
            request,
            exc.status,
            exc.code,
            exc.detail,
            errors=exc.errors,
            headers=exc.headers,
            extensions=exc.extensions,
        )

    @app.exception_handler(AuthIndisponible)
    async def _auth_indisponible(request: Request, exc: AuthIndisponible) -> JSONResponse:
        # Le texte de l'exception ne porte que le statut et le code d'Auth : il se journalise tel quel.
        _identifiant(request)  # pose l'identifiant dans l'état de la requête si un refus précoce l'a devancé
        contexte = {nom: getattr(request.state, nom, None) for nom in CONTEXTE}
        journal.warning("Auth indisponible : %s", exc, exc_info=exc, extra=contexte)
        return reponse(
            request, 503, CODE_AUTH_INDISPONIBLE, "Le service des comptes ne répond pas pour l'instant."
        )

    @app.exception_handler(StorageUnavailable)
    async def _stockage_indisponible(request: Request, exc: StorageUnavailable) -> JSONResponse:
        # Le texte de l'exception ne porte que le statut rendu par le stockage, jamais la clé.
        _identifiant(request)
        contexte = {nom: getattr(request.state, nom, None) for nom in CONTEXTE}
        journal.warning("Stockage indisponible : %s", exc, exc_info=exc, extra=contexte)
        return reponse(
            request, 503, "stockage_indisponible", "Les images ne sont pas joignables pour l'instant."
        )

    @app.exception_handler(CompteDejaExistant)
    async def _compte_existant(request: Request, exc: CompteDejaExistant) -> JSONResponse:
        return reponse(request, 409, CODE_COMPTE_EXISTANT, "Un compte existe déjà pour cette adresse.")

    @app.exception_handler(PhotoRefused)
    async def _photo_refusee(request: Request, exc: PhotoRefused) -> JSONResponse:
        status, code, detail = PHOTO_REFUSALS[exc.reason]
        if exc.reason is Refusal.TOO_MANY:
            detail = _too_many_photos(exc.max_photos)
        return reponse(request, status, code, detail)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if _route_cachee(request):
            return _introuvable(request)
        if await _route_fermee(request, session_ouverte):
            return _refus_sans_session(request, f"refus_{exc.status_code}_avant_la_session")
        titre, code = STATUTS.get(exc.status_code, (TITRE_PAR_DEFAUT, CODE_PAR_DEFAUT))
        detail = "Cette adresse n'existe pas." if exc.status_code == 404 else titre
        return reponse(request, exc.status_code, code, detail, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        if _route_cachee(request):
            return _introuvable(request)
        if await _route_fermee(request, session_ouverte):
            return _refus_sans_session(request, "refus_422_avant_la_session")
        erreurs = [_erreur_de_validation(e) for e in exc.errors()]
        return reponse(request, 422, "donnees_invalides", "Certaines données ne sont pas valides.", erreurs)

    @app.exception_handler(Exception)
    async def _inattendue(request: Request, exc: Exception) -> JSONResponse:
        identifiant = _identifiant(request)
        # Ce gestionnaire s'exécute au-dessus de nos middlewares, qui ont déjà rendu leurs `ContextVar` :
        # les identifiants se lisent donc dans l'état de la requête.
        contexte = {nom: getattr(request.state, nom, None) for nom in CONTEXTE}
        journal.exception("Erreur inattendue", exc_info=exc, extra=contexte)
        setattr(exc, DEJA_JOURNALISEE, True)
        try:
            suivi.signale(exc, identifiant, gabarit_de_la_route(request.scope))
        except Exception:
            # Un récepteur en panne ne doit pas faire échouer la réponse : on le dit, et on rend la 500.
            journal.exception("Le suivi des erreurs a échoué", extra=contexte)
        return reponse(request, 500, "erreur_interne", "Une erreur inattendue est survenue.")
