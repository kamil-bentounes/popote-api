"""Les textes des mails : du texte clair, court, en français. Pur : ni réseau, ni horloge, ni journal.

Chaque réalisation d'`EnvoiMail` (`infra/mails.py`) écrit ses mails avec ces fonctions, jamais avec ses
propres phrases. Deux règles : le code n'est JAMAIS dans l'objet (le fournisseur garde l'objet), et un
prénom n'entre jamais dans un texte sans passer par `prenom_affichable`.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from popote_api.config import HOTES_LOCAUX
from popote_api.infra.comptes import adresse_valide
from popote_api.infra.mails_gabarit import (
    Bouton,
    Contenu,
    enroule,
    lien_de_bouton,
    rend_le_html,
    rend_le_texte,
    typographie,
)

if TYPE_CHECKING:  # `mails` importe ce module : l'import ne se fait que pour le typage
    from popote_api.infra.mails import (
        MessageAvis,
        MessageCode,
        MessageDemandeDeLien,
        MessageDepartDeLAutre,
        MessageInvitation,
        MessageRappelDEffacement,
        MessageRetrait,
    )

# TEM exige un objet d'au moins 10 caractères.
OBJET_DU_CODE: Final = "Ton code de connexion Popote"
OBJET_DU_CODE_DE_REAUTH: Final = "Confirme ton geste sur Popote"
OBJET_DU_CODE_D_INVITATION: Final = "Ton code pour rejoindre Popote"
OBJET_DE_L_INVITATION_DE_REPLI: Final = "Une place t’attend en cuisine"
# Le seul objet qui porte une variable : le prénom de l'HÔTE (jamais celui de l'invité), par `prenom_valide`.
SUITE_DE_L_OBJET_DE_L_INVITATION: Final = " t’a gardé une place en cuisine"
OBJET_DE_LA_CONNEXION_PAR_CODE: Final = "Nouvelle connexion à ton compte Popote"
OBJET_DE_LA_CLE_AJOUTEE: Final = "Une clé d’accès a été ajoutée à Popote"
OBJET_DE_LA_CLE_SUPPRIMEE: Final = "Une clé d’accès a été retirée de Popote"
OBJET_DE_LA_DEMANDE_DE_LIEN: Final = "Une demande de nouveau lien"
OBJET_DU_RETRAIT_DE_REPLI: Final = "Tu n’es plus dans ton foyer Popote"
# Comme l'invitation : le prénom de la personne restée dans le foyer, le seul prénom admis dans cet objet.
DEBUT_DE_L_OBJET_DU_RETRAIT: Final = "Tu n’es plus dans le foyer de "
OBJET_DU_DEPART_DE_L_AUTRE: Final = "Un départ dans ton foyer"
OBJET_DU_RAPPEL_D_EFFACEMENT: Final = "Ton compte Popote s’efface dans 7 jours"
REPLI_DU_PRENOM: Final = "Quelqu’un"
LONGUEUR_MAX_DU_PRENOM: Final = 30
_SEPARATEURS_DU_PRENOM: Final = frozenset(" -'\u2019")  # espace, tiret, apostrophes droite et typographique
MARQUES_DE_SUITE_MAX: Final = (
    3  # voyelles et tons des écritures indiennes ou thaïe : trois au plus sur une lettre
)
# Catégorie Lo mais invisibles : un prénom fait de ces seuls caractères s'afficherait vide.
_REMPLISSAGES_INVISIBLES: Final = frozenset("\u115f\u1160\u3164\uffa0")
# Invisibles ou sans largeur, de toute catégorie : un prénom qui en porte un, où que ce soit, est refusé (un
# « Marc\u3164Support » s'afficherait « Marc Support » : il imiterait un nom officiel).
_INVISIBLES: Final = _REMPLISSAGES_INVISIBLES | frozenset(
    "\u2800\u2060\u2061\u2062\u2063\u2064\ufeff" + "".join(chr(c) for c in range(0x200B, 0x2010))
)
# Marques combinantes qui ne dessinent rien (sélecteurs de variante, jonction de graphèmes, voyelles khmères
# inhérentes, sélecteurs mongols) : elles passeraient la règle des marques et s'afficheraient comme du vide.
_MARQUES_INVISIBLES: Final = frozenset(
    "".join(chr(c) for c in (0x034F, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D, 0x180F, *range(0xFE00, 0xFE10)))
)
# Un prénom n'a qu'UNE écriture (latin, grec, cyrillique, devanagari...) : un « Popote » aux omicrons grecs,
# des lettres pleine chasse ou mathématiques (leur nom ne commence pas par LATIN) ou un titlo cyrillique sur
# une lettre latine passeraient pour un prénom officiel. Une marque « COMBINING <ÉCRITURE> … » compte pour
# son écriture.
_ECRITURES_DES_MARQUES: Final = frozenset({"LATIN", "GREEK", "CYRILLIC"})
_FUSEAU: Final = ZoneInfo("Europe/Paris")


def prenom_valide(texte: str) -> str | None:
    """Le prénom nettoyé s'il est présentable, sinon `None`.

    Présentable : des lettres Unicode, chacune suivie d'au plus trois marques combinantes (écritures
    indiennes, thaïe, arabe vocalisé), des espaces, des tirets et des apostrophes (droite ou typographique),
    30 caractères au plus, une lettre visible au moins. NFC d'abord : « é » décomposé vaut « é ».
    """
    prenom = unicodedata.normalize("NFC", texte).strip()
    if not prenom or len(prenom) > LONGUEUR_MAX_DU_PRENOM:
        return None
    if unicodedata.normalize("NFKC", prenom) != prenom:  # pleine chasse, mathématiques, ligatures...
        return None
    marques = 0
    sur_une_lettre = False  # une marque combinante suit une lettre, jamais le début ni un séparateur
    for caractere in prenom:
        if caractere in _INVISIBLES or caractere in _MARQUES_INVISIBLES:
            return None
        if unicodedata.category(caractere) in ("Mn", "Mc"):
            marques += 1
            if not sur_une_lettre or marques > MARQUES_DE_SUITE_MAX:
                return None
        elif caractere.isalpha() or caractere in _SEPARATEURS_DU_PRENOM:
            marques = 0
            sur_une_lettre = caractere.isalpha()
        else:
            return None
    if not _a_une_lettre_visible(prenom) or len(_ecritures(prenom)) > 1:
        return None
    return prenom


def _ecritures(prenom: str) -> set[str]:
    """Les écritures du prénom : le premier mot du nom Unicode de chaque lettre ou marque d'une écriture."""
    ecritures: set[str] = set()
    for caractere in prenom:
        if not (caractere.isalpha() or unicodedata.category(caractere) in ("Mn", "Mc")):
            continue
        mots = unicodedata.name(caractere, "").split(" ")
        if mots[0] == "COMBINING":
            mots = mots[1:2] if mots[1:2] and mots[1] in _ECRITURES_DES_MARQUES else []
        ecritures.update(mots[:1])
    return ecritures


def _a_une_lettre_visible(prenom: str) -> bool:
    return any(c.isalpha() and c not in _REMPLISSAGES_INVISIBLES for c in prenom)


def prenom_affichable(texte: str) -> str:
    """Le prénom à écrire dans un mail : le sien s'il est présentable, sinon un repli neutre."""
    return prenom_valide(texte) or REPLI_DU_PRENOM


# Le code ne sait pas quel geste il confirme (télécharger ses données comme supprimer son compte) : des
# exemples, pour que personne ne lise qu'on supprime son compte alors qu'il voulait ses données.
_GESTE_SENSIBLE: Final = (
    "Il confirme un geste sensible demandé depuis une session déjà ouverte, comme télécharger tes données, "
    "quitter le foyer ou retirer une clé d’accès."
)


def texte_du_code(message: "MessageCode") -> str:
    minutes = f"{message.validite_min} minute{'s' if message.validite_min > 1 else ''}"
    if message.but == "reauth":
        return enroule(
            f"Ton code Popote est {message.code}. {_GESTE_SENSIBLE} Il est valable {minutes}. "
            "Ne le donne à personne. Si ce n’est pas toi, ferme tes sessions dans « Mes appareils »."
        )
    if message.but == "invitation":
        return enroule(
            f"Ton code Popote est {message.code}. Il confirme que cette adresse est bien la tienne, pour "
            f"rejoindre un foyer sur Popote. Il est valable {minutes}. Ne le donne à personne. "
            "Si tu n’attendais pas cette invitation, ignore ce message."
        )
    return enroule(
        f"Ton code Popote est {message.code}. Il est valable {minutes}. "
        "Si tu n’as rien demandé, ignore ce message."
    )


def _date(quand: datetime) -> str:
    # « 8 h 12 », sans zéro devant l'heure : comme l'appli l'écrit partout.
    local = quand.astimezone(_FUSEAU)
    return f"{local:%d/%m/%Y} à {local.hour}\u00a0h\u00a0{local:%M}"


def texte_de_l_invitation(message: "MessageInvitation") -> str:
    invite = prenom_valide(message.prenom_invite)
    hote = prenom_affichable(message.prenom_hote)
    return "\n\n".join(
        [
            f"Bonjour {invite}," if invite else "Bonjour,",
            enroule(f"{hote} t’invite à rejoindre son foyer sur Popote."),
            enroule(f"Pour accepter, ouvre ce lien : {message.lien}"),
            enroule(
                f"Ce lien est valable jusqu’au {_date(message.expire_le)}. Si tu en as reçu un autre avant, "
                "celui-ci le remplace. Si tu ne connais pas cette personne, ignore ce message."
            ),
        ]
    )


_NAVIGATEURS: Final = {
    "chrome": "Chrome",
    "firefox": "Firefox",
    "safari": "Safari",
    "edge": "Edge",
}
_SYSTEMES: Final = {
    "windows": "Windows",
    "macos": "macOS",
    "linux": "Linux",
    "android": "Android",
    "ios": "iOS",
}
_CE_QUI_S_EST_PASSE: Final = {
    "connexion_par_code": (
        "Une connexion vient d’avoir lieu sur ton compte Popote, avec un code reçu par mail."
    ),
    "cle_ajoutee": "Une clé d’accès vient d’être ajoutée à ton compte Popote.",
    "cle_supprimee": "Une clé d’accès vient d’être retirée de ton compte Popote.",
}
_SI_C_EST_TOI: Final = {
    "connexion_par_code": "C’est toi ? Tu n’as rien à faire.",
    "cle_ajoutee": "Si c’est toi, tu n’as rien à faire.",
    "cle_supprimee": "Si c’est toi, tu n’as rien à faire.",
}
# La clé d'un voleur survit à la fermeture des sessions : l'avis d'un ajout dit de la retirer d'abord.
_SI_CE_N_EST_PAS_TOI: Final = {
    "connexion_par_code": (
        "Ce n’est pas toi ? Ouvre Popote, ferme tes sessions dans « Mes appareils », "
        "puis change le mot de passe de ta boîte mail."
    ),
    "cle_ajoutee": (
        "Si ce n’est pas toi : ouvre Popote, retire la clé que tu ne reconnais pas, "
        "puis ferme tes sessions dans « Mes appareils »."
    ),
    "cle_supprimee": (
        "Si ce n’est pas toi : ouvre Popote, ferme tes sessions dans « Mes appareils » "
        "et vérifie tes clés d’accès."
    ),
}
_OBJET_DE_L_AVIS: Final = {
    "connexion_par_code": OBJET_DE_LA_CONNEXION_PAR_CODE,
    "cle_ajoutee": OBJET_DE_LA_CLE_AJOUTEE,
    "cle_supprimee": OBJET_DE_LA_CLE_SUPPRIMEE,
}


def _appareil_lisible(navigateur: str, systeme: str) -> str:
    """« Chrome sur Windows » ; un côté inconnu ne s'écrit pas (un iPhone installé n'a souvent pas de
    « Safari/ » dans son agent) ; les deux inconnus : « non reconnu »."""
    nom_du_navigateur = _NAVIGATEURS.get(navigateur)
    nom_du_systeme = _SYSTEMES.get(systeme)
    if nom_du_navigateur and nom_du_systeme:
        return f"{nom_du_navigateur} sur {nom_du_systeme}"
    return nom_du_navigateur or nom_du_systeme or "non reconnu"


def texte_de_l_avis(message: "MessageAvis") -> str:
    """L'événement, l'heure à Paris et la famille de l'appareil : ni adresse IP, ni texte d'agent."""
    appareil = _appareil_lisible(message.appareil.navigateur, message.appareil.systeme)
    return "\n\n".join(
        [
            enroule(_CE_QUI_S_EST_PASSE[message.genre]),
            typographie(f"Quand : le {_date(message.quand)} (heure de Paris)\nAppareil : {appareil}"),
            enroule(_SI_C_EST_TOI[message.genre]),
            enroule(_SI_CE_N_EST_PAS_TOI[message.genre]),
        ]
    )


# --- L'enveloppe rendue : la seule chose que les réalisations envoient ---------------------------------

OBJETS_FIXES: Final = frozenset(
    {
        OBJET_DU_CODE,
        OBJET_DU_CODE_DE_REAUTH,
        OBJET_DU_CODE_D_INVITATION,
        OBJET_DE_L_INVITATION_DE_REPLI,
        OBJET_DE_LA_CONNEXION_PAR_CODE,
        OBJET_DE_LA_CLE_AJOUTEE,
        OBJET_DE_LA_CLE_SUPPRIMEE,
        OBJET_DE_LA_DEMANDE_DE_LIEN,
        OBJET_DU_RETRAIT_DE_REPLI,
        OBJET_DU_DEPART_DE_L_AUTRE,
        OBJET_DU_RAPPEL_D_EFFACEMENT,
    }
)
_CACHET: Final = object()  # seul ce module le détient : une enveloppe ne se fabrique pas ailleurs
FORME_DU_JETON_DE_LIEN: Final = re.compile(r"[A-Za-z0-9_-]{1,128}")
CHEMIN_DU_LIEN: Final = "/invitation"


LONGUEUR_MAX_DE_LA_PARTIE_LOCALE: Final = 64
TAILLE_MAX_DU_HTML: Final = 100_000


def objet_de_l_invitation(prenom_hote: str) -> str:
    """« {Hôte} t'a gardé une place en cuisine » ; le prénom de l'hôte est refusé : l'objet de repli."""
    hote = prenom_valide(prenom_hote)
    return f"{hote}{SUITE_DE_L_OBJET_DE_L_INVITATION}" if hote else OBJET_DE_L_INVITATION_DE_REPLI


def objet_du_retrait(prenom_reste: str) -> str:
    """« Tu n'es plus dans le foyer de {Hôte} » ; le prénom est refusé : l'objet de repli."""
    reste = prenom_valide(prenom_reste)
    return f"{DEBUT_DE_L_OBJET_DU_RETRAIT}{reste}" if reste else OBJET_DU_RETRAIT_DE_REPLI


def objet_admis(objet: str) -> bool:
    """Un objet fixe, ou l'un des deux gabarits à prénom d'hôte (invitation, retrait), le prénom présentable
    (30 caractères au plus)."""
    if objet in OBJETS_FIXES:
        return True
    prenom, suite, reste = objet.partition(SUITE_DE_L_OBJET_DE_L_INVITATION)
    if suite and not reste and prenom_valide(prenom) == prenom:
        return True
    debut, _, prenom = objet.partition(DEBUT_DE_L_OBJET_DU_RETRAIT)
    return not debut and bool(prenom) and prenom_valide(prenom) == prenom


def destinataire_valide(valeur: object) -> bool:
    """Une seule adresse : ASCII, sans virgule ni caractère de contrôle ou de direction, 254 au plus, un
    domaine à point (`infra.comptes.adresse_valide`, plus le point : aucun domaine sans point n'est admis)."""
    if not isinstance(valeur, str) or not adresse_valide(valeur):
        return False
    local, _, domaine = valeur.rpartition("@")
    return len(local) <= LONGUEUR_MAX_DE_LA_PARTIE_LOCALE and "." in domaine


@dataclass(frozen=True, slots=True)
class Enveloppe:
    """Ce qu'une réalisation d'`EnvoiMail` transmet au fournisseur : destinataire, objet, texte et HTML, rien
    d'autre. Le HTML dit la même chose que le texte, mis en page par `mails_gabarit`.

    Seules les fonctions `enveloppe_de_…` de ce module la fabriquent (le cachet
    est privé à ce module, un test d'architecture cherche tout autre appel) : l'objet est donc l'un des
    objets autorisés, constants, sans code ni prénom ni lien. Le `repr` masque tout : adresse, code et lien
    s'y trouveraient.
    """

    destinataire: str
    objet: str
    texte: str
    cachet: object = field(repr=False, compare=False)
    # Un code : l'heure après laquelle il est refusé ; le fournisseur ne le livre pas après (`send_before`).
    expire_le: datetime | None = None
    html: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.cachet is not _CACHET:
            raise TypeError("Enveloppe : fabriquée par les fonctions de mails_textes, pas autrement.")
        if type(self.objet) is not str or not objet_admis(self.objet):  # pas une sous-classe de str
            raise ValueError("Enveloppe : objet hors des gabarits autorisés (fixes, sans code).")
        if not destinataire_valide(self.destinataire) or not self.texte:
            raise ValueError("Enveloppe : destinataire invalide ou texte vide.")
        if self.expire_le is not None and self.expire_le.utcoffset() is None:
            raise ValueError("Enveloppe : expire_le doit porter un fuseau horaire.")
        if self.html is not None and (
            type(self.html) is not str or len(self.html.encode()) > TAILLE_MAX_DU_HTML
        ):
            raise ValueError("Enveloppe : html est une chaîne de 100 Ko au plus.")

    def __repr__(self) -> str:
        return "Enveloppe(destinataire=…, objet=…, texte=…, html=…)"


def _jour(quand: datetime) -> str:
    return quand.astimezone(_FUSEAU).strftime("%d/%m/%Y")


def _minutes(message: "MessageCode") -> str:
    return f"{message.validite_min} minute{'s' if message.validite_min > 1 else ''}"


def contenu_du_code(message: "MessageCode") -> Contenu:
    minutes = _minutes(message)
    if message.but == "reauth":
        return Contenu(
            "rose",
            "Confirme ton geste",
            (
                f"Voici ton code. {_GESTE_SENSIBLE} Il est valable {minutes}.",
                "Ne le donne à personne. Si ce n’est pas toi, ferme tes sessions dans « Mes appareils ».",
            ),
            message.code,
        )
    if message.but == "invitation":
        return Contenu(
            "rose",
            "Ton code pour rejoindre Popote",
            (
                "Voici ton code. Il confirme que cette adresse est bien la tienne, pour rejoindre un foyer "
                f"sur Popote. Il est valable {minutes}.",
                "Ne le donne à personne. Si tu n’attendais pas cette invitation, ignore ce message.",
            ),
            message.code,
        )
    return Contenu(
        "rose",
        "Ton code de connexion",
        (
            f"Voici ton code. Il est valable {minutes}.",
            "Tu n’as rien demandé ? Ne fais rien : personne n’entre sans ce code.",
        ),
        message.code,
    )


def enveloppe_du_code(message: "MessageCode", origine: str | None = None) -> Enveloppe:
    """L'échéance est celle du message (fixée à la demande) : elle n'est jamais recalculée à l'envoi.

    `origine` (ici et plus bas) : celle du front, d'où vient l'image de la marmite ; sans elle, ni image
    ni bouton."""
    objet = {
        "reauth": OBJET_DU_CODE_DE_REAUTH,
        "invitation": OBJET_DU_CODE_D_INVITATION,
    }.get(message.but, OBJET_DU_CODE)
    html = rend_le_html(contenu_du_code(message), origine)
    return Enveloppe(message.destinataire, objet, texte_du_code(message), _CACHET, message.expire_le, html)


def lien_d_invitation_admis(lien: str, origines: frozenset[str]) -> bool:
    """Vrai si le lien est `<origine du front>/invitation#<jeton>` : une origine de la liste, rien d'autre.

    Refuse une partie utilisateur (`https://notre-popote.fr@evil.example/…` : l'hôte suit l'`@`), un port non
    admis, un autre chemin, une requête, et `http` ailleurs que vers l'hôte local.
    """
    if not isinstance(lien, str):
        return False
    try:
        parties = urlsplit(lien)
        parties.port  # noqa: B018 (une lecture qui lève `ValueError` si le port est invalide)
    except ValueError:
        return False
    # `urlsplit` retire en silence tabulations, sauts de ligne et blancs de tête, et une requête vide (`?#`) :
    # la forme rendue doit être celle reçue.
    if parties.geturl() != lien:
        return False
    if "@" in parties.netloc or parties.scheme not in ("https", "http"):
        return False
    if parties.scheme == "http" and (parties.hostname or "") not in HOTES_LOCAUX:
        return False
    return (
        f"{parties.scheme}://{parties.netloc.lower()}" in origines
        and parties.path == CHEMIN_DU_LIEN
        and not parties.query
        and FORME_DU_JETON_DE_LIEN.fullmatch(parties.fragment) is not None
    )


def contenu_de_l_invitation(message: "MessageInvitation") -> Contenu:
    invite = prenom_valide(message.prenom_invite)
    hote = prenom_affichable(message.prenom_hote)
    titre = f"{invite}, {hote} t’a gardé une place !" if invite else f"{hote} t’a gardé une place !"
    return Contenu(
        "soleil",
        titre,
        (
            "Vous cuisinez une fois, vous vous régalez toute la semaine. Je pèse tes barquettes rien que "
            "pour toi.",
            f"{hote} t’invite à rejoindre son foyer sur Popote. Si tu ne connais pas cette personne, "
            "ignore ce message.",
        ),
        bouton=Bouton(f"Rejoindre {hote}", message.lien),
        note=f"Ce lien marche jusqu’au {_date(message.expire_le)}, et rien que pour toi.",
    )


def enveloppe_de_l_invitation(
    message: "MessageInvitation", origines: frozenset[str], origine: str | None = None
) -> Enveloppe:
    """`origines` : celles du front de l'environnement (`Settings.origines`)."""
    if not lien_d_invitation_admis(message.lien, origines):
        raise ValueError("Invitation : le lien n'est pas celui d'une origine du front.")
    objet = objet_de_l_invitation(message.prenom_hote)
    html = rend_le_html(contenu_de_l_invitation(message), origine)
    return Enveloppe(message.destinataire, objet, texte_de_l_invitation(message), _CACHET, html=html)


_TITRE_DE_L_AVIS: Final = {
    "connexion_par_code": "C’était bien toi ?",
    "cle_ajoutee": "Une clé d’accès a été ajoutée",
    "cle_supprimee": "Une clé d’accès a été retirée",
}


def contenu_de_l_avis(message: "MessageAvis", origine: str | None) -> Contenu:
    appareil = _appareil_lisible(message.appareil.navigateur, message.appareil.systeme)
    lien = lien_de_bouton(origine, "/compte")
    return Contenu(
        "ciel",
        _TITRE_DE_L_AVIS[message.genre],
        (
            _CE_QUI_S_EST_PASSE[message.genre],
            f"Quand : le {_date(message.quand)} (heure de Paris)\nAppareil : {appareil}",
            f"{_SI_C_EST_TOI[message.genre]} {_SI_CE_N_EST_PAS_TOI[message.genre]}",
        ),
        bouton=Bouton("Voir mes appareils", lien) if lien else None,
    )


def enveloppe_de_l_avis(message: "MessageAvis", origine: str | None = None) -> Enveloppe:
    html = rend_le_html(contenu_de_l_avis(message, origine), origine)
    return Enveloppe(
        message.destinataire, _OBJET_DE_L_AVIS[message.genre], texte_de_l_avis(message), _CACHET, html=html
    )


def _enveloppe_composee(destinataire: str, objet: str, contenu: Contenu, origine: str | None) -> Enveloppe:
    return Enveloppe(
        destinataire, objet, rend_le_texte(contenu), _CACHET, html=rend_le_html(contenu, origine)
    )


def _avec_bouton(libelle: str, origine: str | None, chemin: str) -> Bouton | None:
    lien = lien_de_bouton(origine, chemin)
    return Bouton(libelle, lien) if lien else None


def enveloppe_de_la_demande_de_lien(message: "MessageDemandeDeLien", origine: str | None = None) -> Enveloppe:
    """À l'hôte : la personne invitée dit que son lien ne marche plus. L'objet ne porte aucun prénom."""
    demandeur = prenom_affichable(message.prenom_demandeur)
    contenu = Contenu(
        "soleil",
        "Une demande de nouveau lien",
        (f"{demandeur} demande un nouveau lien. Son lien d’invitation ne marche plus.",),
        bouton=_avec_bouton("Renvoyer l’invitation", origine, "/foyer"),
    )
    return _enveloppe_composee(message.destinataire, OBJET_DE_LA_DEMANDE_DE_LIEN, contenu, origine)


def enveloppe_du_retrait(message: "MessageRetrait", origine: str | None = None) -> Enveloppe:
    """À la personne retirée : le prénom de celle qui reste est le seul prénom de l'objet (filtré)."""
    reste = prenom_affichable(message.prenom_reste)
    contenu = Contenu(
        "ciel",
        f"Tu n’es plus dans le foyer de {reste}",
        ("Tu as 30 jours pour télécharger ce qui est à toi.",),
        bouton=_avec_bouton("Télécharger mes données", origine, "/sans-foyer"),
    )
    return _enveloppe_composee(message.destinataire, objet_du_retrait(message.prenom_reste), contenu, origine)


def enveloppe_du_depart_de_l_autre(message: "MessageDepartDeLAutre", origine: str | None = None) -> Enveloppe:
    """À la personne qui reste. Une ligne déjà confirmée garde son partage : seules les charges communes
    encore à régler passent à 100 % pour elle."""
    parti = prenom_affichable(message.prenom_parti)
    contenu = Contenu(
        "ciel",
        f"{parti} a quitté le foyer",
        (
            f"{parti} a quitté le foyer. Le foyer est à toi.",
            "Les charges communes encore à régler passent à 100 % pour toi.",
        ),
    )
    return _enveloppe_composee(message.destinataire, OBJET_DU_DEPART_DE_L_AUTRE, contenu, origine)


def enveloppe_du_rappel_d_effacement(
    message: "MessageRappelDEffacement", origine: str | None = None
) -> Enveloppe:
    contenu = Contenu(
        "ciel",
        "Ton compte s’efface bientôt",
        (
            f"Ton compte s’efface le {_jour(message.efface_le)}. Télécharge tes données, ou rejoins un "
            "foyer avec une nouvelle invitation.",
        ),
        bouton=_avec_bouton("Télécharger mes données", origine, "/sans-foyer"),
    )
    return _enveloppe_composee(message.destinataire, OBJET_DU_RAPPEL_D_EFFACEMENT, contenu, origine)
