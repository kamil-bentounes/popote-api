"""Accès à Postgres : quatre pools et leurs contextes (spec § 5.1, § 8.2 ; plan 0.5 IA pour le graphe).

- `Base.personne(id)` : pool `popote_api`, `set local role authenticated`, identité de la personne.
- `Base.session(empreinte)` : le contexte « personne » d'une requête portée par une session. Lit la session
  SANS écrire ni verrouiller (`lit_la_session`, exécutable par `popote_api` seul) puis emprunte
  `authenticated`, dans la MÊME transaction. L'activité d'une session vue depuis plus de 5 minutes s'écrit
  dans sa propre transaction courte, validée AVANT celle de la route : aucun verrou de personne ni de ligne
  de session n'est tenu quand la route prend le sien (foyer, invitation, personne, lignes ; migration 0148).
- `Base.connexion()` : son propre pool `popote_api`, ni rôle emprunté ni identité (`current_user =
  popote_api`). Réservé aux fonctions `security definer` dont seul `popote_api` a l'`execute` : connexion,
  limites, sessions, vérification d'un mot de passe (liste fermée). Une route qui tient la transaction de sa
  personne l'appelle : pris dans le même pool, des requêtes qui en tiendraient toutes les connexions
  s'attendraient l'une l'autre jusqu'au délai (#1229). Qui tient ce pool ne demande jamais l'autre : aucune
  attente ne boucle.
- `Base.service()` : pool `popote_internal`, `set local role service_role`. Réservé aux routes internes,
  à l'invitation et aux purges (liste fermée).
- `Base.graphe()` : un autre pool `popote_api`, celui des points de contrôle de l'assistant, que le
  checkpointer de LangGraph emprunte lui-même ; aucune identité n'y est posée (`ia/memoire.py` seul).

Chaque contexte est UNE transaction, ouverte dans le bon rôle : `commit` en sortie normale, `rollback` sur
exception ou annulation. Tout ce qui est posé (rôle, identité, délais) l'est par `set local` ou
`set_config(..., true)`, donc meurt avec la transaction : une connexion rendue au pool, que le pooler en mode
transaction peut passer à un autre client, ne garde rien.
"""

import asyncio
import json
import logging
import selectors
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, LiteralString, Self
from uuid import UUID

import psycopg
from psycopg import AsyncClientCursor, AsyncConnection, AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

journal = logging.getLogger(__name__)

DELAI_TOTAL_S = 3  # connexion et requête de la sonde comprises
DUREE_DU_CACHE_S = 5.0
ATTENTE_D_UNE_CONNEXION_S = 2.0  # au-delà : PoolTimeout, que la frontière rend en 503 base_indisponible
DELAI_DE_CONNEXION_S = 5
# Une connexion rendue au pool depuis moins longtemps, dont la socket est restée muette, est remise sans
# sonde : Supavisor ferme une connexion inactive bien plus tard, et un serveur qui la coupe l'annonce.
INACTIVITE_SANS_SONDE_S = 5.0
# Les routes, dont les outils d'un tour de l'assistant (deux au plus) ; `connexion()` et les points de
# contrôle ont chacun leur pool. 6 + 2 + 3 + 2 = 13 connexions par instance (plan 0.5 IA, budget à mesurer
# en I16) : les 2 de `connexion()` sont prises sur les 8 des routes.
TAILLE_MAX_API = 6
TAILLE_MAX_CONNEXION = 2
TAILLE_MAX_GRAPHE = 3
TAILLE_MAX_INTERNE = 2

# Lit une vraie table, c'est ce qui garde le projet Supabase éveillé (spec § 3.11). `instance_setting` :
# sa politique `true` la rend lisible par `authenticated` sans foyer, et la migration 0009 y sème
# toujours une ligne.
REQUETE_DE_SONDE: LiteralString = "select 1 from public.instance_setting limit 1"

# Délais côté base, posés par `set local` en tête de chaque transaction. Ils doublent `alter role` de la
# migration 0132 (un test compare les deux) : `set role` n'applique pas les réglages du rôle emprunté, et seul
# le rôle de connexion porte les siens. Valeurs et raisons : voir la migration.
DELAIS_API: LiteralString = (
    "set local statement_timeout = '8s'; set local lock_timeout = '5s'; "
    "set local idle_in_transaction_session_timeout = '15s'"
)
DELAIS_INTERNE: LiteralString = (
    "set local statement_timeout = '30s'; set local lock_timeout = '10s'; "
    "set local idle_in_transaction_session_timeout = '15s'"
)
# Le contexte service coupe plus tôt que le rôle (30 s, migration 0132) : l'API répond à 25 s
# (`limites.Delai`), et sous Supavisor l'annulation de la requête ne la coupe pas côté base. Sans cette
# borne, le travail continuerait après la `503`.
DELAI_DE_LA_BASE_DU_SERVICE = "20s"
ROLE_PERSONNE: LiteralString = "set local role authenticated"
PREAMBULE_PERSONNE: LiteralString = f"{ROLE_PERSONNE}; {DELAIS_API}"
# Ouvre la session d'une requête en un aller-retour (#1241), dans cet ordre : les délais, qui bornent aussi
# la lecture ; la session, lue sous le rôle de connexion (seul à pouvoir exécuter `lit_la_session`, sans
# écriture ni verrou, voir `NOTE_L_ACTIVITE`) avec ses revendications, posées seulement si elle rend une
# ligne ; le rôle `authenticated` ; le profil de la personne, sous sa RLS. Une session refusée ne pose aucune
# revendication : le profil ne rend rien, et l'appelant annule la transaction avant tout autre travail.
# Plusieurs instructions et des paramètres : la liaison se fait côté client (`AsyncClientCursor`).
OUVRE_LA_SESSION: LiteralString = (
    f"{DELAIS_API}; "  # noqa: S608  # des constantes ; les valeurs sont liées par le curseur
    "select person_id, session_id, reauth_at, activite_perimee, "
    "set_config('request.jwt.claims', "
    "(%(revendications)s::jsonb || jsonb_build_object('sub', person_id))::text, true) "
    "from public.lit_la_session(%(empreinte)s); "
    f"{ROLE_PERSONNE}; "
    "select household_id, role from public.user_profile where id = auth.uid()"
)
# L'activité d'une session vue depuis plus de 5 minutes : la personne d'abord, la ligne ensuite, en une
# transaction à part que rien ne retient.
NOTE_L_ACTIVITE: LiteralString = "select public.note_l_activite_de_la_session(%s)"
# Lue seulement quand la session est refusée : `session_fermee`, `compte_supprime`, ou null (échue, inconnue,
# personne bannie).
RAISON_DU_REFUS: LiteralString = "select public.raison_du_refus_de_session(%s) as raison"
PREAMBULE_CONNEXION: LiteralString = DELAIS_API  # pas de `set role` : la transaction reste `popote_api`
# L'écriture de l'activité attend la personne 1 s au plus : elle est facultative.
PREAMBULE_ACTIVITE: LiteralString = f"{DELAIS_API}; set local lock_timeout = '1s'"
PREAMBULE_SERVICE: LiteralString = (
    f"set local role service_role; {DELAIS_INTERNE}; "
    f"set local statement_timeout = '{DELAI_DE_LA_BASE_DU_SERVICE}'"
)


class FiltreDuPool(logging.Filter):
    """Ne laisse passer des journaux de psycopg et de son pool que le modèle du message, jamais ses valeurs.

    Ils écrivent l'erreur de libpq (« connection to server at "<hôte>", port … ») et la représentation de la
    connexion (hôte, port, base, rôle) : l'adresse de la base n'a pas à finir dans un journal. On garde le
    texte jusqu'au premier `%` (« error connecting in », « discarding expired connection »), sans arguments ni
    pile.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = str(record.msg).partition("%")[0].rstrip(" :")
        record.args = None
        record.exc_info = None
        record.exc_text = None
        return True


FILTRE_DU_POOL = FiltreDuPool()
# Les journaux de psycopg et de son pool (un filtre de logger ne vaut pas pour ses enfants : liste explicite).
JOURNAUX_A_FILTRER = (
    "psycopg",
    "psycopg.pool",
    "psycopg.transaction",
    "psycopg.waiting",
    "psycopg_pool.sched",
    "psycopg_pool.sched_async",
)

type Curseur = AsyncCursor[DictRow]
type Pool = AsyncConnectionPool[AsyncConnection[Any]]


class BaseError(Exception):
    """Racine des échecs d'accès à la base qui ne viennent pas de psycopg."""


@dataclass(frozen=True, slots=True)
class SessionCourante:
    """Ce que rend la lecture d'une session valide : personne, session, dernière réauthentification."""

    personne: UUID
    session: UUID
    reauth_at: datetime


@dataclass(frozen=True, slots=True)
class Profil:
    """Le foyer d'une personne et son rôle (`owner` ou `member`)."""

    foyer: UUID
    role: str


@dataclass(frozen=True, slots=True)
class SessionOuverte(SessionCourante):
    """La session valide d'une requête, et le profil de sa personne lu dans la même transaction."""

    profil: Profil | None  # pas encore de foyer


class SessionRefuseeError(Exception):
    """Aucune session valide n'a cette empreinte (inconnue, échue, révoquée, personne bannie ou supprimée).

    Ce n'est pas une panne de la base : la frontière HTTP en fait un `401`.
    """


class SessionFermeeError(SessionRefuseeError):
    """La session de cette empreinte a été fermée (révoquée), et sa personne n'est ni bannie ni supprimée."""


class CompteSupprimeError(SessionRefuseeError):
    """La session de cette empreinte était ouverte quand son compte a été supprimé (30 jours au plus)."""


class BaseIndisponibleError(BaseError):
    """Aucune base n'est configurée pour le pool `popote_api`, ou elle n'a pas répondu à temps."""


class ServiceIndisponibleError(BaseError):
    """Le pool `popote_internal` n'est pas configuré : `POPOTE_DATABASE_URL_INTERNAL` manque."""


def revendications_personne(personne_id: UUID, emetteur: str | None) -> dict[str, str]:
    """Ce que PostgREST pose dans `request.jwt.claims` pour une personne connectée, et que le SQL lit.

    Inventaire des migrations (`tests/unit/test_revendications.py` le garde) : `sub` (via `auth.uid()`),
    `role` (`is_service_role()`, `auth.role()`) et `iss` (`tg_recipe_photo`). Le JWT de GoTrue porte aussi
    `aud`, `exp`, `iat`, `email`, `phone`, `app_metadata`, `user_metadata`, `aal`, `amr`, `session_id` et
    `is_anonymous` : aucune requête ne les lit, on ne les invente pas.
    """
    return {"sub": str(personne_id), **_revendications_sans_sujet(emetteur)}


def _revendications_sans_sujet(emetteur: str | None) -> dict[str, str]:
    """Celles d'une personne, sauf `sub` : `OUVRE_LA_SESSION` l'ajoute en SQL, depuis la session lue."""
    revendications = {"role": "authenticated"}
    if emetteur:
        revendications["iss"] = emetteur
    return revendications


class VerifieLesConnexions:
    """Le `check` du pool : ne sonde la base que pour une connexion douteuse, pas à chaque emprunt (#1241).

    La sonde (`check_connection`) est un aller-retour de plus par requête. Une connexion est douteuse si elle
    n'a pas été remise depuis `INACTIVITE_SANS_SONDE_S`, ou si sa socket a reçu quelque chose pendant qu'elle
    dormait : rien n'y arrive sans demande, sauf l'annonce d'une fermeture (message `FATAL` d'un serveur qui
    coupe, fin de flux). La sonde d'une connexion morte lève : le pool la jette et en prend une autre.
    """

    def __init__(self, *, horloge: Callable[[], float] = time.monotonic) -> None:
        self._horloge = horloge
        self._remise_a: weakref.WeakKeyDictionary[AsyncConnection[Any], float] = weakref.WeakKeyDictionary()

    async def __call__(self, connexion: AsyncConnection[Any]) -> None:
        remise_a = self._remise_a.get(connexion)
        if remise_a is None or self._horloge() - remise_a > INACTIVITE_SANS_SONDE_S or _a_recu(connexion):
            await AsyncConnectionPool.check_connection(connexion)
        self._remise_a[connexion] = self._horloge()


def _a_recu(connexion: AsyncConnection[Any]) -> bool:
    """Vrai si la socket a quelque chose à lire, sans attendre ; une connexion fermée lève.

    `selectors` plutôt que `select.select`, qui refuse un descripteur au-delà de 1024 : sous charge, toutes
    les connexions seraient jetées.
    """
    with selectors.DefaultSelector() as selecteur:
        selecteur.register(connexion.pgconn.socket, selectors.EVENT_READ)
        return bool(selecteur.select(timeout=0))


def cree_pool(dsn: str, taille_max: int, attente_s: float = ATTENTE_D_UNE_CONNEXION_S) -> Pool:
    """Un pool fermé, sans connexion ouverte : le conteneur dort à zéro instance (`min_size=0`).

    Pas d'instruction préparée : le pooler en mode transaction change de serveur d'une transaction à l'autre.
    `autocommit` : la transaction est celle, explicite, de chaque contexte, et une connexion qui rentre au
    pool n'a jamais de transaction implicite ouverte. `check` : Supavisor ferme les connexions inactives, on
    ne remet pas au code une connexion morte (`VerifieLesConnexions`).
    """
    return AsyncConnectionPool(
        dsn,
        min_size=0,
        max_size=taille_max,
        open=False,
        timeout=attente_s,
        check=VerifieLesConnexions(),
        kwargs={"autocommit": True, "prepare_threshold": None, "connect_timeout": DELAI_DE_CONNEXION_S},
    )


class Base:
    """Les pools et leurs contextes. Une instance par application, fermée à l'arrêt."""

    def __init__(
        self,
        api: Pool | None,
        interne: Pool | None,
        *,
        emetteur: str | None = None,
        graphe: Pool | None = None,
        connexion: Pool | None = None,
    ) -> None:
        for nom in JOURNAUX_A_FILTRER:
            logging.getLogger(nom).addFilter(FILTRE_DU_POOL)  # sans doublon : même instance
        self._api = api
        self._interne = interne
        self._graphe = graphe
        self._connexion = connexion
        self._emetteur = emetteur

    @classmethod
    def depuis_dsn(cls, dsn_api: str | None, dsn_interne: str | None, *, emetteur: str | None = None) -> Self:
        return cls(
            cree_pool(dsn_api, TAILLE_MAX_API) if dsn_api else None,
            cree_pool(dsn_interne, TAILLE_MAX_INTERNE) if dsn_interne else None,
            emetteur=emetteur,
            graphe=cree_pool(dsn_api, TAILLE_MAX_GRAPHE) if dsn_api else None,
            connexion=cree_pool(dsn_api, TAILLE_MAX_CONNEXION) if dsn_api else None,
        )

    @property
    def service_configure(self) -> bool:
        return self._interne is not None

    async def ouvre(self) -> None:
        """Ouvre les pools : `wait=False` ne bloque jamais, et `min_size=0` n'ouvre aucune connexion."""
        for pool in self._pools():
            await pool.open(wait=False)

    async def ferme(self) -> None:
        for pool in self._pools():
            await pool.close()

    def _pools(self) -> list[Pool]:
        return [
            pool for pool in (self._api, self._interne, self._graphe, self._connexion) if pool is not None
        ]

    def personne(self, personne_id: UUID) -> AbstractAsyncContextManager[Curseur]:
        """Une transaction qui agit comme cette personne : la RLS et les gardes jouent comme pour elle."""
        revendications = revendications_personne(personne_id, self._emetteur)
        return _contexte(self._api, PREAMBULE_PERSONNE, revendications, BaseIndisponibleError())

    def session(self, empreinte: bytes) -> AbstractAsyncContextManager[tuple[SessionOuverte, Curseur]]:
        """Une transaction qui lit la session, puis agit comme sa personne ; `SessionRefuseeError` sinon.

        Cas courant : un seul emprunt au pool, la lecture de la session (sans écriture ni verrou) et tout
        le travail de la requête partagent la transaction, que le contexte valide en sortie normale. Activité
        périmée (plus de 5 minutes) : la lecture est abandonnée, l'activité s'écrit dans une transaction
        courte validée tout de suite (un deuxième emprunt, jamais en même temps que le premier), puis la
        requête recommence (un troisième). Session refusée : la transaction est annulée, et sa raison se lit
        dans une autre, sous le rôle de connexion. Rien n'est tenu quand la route démarre.
        """
        return _contexte_de_session(self._api, empreinte, self._emetteur)

    def connexion(self) -> AbstractAsyncContextManager[Curseur]:
        """Une transaction `popote_api` sans rôle emprunté ni revendication : aucune table n'y est lisible.

        Elle ne sert qu'à appeler les fonctions `security definer` réservées à `popote_api` (rien n'y
        identifie une personne : aucune revendication, et le schéma `auth` lui est fermé).
        Seul le code de la liste fermée l'appelle, avec ou sans la transaction de sa personne ouverte ; jamais
        l'inverse : qui tient `connexion()` n'ouvre ni `personne()` ni `session()`.
        """
        return _contexte(self._connexion, PREAMBULE_CONNEXION, None, BaseIndisponibleError())

    def service(self) -> AbstractAsyncContextManager[Curseur]:
        """Une transaction `service_role`. Seul le code de la liste fermée l'appelle."""
        revendications = {"role": "service_role"}
        return _contexte(self._interne, PREAMBULE_SERVICE, revendications, ServiceIndisponibleError())

    def graphe(self) -> Pool:
        """Le pool des points de contrôle de l'assistant. Seule `ia/memoire.py` le prend.

        Ni rôle emprunté ni identité : l'appartenance d'un fil est prouvée par `ia_fil`, pas par ce pool.
        """
        if self._graphe is None:
            raise BaseIndisponibleError
        return self._graphe

    async def repond(self) -> bool:
        """Vrai si la table de référence rend une ligne ; la ligne n'est ni gardée ni journalisée."""
        try:
            async with asyncio.timeout(DELAI_TOTAL_S):
                # Sans revendication : la politique de `instance_setting` ne regarde personne.
                async with _contexte(self._api, PREAMBULE_PERSONNE, None, BaseIndisponibleError()) as curseur:
                    await curseur.execute(REQUETE_DE_SONDE)
                    ligne = await curseur.fetchone()
        except (psycopg.Error, BaseError, TimeoutError) as erreur:
            # Le type seulement : le message de libpq peut contenir l'hôte de la base.
            journal.warning("Base indisponible : %s", type(erreur).__name__)
            return False
        if ligne is None:
            journal.warning("Base indisponible : aucune ligne lisible dans la table de référence")
        return ligne is not None


@asynccontextmanager
async def _transaction(pool: Pool | None, absente: BaseError) -> AsyncIterator[Curseur]:
    """Une connexion du pool, une transaction, un curseur : la transaction se valide en sortie normale."""
    if pool is None:
        raise absente
    async with pool.connection() as connexion, connexion.transaction():
        async with connexion.cursor(row_factory=dict_row) as curseur:
            yield curseur


@asynccontextmanager
async def _contexte(
    pool: Pool | None,
    preambule: LiteralString,
    revendications: dict[str, str] | None,
    absente: BaseError,
) -> AsyncIterator[Curseur]:
    async with _transaction(pool, absente) as curseur:
        if revendications is None:
            await curseur.execute(preambule)
        else:
            # Un aller-retour : plusieurs instructions et un paramètre, liés côté client.
            async with AsyncClientCursor(curseur.connection) as lot:
                await lot.execute(
                    preambule + "; select set_config('request.jwt.claims', %s, true)",
                    (json.dumps(revendications),),
                )
        yield curseur


_REFUS_PAR_RAISON: Final[Mapping[str, type[SessionRefuseeError]]] = {
    "session_fermee": SessionFermeeError,
    "compte_supprime": CompteSupprimeError,
}


class _ActivitePerimee(Exception):
    """La session lue n'a pas été vue depuis plus de 5 minutes : à écrire avant la transaction de la route."""


class _SessionAbsente(Exception):
    """Aucune session valide : la transaction, déjà sous `authenticated`, s'annule avant de lire le refus."""


@asynccontextmanager
async def _contexte_de_session(
    pool: Pool | None, empreinte: bytes, emetteur: str | None
) -> AsyncIterator[tuple[SessionOuverte, Curseur]]:
    activite_notee = False
    while True:
        try:
            async with _transaction(pool, BaseIndisponibleError()) as curseur:
                ligne, profil = await _ouvre_la_session(curseur, empreinte, emetteur)
                if ligne is None:
                    raise _SessionAbsente
                if ligne["activite_perimee"] and not activite_notee:
                    raise _ActivitePerimee  # rien n'est tenu : la lecture ne verrouille rien
                ouverte = SessionOuverte(ligne["person_id"], ligne["session_id"], ligne["reauth_at"], profil)
                yield ouverte, curseur
            return
        except _ActivitePerimee:
            # Une fois : si l'activité reste périmée (écriture concurrente, session fermée entre-temps), la
            # requête continue sans elle ; la suivante réessaiera.
            await _note_l_activite(pool, empreinte)
            activite_notee = True
        except _SessionAbsente:
            raise await _refus_de_session(pool, empreinte) from None


async def _ouvre_la_session(
    curseur: Curseur, empreinte: bytes, emetteur: str | None
) -> tuple[DictRow | None, Profil | None]:
    """La ligne de la session (ou `None`) et le profil de sa personne, lus par `OUVRE_LA_SESSION`."""
    parametres = {"empreinte": empreinte, "revendications": json.dumps(_revendications_sans_sujet(emetteur))}
    async with AsyncClientCursor(curseur.connection, row_factory=dict_row) as lot:
        await lot.execute(OUVRE_LA_SESSION, parametres)
        lectures: list[list[DictRow]] = []
        while True:
            if lot.description is not None:  # les `set` ne rendent rien
                lectures.append(await lot.fetchall())
            if not lot.nextset():
                break
    sessions, profils = lectures
    profil = Profil(profils[0]["household_id"], profils[0]["role"]) if profils else None
    return (sessions[0] if sessions else None), profil


async def _refus_de_session(pool: Pool | None, empreinte: bytes) -> SessionRefuseeError:
    """Ce qui refuse la session : `session_fermee`, `compte_supprime`, ou un refus sans raison à dire."""
    async with _contexte(pool, PREAMBULE_CONNEXION, None, BaseIndisponibleError()) as curseur:
        await curseur.execute(RAISON_DU_REFUS, (empreinte,))
        refus = await curseur.fetchone()
    assert refus is not None  # noqa: S101  # la fonction rend toujours une ligne
    return _REFUS_PAR_RAISON.get(refus["raison"], SessionRefuseeError)()


async def _note_l_activite(pool: Pool | None, empreinte: bytes) -> None:
    """Écrit l'activité en sa propre transaction, validée tout de suite : rien n'est tenu pendant la route.

    Au mieux : l'activité ne fait pas échouer une requête dont la session est valide. Un verrou qui n'a pas
    lâché en 1 s (une fermeture longue), un interblocage ou un délai de requête laissent l'activité périmée ;
    la requête suivante réessaiera. Seuls ces trois cas sont avalés, et journalisés par leur type.
    """
    try:
        async with _contexte(pool, PREAMBULE_ACTIVITE, None, BaseIndisponibleError()) as curseur:
            await curseur.execute(NOTE_L_ACTIVITE, (empreinte,))
    except (
        psycopg.errors.LockNotAvailable,
        psycopg.errors.DeadlockDetected,
        psycopg.errors.QueryCanceled,
    ) as erreur:
        journal.warning("Activité de session non écrite : %s", type(erreur).__name__)


class SondeBase:
    """La disponibilité de la base, mise en cache pour ne pas emprunter une connexion par sondage.

    Le résultat, succès ou échec, reste valable `DUREE_DU_CACHE_S` secondes, et un seul sondage
    est en vol à la fois : un afflux de requêtes sur /readyz n'épuise pas les connexions.
    """

    def __init__(
        self,
        verifie: Callable[[], Awaitable[bool]] | None,
        *,
        horloge: Callable[[], float] = time.monotonic,
    ) -> None:
        self._verifie = verifie
        self._horloge = horloge
        self._verrou = asyncio.Lock()
        self._valable_jusqu_a: float | None = None
        self._resultat = False

    async def disponible(self) -> bool:
        if self._verifie is None:
            return False
        async with self._verrou:
            if self._valable_jusqu_a is not None and self._horloge() < self._valable_jusqu_a:
                return self._resultat
            self._resultat = await self._verifie()
            self._valable_jusqu_a = self._horloge() + DUREE_DU_CACHE_S
            return self._resultat
