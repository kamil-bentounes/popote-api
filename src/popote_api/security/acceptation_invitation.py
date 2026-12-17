"""Lire, demander le code et accepter une invitation (0.4bis S13 ; spec § 4, § 5.1 ; leçons 1 et 3).

L'ordre est la sécurité de la route, et rien d'autre ne s'exécute avant l'étape qui le précède :

  (1) créneau `invitation_ip` ; (2) lecture SANS EFFET du lien : inconnu, mal formé ou sans adresse ->
  `Inconnue`, échu, utilisé, révoqué -> `LienRefuse`, avant tout appel externe ; (3) créneau
  `invitation_link` ; (4) quand l'hôte détient le jeton (`delivered_by_host`), le code envoyé à l'adresse DE
  L'INVITATION est vérifié ici : un code absent ou faux -> `CodeIncorrect`, avant tout refus qui parlerait du
  compte ou du foyer ; (5) foyer complet -> `FoyerComplet` ; (6) l'adresse, lue en base (jamais du client) ;
  un compte avec profil ou externe -> `CompteExistant` (lien non consommé, aucun appel à Auth) ; (7) Auth :
  compte neuf ou reprise d'un compte sans profil (mot de passe jeté) ; (8) UNE transaction,
  `accepte_invitation` : le lien, le code, le profil, la session et les événements.

L'appel à Auth se fait AVANT la transaction et jamais dedans. Si la transaction échoue, rien n'est consommé :
le lien reste valable, le compte créé est un orphelin sans profil que la tentative suivante reprend ; Auth en
panne, c'est `AuthIndisponible` (503), lien intact.

Ni le jeton, ni son empreinte, ni l'adresse, ni le code ne sont journalisés.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final
from uuid import UUID, uuid4

from popote_api.config import Settings
from popote_api.infra.auth_admin import AuthAdmin, AuthIndisponible, CompteDejaExistant
from popote_api.infra.db import Base, Curseur
from popote_api.security.appareil import resume_agent
from popote_api.security.code_de_connexion import Courrier
from popote_api.security.codes import VIE_DU_CODE_S, code_neuf
from popote_api.security.connexion import Ouverte, empreinte_presentee
from popote_api.security.empreintes import Empreintes
from popote_api.security.jeton import FORME_DU_JETON, jeton_neuf

journal = logging.getLogger(__name__)

SCOPE_IP: Final = "invitation_ip"
SCOPE_LIEN: Final = "invitation_link"
# Cinq codes par lien et par 24 heures (la base le décide). Elle ne dit pas quand le plus ancien se libère
# (24 heures au plus) : une heure est l'attente proposée, le client réessaie jusqu'à la libération.
ETAT_PLAFOND_DE_CODES: Final = "plafond"
ATTENTE_APRES_LE_PLAFOND_S: Final = 3600


class EtatDuLien(StrEnum):
    valide = "valide"
    expiree = "expiree"
    utilisee = "utilisee"
    revoquee = "revoquee"
    inconnue = "inconnue"


@dataclass(frozen=True, slots=True)
class Bloquee:
    attente_s: int


@dataclass(frozen=True, slots=True)
class Inconnue:
    """Jeton inconnu, mal formé OU lien sans adresse : une seule réponse pour les trois."""


@dataclass(frozen=True, slots=True)
class LienRefuse:
    etat: EtatDuLien  # expiree, utilisee ou revoquee
    # Le prénom de l'hôte d'un lien échu depuis moins de sept jours (l'écran dit « {Hôte} reçoit ta
    # demande »).
    host_first_name: str | None = None


@dataclass(frozen=True, slots=True)
class Inspectee:
    host_first_name: str | None
    host_color_slot: int | None
    invited_first_name: str | None
    expires_at: object  # datetime ; typé large pour que le modèle de sortie le valide
    needs_mail_code: bool


@dataclass(frozen=True, slots=True)
class CodeIncorrect:
    """Le code d'invitation manque ou ne convient pas (faux, échu, épuisé, d'un autre lien)."""


@dataclass(frozen=True, slots=True)
class FoyerComplet:
    """Le foyer du lien a déjà ses places : le lien n'est pas consommé."""


@dataclass(frozen=True, slots=True)
class CompteExistant:
    """L'adresse a déjà un compte qu'on ne reprend pas : le lien n'est pas consommé."""


@dataclass(frozen=True, slots=True)
class SessionDifferente:
    """La session présentée n'est pas celle du compte de l'adresse invitée : le lien n'est pas consommé."""


@dataclass(frozen=True, slots=True)
class DejaDansUnFoyer:
    """La personne de la session présentée est déjà membre d'un foyer : le lien n'est pas consommé."""


@dataclass(frozen=True, slots=True)
class Occupee:
    """Un autre lien vise la même adresse, ou le compte est en cours de suppression : réessayer."""


Resultat = (
    Ouverte
    | Bloquee
    | Inconnue
    | LienRefuse
    | CodeIncorrect
    | FoyerComplet
    | CompteExistant
    | SessionDifferente
    | DejaDansUnFoyer
    | Occupee
)


@dataclass(frozen=True, slots=True)
class Compte:
    """Le compte d'une adresse (`compte_pour_acceptation`)."""

    id: UUID
    a_un_profil: bool
    externe: bool
    en_suppression: bool


def empreinte_du_lien(jeton: str) -> bytes | None:
    """Le SHA-256 de la chaîne ASCII du jeton (comme `tire_un_jeton`), `None` si ce n'est pas un jeton."""
    if FORME_DU_JETON.fullmatch(jeton) is None:
        return None
    return hashlib.sha256(jeton.encode("ascii")).digest()


async def _creneau(curseur: Curseur, scope: str, cle: bytes, limite: int, fenetre_s: int) -> int:
    await curseur.execute(
        "select public.prend_un_creneau_invitation(%s, %s, %s, %s) as attente_s",
        (scope, cle, limite, fenetre_s),
    )
    ligne = await curseur.fetchone()
    if ligne is None:
        raise RuntimeError("prend_un_creneau_invitation n'a rien rendu")
    return int(ligne["attente_s"])


async def inspecte(
    base: Base, empreintes: Empreintes, reglages: Settings, *, jeton: str, ip: str | None
) -> Inspectee | Bloquee | Inconnue | LienRefuse:
    """Lecture d'un lien (elle ne fait que noter sa première ouverture).

    Lève `PoivreAbsentError` sans poivre (la route répond 503)."""
    cle_ip = empreintes.cle_ip_requise(ip)
    empreinte = empreinte_du_lien(jeton)
    async with base.connexion() as curseur:
        attente = await _creneau(
            curseur, SCOPE_IP, cle_ip, reglages.invitation_essais_par_ip, reglages.invitation_fenetre_s
        )
        if attente:
            return Bloquee(attente)
        if empreinte is None:
            return Inconnue()
        await curseur.execute(
            "select etat, host_first_name, host_color_slot, invited_first_name, expires_at, delivered_by_host"
            " from public.ouvre_une_invitation(%s)",
            (empreinte,),
        )
        ligne = await curseur.fetchone()
    if ligne is None:
        raise RuntimeError("ouvre_une_invitation n'a rien rendu")
    etat = EtatDuLien(ligne["etat"])
    if etat is EtatDuLien.inconnue:
        return Inconnue()
    if etat is EtatDuLien.expiree:
        return LienRefuse(etat, ligne["host_first_name"])
    if etat is not EtatDuLien.valide:
        return LienRefuse(etat)
    return Inspectee(
        ligne["host_first_name"],
        ligne["host_color_slot"],
        ligne["invited_first_name"],
        ligne["expires_at"],
        ligne["delivered_by_host"],
    )


@dataclass(frozen=True, slots=True)
class LienLu:
    """Un lien lu sans effet : jamais l'adresse. `id` et `foyer` sont nuls pour un jeton inconnu."""

    etat: EtatDuLien
    id: UUID | None
    foyer: UUID | None
    hote: str | None
    par_l_hote: bool
    foyer_complet: bool


async def lit_le_lien(curseur: Curseur, empreinte: bytes) -> LienLu:
    await curseur.execute(
        "select etat, id, household_id, host_first_name, delivered_by_host, foyer_complet"
        " from public.lit_une_invitation(%s)",
        (empreinte,),
    )
    ligne = await curseur.fetchone()
    if ligne is None:
        raise RuntimeError("lit_une_invitation n'a rien rendu")
    return LienLu(
        EtatDuLien(ligne["etat"]),
        ligne["id"],
        ligne["household_id"],
        ligne["host_first_name"],
        ligne["delivered_by_host"],
        ligne["foyer_complet"],
    )


def refus_du_lien(etat: EtatDuLien, hote: str | None = None) -> Inconnue | LienRefuse | None:
    """`None` : le lien est valide. Un lien inconnu, ou sans adresse, se rend `Inconnue`."""
    if etat is EtatDuLien.valide:
        return None
    if etat is EtatDuLien.inconnue:
        return Inconnue()
    return LienRefuse(etat, hote if etat is EtatDuLien.expiree else None)


@dataclass(frozen=True, slots=True)
class Demandee:
    """`code_request_id` : celui de la demande en cours (le même pendant 60 s). `courrier` : `None` si le code
    déjà parti il y a moins de 60 s n'est pas remplacé."""

    code_request_id: UUID
    courrier: Courrier | None


async def demande_le_code(
    base: Base,
    empreintes: Empreintes,
    reglages: Settings,
    *,
    jeton: str,
    ip: str | None,
    maintenant: datetime,
) -> Demandee | Bloquee | Inconnue | LienRefuse:
    """Le code d'un lien, envoyé à l'adresse DU LIEN (jamais à une adresse du client).

    Un lien inconnu, échu, utilisé ou révoqué ne reçoit rien. Lève `PoivreAbsentError` sans poivre."""
    cle_ip = empreintes.cle_ip_requise(ip)
    empreinte = empreinte_du_lien(jeton)
    async with base.service() as curseur:
        attente = await _creneau(
            curseur, SCOPE_IP, cle_ip, reglages.invitation_essais_par_ip, reglages.invitation_fenetre_s
        )
        if attente:
            return Bloquee(attente)
        if empreinte is None:
            return Inconnue()
        lien = await lit_le_lien(curseur, empreinte)
        refus = refus_du_lien(lien.etat, lien.hote)
        if refus is not None or lien.id is None:
            return refus or Inconnue()
        attente = await _creneau(
            curseur,
            SCOPE_LIEN,
            empreintes.cle_lien_requise(lien.id),
            reglages.invitation_essais_par_lien,
            reglages.invitation_fenetre_s,
        )
        if attente:
            return Bloquee(attente)
        cle_du_code = empreintes.cle_de_code_d_invitation_requise(lien.id)
        code, identifiant = code_neuf(), uuid4()
        await curseur.execute(
            "select etat, demande, nouveau, adresse from public.demande_un_code_d_invitation(%s, %s, %s, %s)",
            (
                empreinte,
                identifiant,
                cle_du_code,
                empreintes.empreinte_du_code(identifiant, cle_du_code, code),
            ),
        )
        ligne = await curseur.fetchone()
    if ligne is None:
        raise RuntimeError("demande_un_code_d_invitation n'a rien rendu")
    if ligne["etat"] == ETAT_PLAFOND_DE_CODES:
        return Bloquee(ATTENTE_APRES_LE_PLAFOND_S)
    refus = refus_du_lien(EtatDuLien(ligne["etat"]))
    if refus is not None:
        return refus
    courrier = (
        Courrier(ligne["adresse"], code, maintenant + timedelta(seconds=VIE_DU_CODE_S), but="invitation")
        if ligne["nouveau"]
        else None
    )
    return Demandee(ligne["demande"], courrier)


@dataclass(frozen=True, slots=True)
class Preuve:
    """Le code d'invitation tel que le client le présente, avec les clés qui le lient au lien."""

    code_request_id: UUID
    cle_de_compte: bytes
    empreinte: bytes


def _preuve(
    empreintes: Empreintes, lien: UUID, code_request_id: UUID | None, code: str | None
) -> Preuve | None:
    if code_request_id is None or code is None:
        return None
    cle = empreintes.cle_de_code_d_invitation_requise(lien)
    return Preuve(code_request_id, cle, empreintes.empreinte_du_code(code_request_id, cle, code))


async def _code_est_bon(curseur: Curseur, empreinte: bytes, preuve: Preuve | None) -> bool:
    """Un faux code compte un essai ; un bon code n'est pas consommé (`accepte_invitation` le fait)."""
    if preuve is None:
        return False
    await curseur.execute(
        "select public.verifie_un_code_d_invitation(%s, %s, %s, %s) as bon",
        (empreinte, preuve.code_request_id, preuve.cle_de_compte, preuve.empreinte),
    )
    ligne = await curseur.fetchone()
    return ligne is not None and bool(ligne["bon"])


async def lit_le_compte(curseur: Curseur, adresse: str) -> Compte | None:
    await curseur.execute(
        "select id, a_un_profil, externe, en_suppression from public.compte_pour_acceptation(%s)", (adresse,)
    )
    ligne = await curseur.fetchone()
    if ligne is None:
        return None
    return Compte(ligne["id"], ligne["a_un_profil"], ligne["externe"], ligne["en_suppression"])


def _refus_du_compte(compte: Compte | None) -> CompteExistant | Occupee | None:
    if compte is None:
        return None
    if compte.a_un_profil or compte.externe:
        return CompteExistant()
    return Occupee() if compte.en_suppression else None


async def _personne_de_la_session(curseur: Curseur, empreinte: bytes) -> UUID | None:
    """La personne d'une session ouverte (lecture sans écriture ni verrou), qu'elle ait un foyer ou non."""
    await curseur.execute("select person_id from public.lit_la_session(%s)", (empreinte,))
    ligne = await curseur.fetchone()
    return None if ligne is None else ligne["person_id"]


async def _compte_de(base: Base, adresse: str) -> Compte | None:
    async with base.service() as curseur:
        return await lit_le_compte(curseur, adresse)


async def accepte(
    base: Base,
    empreintes: Empreintes,
    reglages: Settings,
    auth: AuthAdmin,
    *,
    jeton: str,
    first_name: str | None,
    code_request_id: UUID | None,
    code: str | None,
    jeton_de_session: str | None,
    ip: str | None,
    agent: str | None,
    request_id: str | None,
) -> Resultat:
    """Les huit étapes. `jeton_de_session` : le cookie présenté, s'il y en a un (un cookie invalide ou fermé
    vaut pas de cookie : chemin anonyme). Lève `PoivreAbsentError`, `AuthIndisponible` et les erreurs de la
    base ; les autres issues se rendent. `first_name` est déjà filtré par `prenom_valide`."""
    cle_ip = empreintes.cle_ip_requise(ip)
    empreinte = empreinte_du_lien(jeton)
    # (1) à (6) : une transaction courte, validée avant tout appel externe (les compteurs survivent).
    async with base.service() as curseur:
        attente = await _creneau(
            curseur, SCOPE_IP, cle_ip, reglages.invitation_essais_par_ip, reglages.invitation_fenetre_s
        )
        if attente:
            return Bloquee(attente)
        if empreinte is None:
            return Inconnue()
        lien = await lit_le_lien(curseur, empreinte)
        refus = refus_du_lien(lien.etat, lien.hote)
        if refus is not None or lien.id is None:
            return refus or Inconnue()
        attente = await _creneau(
            curseur,
            SCOPE_LIEN,
            empreintes.cle_lien_requise(lien.id),
            reglages.invitation_essais_par_lien,
            reglages.invitation_fenetre_s,
        )
        if attente:
            return Bloquee(attente)
        preuve = _preuve(empreintes, lien.id, code_request_id, code)
        if lien.par_l_hote and not await _code_est_bon(curseur, empreinte, preuve):
            return CodeIncorrect()
        if lien.foyer_complet:
            return FoyerComplet()
        await curseur.execute("select public.adresse_d_une_invitation(%s) as adresse", (empreinte,))
        ligne = await curseur.fetchone()
        adresse: str | None = None if ligne is None else ligne["adresse"]
        if adresse is None:  # le lien a fini entre la lecture et ici
            return Inconnue()
        compte = await lit_le_compte(curseur, adresse)
        presentee = empreinte_presentee(jeton_de_session)
        connectee = None if presentee is None else await _personne_de_la_session(curseur, presentee)
    if connectee is not None:
        # Session valide : la personne est celle de l'adresse invitée, sans foyer ; elle rejoint sans Auth.
        if compte is None or compte.id != connectee:
            return SessionDifferente()
        if compte.a_un_profil:
            return DejaDansUnFoyer()
        return await _termine(
            base,
            empreinte,
            connectee,
            first_name,
            preuve if lien.par_l_hote else None,
            reprise=False,
            ancienne=presentee,
            agent=agent,
            request_id=request_id,
        )
    refus_du_compte = _refus_du_compte(compte)
    if refus_du_compte is not None:
        return refus_du_compte
    # (7) l'adresse est réservée 60 s : deux liens visant la même adresse (compte neuf ou reprise) ne
    # s'exécutent jamais ensemble, et le perdant n'appelle pas Auth.
    cle = empreintes.cle_compte_requise(adresse)
    async with base.service() as curseur:
        await curseur.execute("select public.reserve_reprise(%s) as proprietaire", (cle,))
        reservation = await curseur.fetchone()
    proprietaire: UUID | None = None if reservation is None else reservation["proprietaire"]
    if proprietaire is None:
        return Occupee()
    try:
        # Le compte se relit sous la réservation : un autre lien a pu lui donner un profil entre-temps.
        compte = await _compte_de(base, adresse)
        refus_du_compte = _refus_du_compte(compte)
        if refus_du_compte is not None:
            return refus_du_compte
        compte_pret = await _cree_ou_reprend(base, auth, adresse, compte)
        if isinstance(compte_pret, CompteExistant):
            return compte_pret
        personne, reprise = compte_pret
        # (8) une seule transaction : une erreur annule tout, le lien et le code restent valables.
        return await _termine(
            base,
            empreinte,
            personne,
            first_name,
            preuve if lien.par_l_hote else None,
            reprise=reprise,
            ancienne=None,
            agent=agent,
            request_id=request_id,
        )
    finally:
        await _libere(base, cle, proprietaire)


async def _cree_ou_reprend(
    base: Base, auth: AuthAdmin, adresse: str, compte: Compte | None
) -> tuple[UUID, bool] | CompteExistant:
    """(personne, reprise). `email_exists` à la création : un autre acceptant est passé avant, on relit."""
    if compte is None:
        try:
            return await auth.cree_compte(adresse), False
        except CompteDejaExistant:
            compte = await _compte_de(base, adresse)
            if compte is None:
                raise AuthIndisponible(
                    "Auth dit que l'adresse a un compte que la base ne voit pas."
                ) from None
            if compte.a_un_profil or compte.externe:
                return CompteExistant()
    await auth.neutralise_le_mot_de_passe(compte.id)
    return compte.id, True


async def _termine(
    base: Base,
    empreinte: bytes,
    personne: UUID,
    first_name: str | None,
    preuve: Preuve | None,
    *,
    reprise: bool,
    ancienne: bytes | None,
    agent: str | None,
    request_id: str | None,
) -> Resultat:
    jeton, empreinte_de_session = jeton_neuf()
    appareil = resume_agent(agent)
    async with base.service() as curseur:
        await curseur.execute(
            "select etat, session from public.accepte_invitation("
            "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                empreinte,
                personne,
                first_name,
                empreinte_de_session,
                appareil.navigateur,
                appareil.systeme,
                ancienne,
                preuve.code_request_id if preuve else None,
                preuve.cle_de_compte if preuve else None,
                preuve.empreinte if preuve else None,
                reprise,
                request_id,
            ),
        )
        ligne = await curseur.fetchone()
    if ligne is None:
        raise RuntimeError("accepte_invitation n'a rien rendu")
    etat: str = ligne["etat"]
    if etat == "acceptee":
        return Ouverte(jeton, ligne["session"], personne)
    match etat:
        case "code_incorrect":
            return CodeIncorrect()
        case "foyer_complet":
            return FoyerComplet()
        case "a_deja_un_profil" if ancienne is not None:
            return DejaDansUnFoyer()
        case "a_deja_un_profil" | "adresse_differente" | "compte_refuse":
            return CompteExistant()
        case _:
            return refus_du_lien(EtatDuLien(etat)) or Inconnue()


async def _libere(base: Base, cle: bytes, proprietaire: UUID) -> None:
    try:
        async with base.service() as curseur:
            await curseur.execute("select public.libere_reprise(%s, %s)", (cle, proprietaire))
    except Exception as echec:  # la réservation expire seule en 60 s
        journal.warning("Réservation de reprise non libérée : %s", type(echec).__name__)
