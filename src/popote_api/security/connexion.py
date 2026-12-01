"""L'orchestration de la connexion par code (spec § 4, « Session ») et les créneaux que la réauthentification
partage.

Une seule transaction (`base.connexion()`, A16) : elle se VALIDE aussi quand la connexion est refusée,
sinon le compteur d'essais et l'événement de sécurité d'un échec s'annuleraient avec lui. Le résultat est
donc rendu, jamais levé, tant que la transaction est ouverte ; la route le traduit en réponse. L'événement
d'un refus s'écrit dans un point de sauvegarde (`journalise_sans_lever`) : il ne peut pas annuler l'essai.

Ordre, qui est la sécurité de la route : clés HMAC -> créneaux (l'IP d'abord, B6) ->
`ouvre_une_session_par_code`.
Un créneau refusé n'appelle JAMAIS la vérification (aucun essai de code pour un tiers qui martèle), et les
créneaux se prennent AVANT le verrou de la clé de compte et celui de la personne, que la fonction SQL prend
ensuite. Une adresse inconnue prend un créneau, une vérification et un événement comme une connue : rien ne
dit si le compte existe. Le jeton est tiré ici, jamais lu du client.

La réauthentification (`security/reauth_preuves.py`) partage les créneaux (`prend_ou_bloque`) et
le blocage unique par fenêtre (B21) ; `ouvre_une_session` est la partie « succès » de l'acceptation d'une
invitation (jeton neuf, session, événements).
"""

from dataclasses import dataclass
from uuid import UUID

from popote_api.config import Settings
from popote_api.infra.db import Base, Curseur
from popote_api.security.appareil import resume_agent
from popote_api.security.empreintes import Empreintes
from popote_api.security.jeton import JetonMalFormeError, empreinte_du_jeton, jeton_neuf
from popote_api.security.journal_securite import Evenement, journalise, journalise_sans_lever
from popote_api.security.limites_base import CleBloquee, liberer_le_couple, prendre_les_creneaux
from popote_api.security.sessions_base import cree_session, ouvre_une_session_par_code


@dataclass(frozen=True, slots=True)
class Ouverte:
    jeton: str  # pour le cookie, une seule fois ; la base n'en garde que l'empreinte
    session: UUID
    personne: UUID


@dataclass(frozen=True, slots=True)
class Bloquee:
    attente_s: int


@dataclass(frozen=True, slots=True)
class Refusee:
    """Preuve incorrecte : la raison (inconnu, faux, banni, supprimé...) n'est jamais distinguée."""


Resultat = Ouverte | Bloquee | Refusee


@dataclass(frozen=True, slots=True)
class Reauthentifiee:
    """La preuve est la bonne : `reauth_at` de la session de la personne est à l'instant."""


ResultatDeReauthentification = Reauthentifiee | Bloquee | Refusee


async def ouvre_une_session(
    curseur: Curseur,
    personne: UUID,
    *,
    agent: str | None,
    jeton_presente: str | None,
    request_id: str | None,
) -> Ouverte:
    """Jeton neuf, session, et révocation de la session PRÉSENTÉE si elle est valide (B22)."""
    presentee = empreinte_presentee(jeton_presente)
    jeton, empreinte = jeton_neuf()
    # La base révoque la session présentée si elle est valide et écrit elle-même `session_fermee` (0139).
    session = await cree_session(
        curseur, personne, empreinte, resume_agent(agent), session_presentee=presentee
    )
    await journalise(
        curseur, Evenement.connexion_reussie, personne=personne, session=session, request_id=request_id
    )
    return Ouverte(jeton, session, personne)


async def tente_la_connexion_par_code(
    base: Base,
    empreintes: Empreintes,
    reglages: Settings,
    *,
    email: str,
    code_request_id: UUID,
    code: str,
    ip: str | None,
    agent: str | None,
    jeton_presente: str | None,
    request_id: str | None,
) -> Resultat:
    """Lève `PoivreAbsentError` sans poivre (la route répond 503 : on ne compte pas sans clé)."""
    cle_compte = empreintes.cle_compte_requise(email)
    cle_ip = empreintes.cle_ip_requise(ip)
    cle_couple = empreintes.cle_couple_de_connexion_requise(email, ip)
    empreinte_du_code = empreintes.empreinte_du_code(code_request_id, cle_compte, code)
    jeton, empreinte_du_nouveau_jeton = jeton_neuf()
    async with base.connexion() as curseur:
        bloquee = await prend_ou_bloque(curseur, reglages, cle_couple, cle_compte, cle_ip, request_id)
        if bloquee is not None:
            return bloquee
        ouverture = await ouvre_une_session_par_code(
            curseur,
            code_request_id=code_request_id,
            cle_compte=cle_compte,
            empreinte_du_code=empreinte_du_code,
            empreinte_du_jeton=empreinte_du_nouveau_jeton,
            appareil=resume_agent(agent),
            session_presentee=empreinte_presentee(jeton_presente),
            request_id=request_id,
        )
        if not ouverture.ouverte or ouverture.session is None or ouverture.personne is None:
            await journalise_sans_lever(
                curseur, Evenement.connexion_ratee, cle_compte=cle_compte, request_id=request_id
            )
            return Refusee()
        await liberer_le_couple(curseur, cle_couple, cle_compte)  # jamais l'IP
        return Ouverte(jeton, ouverture.session, ouverture.personne)


async def prend_ou_bloque(
    curseur: Curseur,
    reglages: Settings,
    cle_couple: bytes,
    cle_compte: bytes,
    cle_ip: bytes,
    request_id: str | None,
) -> Bloquee | None:
    """Les créneaux, l'IP d'abord (B6) ; `Bloquee` s'il en manque un, et alors rien d'autre ne s'exécute."""
    creneaux = await prendre_les_creneaux(curseur, cle_couple, cle_compte, cle_ip, reglages)
    if creneaux.passe:
        return None
    # Un seul événement par fenêtre de blocage (B21) : 100 essais refusés n'en écrivent qu'un.
    if creneaux.nouveau_blocage is not None:
        # La clé qui vient de bloquer, et elle seule : un blocage d'IP ne marque pas le compte visé ;
        # le couple s'écrit avec la clé du compte et celle de l'IP, le compte entier avec celle du compte.
        par_ip = creneaux.nouveau_blocage is CleBloquee.ip
        avec_ip = creneaux.nouveau_blocage in (CleBloquee.ip, CleBloquee.couple)
        await journalise_sans_lever(
            curseur,
            Evenement.connexion_bloquee,
            cle_compte=None if par_ip else cle_compte,
            cle_ip=cle_ip if avec_ip else None,
            request_id=request_id,
        )
    return Bloquee(creneaux.attente_s)


def empreinte_presentee(jeton: str | None) -> bytes | None:
    if jeton is None:
        return None
    try:
        return empreinte_du_jeton(jeton)
    except JetonMalFormeError:
        return None  # un cookie invalide est ignoré, sans erreur
