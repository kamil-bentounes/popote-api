"""L'envoi des mails, derrière une interface (0.4bis S3 ; l'envoi réel vient avec S4).

Le reste de l'application ne connaît que `EnvoiMail` : sept messages, le code de connexion, l'invitation,
l'avis de sécurité, la demande de nouveau lien, le retrait du foyer, le départ de l'autre et le rappel
d'effacement.
Un message ne se retrouve JAMAIS dans un journal : le code et le lien sont des secrets, l'adresse est une
donnée personnelle (`__repr__` les masque, et les journaux de ce module ne nomment que le type d'une erreur).

Ce que l'appelant peut compter dessus (la demande de code, S5, et l'invitation, S12, s'y appuient) :
- l'envoi se fait APRÈS la réponse HTTP, en tâche d'arrière-plan : un échec ne change jamais la réponse ;
- une réalisation n'envoie que l'`Enveloppe` rendue par `mails_textes` (objet constant, destinataire strict) ;
- un envoi qui échoue lève `MailIndisponible` ; l'appelant l'enveloppe dans `envoie_sans_remonter`, qui
  journalise le type de l'erreur seul (jamais l'adresse, le code ni le lien) et ne laisse remonter que
  l'annulation ;
- le délai de 25 s de la requête (`limites.Delai`) englobe la tâche d'arrière-plan : un envoi trop long est
  annulé ; `envoie_sans_remonter` a de plus son propre délai (20 s) ;
- un envoi retourné sans erreur veut dire « accepté par le fournisseur », pas « remis » ;
- les textes viennent de `mails_textes.py`, jamais d'une phrase écrite dans une réalisation.
"""

import asyncio
import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol, assert_never

from popote_api.config import MailProvider, Settings
from popote_api.infra import mails_textes as textes
from popote_api.infra.mails_textes import Enveloppe, destinataire_valide
from popote_api.security.appareil import NAVIGATEURS, SYSTEMES, Appareil

journal = logging.getLogger(__name__)
CHIFFRES_DU_CODE = re.compile(r"[0-9]{6}")
LIEN_WEB = re.compile(r"https?://\S+")


class MailIndisponible(Exception):
    """L'envoi n'a pas pu partir (aucun fournisseur, panne). Son message ne porte ni adresse, ni secret.

    `issue_inconnue` : la requête est partie et la réponse manque (coupure, délai) ; le fournisseur a pu
    accepter le mail. Le journal le dit alors, et ne dit jamais « non envoyé ».
    """

    def __init__(self, message: str = "", *, issue_inconnue: bool = False) -> None:
        super().__init__(message)
        self.issue_inconnue = issue_inconnue


@dataclass(frozen=True, slots=True)
class MessageCode:
    """Le code à six chiffres de connexion ; `validite_min` : combien de minutes il vaut (le texte du mail) ;
    `expire_le` : l'instant ABSOLU où la base le refuse (avec fuseau), fixé à la demande et jamais recalculé à
    l'envoi : le fournisseur ne livre pas un code après lui (`send_before`).

    Les tests comparent le texte rendu ou `validite_min`, pas deux messages : le diff d'une assertion qui
    échoue afficherait les codes.
    """

    destinataire: str
    code: str
    validite_min: int
    expire_le: datetime
    # `connexion` : le code de connexion ; `reauth` : il confirme un geste sensible, session ouverte ;
    # `invitation` : il prouve la boîte d'une personne invitée.
    but: Literal["connexion", "reauth", "invitation"] = "connexion"

    def __post_init__(self) -> None:
        if self.but not in ("connexion", "reauth", "invitation"):
            raise ValueError("MessageCode : but inconnu")
        # Le code et l'adresse s'écrivent tels quels dans un mail : rien d'autre n'y entre.
        if not _correspond(CHIFFRES_DU_CODE, self.code):
            raise ValueError("MessageCode : le code fait six chiffres, rien d'autre")
        if not destinataire_valide(self.destinataire):
            raise ValueError("MessageCode : destinataire : une seule adresse, forme stricte")
        if type(self.validite_min) is not int or self.validite_min < 1:
            raise ValueError("MessageCode : validite_min est un entier d'au moins 1")
        if not isinstance(self.expire_le, datetime) or self.expire_le.utcoffset() is None:
            raise ValueError("MessageCode : expire_le est une date avec fuseau horaire")

    def __repr__(self) -> str:
        return "MessageCode(destinataire=…, code=…, validite_min=…, expire_le=…, but=…)"


@dataclass(frozen=True, slots=True)
class MessageInvitation:
    """L'invitation d'un foyer ; `lien` : `<public_base_url>/invitation#<jeton>` ; `expire_le` a un fuseau."""

    destinataire: str
    prenom_invite: str
    prenom_hote: str
    lien: str
    expire_le: datetime

    def __post_init__(self) -> None:
        if not destinataire_valide(self.destinataire):
            raise ValueError("MessageInvitation : destinataire : une seule adresse, forme stricte")
        if not _correspond(LIEN_WEB, self.lien):
            raise ValueError("MessageInvitation : lien web attendu, sans blanc")
        if self.expire_le.utcoffset() is None:
            raise ValueError("MessageInvitation : expire_le doit porter un fuseau horaire")

    def __repr__(self) -> str:
        return "MessageInvitation(destinataire=…, prenom_invite=…, prenom_hote=…, lien=…, expire_le=…)"


class GenreDAvis(StrEnum):
    connexion_par_code = "connexion_par_code"
    cle_ajoutee = "cle_ajoutee"
    cle_supprimee = "cle_supprimee"


@dataclass(frozen=True, slots=True)
class MessageAvis:
    """L'avis de sécurité : ce qui vient de se passer sur le compte, quand (avec fuseau), sur quel appareil.

    L'appareil est une famille de navigateur et de système (`resume_agent`), jamais l'adresse IP ni le
    texte de l'agent.
    """

    destinataire: str
    genre: GenreDAvis
    appareil: Appareil
    quand: datetime

    def __post_init__(self) -> None:
        if not destinataire_valide(self.destinataire):
            raise ValueError("MessageAvis : destinataire : une seule adresse, forme stricte")
        if not isinstance(self.genre, GenreDAvis):
            raise ValueError("MessageAvis : genre hors de la liste fermée")
        if self.appareil.navigateur not in NAVIGATEURS or self.appareil.systeme not in SYSTEMES:
            raise ValueError("MessageAvis : famille de navigateur ou de système inconnue")
        if not isinstance(self.quand, datetime) or self.quand.utcoffset() is None:
            raise ValueError("MessageAvis : quand est une date avec fuseau horaire")

    def __repr__(self) -> str:
        return "MessageAvis(destinataire=…, genre=…, appareil=…, quand=…)"


@dataclass(frozen=True, slots=True)
class MessageDemandeDeLien:
    """À l'hôte : la personne invitée, dont le lien est mort, en demande un autre."""

    destinataire: str
    prenom_demandeur: str

    def __post_init__(self) -> None:
        if not destinataire_valide(self.destinataire):
            raise ValueError("MessageDemandeDeLien : destinataire : une seule adresse, forme stricte")
        if type(self.prenom_demandeur) is not str:
            raise ValueError("MessageDemandeDeLien : le prénom est une chaîne")

    def __repr__(self) -> str:
        return "MessageDemandeDeLien(destinataire=…, prenom_demandeur=…)"


@dataclass(frozen=True, slots=True)
class MessageRetrait:
    """À la personne retirée du foyer : `prenom_reste` est celui de la personne qui y reste."""

    destinataire: str
    prenom_reste: str

    def __post_init__(self) -> None:
        if not destinataire_valide(self.destinataire):
            raise ValueError("MessageRetrait : destinataire : une seule adresse, forme stricte")
        if type(self.prenom_reste) is not str:
            raise ValueError("MessageRetrait : le prénom est une chaîne")

    def __repr__(self) -> str:
        return "MessageRetrait(destinataire=…, prenom_reste=…)"


@dataclass(frozen=True, slots=True)
class MessageDepartDeLAutre:
    """À la personne qui reste : `prenom_parti` est celui de la personne qui a quitté le foyer."""

    destinataire: str
    prenom_parti: str

    def __post_init__(self) -> None:
        if not destinataire_valide(self.destinataire):
            raise ValueError("MessageDepartDeLAutre : destinataire : une seule adresse, forme stricte")
        if type(self.prenom_parti) is not str:
            raise ValueError("MessageDepartDeLAutre : le prénom est une chaîne")

    def __repr__(self) -> str:
        return "MessageDepartDeLAutre(destinataire=…, prenom_parti=…)"


@dataclass(frozen=True, slots=True)
class MessageRappelDEffacement:
    """À une personne sans foyer : son compte s'efface le `efface_le` (avec fuseau)."""

    destinataire: str
    efface_le: datetime

    def __post_init__(self) -> None:
        if not destinataire_valide(self.destinataire):
            raise ValueError("MessageRappelDEffacement : destinataire : une seule adresse, forme stricte")
        if not isinstance(self.efface_le, datetime) or self.efface_le.utcoffset() is None:
            raise ValueError("MessageRappelDEffacement : efface_le est une date avec fuseau horaire")

    def __repr__(self) -> str:
        return "MessageRappelDEffacement(destinataire=…, efface_le=…)"


def _correspond(motif: re.Pattern[str], valeur: object) -> bool:
    return isinstance(valeur, str) and motif.fullmatch(valeur) is not None


class EnvoiMail(Protocol):
    async def envoie_le_code(self, message: MessageCode) -> None:
        """Lève `MailIndisponible` si le message n'est pas parti."""

    async def envoie_l_invitation(self, message: MessageInvitation) -> None:
        """Lève `MailIndisponible` si le message n'est pas parti."""

    async def envoie_l_avis(self, message: MessageAvis) -> None:
        """Lève `MailIndisponible` si le message n'est pas parti."""

    async def envoie_la_demande_de_lien(self, message: MessageDemandeDeLien) -> str | None:
        """L'identifiant du mail chez le fournisseur, s'il en donne un ; lève `MailIndisponible` sinon."""

    async def envoie_le_retrait(self, message: MessageRetrait) -> str | None:
        """L'identifiant du mail chez le fournisseur, s'il en donne un ; lève `MailIndisponible` sinon."""

    async def envoie_le_depart_de_l_autre(self, message: MessageDepartDeLAutre) -> str | None:
        """L'identifiant du mail chez le fournisseur, s'il en donne un ; lève `MailIndisponible` sinon."""

    async def envoie_le_rappel_d_effacement(self, message: MessageRappelDEffacement) -> str | None:
        """L'identifiant du mail chez le fournisseur, s'il en donne un ; lève `MailIndisponible` sinon."""


@dataclass(slots=True)
class BoiteDeTest:
    """Garde les messages en mémoire : les tests et le local les relisent."""

    codes: list[MessageCode] = field(default_factory=list)
    invitations: list[MessageInvitation] = field(default_factory=list)
    avis: list[MessageAvis] = field(default_factory=list)
    demandes_de_lien: list[MessageDemandeDeLien] = field(default_factory=list)
    retraits: list[MessageRetrait] = field(default_factory=list)
    departs: list[MessageDepartDeLAutre] = field(default_factory=list)
    rappels: list[MessageRappelDEffacement] = field(default_factory=list)
    en_panne: bool = (
        False  # vrai : chaque envoi lève `MailIndisponible`, comme un fournisseur qui ne répond plus
    )

    async def envoie_le_code(self, message: MessageCode) -> None:
        self._verifie_la_panne()
        self.codes.append(message)

    async def envoie_l_invitation(self, message: MessageInvitation) -> None:
        self._verifie_la_panne()
        self.invitations.append(message)

    async def envoie_l_avis(self, message: MessageAvis) -> None:
        self._verifie_la_panne()
        self.avis.append(message)

    async def envoie_la_demande_de_lien(self, message: MessageDemandeDeLien) -> str | None:
        self._verifie_la_panne()
        self.demandes_de_lien.append(message)
        return None

    async def envoie_le_retrait(self, message: MessageRetrait) -> str | None:
        self._verifie_la_panne()
        self.retraits.append(message)
        return None

    async def envoie_le_depart_de_l_autre(self, message: MessageDepartDeLAutre) -> str | None:
        self._verifie_la_panne()
        self.departs.append(message)
        return None

    async def envoie_le_rappel_d_effacement(self, message: MessageRappelDEffacement) -> str | None:
        self._verifie_la_panne()
        self.rappels.append(message)
        return None

    def _verifie_la_panne(self) -> None:
        if self.en_panne:
            raise MailIndisponible("Boîte de test en panne.")


class MailAbsent:
    """Aucun fournisseur : chaque envoi échoue proprement."""

    async def envoie_le_code(self, message: MessageCode) -> None:
        raise MailIndisponible("Aucun fournisseur de mail configuré (POPOTE_MAIL_PROVIDER=aucun).")

    async def envoie_l_invitation(self, message: MessageInvitation) -> None:
        raise MailIndisponible("Aucun fournisseur de mail configuré (POPOTE_MAIL_PROVIDER=aucun).")

    async def envoie_l_avis(self, message: MessageAvis) -> None:
        raise MailIndisponible("Aucun fournisseur de mail configuré (POPOTE_MAIL_PROVIDER=aucun).")

    async def envoie_la_demande_de_lien(self, message: MessageDemandeDeLien) -> str | None:
        raise MailIndisponible("Aucun fournisseur de mail configuré (POPOTE_MAIL_PROVIDER=aucun).")

    async def envoie_le_retrait(self, message: MessageRetrait) -> str | None:
        raise MailIndisponible("Aucun fournisseur de mail configuré (POPOTE_MAIL_PROVIDER=aucun).")

    async def envoie_le_depart_de_l_autre(self, message: MessageDepartDeLAutre) -> str | None:
        raise MailIndisponible("Aucun fournisseur de mail configuré (POPOTE_MAIL_PROVIDER=aucun).")

    async def envoie_le_rappel_d_effacement(self, message: MessageRappelDEffacement) -> str | None:
        raise MailIndisponible("Aucun fournisseur de mail configuré (POPOTE_MAIL_PROVIDER=aucun).")


class EnvoiParEnveloppe(ABC):
    """Base de toute réalisation qui envoie pour de bon : elle ne voit QUE l'`Enveloppe`.

    Les méthodes de `EnvoiMail` rendent l'enveloppe par `mails_textes` (objet constant, texte et HTML,
    destinataire strict, lien d'une origine du front) et la passent à `_transmet`, que la réalisation écrit :
    elle n'a ni le code, ni le lien, ni le prénom sous les yeux, donc ne peut pas les mettre dans l'objet.
    """

    def __init__(self, origines: frozenset[str], origine_publique: str | None = None) -> None:
        self._origines = origines  # celles du front de l'environnement (`Settings.origines`)
        self._origine_publique = origine_publique  # `public_base_url` : l'image et les boutons en viennent

    async def envoie_le_code(self, message: MessageCode) -> None:
        await self._transmet(textes.enveloppe_du_code(message, self._origine_publique))

    async def envoie_l_invitation(self, message: MessageInvitation) -> None:
        await self._transmet(
            textes.enveloppe_de_l_invitation(message, self._origines, self._origine_publique)
        )

    async def envoie_l_avis(self, message: MessageAvis) -> None:
        await self._transmet(textes.enveloppe_de_l_avis(message, self._origine_publique))

    async def envoie_la_demande_de_lien(self, message: MessageDemandeDeLien) -> str | None:
        return await self._transmet(textes.enveloppe_de_la_demande_de_lien(message, self._origine_publique))

    async def envoie_le_retrait(self, message: MessageRetrait) -> str | None:
        return await self._transmet(textes.enveloppe_du_retrait(message, self._origine_publique))

    async def envoie_le_depart_de_l_autre(self, message: MessageDepartDeLAutre) -> str | None:
        return await self._transmet(textes.enveloppe_du_depart_de_l_autre(message, self._origine_publique))

    async def envoie_le_rappel_d_effacement(self, message: MessageRappelDEffacement) -> str | None:
        return await self._transmet(textes.enveloppe_du_rappel_d_effacement(message, self._origine_publique))

    @abstractmethod
    async def _transmet(self, enveloppe: Enveloppe) -> str | None:
        """L'identifiant du mail chez le fournisseur, s'il en donne un. Lève `MailIndisponible` si l'enveloppe
        n'est pas partie."""


def cree_envoi_mail(reglages: Settings) -> EnvoiMail:
    match reglages.mail_provider:
        case MailProvider.local:
            return BoiteDeTest()
        case MailProvider.scaleway:
            # Import tardif : `mail_scaleway` importe ce module (base, exception).
            from popote_api.infra.mail_scaleway import cree_envoi_scaleway

            return cree_envoi_scaleway(reglages)
        case MailProvider.mailpit:
            from popote_api.infra.mail_mailpit import cree_envoi_mailpit

            return cree_envoi_mailpit(reglages)
        case MailProvider.aucun:
            return MailAbsent()
        case _:
            assert_never(reglages.mail_provider)


class TypeDeMail(StrEnum):
    """Les seuls noms écrits au journal : un par sorte de mail, jamais un texte libre."""

    code = "code"
    invitation = "invitation"
    avis = "avis"
    demande_de_lien = "demande_de_lien"
    retrait = "retrait"
    depart_de_l_autre = "depart_de_l_autre"
    rappel_d_effacement = "rappel_d_effacement"


# Sous les 25 s de la requête (`limites.DELAI_SECONDES`) et au-dessus des 15 s de l'envoi réel (S4) : un envoi
# bloqué ne garde jamais la tâche ni sa connexion au-delà.
DELAI_D_UN_ENVOI_S = 20.0
# Ce qu'un appelant écrit : l'énumération, ou ses littéraux (convertis et vérifiés à l'exécution).
Sorte = (
    TypeDeMail
    | Literal[
        "code", "invitation", "avis", "demande_de_lien", "retrait", "depart_de_l_autre", "rappel_d_effacement"
    ]
)
MESSAGE_PAR_SORTE: dict[TypeDeMail, type] = {
    TypeDeMail.code: MessageCode,
    TypeDeMail.invitation: MessageInvitation,
    TypeDeMail.avis: MessageAvis,
    TypeDeMail.demande_de_lien: MessageDemandeDeLien,
    TypeDeMail.retrait: MessageRetrait,
    TypeDeMail.depart_de_l_autre: MessageDepartDeLAutre,
    TypeDeMail.rappel_d_effacement: MessageRappelDEffacement,
}


async def envoie_sans_remonter[
    Message: (
        MessageCode,
        MessageInvitation,
        MessageAvis,
        MessageDemandeDeLien,
        MessageRetrait,
        MessageDepartDeLAutre,
        MessageRappelDEffacement,
    )
](envoyer: Callable[[Message], Awaitable[None]], message: Message, quoi: Sorte) -> bool:
    """Envoie un message APRÈS la réponse : vrai s'il est parti, faux s'il a échoué (journalisé).

    Le journal ne porte que `quoi` (un `TypeDeMail`, vérifié ici : une chaîne libre, qui pourrait contenir une
    adresse ou un code, lève `ValueError`) et le type de l'erreur. L'envoi est borné par son propre délai.
    Une annulation ou un délai pendant l'appel, ou une panne après l'envoi de la requête
    (`MailIndisponible.issue_inconnue`), laisse l'issue INCONNUE : le journal le dit, jamais « non envoyé ».
    L'annulation se journalise puis repart, jamais avalée, même si la réalisation l'a traduite en erreur.
    """
    sorte = TypeDeMail(quoi)  # `ValueError` hors de la liste fermée, même si l'appelant ne type pas
    if type(message) is not MESSAGE_PAR_SORTE[sorte]:
        raise ValueError("Le type de mail ne correspond pas au message.")
    limite = asyncio.timeout(DELAI_D_UN_ENVOI_S)
    try:
        async with limite:
            await envoyer(message)
    except asyncio.CancelledError:
        journal.error("Mail (%s) : annulé pendant l'envoi, issue inconnue (il a pu partir)", sorte.value)
        raise
    except Exception as erreur:  # une tâche d'arrière-plan ne fait jamais échouer une réponse déjà partie
        _laisse_remonter_l_annulation(sorte)
        if limite.expired():
            journal.error(
                "Mail (%s) : délai de l'envoi dépassé, issue inconnue (il a pu partir)", sorte.value
            )
        elif getattr(erreur, "issue_inconnue", False):
            journal.error(
                "Mail (%s) : %s, issue inconnue (il a pu partir)", sorte.value, type(erreur).__name__
            )
        else:
            journal.error("Mail (%s) non envoyé : %s", sorte.value, type(erreur).__name__)
        return False
    _laisse_remonter_l_annulation(sorte)
    return True


def _laisse_remonter_l_annulation(sorte: TypeDeMail) -> None:
    """Une annulation demandée du dehors repart même si la réalisation l'a traduite en erreur ou avalée."""
    tache = asyncio.current_task()
    if tache is not None and tache.cancelling():
        journal.error("Mail (%s) : annulé pendant l'envoi, issue inconnue (il a pu partir)", sorte.value)
        raise asyncio.CancelledError
