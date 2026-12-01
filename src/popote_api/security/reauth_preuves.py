"""La réauthentification : un code reçu par mail ou une clé d'accès, pour les gestes sensibles (0.4bis S11).

Trois fonctions, une transaction de contexte connexion chacune (`base.connexion()`) : elle se VALIDE aussi
quand la
preuve est refusée, sinon le compteur d'essais, le défi brûlé et l'événement d'un échec s'annuleraient avec
elle. Un refus
est donc un RÉSULTAT, une ERREUR (la base, une clé publique illisible) annule tout et laisse le code ou le
défi valable.

Ordre, qui est la sécurité : clés HMAC, créneaux (les mêmes que la connexion : l'IP, le couple compte-IP, le
compte entier,
5 par 15 minutes, plafond de 24 h, la même ligne), puis la preuve. Un créneau refusé n'appelle JAMAIS la
vérification.
La session se désigne par l'EMPREINTE de son cookie, jamais par son identifiant : le code est lié à la
session qui l'a
demandé, le défi aussi, et la clé doit être celle de la personne de cette session. Le succès marque cette
session seule,
dans le même appel SQL que la consommation de la preuve.

La demande d'un code a son propre créneau (`code_reauth`, 3 par 15 minutes et par compte, sans escalade), pris
par la base APRÈS la déduplication de 60 s : elle n'use pas les essais de connexion, ni un double clic.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from popote_api.config import Settings
from popote_api.infra.db import Base, Curseur
from popote_api.infra.webauthn import (
    CleStockeeIllisible,
    PartieDeConfiance,
    ReponseDeCleRefusee,
    SignalDeClonage,
    defi_de_la_reponse,
    identifiant_de_la_cle,
    verifie_la_connexion,
)
from popote_api.security.code_de_connexion import Courrier
from popote_api.security.codes import VIE_DU_CODE_S, code_neuf
from popote_api.security.connexion import (
    Bloquee,
    Reauthentifiee,
    Refusee,
    ResultatDeReauthentification,
    prend_ou_bloque,
)
from popote_api.security.connexion_par_cle import lit_la_cle
from popote_api.security.empreintes import Empreintes, email_normalise
from popote_api.security.journal_securite import Evenement, journalise_sans_lever
from popote_api.security.limites_base import liberer_le_couple

journal = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SessionPerimee:
    """La session n'est plus ouverte (fermée, échue) : la route répond `401`."""


@dataclass(frozen=True, slots=True)
class Demandee:
    """`code_request_id` : celui de la demande en cours (le même pendant 60 s). `courrier` : `None` si
    rien ne part
    (un code de la même session est parti il y a moins de 60 s)."""

    code_request_id: UUID
    courrier: Courrier | None


async def demande_le_code_de_reauth(
    base: Base,
    empreintes: Empreintes,
    *,
    empreinte_de_session: bytes,
    email: str,
    request_id: str | None,
    maintenant: datetime,
) -> Bloquee | SessionPerimee | Demandee:
    """Lève `PoivreAbsentError` sans poivre. `email` est celui de la session, lu par la route sous la
    personne.

    `maintenant` (avec fuseau) : l'instant de la demande, pris AVANT la base ; l'échéance du mail en vient
    (la base
    ne peut pas être plus tôt), donc un code n'est jamais livré après l'avoir été à la base.
    """
    cle_compte = empreintes.cle_compte_requise(email)
    code, identifiant = code_neuf(), uuid4()
    empreinte = empreintes.empreinte_du_code(identifiant, cle_compte, code)
    async with base.connexion() as curseur:
        await curseur.execute(
            "select etat, demande, nouveau, attente_s"
            " from public.demande_un_code_de_reauth(%s, %s, %s, %s, %s)",
            (empreinte_de_session, identifiant, cle_compte, empreinte, request_id),
        )
        ligne = await curseur.fetchone()
        if ligne is None:  # une fonction `returns table` qui rend toujours une ligne
            raise RuntimeError("demande_un_code_de_reauth n'a rien rendu")
    if ligne["etat"] == "bloquee":
        return Bloquee(ligne["attente_s"])
    if ligne["etat"] != "creee":
        return SessionPerimee()
    courrier = (
        Courrier(email_normalise(email), code, maintenant + timedelta(seconds=VIE_DU_CODE_S), "reauth")
        if ligne["nouveau"]
        else None
    )
    return Demandee(ligne["demande"], courrier)


async def tente_la_reauthentification_par_code(
    base: Base,
    empreintes: Empreintes,
    reglages: Settings,
    *,
    personne: UUID,
    session: UUID,
    empreinte_de_session: bytes,
    email: str,
    code_request_id: UUID,
    code: str,
    ip: str | None,
    request_id: str | None,
) -> ResultatDeReauthentification:
    """Lève `PoivreAbsentError` sans poivre. `email` est celui de la session, lu par la route sous la
    personne."""
    cle_compte = empreintes.cle_compte_requise(email)
    cle_ip = empreintes.cle_ip_requise(ip)
    cle_couple = empreintes.cle_couple_de_connexion_requise(email, ip)
    empreinte_du_code = empreintes.empreinte_du_code(code_request_id, cle_compte, code)
    async with base.connexion() as curseur:
        bloquee = await prend_ou_bloque(curseur, reglages, cle_couple, cle_compte, cle_ip, request_id)
        if bloquee is not None:
            return bloquee
        await curseur.execute(
            "select public.consomme_un_code_de_reauth(%s, %s, %s, %s, %s) as ok",
            (empreinte_de_session, code_request_id, cle_compte, empreinte_du_code, request_id),
        )
        ligne = await curseur.fetchone()
        if ligne is None or not ligne["ok"]:
            await _journalise_le_refus(curseur, personne, session, cle_compte, request_id)
            return Refusee()
        await liberer_le_couple(curseur, cle_couple, cle_compte)  # jamais l'IP
        return Reauthentifiee()


async def tente_la_reauthentification_par_cle(
    base: Base,
    empreintes: Empreintes,
    reglages: Settings,
    partie: PartieDeConfiance,
    *,
    personne: UUID,
    session: UUID,
    empreinte_de_session: bytes,
    email: str,
    reponse: dict[str, Any],
    ip: str | None,
    request_id: str | None,
) -> ResultatDeReauthentification:
    """Lève `PoivreAbsentError` sans poivre et `CleStockeeIllisible` si la clé lue en base ne se charge
    pas (la
    route répond `503`, la transaction s'annule, le défi reste valable)."""
    cle_compte = empreintes.cle_compte_requise(email)
    cle_ip = empreintes.cle_ip_requise(ip)
    cle_couple = empreintes.cle_couple_de_connexion_requise(email, ip)
    async with base.connexion() as curseur:
        bloquee = await prend_ou_bloque(curseur, reglages, cle_couple, cle_compte, cle_ip, request_id)
        if bloquee is not None:
            return bloquee
        if not await _verifie_et_marque(
            curseur, partie, personne, session, empreinte_de_session, reponse, request_id
        ):
            await _journalise_le_refus(curseur, personne, session, cle_compte, request_id)
            return Refusee()
        await liberer_le_couple(curseur, cle_couple, cle_compte)  # jamais l'IP
        return Reauthentifiee()


async def _verifie_et_marque(
    curseur: Curseur,
    partie: PartieDeConfiance,
    personne: UUID,
    session: UUID,
    empreinte_de_session: bytes,
    reponse: dict[str, Any],
    request_id: str | None,
) -> bool:
    """Défi, clé, signature, marque : faux au premier refus. Le curseur tient la transaction de l'appelant."""
    try:
        annonce = defi_de_la_reponse(reponse)
        identifiant = identifiant_de_la_cle(reponse)
    except ReponseDeCleRefusee as erreur:
        _note_le_refus(erreur)
        return False
    # La clé d'abord : `cle_pour_connexion` prend le verrou de SA personne et celui de la session présentée,
    # dans l'ordre
    # des identifiants. Prendre celui de la session avant (par le défi) ferait un cycle avec une autre
    # personne qui
    # présente notre clé.
    cle = await lit_la_cle(curseur, identifiant, empreinte_de_session)
    if cle is None or cle.personne != personne:
        return False
    await curseur.execute(
        "select public.consomme_un_defi_de_reauth(%s, %s) as defi", (empreinte_de_session, annonce)
    )
    ligne = await curseur.fetchone()
    if ligne is None or ligne["defi"] is None:
        return False
    defi = bytes(ligne["defi"])
    try:
        verifiee = verifie_la_connexion(
            partie,
            reponse=reponse,
            defi=defi,
            cle=cle.cle_de_verification,
            poignee_obligatoire=False,
        )
    except SignalDeClonage as erreur:
        _note_le_refus(erreur)
        await journalise_sans_lever(
            curseur, Evenement.cle_suspecte, personne=personne, session=session, request_id=request_id
        )
        return False
    except ReponseDeCleRefusee as erreur:
        _note_le_refus(erreur)
        return False
    except CleStockeeIllisible:
        journal.error("Clé d'accès illisible en base : la réauthentification n'est pas jugée.")
        raise
    await curseur.execute(
        "select public.marque_la_reauth_par_cle(%s, %s, %s, %s, %s, %s, %s) as ok",
        (
            empreinte_de_session,
            cle.cle,
            cle.cle_de_verification.compteur,
            verifiee.compteur,
            verifiee.est_sauvegardee,
            verifiee.verification_utilisateur,
            request_id,
        ),
    )
    marquee = await curseur.fetchone()
    return bool(marquee is not None and marquee["ok"])


async def _journalise_le_refus(
    curseur: Curseur, personne: UUID, session: UUID, cle_compte: bytes, request_id: str | None
) -> None:
    await journalise_sans_lever(
        curseur,
        Evenement.reauthentification_ratee,
        personne=personne,
        session=session,
        cle_compte=cle_compte,
        request_id=request_id,
    )


def _note_le_refus(erreur: ReponseDeCleRefusee) -> None:
    # Le message d'un refus est fixe ; le type de sa cause seul : le texte de la cause recopie la réponse.
    journal.info("Réauthentification par clé refusée : %s (%s)", erreur, erreur.type_de_la_cause)
